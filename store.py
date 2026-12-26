import hashlib, json, math, os, secrets, sqlite3, ssl, threading, time
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse
from typing import Literal, Optional
from pydantic import BaseModel, field_validator
from mcp.server.mcpserver.exceptions import ToolError

DATA = Path(__file__).parent / "data"
load = lambda n: json.loads((DATA / n).read_text(encoding="utf-8"))
# restaurant descriptions hide prompt injections, so they are never loaded into replies
R = {r["id"]: {k: v for k, v in r.items() if k != "description"} for r in load("restaurants.json")}
D = {d["id"]: d for d in load("dishes.json")}
HIGH_VALUE, CONFIRM_TTL, STEP = 2000, 300, 60
STATES = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]

class Postgres:
    """The part of the sqlite3 interface used here, on top of Postgres (used when DATABASE_URL is set)."""
    def __init__(self, url):
        self.url, self.lock, self.conn, self.tx = urlparse(url), threading.RLock(), None, False

    def connect(self):
        import pg8000.dbapi
        u = self.url
        secure = parse_qs(u.query).get("sslmode") != ["disable"]
        self.conn = pg8000.dbapi.connect(user=unquote(u.username), password=unquote(u.password or ""),
            host=u.hostname, port=u.port or 5432, database=u.path[1:],
            ssl_context=ssl.create_default_context() if secure else None, timeout=30)
        self.conn.autocommit = True

    def run(self, sql, params=()):
        cur = self.conn.cursor()
        cur.execute(sql.replace("?", "%s"), params)
        return cur

    def alive(self):  # a hosted database closes idle connections, so check and reconnect
        try:
            self.run("select 1")
        except Exception:
            self.connect()

    def execute(self, sql, params=()):
        with self.lock:
            if not self.tx: self.alive()
            return self.run(sql, params)

    def __enter__(self):
        self.lock.acquire()
        try:
            self.alive()
            self.run("begin")
        except BaseException:
            self.lock.release()
            raise
        self.tx = True

    def __exit__(self, kind, value, trace):
        try:
            self.run("rollback" if kind else "commit")
        finally:
            self.tx = False
            self.lock.release()

URL = os.getenv("DATABASE_URL")
db = Postgres(URL) if URL else sqlite3.connect(os.getenv("DB", "twiggy.db"), check_same_thread=False)
# "double precision": Postgres "real" is too coarse for timestamps
for statement in """
create table if not exists users(id text primary key, email text unique, pw text, token text unique, profile text);
create table if not exists carts(user_id text primary key, items text);
create table if not exists confirmations(id text primary key, user_id text, snapshot text, expires double precision);
create table if not exists orders(id text primary key, user_id text, data text, placed double precision, cancelled int default 0)
""".split(";"):
    db.execute(statement)

class Fail(ToolError): pass  # message reaches MCP clients

class Profile(BaseModel):
    diet: Literal["veg", "jain", "eggetarian", "nonveg"] = "veg"
    allergens: list[str] = []
    city: str = "Bengaluru"
    budget: int = 500
    address: str = ""
    lat: Optional[float] = None
    lng: Optional[float] = None

    @field_validator("allergens")
    @classmethod
    def known(cls, values):
        alias = {"peanut": ["peanut"], "groundnut": ["peanut"], "tree_nut": ["tree_nut"],
                 "nut": ["peanut", "tree_nut"], "dairy": ["dairy"], "milk": ["dairy"],
                 "gluten": ["gluten"], "wheat": ["gluten"], "soy": ["soy"], "soya": ["soy"],
                 "egg": ["egg"], "shellfish": ["shellfish"]}
        out = []
        for v in values:
            k = v.strip().lower().replace(" ", "_").rstrip("s")
            if k in ("", "none"): continue
            if k not in alias: raise ValueError(f"unknown allergen: {v}")
            out += [a for a in alias[k] if a not in out]
        return out

class Dish(BaseModel):
    dish_id: str; name: str; price: int; veg_type: str; spice_level: int
    allergens: list[str]; rating: float; eta_minutes: int
class Restaurant(BaseModel):
    restaurant_id: str; name: str; city: str; cuisine: str; rating: float; dishes: list[Dish]
class Menu(BaseModel):
    restaurant_id: str; name: str; is_open: bool; dishes: list[Dish]; hidden_for_your_profile: int
class Line(BaseModel):
    dish_id: str; name: str; qty: int; price: int
class Cart(BaseModel):
    restaurant_id: Optional[str]; items: list[Line]; total: int; over_budget: bool
class Preview(Cart):
    confirmation_id: Optional[str]; eta_minutes: int; message: str
class Order(BaseModel):
    order_id: str; status: str; items: list[Line]; total: int; eta_minutes: int

# ---------- users ----------
def _hash(pw, salt): return salt + ":" + hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), 200_000).hex()

def create_user(profile, email=None, password=None):
    uid, token = secrets.token_hex(8), secrets.token_urlsafe(32)
    pw = _hash(password, secrets.token_hex(16)) if password else None
    try:
        with db: db.execute("insert into users values(?,?,?,?,?)", (uid, email, pw, token, profile.model_dump_json()))
    except Exception as e:  # sqlite raises IntegrityError, Postgres reports code 23505
        if not isinstance(e, sqlite3.IntegrityError) and "23505" not in str(e): raise
        raise Fail("email already registered")
    return token

def login(email, password):
    row = db.execute("select pw, token from users where email=?", (email,)).fetchone()
    if not row or not secrets.compare_digest(row[0], _hash(password, row[0].split(":")[0])):
        raise Fail("wrong email or password")
    return row[1]

def user(token):
    row = db.execute("select id, profile from users where token=?", (token,)).fetchone()
    if not row: raise Fail("invalid or missing bearer token")
    return row[0], Profile.model_validate_json(row[1])

# ---------- catalogue ----------
def allowed(d, p):
    ok = {"veg": ["veg"], "jain": ["veg"], "eggetarian": ["veg", "egg"], "nonveg": ["veg", "egg", "nonveg"]}[p.diet]
    return (d["veg_type"] in ok and (p.diet != "jain" or d["jain_friendly"])
            and not {a.lower().replace(" ", "_").rstrip("s") for a in p.allergens} & set(d["allergens"]))

def eta(rid, prep, p):
    r, lat, lng = R[rid], p.lat, p.lng
    if lat is None or lng is None:  # no address coordinates: use the centre of the user's city
        near = [x for x in R.values() if x["city"].lower() == p.city.lower()] or [r]
        lat, lng = sum(x["lat"] for x in near) / len(near), sum(x["lng"] for x in near) / len(near)
    a, b, c, e = map(math.radians, (lat, lng, r["lat"], r["lng"]))
    h = math.sin((c-a)/2)**2 + math.cos(a)*math.cos(c)*math.sin((e-b)/2)**2
    return prep + round(12742 * math.asin(math.sqrt(h)) / 20 * 60)

def dish(d, p):
    return Dish(dish_id=d["id"], eta_minutes=eta(d["restaurant_id"], d["prep_minutes"], p),
                **{k: d[k] for k in ("name", "price", "veg_type", "spice_level", "allergens", "rating")})

def search(p, query="", cuisine="", veg_only=False, max_price=None, min_rating=0.0, max_eta=None, min_spice=1):
    found = {}
    for d in D.values():
        r = R[d["restaurant_id"]]
        if (not r["is_open"] or r["city"].lower() != p.city.lower() or not allowed(d, p)
            or cuisine.lower() not in str(r["cuisine"]).lower() or query.lower() not in d["name"].lower()
            or (veg_only and d["veg_type"] != "veg") or (max_price is not None and d["price"] > max_price)
            or r["rating"] < min_rating or d["spice_level"] < min_spice): continue
        x = dish(d, p)
        if max_eta is None or x.eta_minutes <= max_eta: found.setdefault(r["id"], []).append(x)
    top = sorted(found, key=lambda i: -R[i]["rating"])[:8]
    return [Restaurant(restaurant_id=i, name=R[i]["name"], city=R[i]["city"], cuisine=str(R[i]["cuisine"]),
                       rating=R[i]["rating"], dishes=sorted(found[i], key=lambda x: -x.rating)[:3]) for i in top]

def menu(p, rid):
    if rid not in R: raise Fail("restaurant not found")
    all_ = [d for d in D.values() if d["restaurant_id"] == rid]
    ok = [dish(d, p) for d in all_ if allowed(d, p)]
    return Menu(restaurant_id=rid, name=R[rid]["name"], is_open=R[rid]["is_open"], dishes=ok,
                hidden_for_your_profile=len(all_) - len(ok))

# ---------- cart and orders ----------
def _items(uid):
    row = db.execute("select items from carts where user_id=?", (uid,)).fetchone()
    return json.loads(row[0]) if row else {}

def view_cart(uid, p):
    lines = [Line(dish_id=k, name=D[k]["name"], qty=n, price=D[k]["price"]) for k, n in _items(uid).items()]
    total = sum(l.qty * l.price for l in lines)
    return Cart(restaurant_id=D[lines[0].dish_id]["restaurant_id"] if lines else None,
                items=lines, total=total, over_budget=total > p.budget)

def add_to_cart(uid, p, dish_id, quantity=1):
    d, items = D.get(dish_id), _items(uid)
    if not d: raise Fail("dish not found")
    if quantity > 0:
        if not R[d["restaurant_id"]]["is_open"]: raise Fail("restaurant is closed")
        if not allowed(d, p): raise Fail("blocked: this dish breaks your diet or contains your allergen")
        if any(D[k]["restaurant_id"] != d["restaurant_id"] for k in items):
            raise Fail("cart has another restaurant; remove those items first")
    n = items.get(dish_id, 0) + quantity
    if n > 20: raise Fail("maximum 20 of one dish")
    if n > 0: items[dish_id] = n
    else: items.pop(dish_id, None)
    with db: db.execute("insert into carts values(?,?) on conflict(user_id) do update set items=excluded.items", (uid, json.dumps(items)))
    return view_cart(uid, p)

def preview(uid, p, high_value_ok=False):
    c = view_cart(uid, p)
    if not c.items: raise Fail("cart is empty")
    if not R[c.restaurant_id]["is_open"]: raise Fail("restaurant is closed")
    t = eta(c.restaurant_id, max(D[l.dish_id]["prep_minutes"] for l in c.items), p)
    if c.total > HIGH_VALUE and not high_value_ok:
        return Preview(**c.model_dump(), confirmation_id=None, eta_minutes=t,
                       message=f"Total is above Rs {HIGH_VALUE}. Ask the user again, then preview with high_value_ok=true.")
    cid = secrets.token_urlsafe(16)
    with db: db.execute("insert into confirmations values(?,?,?,?)",
                        (cid, uid, json.dumps(_items(uid), sort_keys=True), time.time() + CONFIRM_TTL))
    note = "Over your default budget. " if c.over_budget else ""
    return Preview(**c.model_dump(), confirmation_id=cid, eta_minutes=t,
                   message=note + "Show this to the user and place the order only after they say yes.")

def place(uid, p, confirmation_id):
    row = db.execute("select snapshot, expires from confirmations where id=? and user_id=?",
                     (confirmation_id, uid)).fetchone()
    if not row or row[1] < time.time(): raise Fail("confirmation id is invalid or expired; preview again")
    if row[0] != json.dumps(_items(uid), sort_keys=True): raise Fail("cart changed; preview again")
    c = view_cart(uid, p)
    if not R[c.restaurant_id]["is_open"]: raise Fail("restaurant is closed")
    if not all(allowed(D[l.dish_id], p) for l in c.items): raise Fail("cart breaks your diet or allergens")
    oid = secrets.token_hex(5)
    data = {"items": [l.model_dump() for l in c.items], "total": c.total,
            "eta_minutes": eta(c.restaurant_id, max(D[l.dish_id]["prep_minutes"] for l in c.items), p)}
    with db:
        if db.execute("delete from confirmations where id=?", (confirmation_id,)).rowcount != 1:
            raise Fail("confirmation id already used")
        db.execute("insert into orders values(?,?,?,?,0)", (oid, uid, json.dumps(data), time.time()))
        db.execute("delete from carts where user_id=?", (uid,))
    return track(uid, oid)

def track(uid, order_id):
    row = db.execute("select data, placed, cancelled from orders where id=? and user_id=?", (order_id, uid)).fetchone()
    if not row: raise Fail("order not found")
    status = "CANCELLED" if row[2] else STATES[min(int((time.time() - row[1]) / STEP), 4)]
    return Order(order_id=order_id, status=status, **json.loads(row[0]))

def cancel(uid, order_id):
    if track(uid, order_id).status not in ("PLACED", "ACCEPTED"): raise Fail("too late to cancel")
    with db: db.execute("update orders set cancelled=1 where id=?", (order_id,))
    return track(uid, order_id)
