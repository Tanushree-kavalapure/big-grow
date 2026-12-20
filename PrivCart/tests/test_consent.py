"""Phase 5: consent management, enforcement and tamper-evident history."""
import json
import sqlite3

import pytest

from conftest import data, place_order, product_id

OPTIONAL = {"delivery_tracking", "personalised_recommendations", "shopping_personalisation", "usage_analytics",
            "promotional_communication"}


def _prefs(client):
    return {p["code"]: p for p in data(client.get("/api/consent"))}


def _q(app, sql, params=()):
    with app.app_context():
        from database.db import query_all
        return [dict(r) for r in query_all(sql, params)]


def _uid(app, email):
    return _q(app, "SELECT id FROM users WHERE email = ?", (email,))[0]["id"]


def _advance(business, courier, num):
    for s in ("accepted", "preparing", "ready_for_pickup"):
        data(business.post(f"/api/business/orders/{num}/status", {"status": s}))
    job = next(d for d in data(courier.get("/api/delivery/assignments")) if d["order_number"] == num)
    data(courier.post(f"/api/delivery/{job['id']}/accept"))
    return job["id"]


# --- Granular consent ---------------------------------------------------------------

def test_new_customer_has_required_purposes_and_everything_optional_off(make_client):
    c = make_client()
    data(c.post("/api/auth/register", {"full_name": "New Person", "email": "new@example.com",
                                       "password": "Secure123", "accept_terms": True}))
    prefs = _prefs(c)
    assert {"name", "email", "phone", "address", "location", "purchase_history", "shopping_preferences",
            "marketing_preferences"} <= {p["data_category"] for p in prefs.values()}
    for code, p in prefs.items():
        assert {"status", "purpose", "changed_at", "version", "current_version", "lawful_basis"} <= set(p)
        if code in OPTIONAL:
            assert p["optional"] and p["status"] == "not_set" and not p["permitted"]
        else:
            assert not p["optional"] and p["status"] == "required" and p["permitted"]
    history = data(c.get("/api/consent/history"))
    assert [h["purpose_code"] for h in history] == ["terms_of_service"]


def test_grant_and_withdraw_individually_without_bundling(make_client, app):
    c = make_client("arjun@privcart.local")
    before = _prefs(c)
    r = data(c.post("/api/consent/personalised_recommendations/grant"))
    assert r["permitted"] and r["status"] == "granted" and r["changed"] and r["changed_at"] and r["version"] == "1.0"
    after = _prefs(c)
    for code in OPTIONAL - {"personalised_recommendations"}:
        assert after[code]["status"] == before[code]["status"], code  # nothing else changed
    assert data(c.get("/api/consent/check/personalised_recommendations"))["permitted"]
    assert not data(c.get("/api/consent/check/delivery_tracking"))["permitted"]
    # Repeating a grant is a no-op, not a new record.
    assert not data(c.post("/api/consent/personalised_recommendations/grant"))["changed"]
    r = data(c.post("/api/consent/personalised_recommendations/withdraw"))
    assert r["status"] == "withdrawn" and not r["permitted"]
    perms = data(c.get("/api/consent/permissions"))
    assert perms["personalised_recommendations"] is False and perms["grocery_delivery"] is True
    hist = [h for h in data(c.get("/api/consent/history")) if h["purpose_code"] == "personalised_recommendations"]
    assert [(h["previous_status"], h["new_status"]) for h in hist] == [("granted", "withdrawn"), ("not_set", "granted")]
    assert all(h["policy_version"] == "1.0" and h["created_at"] and len(h["hash"]) == 64 for h in hist)


def test_required_and_unknown_purposes_cannot_be_toggled(customer):
    r = customer.post("/api/consent/grocery_delivery/withdraw")
    assert r.status_code == 409 and r.get_json()["error"]["code"] == "not_optional"
    assert customer.post("/api/consent/account_identification/withdraw").status_code == 409
    assert customer.post("/api/consent/not_a_purpose/grant").status_code == 404
    assert customer.post("/api/consent/terms_of_service/withdraw").status_code == 404  # hidden agreement record
    assert customer.get("/api/consent/check/not_a_purpose").status_code == 404


def test_consent_toggles_need_csrf_and_customer_role(customer, business, courier, admin):
    assert customer.post("/api/consent/usage_analytics/withdraw", csrf=False).status_code == 400
    for other in (business, courier, admin):
        assert other.get("/api/consent").status_code == 403
        assert other.post("/api/consent/usage_analytics/grant").status_code == 403


# --- Enforcement -----------------------------------------------------------------------

def test_recommendations_require_consent_and_withdrawal_purges_cache(make_client, app):
    c = make_client("arjun@privcart.local")  # has order history, no recommendation consent
    r = c.get("/api/recommendations")
    assert r.status_code == 403 and r.get_json()["error"]["code"] == "consent_required"
    assert "Recommended for you" not in c.get("/customer/").data.decode()
    data(c.post("/api/consent/personalised_recommendations/grant"))
    recs = data(c.get("/api/recommendations"))
    assert recs["products"] and recs["based_on_orders"] >= 1
    assert "Recommended for you" in c.get("/customer/").data.decode()
    uid = _uid(app, "arjun@privcart.local")
    assert _q(app, "SELECT COUNT(*) AS n FROM cache_entries WHERE user_id = ?", (uid,))[0]["n"] >= 1
    data(c.post("/api/consent/personalised_recommendations/withdraw"))
    assert c.get("/api/recommendations").status_code == 403
    assert _q(app, "SELECT COUNT(*) AS n FROM cache_entries WHERE user_id = ?", (uid,))[0]["n"] == 0
    assert "Recommended for you" not in c.get("/customer/").data.decode()
    # Order history (contract basis) is untouched by the withdrawal.
    assert len(data(c.get("/api/orders"))) >= 1


def test_shopping_preferences_need_consent_to_save_or_be_used(make_client):
    c = make_client("arjun@privcart.local")
    body = {"favourite_categories": ["fruits", "bakery"], "dietary_notes": "Vegetarian"}
    r = c.http.put("/api/preferences", json=body, headers={"X-CSRF-Token": "test-csrf-token"})
    assert r.status_code == 403
    data(c.post("/api/consent/shopping_personalisation/grant"))
    r = c.http.put("/api/preferences", json=body, headers={"X-CSRF-Token": "test-csrf-token"})
    saved = data(r)
    assert saved["favourite_categories"] == ["fruits", "bakery"] and saved["in_use"]
    data(c.post("/api/consent/personalised_recommendations/grant"))
    assert data(c.get("/api/recommendations"))["used_preferences"]
    data(c.post("/api/consent/shopping_personalisation/withdraw"))
    prefs = data(c.get("/api/preferences"))
    assert prefs["saved"] and not prefs["in_use"]  # kept, not erased, but no longer used
    assert not data(c.get("/api/recommendations"))["used_preferences"]
    r = c.http.put("/api/preferences", json=body, headers={"X-CSRF-Token": "test-csrf-token"})
    assert r.status_code == 403


def test_browsing_analytics_only_with_consent(customer, make_client, app):
    pid = product_id(app, "GB-APL")
    priya, arjun = _uid(app, "priya@privcart.local"), _uid(app, "arjun@privcart.local")
    count = lambda uid: _q(app, "SELECT COUNT(*) AS n FROM analytics_events WHERE user_id = ?", (uid,))[0]["n"]  # noqa
    customer.get(f"/customer/products/{pid}")       # Priya granted analytics in seed data
    customer.get("/customer/?q=milk")
    assert count(priya) == 2
    other = make_client("arjun@privcart.local")
    other.get(f"/customer/products/{pid}")
    assert count(arjun) == 0
    data(customer.post("/api/consent/usage_analytics/withdraw"))
    customer.get(f"/customer/products/{pid}")
    assert count(priya) == 2  # no new events after withdrawal


def test_promotions_reach_only_opted_in_customers(customer, make_client, business, app):
    place_order(customer, [(product_id(app, "GB-APL"), 1)])
    r = business.post("/api/business/promotions", {"title": "Mango week", "message": "15% off mangoes this week."})
    result = data(r)
    # Seed: both customers ordered from Green Basket; Priya opted in, Arjun withdrew.
    assert result["audience"] == 2 and result["sent"] == 1 and result["suppressed"] == 1
    assert set(result) == {"campaign_ref", "audience", "sent", "suppressed"}  # no identities for the store
    priya, arjun = _uid(app, "priya@privcart.local"), _uid(app, "arjun@privcart.local")
    marketing = lambda uid: _q(app, "SELECT COUNT(*) AS n FROM notifications WHERE user_id = ? AND category = 'marketing'", (uid,))[0]["n"]  # noqa
    assert marketing(priya) == 2 and marketing(arjun) == 0  # in-app + email
    shares = _q(app, "SELECT user_id FROM third_party_shares WHERE service_code = 'mailbridge'")
    assert [s["user_id"] for s in shares] == [priya]
    inbox = data(customer.get("/api/notifications"))
    assert any(n["subject"] == "Mango week" and n["sender"] == "Green Basket Market" for n in inbox["items"])
    # Priya withdraws -> the next campaign skips her too.
    data(customer.post("/api/consent/promotional_communication/withdraw"))
    again = data(business.post("/api/business/promotions", {"title": "Again", "message": "Another offer."}))
    assert again["sent"] == 0 and again["suppressed"] == 2
    assert marketing(priya) == 2
    assert data(business.get("/api/business/promotions"))[0]["suppressed"] == 2


def test_location_tracking_needs_consent_and_withdrawal_revokes_share(customer, business, courier, other_courier,
                                                                     app):
    data(other_courier.patch("/api/delivery/availability", {"is_available": False}))
    num = place_order(customer, [(product_id(app, "GB-APL"), 1)])[0]["order_number"]
    did = _advance(business, courier, num)
    assert customer.get(f"/api/orders/{num}/tracking").status_code == 409  # not in transit yet
    data(courier.post(f"/api/delivery/{did}/status", {"status": "picked_up"}))
    shares = _q(app, "SELECT * FROM third_party_shares WHERE reference = ?", (num,))
    assert len(shares) == 1 and shares[0]["service_code"] == "maproute" and shares[0]["status"] == "active"
    assert json.loads(shares[0]["fields_shared"]) == ["delivery_line1", "delivery_city", "delivery_postal"]
    live = data(customer.get(f"/api/orders/{num}/tracking"))
    assert live["eta_minutes"] >= 1 and live["tracking_ref"].startswith("MR-")
    assert data(courier.get(f"/api/delivery/{did}"))["live_tracking"] is True

    data(customer.post("/api/consent/delivery_tracking/withdraw"))
    assert _q(app, "SELECT status FROM third_party_shares WHERE reference = ?", (num,))[0]["status"] == "revoked"
    r = customer.get(f"/api/orders/{num}/tracking")
    assert r.status_code == 403 and r.get_json()["error"]["code"] == "consent_required"
    job = data(courier.get(f"/api/delivery/{did}"))
    assert job["live_tracking"] is False
    # Essential delivery continues under the contract basis: the rider still has the address.
    assert job["customer"]["address_lines"] and job["customer"]["phone"] == "+91 98450 12345"
    data(courier.post(f"/api/delivery/{did}/status", {"status": "out_for_delivery"}))
    assert len(_q(app, "SELECT * FROM third_party_shares WHERE reference = ? AND status = 'active'", (num,))) == 0
    assert data(courier.post(f"/api/delivery/{did}/status", {"status": "delivered"}))["status"] == "delivered"


def test_essential_operations_continue_with_all_optional_consent_withdrawn(customer, business, courier,
                                                                           other_courier, app):
    for code in OPTIONAL:
        data(customer.post(f"/api/consent/{code}/withdraw"))
    assert not any(v for k, v in data(customer.get("/api/consent/permissions")).items() if k in OPTIONAL)
    data(other_courier.patch("/api/delivery/availability", {"is_available": False}))
    num = place_order(customer, [(product_id(app, "GB-BAN"), 2)])[0]["order_number"]
    assert data(business.get(f"/api/business/orders/{num}"))["customer"]["display_name"] == "Priya S."
    did = _advance(business, courier, num)
    for s in ("picked_up", "out_for_delivery", "delivered"):
        data(courier.post(f"/api/delivery/{did}/status", {"status": s}))
    assert data(customer.get(f"/api/orders/{num}"))["status"] == "delivered"
    assert not _q(app, "SELECT * FROM third_party_shares WHERE reference = ?", (num,))
    # Transactional order updates still arrive (contract basis).
    assert any(n["order_number"] == num for n in data(customer.get("/api/notifications"))["items"])


def test_consent_cannot_widen_role_based_access(customer, business, courier):
    for code in OPTIONAL:
        customer.post(f"/api/consent/{code}/grant")
    assert customer.get("/api/business/orders").status_code == 403
    assert customer.get("/api/admin/consent/summary").status_code == 403
    assert business.get("/api/privacy/footprint").status_code == 403
    assert courier.get("/api/consent/history").status_code == 403
    assert courier.get("/api/admin/footprint").status_code == 403


# --- Tamper evidence ----------------------------------------------------------------------

def test_history_cannot_be_modified_through_the_api(customer, app):
    event = data(customer.get("/api/consent/history"))[0]["event_id"]
    for method in ("patch", "delete"):
        r = getattr(customer, method)(f"/api/consent/history/{event}")
        assert r.status_code == 405 and r.get_json()["error"]["code"] == "immutable"
    r = customer.http.put(f"/api/consent/history/{event}", json={}, headers={"X-CSRF-Token": "test-csrf-token"})
    assert r.status_code == 405


def test_database_rejects_updates_and_deletes_of_consent_history(app):
    with app.app_context():
        from database.db import get_db
        db = get_db()
        for sql in ("UPDATE consent_records SET status = 'granted'", "DELETE FROM consent_records",
                    "UPDATE consent_audit_logs SET new_status = 'granted'", "DELETE FROM consent_audit_logs"):
            with pytest.raises(sqlite3.DatabaseError, match="append-only"):
                db.execute(sql)
            db.rollback()


def test_hash_chain_detects_tampering(customer, admin, app):
    data(customer.post("/api/consent/usage_analytics/withdraw"))
    data(customer.post("/api/consent/usage_analytics/grant"))
    assert data(admin.get("/api/admin/consent/verify"))["valid"]
    with app.app_context():
        from database.db import get_db
        from modules.consent import verify_chain
        db = get_db()
        # Simulate an attacker with raw database access who removes the guard.
        db.execute("DROP TRIGGER trg_consent_audit_no_update")
        target = db.execute("SELECT id FROM consent_audit_logs WHERE new_status = 'withdrawn' ORDER BY id DESC"
                            " LIMIT 1").fetchone()["id"]
        db.execute("UPDATE consent_audit_logs SET new_status = 'granted' WHERE id = ?", (target,))
        db.commit()
        result = verify_chain()
        assert not result["valid"] and result["broken_at"] == target
    report = data(admin.get("/api/admin/consent/verify"))
    assert not report["valid"] and report["broken_at"] == target
    assert "Broken" in admin.get("/admin/consent").data.decode()


def test_hash_chain_detects_deleted_entries(app):
    with app.app_context():
        from database.db import get_db
        from modules.consent import verify_chain
        db = get_db()
        assert verify_chain()["valid"]
        db.execute("DROP TRIGGER trg_consent_audit_no_delete")
        middle = db.execute("SELECT id FROM consent_audit_logs ORDER BY id LIMIT 1 OFFSET 3").fetchone()["id"]
        db.execute("DELETE FROM consent_audit_logs WHERE id = ?", (middle,))
        db.commit()
        result = verify_chain()
        assert not result["valid"] and "removed" in result["reason"]


def test_policy_version_change_requires_fresh_consent(customer, app):
    assert data(customer.get("/api/consent/check/delivery_tracking"))["permitted"]
    with app.app_context():
        from database.db import get_db
        db = get_db()
        db.execute("UPDATE consent_purposes SET version = '2.0' WHERE code = 'delivery_tracking'")
        db.commit()
    pref = _prefs(customer)["delivery_tracking"]
    assert pref["stale"] and not pref["permitted"]
    data(customer.post("/api/consent/delivery_tracking/grant"))  # re-consent to the new version
    pref = _prefs(customer)["delivery_tracking"]
    assert pref["permitted"] and pref["version"] == "2.0"


# --- Admin monitoring & real time -------------------------------------------------------------

def test_admin_consent_monitoring(admin, customer, app):
    data(customer.post("/api/consent/shopping_personalisation/grant"))
    s = data(admin.get("/api/admin/consent/summary"))
    by = {p["code"]: p for p in s["by_purpose"]}
    # Seed: Priya granted 4; Arjun withdrew promotions. Plus Priya's new grant.
    assert s["active_permissions"] == 5 and s["withdrawn_permissions"] == 1
    assert by["promotional_communication"]["granted"] == 1 and by["promotional_communication"]["withdrawn"] == 1
    assert by["shopping_personalisation"]["granted"] == 1 and s["changes"] >= 7
    code = _q(app, "SELECT customer_code FROM customer_profiles cp JOIN users u ON u.id = cp.user_id"
                   " WHERE u.email = 'priya@privcart.local'")[0]["customer_code"]
    state = data(admin.get(f"/api/admin/consent/customer/{code}"))
    assert state["customer_ref"] == code and len(state["history"]) >= 5
    assert "priya@privcart.local" not in json.dumps(state) and "98450" not in json.dumps(state)
    check = data(admin.get(f"/api/admin/consent/check?customer={code}&purpose=shopping_personalisation"))
    assert check["permitted"] is True
    assert admin.get("/api/admin/consent/customer/CUS-NOPE00").status_code == 404
    page = admin.get(f"/admin/consent?customer={code}").data.decode()
    assert code in page and "Verified" in page


def test_consent_change_is_pushed_in_real_time(customer, admin):
    cs, ad = customer.socket(), admin.socket()
    cs.get_received()
    ad.get_received()
    data(customer.post("/api/consent/usage_analytics/withdraw"))
    for sock in (cs, ad):
        evts = [e for e in sock.get_received() if e["name"] == "consent:changed"]
        assert evts and evts[-1]["args"][0] == {"purpose": "usage_analytics", "status": "withdrawn"}
