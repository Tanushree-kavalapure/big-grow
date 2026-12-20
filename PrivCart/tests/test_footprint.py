"""Phase 6: data footprint discovery, lineage, filters and admin views."""
import json

from conftest import data, place_order, product_id


def _q(app, sql, params=()):
    with app.app_context():
        from database.db import query_all
        return [dict(r) for r in query_all(sql, params)]


def _code(app, email):
    return _q(app, "SELECT cp.customer_code FROM customer_profiles cp JOIN users u ON u.id = cp.user_id"
                   " WHERE u.email = ?", (email,))[0]["customer_code"]


def _nodes(fp):
    return {n["id"]: n for n in fp["graph"]["nodes"]}


def _edges(fp):
    return {(e["source"], e["target"], e["category"]) for e in fp["graph"]["edges"]}


def test_footprint_discovers_real_locations_with_real_counts(customer, app):
    fp = data(customer.get("/api/privacy/footprint"))
    nodes = _nodes(fp)
    for loc in ("users", "customer_profiles", "addresses", "orders", "order_items", "deliveries", "consent_records",
                "business_dashboard", "delivery_dashboard"):
        assert loc in nodes, loc
    uid = _q(app, "SELECT id FROM users WHERE email = 'priya@privcart.local'")[0]["id"]
    n_orders = _q(app, "SELECT COUNT(*) AS n FROM orders WHERE customer_id = ?", (uid,))[0]["n"]
    n_items = _q(app, "SELECT COUNT(*) AS n FROM order_items oi JOIN orders o ON o.id = oi.order_id"
                      " WHERE o.customer_id = ?", (uid,))[0]["n"]
    entries = {(e["location"], e["category"]): e for n in nodes.values() for e in n.get("entries", [])}
    assert entries[("orders", "purchase_history")]["records"] == n_orders
    assert entries[("order_items", "purchase_history")]["records"] == n_items
    assert entries[("addresses", "address")]["records"] == 2
    # Nothing is present that has no records behind it.
    for absent in ("recommendation_cache", "analytics_store", "maproute", "mailbridge", "shopping_preferences"):
        assert absent not in nodes, absent
    rows = {}
    for (loc, _), e in entries.items():
        rows[loc] = max(rows.get(loc, 0), e["records"])
    assert fp["summary"]["records"] == sum(rows.values())  # rows, not row x category
    assert nodes["orders"]["records"] == n_orders and nodes["addresses"]["records"] == 2
    assert {"pending_erasure", "erased"}.isdisjoint({s["code"] for s in fp["statuses"]})


def test_lineage_relationships_across_layers(customer, app):
    edges = _edges(data(customer.get("/api/privacy/footprint")))
    for edge in [("customer", "users", "email"), ("customer", "addresses", "address"),
                 ("addresses", "orders", "address"), ("orders", "order_items", "purchase_history"),
                 ("orders", "deliveries", "address"), ("deliveries", "delivery_dashboard", "phone"),
                 ("orders", "business_dashboard", "name"), ("orders", "store_analytics", "purchase_history")]:
        assert edge in edges, edge
    rows = data(customer.get("/api/privacy/lineage"))
    row = next(r for r in rows if r["location"] == "orders" and r["category"] == "address")
    assert row["purpose"] == "grocery_delivery" and row["consent_status"] == "required"
    assert "Business dashboard" in row["accessing_services"] and row["retention"].startswith("7 years")
    assert row["dashboard"] == "Business"


def test_footprint_is_customer_specific(customer, make_client, app):
    mine = data(customer.get("/api/privacy/footprint"))
    other = data(make_client("arjun@privcart.local").get("/api/privacy/footprint"))
    assert mine["customer"]["customer_ref"] == _code(app, "priya@privcart.local")
    assert other["customer"]["customer_ref"] == _code(app, "arjun@privcart.local")
    a = {(e["location"], e["category"]): e["records"] for e in mine["lineage"]}
    b = {(e["location"], e["category"]): e["records"] for e in other["lineage"]}
    assert a[("addresses", "address")] == 2 and b[("addresses", "address")] == 1
    # The customer endpoint ignores any attempt to look up someone else.
    again = data(customer.get(f"/api/privacy/footprint?customer={other['customer']['customer_ref']}"))
    assert again["customer"]["customer_ref"] == mine["customer"]["customer_ref"]


def test_filters_by_category_and_storage_layer(customer):
    fp = data(customer.get("/api/privacy/footprint?category=phone"))
    assert fp["graph"]["edges"] and all(e["category"] == "phone" for e in fp["graph"]["edges"])
    assert "order_items" not in _nodes(fp)  # holds no phone numbers
    fp = data(customer.get("/api/privacy/footprint?layer=orders"))
    core = [n for n in fp["graph"]["nodes"] if not n.get("context") and n["id"] != "customer"]
    assert {n["layer"] for n in core} == {"orders"}
    assert all(e["source"] in {"orders", "order_items"} or e["target"] in {"orders", "order_items"}
               for e in fp["graph"]["edges"])


def test_footprint_reflects_database_changes(customer, business, courier, other_courier, app):
    nodes = _nodes(data(customer.get("/api/privacy/footprint")))
    assert "recommendation_cache" not in nodes and "analytics_store" not in nodes
    data(customer.get("/api/recommendations"))                 # cache written (consent granted in seed)
    customer.get(f"/customer/products/{product_id(app, 'GB-APL')}")  # analytics event (consent granted)
    nodes = _nodes(data(customer.get("/api/privacy/footprint")))
    assert nodes["recommendation_cache"]["status"] == "active_processing"
    assert nodes["analytics_store"]["records"] == 1
    data(customer.post("/api/consent/personalised_recommendations/withdraw"))
    data(customer.post("/api/consent/usage_analytics/withdraw"))
    nodes = _nodes(data(customer.get("/api/privacy/footprint")))
    assert "recommendation_cache" not in nodes                 # derived cache purged
    assert nodes["analytics_store"]["status"] == "restricted"  # stored data kept but processing stopped
    assert nodes["analytics_store"]["records"] == 1            # not marked erased
    # A delivery with location sharing adds the maps provider; a new order changes counts.
    data(other_courier.patch("/api/delivery/availability", {"is_available": False}))
    num = place_order(customer, [(product_id(app, "GB-BAN"), 1)])[0]["order_number"]
    for s in ("accepted", "preparing", "ready_for_pickup"):
        data(business.post(f"/api/business/orders/{num}/status", {"status": s}))
    job = next(d for d in data(courier.get("/api/delivery/assignments")) if d["order_number"] == num)
    data(courier.post(f"/api/delivery/{job['id']}/accept"))
    data(courier.post(f"/api/delivery/{job['id']}/status", {"status": "picked_up"}))
    fp = data(customer.get("/api/privacy/footprint"))
    nodes = _nodes(fp)
    assert nodes["maproute"]["status"] == "active_processing"
    assert ("deliveries", "maproute", "location") in _edges(fp)
    assert nodes["delivery_dashboard"]["has_current_access"] and nodes["orders"]["status"] == "active_processing"
    data(customer.post("/api/consent/delivery_tracking/withdraw"))
    nodes = _nodes(data(customer.get("/api/privacy/footprint")))
    assert nodes["maproute"]["status"] == "restricted"
    assert "revoked" in nodes["maproute"]["entries"][0]["note"]


def test_unauthorised_access_attempts_appear_in_footprint(customer, other_business, admin, app):
    num = place_order(customer, [(product_id(app, "GB-APL"), 1)])[0]["order_number"]
    assert other_business.get(f"/api/business/orders/{num}").status_code == 404
    fp = data(customer.get("/api/privacy/footprint"))
    nodes = _nodes(fp)
    assert nodes["business_dashboard"]["status"] == "unauthorised_access"
    assert nodes["orders"]["status"] == "unauthorised_access"
    assert any(e["relationship"] == "denied" and e["target"] == "business_dashboard" for e in fp["graph"]["edges"])
    assert fp["summary"]["unauthorised_attempts"] == 3  # name, address, purchase history
    rel = data(admin.get("/api/admin/footprint"))["relationships"]
    assert any(r["service_code"] == "business_dashboard" and r["denied"] for r in rel)


def test_allowed_dashboard_access_is_recorded(customer, business, app):
    num = place_order(customer, [(product_id(app, "GB-APL"), 1)])[0]["order_number"]
    business.get(f"/api/business/orders/{num}")
    business.get(f"/api/business/orders/{num}")  # de-duplicated
    rows = _q(app, "SELECT data_category, authorized FROM data_access_records WHERE service_code ="
                   " 'business_dashboard' AND entity_id = ?", (num,))
    assert sorted(r["data_category"] for r in rows) == ["address", "name", "purchase_history"]
    assert all(r["authorized"] for r in rows)
    node = _nodes(data(customer.get("/api/privacy/footprint")))["business_dashboard"]
    assert sum(a["n"] for a in node["access"] if a["authorized"]) >= 3


def test_admin_footprint_search_without_raw_personal_data(admin, customer, app):
    code = _code(app, "priya@privcart.local")
    fp = data(admin.get(f"/api/admin/footprint?customer={code}"))
    assert fp["customer"]["customer_ref"] == code and _nodes(fp)["orders"]["records"] >= 1
    blob = json.dumps(fp)
    for secret in ("priya@privcart.local", "Priya Sharma", "98450", "Lakeview", "HAL 2nd Stage"):
        assert secret not in blob, secret
    logged = _q(app, "SELECT * FROM data_access_records WHERE service_code = 'admin_console' AND entity_id = ?",
                (code,))
    assert logged and logged[0]["access_type"] == "metadata"
    assert admin.get("/api/admin/footprint?customer=CUS-NOPE00").status_code == 404
    rows = data(admin.get(f"/api/admin/lineage?customer={code}&category=address"))
    assert rows and {r["category"] for r in rows} == {"address"}
    locs = {loc["code"]: loc for loc in data(admin.get("/api/admin/storage-locations?layer=orders"))}
    assert set(locs) == {"orders", "order_items", "legacy_orders"}
    assert locs["orders"]["records"] >= 1 and locs["order_items"]["records"] >= 1
    third = data(admin.get("/api/admin/storage-locations?kind=third_party"))
    assert {loc["code"] for loc in third} == {"maproute", "mailbridge"}
    summary = data(admin.get("/api/admin/footprint"))
    assert summary["storage_locations"] == 20 and summary["records"] > 0
    assert customer.get(f"/api/admin/footprint?customer={code}").status_code == 403


def test_new_pages_render(customer, business, admin, app):
    code = _code(app, "priya@privcart.local")
    for client, urls in [
        (customer, ["/customer/privacy", "/customer/privacy?category=address", "/customer/privacy?layer=orders",
                    "/customer/notifications", "/customer/"]),
        (business, ["/business/promotions"]),
        (admin, ["/admin/consent", f"/admin/consent?customer={code}", "/admin/footprint",
                 f"/admin/footprint?customer={code}", f"/admin/footprint?customer={code}&category=phone",
                 "/admin/footprint?customer=CUS-NOPE00"]),
    ]:
        for url in urls:
            assert client.get(url).status_code == 200, url
    page = admin.get(f"/admin/footprint?customer={code}").data.decode()
    assert 'data-lineage' in page and code in page and "Lakeview" not in page
    privacy = customer.get("/customer/privacy").data.decode()
    assert "Where your data lives" in privacy and "Live delivery tracking" in privacy
