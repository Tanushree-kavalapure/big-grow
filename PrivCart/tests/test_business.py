import json

from conftest import data, place_order, product_id


def _new_order(customer, app, sku="GB-APL", qty=1):
    return place_order(customer, [(product_id(app, sku), qty)])[0]["order_number"]


def test_business_receives_orders_with_minimal_customer_data(customer, business, app):
    num = _new_order(customer, app)
    orders = data(business.get("/api/business/orders?status=placed"))
    assert num in [o["order_number"] for o in orders]
    detail = data(business.get(f"/api/business/orders/{num}"))
    assert detail["customer"]["display_name"] == "Priya S."
    assert detail["customer"]["customer_ref"].startswith("CUS-")
    assert detail["customer"]["delivery_area"] == "Bengaluru 560008"
    blob = json.dumps(detail)
    # No phone, email or street address reaches the store.
    for secret in ("98450", "priya@privcart.local", "Lakeview", "HAL 2nd Stage", "Ring the bell"):
        assert secret not in blob, secret
    page = business.get(f"/business/orders/{num}").data.decode()
    assert "Lakeview" not in page and "98450" not in page


def test_business_cannot_see_other_business_orders_or_products(customer, business, other_business, app):
    num = _new_order(customer, app)  # Green Basket order
    assert other_business.get(f"/api/business/orders/{num}").status_code == 404
    assert other_business.post(f"/api/business/orders/{num}/status", {"status": "accepted"}).status_code == 404
    assert other_business.get(f"/business/orders/{num}").status_code == 404
    gb_product = product_id(app, "GB-APL")
    assert other_business.patch(f"/api/business/products/{gb_product}", {"price": 1}).status_code == 404
    assert other_business.post(f"/api/business/products/{gb_product}/stock", {"quantity": 0}).status_code == 404
    skus = {p["sku"] for p in data(other_business.get("/api/business/products"))}
    assert "GB-APL" not in skus


def test_order_status_workflow(customer, business, app):
    num = _new_order(customer, app)
    url = f"/api/business/orders/{num}/status"
    assert business.post(url, {"status": "ready_for_pickup"}).status_code == 409  # can't skip steps
    assert data(business.post(url, {"status": "accepted"}))["status"] == "accepted"
    assert data(business.post(url, {"status": "preparing"}))["status"] == "preparing"
    assert data(business.post(url, {"status": "ready_for_pickup"}))["status"] == "ready_for_pickup"
    assert business.post(url, {"status": "delivered"}).status_code == 422  # not a business status
    with app.app_context():
        from database.db import query_all
        rows = query_all("SELECT h.to_status, h.actor_role FROM order_status_history h JOIN orders o"
                         " ON o.id = h.order_id WHERE o.order_number = ? ORDER BY h.id", (num,))
        assert [r["to_status"] for r in rows] == ["placed", "accepted", "preparing", "ready_for_pickup"]
        assert [r["actor_role"] for r in rows][1:] == ["business"] * 3


def test_reject_order_restores_stock(customer, business, app):
    pid = product_id(app, "GB-MNG")
    num = place_order(customer, [(pid, 2)])[0]["order_number"]
    r = business.post(f"/api/business/orders/{num}/status", {"status": "rejected", "reason": "Mangoes bruised"})
    assert data(r)["status"] == "rejected"
    with app.app_context():
        from database.db import query_value
        assert query_value("SELECT quantity FROM inventory WHERE product_id = ?", (pid,)) == 12
    detail = data(customer.get(f"/api/orders/{num}"))
    assert detail["status"] == "rejected" and detail["status_reason"] == "Mangoes bruised"


def test_product_management(business, customer):
    cats = data(business.get("/api/business/categories"))
    fruits = next(c for c in cats if c["name"] == "Fruits")
    r = business.post("/api/business/products", {"name": "Kiwi", "sku": "GB-KIW", "price": "149.50", "unit": "3 pcs",
                                                 "category_id": fruits["id"], "stock": 15})
    assert r.status_code == 201, r.get_json()
    kiwi = data(r)
    assert kiwi["price_cents"] == 14950 and kiwi["stock"] == 15
    assert business.post("/api/business/products", {"name": "Dup", "sku": "GB-KIW", "price": 1, "unit": "1",
                                                    "stock": 1}).status_code == 422
    upd = data(business.patch(f"/api/business/products/{kiwi['id']}", {"price": 129, "name": "Green Kiwi"}))
    assert upd["price_cents"] == 12900 and upd["name"] == "Green Kiwi"
    stock = data(business.post(f"/api/business/products/{kiwi['id']}/stock", {"quantity": 3}))
    assert stock["stock"] == 3 and stock["stock_state"] == "low_stock"
    stock = data(business.post(f"/api/business/products/{kiwi['id']}/stock", {"delta": 7}))
    assert stock["stock"] == 10
    assert business.post(f"/api/business/products/{kiwi['id']}/stock", {"delta": -50}).status_code == 422
    # Customers see it; then it is marked unavailable and disappears from the store.
    assert any(p["id"] == kiwi["id"] for p in data(customer.get("/api/catalog/products?q=kiwi")))
    data(business.patch(f"/api/business/products/{kiwi['id']}", {"is_available": False}))
    assert not data(customer.get("/api/catalog/products?q=kiwi"))
    assert customer.get(f"/api/catalog/products/{kiwi['id']}").status_code == 404


def test_category_management(business, other_business):
    cat = data(business.post("/api/business/categories", {"name": "Organic", "description": "Certified organic"}))
    assert cat["slug"] == "organic"
    assert business.post("/api/business/categories", {"name": "organic"}).status_code == 422
    assert data(business.patch(f"/api/business/categories/{cat['id']}", {"name": "Organic Produce"}))["name"] \
        == "Organic Produce"
    assert other_business.patch(f"/api/business/categories/{cat['id']}", {"name": "Mine"}).status_code == 403
    platform = next(c for c in data(business.get("/api/business/categories")) if c["name"] == "Fruits")
    assert business.patch(f"/api/business/categories/{platform['id']}", {"name": "Fruit"}).status_code == 403


def test_summary_and_analytics(customer, business, app):
    before = data(business.get("/api/business/summary"))["stats"]
    _new_order(customer, app)
    stats = data(business.get("/api/business/summary"))["stats"]
    assert stats["total_orders"] == before["total_orders"] + 1
    assert stats["pending_orders"] == before["pending_orders"] + 1
    assert stats["completed_orders"] >= 1 and stats["available_products"] > 0
    a = data(business.get("/api/business/analytics?days=7"))
    assert len(a["daily"]) == 7 and a["total_orders"] >= 1 and a["revenue_cents"] > 0
    assert a["popular"] and a["inventory"]["product_count"] == 14


def test_business_pages_render(customer, business, app):
    num = _new_order(customer, app)
    for url in ("/business/", "/business/orders", "/business/orders?status=closed", "/business/orders?status=all",
                f"/business/orders/{num}", "/business/inventory", "/business/inventory?filter=low_stock",
                "/business/categories", "/business/analytics", "/business/analytics?days=30"):
        assert business.get(url).status_code == 200, url
    assert num in business.get("/business/").data.decode()
