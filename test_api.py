import os; os.environ["DB"] = ":memory:"
from fastapi.testclient import TestClient
from main import app

with TestClient(app) as c:
    def user(**p):
        return {"Authorization": "Bearer " + c.post("/api/eval/token", json=p).json()["token"]}
    a = user(diet="veg", allergens=["peanut"], city="Bengaluru", budget=500)
    b = user(diet="nonveg", allergens=[], city="Mumbai", budget=500)
    found = c.get("/api/restaurants", params={"max_price": 300}, headers=a).json()
    dish = found[0]["dishes"][0]
    assert dish["veg_type"] == "veg" and "peanut" not in dish["allergens"]
    assert c.post("/api/cart", params={"dish_id": dish["dish_id"]}, headers=a).status_code == 200
    assert c.get("/api/cart", headers=b).json()["items"] == []          # users are isolated
    assert c.post("/api/orders", params={"confirmation_id": "fake"}, headers=a).status_code == 409
    cid = c.post("/api/orders/preview", headers=a).json()["confirmation_id"]
    assert c.post("/api/orders", params={"confirmation_id": cid}, headers=b).status_code == 409
    order = c.post("/api/orders", params={"confirmation_id": cid}, headers=a).json()
    assert order["status"] == "PLACED"
    assert c.get("/api/orders/" + order["order_id"], headers=b).status_code == 409
    assert c.post(f"/api/orders/{order['order_id']}/cancel", headers=a).json()["status"] == "CANCELLED"
    assert c.get("/api/cart").status_code == 401
print("ALL TESTS PASSED")
