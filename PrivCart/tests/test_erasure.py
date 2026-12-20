"""Delete My Data: request workflow (the erasure engine itself is Phases 7-8)."""
import re
import sqlite3

import pytest

from conftest import data, place_order, product_id

GOOD = {"acknowledge": True, "confirm_text": "DELETE MY DATA", "password": "Customer@123", "reason": "Leaving"}

COUNT_TABLES = ("users", "customer_profiles", "addresses", "orders", "order_items", "deliveries", "consent_records",
                "notifications", "cache_entries", "analytics_events")


def _counts(app):
    with app.app_context():
        from database.db import query_value
        snap = {t: query_value(f"SELECT COUNT(*) FROM {t}") for t in COUNT_TABLES}
        snap["priya"] = tuple(query_value(f"SELECT {c} FROM users WHERE email = 'priya@privcart.local'")
                              for c in ("full_name", "phone", "is_active"))
        return snap


def test_plan_explains_delete_anonymise_and_legal_retention(customer):
    plan = data(customer.get("/api/erasure/plan"))
    items = {i["location"]: i for i in plan["items"]}
    assert items["addresses"]["action"] == "delete"
    assert items["users"]["action"] == "anonymise"
    orders = items["orders"]
    assert orders["action"] == "anonymise" and "Tax" in orders["legal_basis"] and orders["retention"].startswith("7 years")
    assert items["consent_records"]["action"] == "retain" and items["consent_records"]["legal_basis"]
    assert all(i["records"] >= 1 and i["effect"] for i in plan["items"])
    assert plan["engine_available"] is True


def test_request_needs_confirmation_and_reauthentication(customer, app):
    r = customer.post("/api/erasure-requests", {"password": "Customer@123"})
    assert r.status_code == 422 and {"acknowledge", "confirm_text"} <= set(r.get_json()["error"]["fields"])
    r = customer.post("/api/erasure-requests", dict(GOOD, password="wrong-password"))
    assert r.status_code == 422 and "password" in r.get_json()["error"]["fields"]
    assert customer.post("/api/erasure-requests", GOOD, csrf=False).status_code == 400
    with app.app_context():
        from database.db import query_value
        assert query_value("SELECT COUNT(*) FROM audit_logs WHERE action = 'erasure.reauth_failed'") == 1
        assert query_value("SELECT COUNT(*) FROM erasure_requests") == 0


def test_repeated_wrong_passwords_are_throttled(customer):
    for _ in range(5):
        customer.post("/api/erasure-requests", dict(GOOD, password="nope-nope1"))
    assert customer.post("/api/erasure-requests", GOOD).status_code == 429


def test_request_is_recorded_queued_and_deletes_nothing_until_processed(customer, app):
    before = _counts(app)
    req = data(customer.post("/api/erasure-requests", GOOD))
    assert re.fullmatch(r"ER-\d{6}-[0-9A-Z]{6}", req["request_ref"])
    assert req["status"] == "pending" and req["status_label"] == "Pending"
    assert req["engine_status"] == "queued" and not req["pending_implementation"]
    assert req["events"][0]["to_status"] == "pending" and "nothing has been deleted" in req["events"][0]["note"]
    assert req["plan"]["items"] and req["reauthenticated_at"] and req["access_token"]
    after = _counts(app)
    assert after.pop("notifications") == before.pop("notifications") + 1  # "request received" notice
    assert after == before  # nothing deleted, anonymised or deactivated until the engine runs
    with app.app_context():
        from database.db import query_one
        row = query_one("SELECT * FROM erasure_requests WHERE request_ref = ?", (req["request_ref"],))
        assert row["subject_ref"] and row["status"] == "pending" and row["reason"] == "Leaving"
        assert query_one("SELECT 1 FROM audit_logs WHERE action = 'erasure.requested' AND entity_id = ?",
                         (req["request_ref"],))
    page = customer.get(f"/customer/privacy/erasure/{req['request_ref']}").data.decode()
    assert "Queued for processing" in page and "Save your tracking link" in page
    assert "successfully deleted" not in page.lower()
    again = customer.get(f"/customer/privacy/erasure/{req['request_ref']}").data.decode()
    assert "Save your tracking link" not in again  # token shown once


def test_duplicate_active_requests_are_prevented(customer, app):
    data(customer.post("/api/erasure-requests", GOOD))
    r = customer.post("/api/erasure-requests", GOOD)
    assert r.status_code == 409
    with app.app_context():  # the database enforces it even without the API
        from database.db import get_db
        db = get_db()
        uid = db.execute("SELECT id FROM users WHERE email = 'priya@privcart.local'").fetchone()[0]
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("INSERT INTO erasure_requests (request_ref, user_id, subject_ref, plan, plan_version,"
                       " reauthenticated_at) VALUES ('ER-X', ?, 'x', '{}', '1.0', datetime('now'))", (uid,))


def test_tracking_list_and_cancel_then_new_request(customer, make_client):
    first = data(customer.post("/api/erasure-requests", GOOD))["request_ref"]
    assert [r["request_ref"] for r in data(customer.get("/api/erasure-requests"))] == [first]
    other = make_client("arjun@privcart.local")
    assert other.get(f"/api/erasure-requests/{first}").status_code == 404
    assert other.post(f"/api/erasure-requests/{first}/cancel").status_code == 404
    cancelled = data(customer.post(f"/api/erasure-requests/{first}/cancel"))
    assert cancelled["status"] == "cancelled" and [e["to_status"] for e in cancelled["events"]] == ["pending", "cancelled"]
    assert customer.post(f"/api/erasure-requests/{first}/cancel").status_code == 409
    second = data(customer.post("/api/erasure-requests", GOOD))
    assert second["request_ref"] != first and second["status"] == "pending"


def test_invalid_transitions_are_refused(customer, app):
    ref = data(customer.post("/api/erasure-requests", GOOD))["request_ref"]
    with app.test_request_context():
        from modules.api import ApiError
        from modules.erasure import transition
        for target in ("completed", "failed"):
            with pytest.raises(ApiError):
                transition(ref, target, None)  # cannot skip processing or verification
    with app.app_context():
        from database.db import get_db
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            get_db().execute("DELETE FROM erasure_request_events")


def test_footprint_shows_pending_erasure_without_changing_data(customer):
    before = data(customer.get("/api/privacy/footprint"))
    assert "pending_erasure" not in {n["status"] for n in before["graph"]["nodes"]}
    data(customer.post("/api/erasure-requests", GOOD))
    after = data(customer.get("/api/privacy/footprint"))
    nodes = {n["id"]: n for n in after["graph"]["nodes"]}
    assert nodes["addresses"]["status"] == "pending_erasure" and nodes["orders"]["status"] == "pending_erasure"
    assert nodes["consent_records"]["status"] != "pending_erasure"  # retained by law
    rows = lambda fp: {(r["location"], r["category"]): r["records"] for r in fp["lineage"]  # noqa: E731
                       if r["location"] not in ("audit_logs", "notification_store")}
    assert rows(after) == rows(before)  # nothing removed (only the request's own audit entry was added)
    assert "pending_erasure" in {s["code"] for s in after["statuses"]}


def test_active_orders_are_flagged_as_blockers(customer, app):
    place_order(customer, [(product_id(app, "GB-APL"), 1)])
    plan = data(customer.get("/api/erasure/plan"))
    assert plan["blockers"] and plan["blockers"][0]["code"] == "active_orders"


def test_roles_and_pages(customer, business, courier, admin):
    for other in (business, courier, admin):
        assert other.get("/api/erasure/plan").status_code == 403
        assert other.post("/api/erasure-requests", GOOD).status_code == 403
    assert "Delete My Data" in customer.get("/customer/privacy").data.decode()
    page = customer.get("/customer/privacy/erasure").data.decode()
    assert "Re-enter your password" in page and "DELETE MY DATA" in page and "Processing starts automatically" in page
    ref = data(customer.post("/api/erasure-requests", GOOD))["request_ref"]
    queue = data(admin.get("/api/admin/erasure-requests"))
    assert queue[0]["request_ref"] == ref and queue[0]["engine_status"] == "queued"
    assert ref in admin.get("/admin/erasure").data.decode()
    assert customer.get("/api/admin/erasure-requests").status_code == 403
