import json, math, uuid
from pathlib import Path
from typing import Literal, Optional
from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

DATA = Path(__file__).parent / "data"
load = lambda n: json.loads((DATA / n).read_text(encoding="utf-8"))
# description is dropped: the dataset hides prompt injections in it
R = {r["id"]: {k: v for k, v in r.items() if k != "description"} for r in load("restaurants.json")}
D = {d["id"]: d for d in load("dishes.json")}
CARTS, ORDERS = {}, {}   # in memory: lost on restart

app = FastAPI(title="Twiggy Commerce API")
Diet = Literal["veg", "jain", "nonveg"]

class Profile(BaseModel):
    diet: Diet
    allergens: list[str]

class AddItem(BaseModel):
    dish_id: str
    qty: int = Field(1, ge=1, le=20)
    profile: Profile

class Order(BaseModel):
    cart_id: str
    profile: Profile
    lat: float
    lng: float
    confirm: bool = False

def problem(d, diet, allergens):
    if diet == "veg" and d["veg_type"] != "veg": return "not vegetarian"
    if diet == "jain" and not (d["jain_friendly"] and d["veg_type"] == "veg"): return "not jain friendly"
    hit = {a.lower() for a in allergens} & set(d["allergens"])
    if hit: return "contains " + ", ".join(sorted(hit))

def eta(rid, prep, lat, lng):
    r = R[rid]
    a, b, c, e = map(math.radians, (lat, lng, r["lat"], r["lng"]))
    h = math.sin((c-a)/2)**2 + math.cos(a)*math.cos(c)*math.sin((e-b)/2)**2
    km = 12742 * math.asin(math.sqrt(h))
    return prep + round(km / 20 * 60)   # assumes 20 km/h

def get(table, key, what):
    if key not in table: raise HTTPException(404, f"{what} not found")
    return table[key]

@app.get("/restaurants")
def restaurants(city: Optional[str] = None, cuisine: Optional[str] = None, open_only: bool = True):
    return [r for r in R.values()
            if (not city or r["city"].lower() == city.lower())
            and (not cuisine or cuisine.lower() in str(r["cuisine"]).lower())
            and (not open_only or r["is_open"])]

@app.get("/dishes")
def dishes(city: Optional[str] = None, restaurant_id: Optional[str] = None, q: Optional[str] = None,
           diet: Diet = "nonveg", exclude_allergens: list[str] = Query([]),
           max_price: Optional[int] = None, min_spice: int = 1, max_eta: Optional[int] = None,
           lat: Optional[float] = None, lng: Optional[float] = None, limit: int = 20):
    if max_eta is not None and (lat is None or lng is None):
        raise HTTPException(422, "max_eta needs lat and lng")
    out = []
    for d in D.values():
        r = R[d["restaurant_id"]]
        if (not r["is_open"] or problem(d, diet, exclude_allergens)
            or (restaurant_id and r["id"] != restaurant_id)
            or (city and r["city"].lower() != city.lower())
            or (q and q.lower() not in d["name"].lower())
            or (max_price is not None and d["price"] > max_price)
            or d["spice_level"] < min_spice): continue
        t = eta(r["id"], d["prep_minutes"], lat, lng) if lat is not None and lng is not None else None
        if max_eta is not None and t > max_eta: continue
        out.append({**d, "restaurant_name": r["name"], "eta_minutes": t})
    return sorted(out, key=lambda d: -d["rating"])[:limit]

@app.get("/restaurants/{rid}/menu")
def menu(rid: str):
    get(R, rid, "restaurant")
    return [d for d in D.values() if d["restaurant_id"] == rid]

def view(cid):
    c = get(CARTS, cid, "cart")
    items = [{"dish_id": k, "name": D[k]["name"], "qty": n, "price": D[k]["price"]} for k, n in c["items"].items()]
    return {"cart_id": cid, "restaurant_id": c["rid"], "items": items,
            "total": sum(i["qty"] * i["price"] for i in items)}

@app.post("/carts")
def new_cart():
    cid = uuid.uuid4().hex
    CARTS[cid] = {"rid": None, "items": {}}
    return view(cid)

@app.get("/carts/{cid}")
def show_cart(cid: str): return view(cid)

@app.post("/carts/{cid}/items")
def add(cid: str, item: AddItem):
    c, d = get(CARTS, cid, "cart"), get(D, item.dish_id, "dish")
    if not R[d["restaurant_id"]]["is_open"]: raise HTTPException(409, "restaurant is closed")
    why = problem(d, item.profile.diet, item.profile.allergens)
    if why: raise HTTPException(409, why)
    if c["rid"] not in (None, d["restaurant_id"]): raise HTTPException(409, "cart holds another restaurant")
    c["rid"] = d["restaurant_id"]
    c["items"][item.dish_id] = c["items"].get(item.dish_id, 0) + item.qty
    return view(cid)

@app.delete("/carts/{cid}/items/{dish_id}")
def remove(cid: str, dish_id: str):
    get(CARTS, cid, "cart")["items"].pop(dish_id, None)
    if not CARTS[cid]["items"]: CARTS[cid]["rid"] = None
    return view(cid)

@app.post("/orders")
def order(o: Order):
    v = view(o.cart_id)
    if not v["items"]: raise HTTPException(409, "cart is empty")
    if not R[v["restaurant_id"]]["is_open"]: raise HTTPException(409, "restaurant is closed")
    for i in v["items"]:
        why = problem(D[i["dish_id"]], o.profile.diet, o.profile.allergens)
        if why: raise HTTPException(409, f"{i['name']}: {why}")
    v["eta_minutes"] = eta(v["restaurant_id"], max(D[i["dish_id"]]["prep_minutes"] for i in v["items"]), o.lat, o.lng)
    if not o.confirm: return {**v, "status": "needs_confirmation"}
    oid = uuid.uuid4().hex[:10]
    ORDERS[oid] = {**v, "order_id": oid, "status": "placed"}
    del CARTS[o.cart_id]
    return ORDERS[oid]

@app.get("/orders/{oid}")
def show_order(oid: str): return get(ORDERS, oid, "order")
