"""Phases 7-8: automated erasure, verification, retries, processors, certificates."""
import json
import os
import re
import shutil

import pytest

from conftest import ApiClient, data, place_order, product_id

GOOD = {"acknowledge": True, "confirm_text": "DELETE MY DATA", "password": "Customer@123"}
PRIYA = ("Priya Sharma", "priya@privcart.local", "98450 12345", "9845012345", "Lakeview", "HAL 2nd Stage")


def q(app, sql, params=()):
    with app.app_context():
        from database.db import query_all
        return [dict(r) for r in query_all(sql, params)]


def one(app, sql, params=()):
    rows = q(app, sql, params)
    return list(rows[0].values())[0] if rows else None


def priya_id(app):
    return one(app, "SELECT id FROM users WHERE email = 'priya@privcart.local' OR full_name = '[erased]'")


def submit(client):
    return data(client.post("/api/erasure-requests", GOOD))


def process(admin, ref):
    return data(admin.post(f"/api/admin/erasure/requests/{ref}/process"))


def deliver_order_with_tracking(customer, business, courier, other_courier, app):
    """Real order that shares location with MapRoute, then completes."""
    data(other_courier.patch("/api/delivery/availability", {"is_available": False}))
    num = place_order(customer, [(product_id(app, "GB-APL"), 1)])[0]["order_number"]
    for s in ("accepted", "preparing", "ready_for_pickup"):
        data(business.post(f"/api/business/orders/{num}/status", {"status": s}))
    job = next(d for d in data(courier.get("/api/delivery/assignments")) if d["order_number"] == num)
    data(courier.post(f"/api/delivery/{job['id']}/accept"))
    for s in ("picked_up", "out_for_delivery", "delivered"):
        data(courier.post(f"/api/delivery/{job['id']}/status", {"status": s}))
    return num


# --- full erasure -----------------------------------------------------------------------

def test_full_erasure_of_native_customer(customer, business, courier, other_courier, admin, app):
    num = deliver_order_with_tracking(customer, business, courier, other_courier, app)
    data(business.post("/api/business/promotions", {"title": "Offer", "message": "Fresh deals this week."}))
    customer.get("/api/recommendations")
    customer.get(f"/customer/products/{product_id(app, 'GB-APL')}")  # analytics event (consent granted)
    uid = priya_id(app)
    orders_before = one(app, "SELECT COUNT(*) FROM orders WHERE customer_id = ?", (uid,))
    items_before = one(app, "SELECT COUNT(*) FROM order_items oi JOIN orders o ON o.id = oi.order_id"
                            " WHERE o.customer_id = ?", (uid,))

    ref = submit(customer)["request_ref"]
    req = process(admin, ref)
    # External processors were asked to delete; the request waits honestly for them.
    assert req["status"] == "processing" and req["engine_status"] == "awaiting_third_party"
    assert {p["service_code"] for p in req["processors"]} == {"maproute", "mailbridge"}
    assert req["certificate"] is None
    with app.app_context():
        from modules.erasure_engine import process_processor_confirmations
        assert process_processor_confirmations() == 2
    req = data(admin.get(f"/api/admin/erasure/requests/{ref}"))
    assert req["status"] == "completed" and req["engine_status"] == "verified"
    tasks = {t["location_code"]: t for t in req["tasks"]}
    assert all(t["status"] == "completed" and t["verified"] for t in tasks.values())
    for loc in ("addresses", "recommendation_cache", "analytics_store", "notification_store", "orders", "users",
                "customer_profiles", "audit_logs", "consent_records", "order_items", "deliveries", "maproute",
                "mailbridge"):
        assert loc in tasks, loc

    # Deleted, anonymised and retained exactly as planned.
    assert one(app, "SELECT COUNT(*) FROM addresses WHERE user_id = ?", (uid,)) == 0
    for t in ("cache_entries", "analytics_events", "notifications", "shopping_preferences"):
        assert one(app, f"SELECT COUNT(*) FROM {t} WHERE user_id = ?", (uid,)) == 0, t
    assert one(app, "SELECT COUNT(*) FROM orders WHERE customer_id = ?", (uid,)) == orders_before  # kept for tax
    assert one(app, "SELECT COUNT(*) FROM order_items oi JOIN orders o ON o.id = oi.order_id WHERE o.customer_id = ?",
               (uid,)) == items_before
    assert {r["delivery_name"] for r in q(app, "SELECT delivery_name FROM orders WHERE customer_id = ?", (uid,))} \
        == {"[erased]"}
    user = q(app, "SELECT * FROM users WHERE id = ?", (uid,))[0]
    assert user["full_name"] == "[erased]" and user["phone"] is None and not user["is_active"]
    assert user["email"].endswith("@erased.invalid")
    assert one(app, "SELECT COUNT(*) FROM audit_logs WHERE actor_user_id = ? AND ip_address IS NOT NULL", (uid,)) == 0
    assert q(app, "PRAGMA foreign_key_check") == []
    # Optional consents withdrawn through the hash-chained engine, which still verifies.
    assert one(app, "SELECT COUNT(*) FROM consent_audit_logs WHERE user_id = ? AND source = 'erasure'", (uid,)) >= 1
    assert data(admin.get("/api/admin/consent/verify"))["valid"]

    # No personal value survives anywhere in the database.
    with app.app_context():
        from database.db import get_db
        db = get_db()
        dump = "\n".join(db.iterdump())
    for value in PRIYA:
        assert value not in dump, value

    # Propagation: no sign-in, old session dead, store sees an anonymised order.
    assert customer.get("/api/profile").status_code == 401
    r = ApiClient(app).post("/api/auth/login", {"email": "priya@privcart.local", "password": "Customer@123"})
    assert r.status_code == 401
    biz = data(business.get(f"/api/business/orders/{num}"))
    assert biz["customer"]["display_name"] == "[erased]" and "Priya" not in json.dumps(biz)
    code = one(app, "SELECT customer_code FROM customer_profiles WHERE user_id = ?", (uid,))
    fp = data(admin.get(f"/api/admin/footprint?customer={code}"))
    nodes = {n["id"]: n for n in fp["graph"]["nodes"]}
    assert nodes["addresses"]["status"] == "erased" and nodes["analytics_store"]["status"] == "erased"
    assert "Priya" not in json.dumps(fp)
    assert data(admin.get("/api/admin/users?q=priya")) == []


def test_certificate_is_a_pdf_without_personal_data(customer, admin, app):
    ref = data(customer.post("/api/erasure-requests", dict(GOOD, reason="Moving to Pune, Priya")))["request_ref"]
    req = process(admin, ref)
    assert req["status"] == "completed"  # no processors involved for seed-only data
    assert one(app, "SELECT reason FROM erasure_requests WHERE request_ref = ?", (ref,)) is None
    cert = req["certificate"]
    assert re.fullmatch(r"EC-\d{6}-[0-9A-Z]{6}", cert["certificate_id"])
    pdf = admin.http.get(f"/admin/erasure/certificates/{cert['certificate_id']}.pdf")
    assert pdf.status_code == 200 and pdf.mimetype == "application/pdf"
    body = pdf.data
    assert body.startswith(b"%PDF-1.4") and body.rstrip().endswith(b"%%EOF")
    text = body.decode("latin-1")
    for needed in (ref, cert["certificate_id"], "Completed", "VERIFIED", "Exceptions \\(kept by law\\)", "Tax",
                   "Data categories erased or anonymised", "Content SHA-256"):
        assert needed in text, needed
    for value in PRIYA + ("priya",):
        assert value not in text, value
    content = json.loads(one(app, "SELECT content FROM erasure_certificates WHERE certificate_id = ?",
                             (cert["certificate_id"],)))
    assert content["verification_summary"]["failed"] == 0 and content["exceptions"]
    assert {"Orders", "Consent records"} <= {e["location"] for e in content["exceptions"]}
    assert data(admin.get(f"/api/admin/certificates/{cert['certificate_id']}/verify")) == {
        "certificate_id": cert["certificate_id"], "content_valid": True, "pdf_valid": True}


def test_customer_tracks_and_downloads_after_account_closes(customer, admin, app):
    created = submit(customer)
    ref, token = created["request_ref"], created["access_token"]
    process(admin, ref)
    anon = ApiClient(app)
    page = anon.http.get(f"/erasure/track/{ref}?token={token}")
    assert page.status_code == 200 and b"has been erased" in page.data
    pdf = anon.http.get(f"/erasure/track/{ref}/certificate.pdf?token={token}")
    assert pdf.status_code == 200 and pdf.data.startswith(b"%PDF")
    assert anon.http.get(f"/erasure/track/{ref}?token=wrong").status_code == 404
    assert anon.http.get(f"/erasure/track/{ref}").status_code == 404
    assert one(app, "SELECT access_token_hash FROM erasure_requests WHERE request_ref = ?", (ref,)) != token


# --- failures, retries, waiting ------------------------------------------------------------

def test_partial_failure_rolls_back_location_and_retry_completes(customer, admin, app):
    app.config["ERASURE_FAULT_INJECTION"] = {"orders"}
    ref = submit(customer)["request_ref"]
    req = process(admin, ref)
    tasks = {t["location_code"]: t for t in req["tasks"]}
    assert req["status"] == "failed" and req["certificate"] is None
    assert tasks["orders"]["status"] == "failed" and "simulated storage failure" in tasks["orders"]["last_error"]
    # The failed location was rolled back; identity was not touched so a retry can still work.
    uid = priya_id(app)
    assert one(app, "SELECT COUNT(*) FROM orders WHERE customer_id = ? AND delivery_name = 'Priya Sharma'", (uid,)) > 0
    assert tasks["users"]["status"] == "pending"
    assert one(app, "SELECT is_active FROM users WHERE id = ?", (uid,)) == 1
    assert tasks["addresses"]["status"] == "completed"  # other locations proceed independently
    failed = data(admin.get("/api/admin/erasure/requests"))["failed_tasks"]
    assert failed and failed[0]["location_code"] == "orders" and "Priya" not in json.dumps(failed)
    assert "Priya" not in json.dumps(q(app, "SELECT details FROM audit_logs WHERE action LIKE 'erasure.%'"))

    app.config["ERASURE_FAULT_INJECTION"] = set()
    req = data(admin.post(f"/api/admin/erasure/requests/{ref}/retry"))
    tasks = {t["location_code"]: t for t in req["tasks"]}
    assert req["status"] == "completed" and req["attempts"] == 2
    assert tasks["orders"]["attempts"] == 2 and tasks["orders"]["status"] == "completed"
    assert tasks["addresses"]["attempts"] == 1  # completed tasks are not re-run
    assert req["certificate"]
    assert admin.post(f"/api/admin/erasure/requests/{ref}/retry").status_code == 409


def test_processor_failure_is_reported_not_hidden(customer, business, courier, other_courier, admin, app):
    deliver_order_with_tracking(customer, business, courier, other_courier, app)
    app.config["ERASURE_PROCESSOR_FAILURES"] = {"maproute"}
    ref = submit(customer)["request_ref"]
    assert process(admin, ref)["engine_status"] == "awaiting_third_party"
    with app.app_context():
        from modules.erasure_engine import process_processor_confirmations
        process_processor_confirmations()
    req = data(admin.get(f"/api/admin/erasure/requests/{ref}"))
    assert req["status"] == "failed" and req["certificate"] is None
    assert {t["location_code"]: t["status"] for t in req["tasks"]}["maproute"] == "failed"


def test_waits_for_active_orders_before_erasing(customer, admin, app):
    place_order(customer, [(product_id(app, "GB-APL"), 1)])
    ref = submit(customer)["request_ref"]
    req = process(admin, ref)
    assert req["status"] == "pending" and req["engine_status"] == "waiting_active_orders"
    assert req["tasks"] == [] and one(app, "SELECT is_active FROM users WHERE id = ?", (priya_id(app),)) == 1


def test_cancelled_request_is_not_processed(customer, admin):
    ref = submit(customer)["request_ref"]
    data(customer.post(f"/api/erasure-requests/{ref}/cancel"))
    assert process(admin, ref)["status"] == "cancelled"


def test_worker_processes_queue(customer, admin, app):
    ref = submit(customer)["request_ref"]
    assert data(admin.post("/api/admin/erasure/run-worker"))["processed"] == [ref]
    assert data(admin.get(f"/api/admin/erasure/requests/{ref}"))["status"] == "completed"


def test_progress_notifications_and_realtime(customer, admin, app):
    sock = customer.socket()
    sock.get_received()
    ref = submit(customer)["request_ref"]
    inbox = data(customer.get("/api/notifications"))["items"]
    assert any(n["subject"] == f"Erasure request {ref}" for n in inbox)
    adm = admin.socket()
    adm.get_received()
    process(admin, ref)
    assert any(e["name"] == "erasure:status" for e in adm.get_received())
    events = [e["note"] for e in data(admin.get(f"/api/admin/erasure/requests/{ref}"))["events"]]
    assert any("Completion notice sent" in (n or "") for n in events)


def test_admin_controls_need_admin(customer, business, admin):
    ref = submit(customer)["request_ref"]
    for other in (customer, business):
        assert other.post(f"/api/admin/erasure/requests/{ref}/process").status_code == 403
        assert other.get("/api/admin/retention/policies").status_code == 403
    assert "Erasure &amp; Retention" in admin.get("/admin/erasure").data.decode()
    assert admin.get(f"/admin/erasure/{ref}").status_code == 200


# --- imported dataset ----------------------------------------------------------------------

DATASET = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "datasets")
needs_dataset = pytest.mark.skipif(not os.path.exists(os.path.join(DATASET, "shop.db")), reason="no dataset")


@pytest.fixture
def iapp(seeded_template, tmp_path):
    from app import create_app
    from database.dataset_import import import_dataset, set_password
    from database.db import connect
    path = tmp_path / "imp.db"
    shutil.copy(seeded_template, path)
    conn = connect(str(path))
    import_dataset(conn, DATASET, "test-secret-key")
    set_password(conn, "user_402", "Ananya12345")
    conn.close()
    return create_app("testing", {"DATABASE": str(path), "AUTO_SEED_DEMO": False, "DATASET_DIR": DATASET})


@needs_dataset
def test_imported_customer_erasure_and_reimport_suppression(iapp):
    c = ApiClient(iapp)
    data(c.post("/api/auth/login", {"email": "ananya.kulkarni402@example.com", "password": "Ananya12345"}))
    ref = data(c.post("/api/erasure-requests", dict(GOOD, password="Ananya12345")))["request_ref"]
    admin = ApiClient(iapp)
    admin.login("admin@privcart.local")
    req = process(admin, ref)
    assert req["status"] == "completed", [(t["location_code"], t["last_error"]) for t in req["tasks"] if t["last_error"]]
    tasks = {t["location_code"]: t for t in req["tasks"]}
    for loc, action in [("legacy_orders", "anonymise"), ("legacy_orders_export", "delete"),
                        ("legacy_users_backup", "delete"), ("support_desk", "delete"),
                        ("legacy_marketing_list", "delete"), ("legacy_app_log", "anonymise"),
                        ("legacy_session_cache", "delete")]:
        assert tasks[loc]["action"] == action and tasks[loc]["verified"], loc
    uid = one(iapp, "SELECT user_id FROM external_identities WHERE external_id = 'user_402'")
    assert one(iapp, "SELECT COUNT(*) FROM legacy_orders WHERE user_id = ? AND source_code = 'shop_db.orders'",
               (uid,)) == 5  # transaction records kept
    assert {r["ship_phone"] for r in q(iapp, "SELECT ship_phone FROM legacy_orders WHERE user_id = ?", (uid,))} \
        == {"[erased]"}
    for t in ("support_tickets", "legacy_marketing_list", "legacy_user_records", "legacy_session_cache"):
        assert one(iapp, f"SELECT COUNT(*) FROM {t} WHERE user_id = ?", (uid,)) == 0, t
    lines = [r["raw_line"] for r in q(iapp, "SELECT raw_line FROM legacy_log_entries WHERE user_id = ?"
                                            " AND source_code = 'app.log'", (uid,))]
    assert len(lines) == 8 and all("Ananya" not in ln and "12402" not in ln and "12, 4th Cross" not in ln
                                   for ln in lines)
    with iapp.app_context():
        from database.db import get_db
        dump = "\n".join(get_db().iterdump())
    for value in ("Ananya Kulkarni", "ananya.kulkarni402", "9999912402", "99999 12402", "12, 4th Cross, Hubballi",
                  "1998-06-14"):
        assert value not in dump, value
    # Her two tickets (146, 147) are gone; the same template text from other customers stays.
    assert one(iapp, "SELECT COUNT(*) FROM support_tickets WHERE source_ticket_id IN (146, 147)") == 0
    assert one(iapp, "SELECT COUNT(*) FROM erasure_suppressions WHERE request_id IS NOT NULL") >= 3

    # Re-importing the dataset must not bring Ananya back.
    from database.dataset_import import import_dataset
    from database.db import connect
    conn = connect(iapp.config["DATABASE"])
    report = import_dataset(conn, DATASET, "test-secret-key")
    conn.close()
    assert "user_402" in report["erased_skipped"] and report["suppressed_records"] > 0
    with iapp.app_context():
        from database.db import get_db
        dump = "\n".join(get_db().iterdump())
    assert "ananya.kulkarni402" not in dump and "Ananya Kulkarni" not in dump
    assert one(iapp, "SELECT COUNT(*) FROM legacy_marketing_list") == 360  # her row stays gone
    pdf = admin.http.get(f"/admin/erasure/certificates/{req['certificate']['certificate_id']}.pdf").data
    assert b"Imported orders" in pdf and b"Ananya" not in pdf and b"user_402" not in pdf
