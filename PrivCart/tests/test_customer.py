import re

from conftest import data, place_order, product_id


def test_browse_search_and_filter(customer):
    products = data(customer.get("/api/catalog/products"))
    assert len(products) >= 20
    assert all(p["is_available"] for p in products)
    apples = data(customer.get("/api/catalog/products?q=apple"))
    assert [p["name"] for p in apples] == ["Shimla Apples"]
    dairy = data(customer.get("/api/catalog/products?category=dairy-eggs"))
    assert dairy and all(p["category_slug"] == "dairy-eggs" for p in dairy)
    cats = data(customer.get("/api/catalog/categories"))
    assert {"Fruits", "Pantry"} <= {c["name"] for c in cats}
    detail = data(customer.get(f"/api/catalog/products/{apples[0]['id']}"))
    assert detail["price_cents"] == 18000 and detail["stock_state"] == "in_stock"


def test_out_of_stock_product_is_shown_but_not_purchasable(customer, app):
    bread = product_id(app, "DF-BRD")  # seeded with 0 stock
    p = data(customer.get(f"/api/catalog/products/{bread}"))
    assert p["stock_state"] == "out_of_stock" and not p["purchasable"]
    r = customer.post("/api/cart/items", {"product_id": bread})
    assert r.status_code == 409


def test_cart_add_update_remove_and_totals(customer, app):
    apples, milk, rice = product_id(app, "GB-APL"), product_id(app, "GB-MLK"), product_id(app, "DF-RCE")
    customer.post("/api/cart/items", {"product_id": apples, "quantity": 2})
    customer.post("/api/cart/items", {"product_id": milk})
    cart = data(customer.post("/api/cart/items", {"product_id": milk}))  # adds onto existing line
    lines = {i["product_id"]: i for i in cart["items"]}
    assert lines[milk]["quantity"] == 2
    assert cart["subtotal_cents"] == 2 * 18000 + 2 * 6200
    assert cart["delivery_fee_cents"] == 3000  # under the free-delivery threshold
    cart = data(customer.patch(f"/api/cart/items/{apples}", {"quantity": 3}))
    assert cart["delivery_fee_cents"] == 0  # 3*180 + 2*62 = 664 >= 500
    cart = data(customer.patch(f"/api/cart/items/{apples}", {"quantity": 1}))
    assert cart["subtotal_cents"] == 18000 + 2 * 6200
    assert cart["delivery_fee_cents"] == 3000 and cart["total_cents"] == 18000 + 12400 + 3000
    cart = data(customer.post("/api/cart/items", {"product_id": rice}))
    assert len(cart["groups"]) == 2  # two stores
    cart = data(customer.delete(f"/api/cart/items/{rice}"))
    assert len(cart["groups"]) == 1
    cart = data(customer.patch(f"/api/cart/items/{milk}", {"quantity": 0}))
    assert [i["product_id"] for i in cart["items"]] == [apples]
    assert customer.patch(f"/api/cart/items/{apples}", {"quantity": 9999}).status_code == 422
    assert customer.patch(f"/api/cart/items/{apples}", {"quantity": 45}).status_code == 409  # stock is 40


def test_place_order_generates_ids_reserves_stock_and_clears_cart(customer, app):
    apples, rice = product_id(app, "GB-APL"), product_id(app, "DF-RCE")
    placed = place_order(customer, [(apples, 3), (rice, 1)], notes="Leave at door")
    assert len(placed) == 2  # one order per store
    for o in placed:
        assert re.fullmatch(r"PC-\d{6}-[0-9A-Z]{6}", o["order_number"])
        assert o["status"] == "placed"
    assert data(customer.get("/api/cart"))["items"] == []
    with app.app_context():
        from database.db import query_one, query_value
        assert query_value("SELECT quantity FROM inventory WHERE product_id = ?", (apples,)) == 37
        o = query_one("SELECT * FROM orders WHERE order_number = ?", (placed[0]["order_number"],))
        assert o["delivery_line1"] and o["customer_notes"] == "Leave at door"
        hist = query_value("SELECT COUNT(*) FROM order_status_history WHERE order_id = ?", (o["id"],))
        assert hist == 1


def test_checkout_requires_own_address_and_items(customer, make_client, app):
    assert customer.post("/api/orders", {"address_id": 1}).status_code == 409  # empty cart
    other = make_client("arjun@privcart.local")
    arjun_addr = data(other.get("/api/addresses"))[0]["id"]
    customer.post("/api/cart/items", {"product_id": product_id(app, "GB-APL")})
    r = customer.post("/api/orders", {"address_id": arjun_addr})
    assert r.status_code == 422  # cannot ship to another customer's address


def test_order_history_and_details(customer, app):
    history = data(customer.get("/api/orders"))
    seeded = len(history)
    assert seeded >= 1 and all(o["status"] == "delivered" for o in history)
    placed = place_order(customer, [(product_id(app, "GB-BAN"), 2)])
    history = data(customer.get("/api/orders"))
    assert len(history) == seeded + 1 and history[0]["order_number"] == placed[0]["order_number"]
    detail = data(customer.get(f"/api/orders/{placed[0]['order_number']}"))
    assert detail["items"][0]["product_name"] == "Robusta Bananas"
    assert [s["status"] for s in detail["timeline"]][:2] == ["placed", "accepted"]
    assert detail["timeline"][0]["state"] == "current"


def test_customer_cannot_see_another_customers_order(customer, make_client, app):
    placed = place_order(customer, [(product_id(app, "GB-BAN"), 1)])
    other = make_client("arjun@privcart.local")
    assert other.get(f"/api/orders/{placed[0]['order_number']}").status_code == 404
    assert other.post(f"/api/orders/{placed[0]['order_number']}/cancel").status_code == 404


def test_cancel_restores_stock(customer, app):
    pid = product_id(app, "GB-POM")
    placed = place_order(customer, [(pid, 5)])
    r = customer.post(f"/api/orders/{placed[0]['order_number']}/cancel")
    assert data(r)["status"] == "cancelled"
    with app.app_context():
        from database.db import query_value
        assert query_value("SELECT quantity FROM inventory WHERE product_id = ?", (pid,)) == 25
    assert customer.post(f"/api/orders/{placed[0]['order_number']}/cancel").status_code == 409


def test_profile_and_addresses(customer):
    prof = data(customer.get("/api/profile"))
    assert prof["customer_code"].startswith("CUS-")
    r = customer.patch("/api/profile", {"full_name": "Priya S Sharma", "phone": "+91 98450 00000",
                                        "preferred_name": "Pri", "preferred_contact": "phone"})
    assert r.status_code == 200
    assert data(customer.get("/api/profile"))["user"]["full_name"] == "Priya S Sharma"
    assert customer.patch("/api/profile", {"full_name": "", "phone": "abc"}).status_code == 422

    new = data(customer.post("/api/addresses", {"label": "Parents", "recipient_name": "Priya Sharma",
                                                "phone": "+91 90000 12345", "line1": "5 MG Road", "city": "Mysuru",
                                                "postal_code": "570001", "is_default": True}))
    addrs = data(customer.get("/api/addresses"))
    assert addrs[0]["id"] == new["id"] and sum(a["is_default"] for a in addrs) == 1
    upd = dict(new, city="Mysore", is_default=True)
    assert data(customer.patch(f"/api/addresses/{new['id']}", upd))["city"] == "Mysore"
    assert customer.delete(f"/api/addresses/{new['id']}").status_code == 200
    addrs = data(customer.get("/api/addresses"))
    assert new["id"] not in [a["id"] for a in addrs]
    assert sum(a["is_default"] for a in addrs) == 1
    assert customer.post("/api/addresses", {"recipient_name": "A"}).status_code == 422


def test_customer_pages_render(customer, app):
    pid = product_id(app, "GB-APL")
    customer.post("/api/cart/items", {"product_id": pid})
    for url in ("/customer/", "/customer/?q=milk", "/customer/?category=fruits", f"/customer/products/{pid}",
                "/customer/cart", "/customer/checkout", "/customer/orders", "/customer/profile",
                "/customer/privacy"):
        r = customer.get(url)
        assert r.status_code == 200, url
    placed = place_order(customer, [(product_id(app, "GB-BAN"), 1)])
    num = placed[0]["order_number"]
    assert customer.get(f"/customer/orders/{num}").status_code == 200
    page = customer.get("/customer/orders").data.decode()
    assert num in page
    privacy = customer.get("/customer/privacy").data.decode()
    assert "Optional permissions" in privacy and "Consent history" in privacy and "Data deletion request" in privacy
