"""Phases 9-10: breach detection, containment, tamper-evident trail, blast radius, reports."""
import json
import sqlite3

import pytest

from conftest import ApiClient, data, place_order, product_id

PII = ("Priya Sharma", "Arjun Mehta", "priya@privcart.local", "arjun@privcart.local", "98450", "Lakeview",
       "Jayanagar")


def q(app, sql, params=()):
    with app.app_context():
        from database.db import query_all
        return [dict(r) for r in query_all(sql, params)]


def one(app, sql, params=()):
    rows = q(app, sql, params)
    return list(rows[0].values())[0] if rows else None


def detect(admin):
    return data(admin.post("/api/admin/security/detect"))


def alerts(admin, **params):
    qs = "&".join(f"{k}={v}" for k, v in params.items())
    return data(admin.get(f"/api/admin/security/alerts?{qs}"))


def by_rule(admin, rule, simulated="0"):
    return [a for a in alerts(admin, simulated=simulated) if a["rule"] == rule]


@pytest.fixture
def rules(app):
    def set_rules(**kw):
        app.config["BREACH_RULES"] = {"rate_limit_per_minute": 5000, **kw}
    return set_rules


# --- telemetry ------------------------------------------------------------------------------

def test_requests_are_logged_without_query_strings(customer, make_client, app):
    customer.get("/api/catalog/products?q=secret-search")
    anon = make_client()
    anon.post("/api/auth/login", {"email": "nobody@example.com", "password": "wrong-pass1"})
    rows = q(app, "SELECT * FROM security_request_log ORDER BY id")
    assert any(r["path"] == "/api/catalog/products" and r["status"] == 200 and r["role"] == "customer" for r in rows)
    assert all("secret-search" not in r["path"] for r in rows)
    failed = [r for r in rows if r["path"] == "/api/auth/login" and r["status"] == 401]
    assert failed and failed[0]["user_id"] is None and failed[0]["ip_address"]


# --- detectors on real application activity --------------------------------------------------

def test_restricted_access_is_tracked_as_blocked_with_fields(customer, other_business, admin, app):
    num = place_order(customer, [(product_id(app, "GB-APL"), 1)])[0]["order_number"]
    assert other_business.get(f"/api/business/orders/{num}").status_code == 404  # cross-store probe refused
    detect(admin)
    [alert] = by_rule(admin, "restricted_access")
    assert alert["outcome"] == "blocked" and alert["severity"] == "medium" and alert["source_type"] == "user"
    detail = data(admin.get(f"/api/admin/security/alerts/{alert['alert_ref']}"))
    access = detail["evidence"]["access"]
    assert {a["outcome"] for a in access} == {"blocked"} and {a["data_category"] for a in access} == \
        {"name", "address", "purchase_history"}
    assert all(a["customer_code"].startswith("CUS-") for a in access)
    assert "delivery_name" in {f for a in access for f in a["fields"]}
    assert not any(p in json.dumps(detail) for p in PII)


def test_out_of_role_access(customer, admin, rules):
    rules(out_of_role_requests=3)
    for path in ("/api/admin/users", "/api/admin/stats", "/api/business/orders"):
        assert customer.get(path).status_code == 403
    detect(admin)
    [alert] = by_rule(admin, "out_of_role")
    assert alert["outcome"] == "blocked" and alert["event_count"] == 3
    assert set(alert["details"]["areas"]) == {"admin", "business"}


def test_repeated_failed_sign_ins(make_client, admin, rules):
    rules(repeated_failures=5)
    attacker = make_client()
    for _ in range(6):
        attacker.post("/api/auth/login", {"email": "priya@privcart.local", "password": "guess-123"})
    detect(admin)
    [alert] = by_rule(admin, "repeated_suspicious")
    assert alert["source_type"] == "ip" and alert["details"]["failed_sign_ins"] == 6 and alert["outcome"] == "blocked"


def test_excessive_requests_are_rate_limited_and_auto_contained(customer, admin, app, rules):
    rules(rate_limit_per_minute=15, auto_block_minutes=30)
    codes = [customer.get("/api/catalog/categories").status_code for _ in range(18)]
    first_429 = codes.index(429)  # the sign-in request also counts towards the minute
    assert first_429 >= 13 and all(c == 200 for c in codes[:first_429])
    [alert] = by_rule(admin, "excessive_requests")  # raised inline, no detection run needed
    assert alert["outcome"] == "blocked" and alert["status"] == "open"
    blocks = data(admin.get("/api/admin/security/blocks"))
    assert blocks and blocks[0]["kind"] == "user" and blocks[0]["reason"].startswith("Automatic")
    r = customer.get("/api/catalog/categories")
    assert r.status_code in (401, 403)  # blocked, and its session was revoked
    rules(rate_limit_per_minute=5000)
    data(admin.post(f"/api/admin/security/blocks/{blocks[0]['id']}/lift"))
    fresh = ApiClient(app)
    fresh.login("priya@privcart.local")
    assert fresh.get("/api/catalog/categories").status_code == 200


def test_bulk_export_and_bulk_access_open_an_incident(business, admin, app, rules):
    rules(bulk_export_records=2, bulk_access_customers=2)
    rows = data(business.get("/api/business/orders"))
    customers = {r["customer"]["customer_ref"] for r in rows}
    assert len(customers) >= 2
    detect(admin)
    export = by_rule(admin, "bulk_export")
    bulk = by_rule(admin, "bulk_access")
    assert export and export[0]["outcome"] == "exposed" and export[0]["details"]["records"] == len(customers)
    assert bulk and bulk[0]["details"]["customers"] == len(customers)
    inc_ref = bulk[0]["incident_ref"]
    assert inc_ref and inc_ref == export[0]["incident_ref"]  # same source -> same incident
    access = data(admin.get(f"/api/admin/security/alerts/{bulk[0]['alert_ref']}"))["evidence"]["access"]
    assert {f for a in access for f in a["fields"]} == {"delivery_name", "delivery_city", "delivery_postal"}
    assert {a["outcome"] for a in access} == {"exposed"}


# --- blast radius ---------------------------------------------------------------------------

def _bulk_incident(business, admin, rules):
    rules(bulk_export_records=2, bulk_access_customers=2)
    business.get("/api/business/orders")
    detect(admin)
    return by_rule(admin, "bulk_access")[0]["incident_ref"]


def test_blast_radius_is_computed_from_evidence(business, admin, app, rules):
    ref = _bulk_incident(business, admin, rules)
    br = data(admin.get(f"/api/admin/security/incidents/{ref}/blast-radius"))
    s = br["summary"]
    gb_customers = one(app, "SELECT COUNT(DISTINCT customer_id) FROM orders WHERE business_id ="
                            " (SELECT id FROM business_profiles WHERE business_name = 'Green Basket Market')")
    assert s["affected_customers"] == gb_customers and s["attempted_customers"] == 0
    assert set(s["exposed_categories"]) == {"Name", "Address"}
    assert set(s["exposed_fields"]) == {"delivery_name", "delivery_city", "delivery_postal"}
    assert s["storage_locations"] == ["Orders"] and s["services"] == ["Business dashboard"]
    assert "Delivery records" in s["connected_not_accessed"]  # lineage copy of address, not accessed
    unaffected = {u["code"] for u in br["unaffected"]}
    assert {"users", "addresses", "consent_records", "audit_logs"} <= unaffected and "orders" not in unaffected
    assert s["containment_status"] == "open"
    assert [e["kind"] for e in br["timeline"]][0] == "activity"
    nodes = {n["id"]: n for n in br["graph"]["nodes"]}
    assert nodes["loc:orders"]["status"] == "exposed" and nodes["loc:users"]["status"] == "unaffected"
    assert nodes["loc:deliveries"]["status"] == "connected"
    assert any(e["source"].startswith("src:") and e["status"] == "unauthorised" for e in br["graph"]["edges"])
    assert all(c["customer_ref"].startswith("CUS-") for c in br["customers"])
    assert not any(p in json.dumps(br) for p in PII)


def test_blocked_only_incident_exposes_nothing(customer, other_business, admin, app, rules):
    rules(restricted_attempts_high=2)
    nums = [place_order(customer, [(product_id(app, sku), 1)])[0]["order_number"] for sku in ("GB-APL", "GB-BAN")]
    for n in nums:
        other_business.get(f"/api/business/orders/{n}")
    detect(admin)
    [alert] = by_rule(admin, "restricted_access")
    assert alert["severity"] == "high" and alert["incident_ref"]
    br = data(admin.get(f"/api/admin/security/incidents/{alert['incident_ref']}/blast-radius"))
    assert br["summary"]["affected_customers"] == 0 and br["summary"]["attempted_customers"] == 1
    assert br["summary"]["exposed_fields"] == [] and br["summary"]["blocked_attempts"] >= 2
    notices = data(admin.get(f"/api/admin/security/incidents/{alert['incident_ref']}/reports/customer-notifications"))
    assert notices["drafts"] == [] and notices["not_notified_blocked_only"] == 1
    reg = data(admin.get(f"/api/admin/security/incidents/{alert['incident_ref']}/reports/regulator"))
    assert reg["data_principals_affected"] == 0 and "No personal data was disclosed" in reg["likely_consequences"]


# --- containment & incident tracking ---------------------------------------------------------

def test_manual_containment_blocks_and_revokes_then_resolves(business, admin, app, rules):
    ref = _bulk_incident(business, admin, rules)
    inc = data(admin.post(f"/api/admin/security/incidents/{ref}/contain", {"action": "block_user", "minutes": 60}))
    assert inc["actions"][-1]["action"] == "block_user"
    assert business.get("/api/business/summary").status_code in (401, 403)
    again = ApiClient(app)
    r = again.post("/api/auth/login", {"email": "greenbasket@privcart.local", "password": "Business@123"})
    assert r.status_code == 200  # signing in is possible...
    assert again.get("/api/business/summary").status_code == 403  # ...but the blocked account can't do anything
    inc = data(admin.post(f"/api/admin/security/incidents/{ref}/contain", {"action": "mark_contained"}))
    assert inc["status"] == "contained" and inc["contained_at"]
    assert {a["status"] for a in inc["alerts"]} == {"contained"}
    assert data(admin.get(f"/api/admin/security/incidents/{ref}/blast-radius"))["summary"]["containment_status"] \
        == "contained"
    inc = data(admin.post(f"/api/admin/security/incidents/{ref}/contain", {"action": "mark_resolved"}))
    assert inc["status"] == "resolved"
    assert admin.post(f"/api/admin/security/incidents/{ref}/contain", {"action": "mark_contained"}).status_code == 409
    events = [e["event_type"] for e in q(app, "SELECT event_type FROM security_audit_log ORDER BY id")]
    for expected in ("alert_raised", "incident_opened", "containment_block_user", "containment_mark_contained",
                     "containment_mark_resolved"):
        assert expected in events, expected


def test_alert_triage_actions(customer, other_business, admin, app):
    num = place_order(customer, [(product_id(app, "GB-APL"), 1)])[0]["order_number"]
    other_business.get(f"/api/business/orders/{num}")
    detect(admin)
    ref = by_rule(admin, "restricted_access")[0]["alert_ref"]
    assert data(admin.post(f"/api/admin/security/alerts/{ref}/status", {"status": "acknowledged"}))["status"] \
        == "acknowledged"
    escalated = data(admin.post(f"/api/admin/security/alerts/{ref}/escalate"))
    assert escalated["incident_ref"]
    assert data(admin.post(f"/api/admin/security/alerts/{ref}/status", {"status": "false_positive"}))["status"] \
        == "false_positive"


# --- tamper evidence & access control ---------------------------------------------------------

def test_security_audit_log_is_tamper_evident(customer, other_business, admin, app):
    num = place_order(customer, [(product_id(app, "GB-APL"), 1)])[0]["order_number"]
    other_business.get(f"/api/business/orders/{num}")
    detect(admin)
    assert data(admin.get("/api/admin/security/audit/verify"))["valid"]
    with app.app_context():
        from database.db import get_db
        from modules.breach import verify_security_chain
        db = get_db()
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            db.execute("UPDATE security_audit_log SET event_type = 'x'")
        db.rollback()
        db.execute("DROP TRIGGER trg_security_audit_no_update")
        db.execute("UPDATE security_audit_log SET details = '{}' WHERE id = 1")
        db.commit()
        assert not verify_security_chain()["valid"]
    # Mirrored into the general audit log too.
    assert one(app, "SELECT COUNT(*) FROM audit_logs WHERE action = 'security.alert_raised'") >= 1


def test_security_information_is_admin_only(customer, business, courier, admin):
    for client in (customer, business, courier):
        for url in ("/api/admin/security/alerts", "/api/admin/security/incidents", "/api/admin/security/summary"):
            assert client.get(url).status_code == 403, url
        assert client.post("/api/admin/security/simulations", {"scenario": "api_flood"}).status_code == 403
        assert client.get("/admin/security").status_code == 403
    assert admin.get("/admin/security").status_code == 200


# --- simulation --------------------------------------------------------------------------------

def test_simulation_is_isolated_from_real_events(customer, business, admin, app, rules):
    rules(bulk_export_records=2, bulk_access_customers=2)  # the test database has only 2 real customers
    real_before = data(admin.get("/api/admin/security/summary"))["stats"]
    fp_before = data(customer.get("/api/privacy/footprint"))["summary"]
    sim = data(admin.post("/api/admin/security/simulations", {"scenario": "bulk_export"}))
    assert sim["status"] == "completed" and sim["alerts"] and sim["incidents"]
    assert {a["rule"] for a in sim["alerts"]} >= {"bulk_export", "bulk_access"}
    assert all(a["is_simulated"] and a["source_ref"].startswith("203.0.113.") for a in sim["alerts"])
    # Real-world views are untouched.
    stats = data(admin.get("/api/admin/security/summary"))["stats"]
    assert stats["open_alerts"] == real_before["open_alerts"] and stats["simulated_alerts"] == len(sim["alerts"])
    assert alerts(admin, simulated="0") == [] or all(not a["is_simulated"] for a in alerts(admin, simulated="0"))
    fp_after = data(customer.get("/api/privacy/footprint"))["summary"]
    assert fp_after["unauthorised_attempts"] == fp_before["unauthorised_attempts"]
    assert business.get("/api/business/summary").status_code == 200  # simulated blocks never block real users
    # Blast radius uses real customers but is clearly a simulation.
    ref = sim["incidents"][0]
    br = data(admin.get(f"/api/admin/security/incidents/{ref}/blast-radius"))
    assert br["incident"]["is_simulated"] and br["incident"]["title"].startswith("[SIMULATION]")
    assert br["summary"]["affected_customers"] == one(app, "SELECT COUNT(*) FROM users WHERE role = 'customer'"
                                                               " AND is_active = 1")
    assert set(br["summary"]["exposed_fields"]) == {"full_name", "email"}
    real_codes = {r["customer_code"] for r in q(app, "SELECT customer_code FROM customer_profiles")}
    assert {c["customer_ref"] for c in br["customers"]} <= real_codes  # no invented customers
    reg = data(admin.get(f"/api/admin/security/incidents/{ref}/reports/regulator"))
    assert reg["simulated"] and reg["banner"].startswith("SIMULATION")


@pytest.mark.parametrize("scenario,rule", [("credential_stuffing", "repeated_suspicious"),
                                           ("cross_store_probe", "restricted_access"),
                                           ("api_flood", "excessive_requests"),
                                           ("privilege_escalation", "out_of_role")])
def test_each_scenario_triggers_its_detector(admin, scenario, rule):
    sim = data(admin.post("/api/admin/security/simulations", {"scenario": scenario}))
    assert rule in {a["rule"] for a in sim["alerts"]}
    assert all(a["is_simulated"] for a in sim["alerts"])


def test_real_admin_bulk_export_is_detected_but_not_auto_blocked(admin, app, rules):
    rules(bulk_export_records=2, bulk_access_customers=1)  # 2 customers -> critical
    data(admin.get("/api/admin/users?role=customer"))
    detect(admin)
    export = by_rule(admin, "bulk_export")
    assert export and export[0]["actor_role"] == "admin" and export[0]["outcome"] == "exposed"
    assert by_rule(admin, "bulk_access")[0]["severity"] == "critical"
    assert data(admin.get("/api/admin/security/blocks")) == []  # admins are never auto-blocked
    assert admin.get("/api/admin/stats").status_code == 200


def test_unknown_scenario_is_rejected(admin):
    assert admin.post("/api/admin/security/simulations", {"scenario": "nope"}).status_code == 422


# --- reports ------------------------------------------------------------------------------------

def test_reports_download_without_personal_data(business, admin, rules):
    ref = _bulk_incident(business, admin, rules)
    notices = data(admin.get(f"/api/admin/security/incidents/{ref}/reports/customer-notifications"))
    assert notices["drafts"] and all(d["customer_ref"].startswith("CUS-") and d["status"] == "draft"
                                     for d in notices["drafts"])
    assert "Name" in notices["drafts"][0]["exposed_categories"]
    for kind in ("regulator", "customer-notifications"):
        for fmt, mime in (("pdf", "application/pdf"), ("md", "text/markdown"), ("json", "application/json")):
            r = admin.http.get(f"/admin/security/incidents/{ref}/report/{kind}.{fmt}")
            assert r.status_code == 200 and r.mimetype == mime, (kind, fmt)
            assert "attachment" in r.headers["Content-Disposition"]
            body = r.data.decode("latin-1")
            assert not any(p in body for p in PII), (kind, fmt)
            if fmt == "pdf":
                assert r.data.startswith(b"%PDF")
    page = admin.get(f"/admin/security/incidents/{ref}").data.decode()
    assert "Blast radius" in page and "data-lineage" in page and not any(p in page for p in PII)
