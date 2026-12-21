from fastapi.testclient import TestClient
from main import app, D, R
c = TestClient(app)
p = {"diet": "veg", "allergens": ["peanut"]}
found = c.get("/dishes", params={"city": "Bengaluru", "diet": "veg", "exclude_allergens": "peanut", "max_price": 300}).json()
assert found and all(d["veg_type"] == "veg" and "peanut" not in d["allergens"] and d["price"] <= 300 for d in found)
cid = c.post("/carts").json()["cart_id"]
assert c.post(f"/carts/{cid}/items", json={"dish_id": found[0]["id"], "profile": p}).status_code == 200
body = {"cart_id": cid, "profile": p, "lat": 12.97, "lng": 77.59}
assert c.post("/orders", json=body).json()["status"] == "needs_confirmation"
assert c.post("/orders", json={**body, "confirm": True}).json()["status"] == "placed"
closed = [d for d in D.values() if not R[d["restaurant_id"]]["is_open"]]
if closed:
    cid = c.post("/carts").json()["cart_id"]
    r = c.post(f"/carts/{cid}/items", json={"dish_id": closed[0]["id"], "profile": {"diet": "nonveg", "allergens": []}})
    assert r.status_code == 409
assert "description" not in c.get("/restaurants").json()[0]
print("ALL TESTS PASSED")
