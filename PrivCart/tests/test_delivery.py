import json

from conftest import data, place_order, product_id


def _ready_order(customer, business, app, sku="GB-APL"):
    num = place_order(customer, [(product_id(app, sku), 1)])[0]["order_number"]
    for s in ("accepted", "preparing", "ready_for_pickup"):
        assert business.post(f"/api/business/orders/{num}/status", {"status": s}).status_code == 200
    return num


def _find(client, num):
    return next((d for d in data(client.get("/api/delivery/assignments")) if d["order_number"] == num), None)


def test_ready_order_is_auto_assigned_to_a_partner(customer, business, courier, other_courier, app):
    num = _ready_order(customer, business, app)
    mine, theirs = _find(courier, num), _find(other_courier, num)
    assert (mine is None) != (theirs is None), "assigned to exactly one partner"
    job = mine or theirs
    assert job["status"] == "assigned" and job["can_respond"]
    # The assigned partner sees the full delivery details.
    assert job["customer"]["name"] == "Priya Sharma"
    assert job["customer"]["phone"] == "+91 98450 12345"
    assert "Flat 302, Lakeview Apartments" in job["customer"]["address_lines"]


def test_full_delivery_flow(customer, business, courier, other_courier, app):
    data(other_courier.patch("/api/delivery/availability", {"is_available": False}))
    num = _ready_order(customer, business, app)
    job = _find(courier, num)
    assert job and job["status"] == "assigned"
    did = job["id"]
    url = f"/api/delivery/{did}/status"
    assert courier.post(url, {"status": "picked_up"}).status_code == 409  # must accept first
    assert data(courier.post(f"/api/delivery/{did}/accept"))["status"] == "accepted"
    assert courier.post(url, {"status": "delivered"}).status_code == 409  # cannot skip
    assert data(courier.post(url, {"status": "picked_up"}))["status"] == "picked_up"
    assert data(customer.get(f"/api/orders/{num}"))["status"] == "picked_up"
    assert data(courier.post(url, {"status": "out_for_delivery"}))["status"] == "out_for_delivery"
    done = data(courier.post(url, {"status": "delivered"}))
    assert done["status"] == "delivered" and done["delivered_at"]
    # Contact details are masked once delivered.
    assert done["customer"]["masked"] and "98450" not in done["customer"]["phone"]
    assert done["customer"]["address_lines"] == []
    history = data(courier.get("/api/delivery/history"))
    assert history[0]["order_number"] == num
    assert "Lakeview" not in json.dumps(history)
    order = data(customer.get(f"/api/orders/{num}"))
    assert order["status"] == "delivered"
    assert all(s["state"] == "done" for s in order["timeline"])
    assert data(business.get(f"/api/business/orders/{num}"))["status"] == "delivered"


def test_partner_cannot_touch_others_deliveries(customer, business, courier, other_courier, app):
    data(other_courier.patch("/api/delivery/availability", {"is_available": False}))
    num = _ready_order(customer, business, app)
    did = _find(courier, num)["id"]
    assert other_courier.get(f"/api/delivery/{did}").status_code == 404
    assert other_courier.post(f"/api/delivery/{did}/accept").status_code == 404
    assert other_courier.post(f"/api/delivery/{did}/status", {"status": "picked_up"}).status_code == 404
    assert other_courier.get(f"/delivery/{did}").status_code == 404
    # A delivery partner cannot use the business API to push the order along either.
    assert other_courier.post(f"/api/business/orders/{num}/status", {"status": "accepted"}).status_code == 403


def test_decline_reassigns_or_returns_to_pool(customer, business, courier, other_courier, app):
    data(other_courier.patch("/api/delivery/availability", {"is_available": False}))
    num = _ready_order(customer, business, app)
    did = _find(courier, num)["id"]
    data(other_courier.patch("/api/delivery/availability", {"is_available": True}))
    res = data(courier.post(f"/api/delivery/{did}/decline"))
    assert res["reassigned"]
    assert _find(other_courier, num)["status"] == "assigned"
    # Second decline with nobody else online -> open pool.
    data(courier.patch("/api/delivery/availability", {"is_available": False}))
    res = data(other_courier.post(f"/api/delivery/{did}/decline"))
    assert not res["reassigned"]
    pool = data(other_courier.get("/api/delivery/pool"))
    item = next(p for p in pool if p["order_number"] == num)
    # Pool entries reveal only the delivery area.
    assert item["delivery_area"] == "Bengaluru 560008"
    assert "Lakeview" not in json.dumps(item) and "98450" not in json.dumps(item)


def test_claim_from_pool(customer, business, courier, other_courier, app):
    for c in (courier, other_courier):
        data(c.patch("/api/delivery/availability", {"is_available": False}))
    num = _ready_order(customer, business, app)
    with app.app_context():
        from database.db import query_one
        d = query_one("SELECT d.* FROM deliveries d JOIN orders o ON o.id = d.order_id WHERE o.order_number = ?",
                      (num,))
        assert d["status"] == "unassigned" and d["partner_id"] is None
    assert courier.post(f"/api/delivery/{d['id']}/claim").status_code == 409  # offline
    data(courier.patch("/api/delivery/availability", {"is_available": True}))
    data(other_courier.patch("/api/delivery/availability", {"is_available": True}))
    claimed = data(courier.post(f"/api/delivery/{d['id']}/claim"))
    assert claimed["status"] == "accepted" and claimed["customer"]["name"] == "Priya Sharma"
    assert other_courier.post(f"/api/delivery/{d['id']}/claim").status_code == 409


def test_delivery_summary_and_pages(customer, business, courier, other_courier, app):
    data(other_courier.patch("/api/delivery/availability", {"is_available": False}))
    num = _ready_order(customer, business, app)
    s = data(courier.get("/api/delivery/summary"))
    assert s["pending"] >= 1 and s["completed"] >= 1
    did = _find(courier, num)["id"]
    for url in ("/delivery/", "/delivery/?tab=available", "/delivery/?tab=history", "/delivery/history",
                f"/delivery/{did}"):
        assert courier.get(url).status_code == 200, url
    assert num in courier.get("/delivery/").data.decode()
