"""End-to-end lifecycle across all three dashboards, including real-time events."""
from conftest import data, place_order, product_id


def _events(sock, name=None):
    received = sock.get_received()
    return [e for e in received if name is None or e["name"] == name]


def test_full_order_lifecycle_with_realtime_updates(customer, business, courier, other_courier, admin, app):
    data(other_courier.patch("/api/delivery/availability", {"is_available": False}))
    cust_sock, biz_sock, dlv_sock, other_sock, admin_sock = (
        customer.socket(), business.socket(), courier.socket(), other_courier.socket(), admin.socket())
    for s in (cust_sock, biz_sock, dlv_sock, other_sock, admin_sock):
        assert s.is_connected()
        s.get_received()

    # 1. Customer places order -> appears for the business in real time.
    num = place_order(customer, [(product_id(app, "GB-APL"), 2), (product_id(app, "GB-MLK"), 1)])[0]["order_number"]
    new = _events(biz_sock, "order:new")
    assert [e["args"][0]["order_number"] for e in new] == [num]
    assert num in [o["order_number"] for o in data(business.get("/api/business/orders"))]
    assert num in business.get("/business/orders").data.decode()
    assert _events(admin_sock, "order:activity")

    # 2-3. Business accepts and prepares -> customer sees each status live.
    for status in ("accepted", "preparing"):
        data(business.post(f"/api/business/orders/{num}/status", {"status": status}))
        evts = _events(cust_sock, "order:status")
        assert evts[-1]["args"][0] == {**evts[-1]["args"][0], "order_number": num, "status": status}
        assert data(customer.get(f"/api/orders/{num}"))["status"] == status

    # 4-5. Ready for pickup -> delivery partner receives the assignment.
    data(business.post(f"/api/business/orders/{num}/status", {"status": "ready_for_pickup"}))
    assigned = _events(dlv_sock, "delivery:assigned")
    assert assigned and assigned[0]["args"][0]["order_number"] == num
    assert not _events(other_sock, "delivery:assigned")  # offline partner gets nothing
    job = next(d for d in data(courier.get("/api/delivery/assignments")) if d["order_number"] == num)
    with app.app_context():
        from database.db import query_one
        row = query_one("SELECT d.order_id, o.id FROM deliveries d JOIN orders o ON o.id = d.order_id"
                        " WHERE d.id = ?", (job["id"],))
        assert row["order_id"] == row["id"]  # delivery tied to the right order

    # 6-7. Partner accepts, picks up and delivers -> customer and business see it live.
    data(courier.post(f"/api/delivery/{job['id']}/accept"))
    for status in ("picked_up", "out_for_delivery", "delivered"):
        cust_sock.get_received()
        biz_sock.get_received()
        data(courier.post(f"/api/delivery/{job['id']}/status", {"status": status}))
        assert _events(cust_sock, "order:status")[-1]["args"][0]["status"] == status
        assert _events(biz_sock, "order:status")[-1]["args"][0]["status"] == status
    order = data(customer.get(f"/api/orders/{num}"))
    assert order["status"] == "delivered"
    assert order["delivery"]["partner_name"] == "Ravi"  # first name only
    assert [h["to_status"] for h in order["history"]] == [
        "placed", "accepted", "preparing", "ready_for_pickup", "picked_up", "out_for_delivery", "delivered"]
    assert "Delivered" in customer.get(f"/customer/orders/{num}").data.decode()

    # Events never leak to unrelated users.
    other_cust = customer.__class__(app)
    other_cust.login("arjun@privcart.local")
    s = other_cust.socket()
    s.get_received()
    data(business.get("/api/business/orders"))
    assert not _events(s)

    # Everything was audited.
    with app.app_context():
        from database.db import query_all
        actions = [r["action"] for r in query_all(
            "SELECT action FROM audit_logs WHERE entity_id = ? ORDER BY id", (num,))]
        assert actions.count("order.status_changed") == 6
        assert "order.placed" in actions and "delivery.assigned" in actions and "delivery.accepted" in actions


def test_anonymous_socket_is_rejected(make_client):
    c = make_client()
    sock = c.socket()
    assert not sock.is_connected()


def test_unauthorised_users_cannot_reach_restricted_information(customer, business, other_business, courier,
                                                                 make_client, app):
    num = place_order(customer, [(product_id(app, "GB-APL"), 1)])[0]["order_number"]
    arjun = make_client("arjun@privcart.local")
    assert arjun.get(f"/api/orders/{num}").status_code == 404
    assert arjun.get(f"/customer/orders/{num}").status_code == 404
    assert other_business.get(f"/api/business/orders/{num}").status_code == 404
    # Before assignment, no delivery partner can see the order at all.
    assert all(d["order_number"] != num for d in data(courier.get("/api/delivery/assignments")))
    assert all(p["order_number"] != num for p in data(courier.get("/api/delivery/pool")))
    assert courier.get(f"/api/orders/{num}").status_code == 403


def test_admin_dashboard(admin, customer, app):
    place_order(customer, [(product_id(app, "GB-APL"), 1)])
    stats = data(admin.get("/api/admin/stats"))
    assert stats["users"] == {"customer": 2, "business": 2, "delivery": 2, "admin": 1}
    assert stats["orders"]["active"] == 1
    assert len(data(admin.get("/api/admin/users?role=business"))) == 2
    assert len(data(admin.get("/api/admin/businesses"))) == 2
    assert len(data(admin.get("/api/admin/partners"))) == 2
    assert data(admin.get("/api/admin/orders?status=placed"))
    assert any(e["action"] == "order.placed" for e in data(admin.get("/api/admin/activity")))
    for url in ("/admin/", "/admin/users", "/admin/users?role=customer&q=priya", "/admin/businesses",
                "/admin/partners", "/admin/catalog", "/admin/catalog?status=placed", "/admin/activity",
                "/admin/activity?action=auth.", "/admin/consent", "/admin/footprint",
                "/admin/erasure", "/admin/retention", "/admin/security", "/admin/blast-radius", "/admin/audit"):
        assert admin.get(url).status_code == 200, url
    assert admin.get("/admin/modules/not-a-module").status_code == 404
    # The two modules delivered in Phase 5/6 now redirect from their placeholder URLs.
    assert admin.get("/admin/modules/consent-monitoring").headers["Location"].endswith("/admin/consent")
    assert admin.get("/admin/modules/data-footprint").headers["Location"].endswith("/admin/footprint")
    assert admin.get("/admin/modules/automated-erasure").headers["Location"].endswith("/admin/erasure")
    assert admin.get("/admin/modules/breach-detection").headers["Location"].endswith("/admin/security")
    assert admin.get("/admin/modules/blast-radius").headers["Location"].endswith("/admin/blast-radius")
    assert admin.get("/admin/modules/security-audit-logs").headers["Location"].endswith("/admin/audit")


def test_error_pages_and_security_headers(customer):
    r = customer.get("/customer/does-not-exist")
    assert r.status_code == 404
    r = customer.get("/api/orders/PC-000000-NOPE00")
    assert r.status_code == 404 and r.get_json()["error"]["code"] == "not_found"
    r = customer.get("/customer/")
    assert "frame-ancestors 'none'" in r.headers["Content-Security-Policy"]
    assert r.headers["X-Frame-Options"] == "DENY"
