"""Phase 12: the whole ecosystem end to end, plus RBAC, navigation and consistency checks."""
import json
import re

import pytest

from conftest import ApiClient, data, product_id


def one(app, sql, params=()):
    with app.app_context():
        from database.db import query_value
        return query_value(sql, params)


# ---------------------------------------------------------------------------
# One continuous journey across all four dashboards
# ---------------------------------------------------------------------------

def test_complete_journey(app, make_client, business, courier, other_courier, admin):
    app.config["BREACH_RULES"] = {"rate_limit_per_minute": 5000, "restricted_attempts_high": 1}

    # 1. Registration through the real HTML form
    shopper = make_client()
    page = shopper.http.get("/register").data.decode()
    token = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
    r = shopper.http.post("/register", data={
        "role": "customer", "full_name": "Kavya Rao", "email": "kavya@example.com", "phone": "+91 90000 55555",
        "password": "Kavya1234", "confirm_password": "Kavya1234", "accept_terms": "on", "csrf_token": token})
    assert r.status_code == 302 and r.headers["Location"].endswith("/customer/")
    with shopper.http.session_transaction() as s:
        s["_csrf"] = "test-csrf-token"
    uid = one(app, "SELECT id FROM users WHERE email = 'kavya@example.com'")
    code = one(app, "SELECT customer_code FROM customer_profiles WHERE user_id = ?", (uid,))

    # 2. Address, consent, shopping, checkout
    data(shopper.post("/api/addresses", {"label": "Home", "recipient_name": "Kavya Rao", "phone": "+91 90000 55555",
                                         "line1": "7 Temple Street", "city": "Mysuru", "postal_code": "570001"}))
    for purpose in ("delivery_tracking", "personalised_recommendations", "promotional_communication"):
        data(shopper.post(f"/api/consent/{purpose}/grant"))
    data(shopper.post("/api/cart/items", {"product_id": product_id(app, "GB-APL"), "quantity": 2}))
    addr = data(shopper.get("/api/addresses"))[0]["id"]
    num = data(shopper.post("/api/orders", {"address_id": addr}))["orders"][0]["order_number"]

    # 3. Business and delivery fulfil it; customer sees every step
    assert num in [o["order_number"] for o in data(business.get("/api/business/orders"))]
    for s in ("accepted", "preparing", "ready_for_pickup"):
        data(business.post(f"/api/business/orders/{num}/status", {"status": s}))
    data(other_courier.patch("/api/delivery/availability", {"is_available": False}))
    job = next(d for d in data(courier.get("/api/delivery/assignments")) if d["order_number"] == num)
    assert job["customer"]["address_lines"] == ["7 Temple Street"]  # rider sees what's needed
    data(courier.post(f"/api/delivery/{job['id']}/accept"))
    data(courier.post(f"/api/delivery/{job['id']}/status", {"status": "picked_up"}))
    assert data(shopper.get(f"/api/orders/{num}/tracking"))["eta_minutes"] >= 1  # consented live tracking
    for s in ("out_for_delivery", "delivered"):
        data(courier.post(f"/api/delivery/{job['id']}/status", {"status": s}))
    order = data(shopper.get(f"/api/orders/{num}"))
    assert order["status"] == "delivered" and all(t["state"] == "done" for t in order["timeline"])
    assert sum(1 for n in data(shopper.get("/api/notifications"))["items"] if n["order_number"] == num) >= 6

    # 4. Consent withdrawal stops optional processing
    assert data(shopper.get("/api/recommendations"))["products"]
    data(shopper.post("/api/consent/personalised_recommendations/withdraw"))
    assert shopper.get("/api/recommendations").status_code == 403
    assert one(app, "SELECT COUNT(*) FROM cache_entries WHERE user_id = ?", (uid,)) == 0
    data(shopper.post("/api/consent/promotional_communication/withdraw"))
    promo = data(business.post("/api/business/promotions", {"title": "Deal", "message": "Fresh fruit offer."}))
    assert one(app, "SELECT COUNT(*) FROM notifications WHERE user_id = ? AND category = 'marketing'", (uid,)) == 0
    assert promo["suppressed"] >= 1

    # 5. Breach: a rival store probes this order; detection, containment, blast radius
    rival = make_client("dailyfresh@privcart.local")
    assert rival.get(f"/api/business/orders/{num}").status_code == 404
    data(admin.post("/api/admin/security/detect"))
    alert = next(a for a in data(admin.get("/api/admin/security/alerts?simulated=0")) if a["rule"] == "restricted_access")
    inc = alert["incident_ref"]
    br = data(admin.get(f"/api/admin/security/incidents/{inc}/blast-radius"))
    assert br["summary"]["affected_customers"] == 0 and br["summary"]["attempted_customers"] == 1
    assert br["customers"][0]["customer_ref"] == code and br["customers"][0]["outcome"] == "blocked"
    data(admin.post(f"/api/admin/security/incidents/{inc}/contain", {"action": "block_user", "minutes": 30}))
    assert rival.get("/api/business/summary").status_code in (401, 403)
    data(admin.post(f"/api/admin/security/incidents/{inc}/contain", {"action": "mark_contained"}))

    # 6. Erasure across every location; certificate only after verification
    created = data(shopper.post("/api/erasure-requests", {"acknowledge": True, "confirm_text": "DELETE MY DATA",
                                                          "password": "Kavya1234"}))
    ref = created["request_ref"]
    req = data(admin.post(f"/api/admin/erasure/requests/{ref}/process"))
    assert req["engine_status"] == "awaiting_third_party" and req["certificate"] is None  # MapRoute must confirm
    assert one(app, "SELECT COUNT(*) FROM erasure_certificates") == 0
    with app.app_context():
        from modules.erasure_engine import process_processor_confirmations
        process_processor_confirmations()
    req = data(admin.get(f"/api/admin/erasure/requests/{ref}"))
    assert req["status"] == "completed" and req["certificate"]
    assert all(t["verified"] for t in req["tasks"])
    with app.app_context():
        from database.db import get_db
        dump = "\n".join(get_db().iterdump())
    for value in ("Kavya Rao", "kavya@example.com", "90000 55555", "7 Temple Street"):
        assert value not in dump, value
    assert shopper.get("/api/profile").status_code == 401
    assert data(business.get(f"/api/business/orders/{num}"))["customer"]["display_name"] == "[erased]"
    fp = data(admin.get(f"/api/admin/footprint?customer={code}"))
    assert {n["id"] for n in fp["graph"]["nodes"] if n["status"] == "erased"} >= {"addresses", "notification_store"}
    anon = ApiClient(app)
    pdf = anon.http.get(f"/erasure/track/{ref}/certificate.pdf?token={created['access_token']}")
    assert pdf.status_code == 200 and b"Kavya" not in pdf.data

    # 7. Retention, scheduled
    from modules import scheduler
    done = scheduler.run_once(app, include_retention=True)
    assert len(done["retention"]) == one(app, "SELECT COUNT(*) FROM retention_policies WHERE is_active = 1")
    assert one(app, "SELECT COUNT(*) FROM retention_runs WHERE triggered_by = 'scheduler'") == len(done["retention"])

    # 8. Audit search ties it together; both hash chains verify
    audit = data(admin.get(f"/api/admin/audit?q={ref}"))
    assert {r["source"] for r in audit["rows"]} >= {"audit", "erasure"}
    sec = data(admin.get(f"/api/admin/audit?q={inc}&source=security"))
    assert sec["total"] >= 3 and all(r["hash"] for r in sec["rows"])
    dash = data(admin.get("/api/admin/dashboard"))
    assert dash["audit"]["consent_chain"]["valid"] and dash["audit"]["security_chain"]["valid"]
    assert dash["erasure"]["completed"] == 1 and dash["erasure"]["certificates"] == 1
    assert "Kavya" not in json.dumps(dash) and "kavya@" not in json.dumps(audit)


# ---------------------------------------------------------------------------
# RBAC across every API route
# ---------------------------------------------------------------------------

OWNER = {"customer": "customer", "privacy": "customer", "business": "business", "delivery": "delivery",
         "admin": "admin", "admin_privacy": "admin", "admin_erasure": "admin", "admin_security": "admin"}


def _api_routes(app):
    for rule in app.url_map.iter_rules():
        bp = rule.endpoint.split(".")[0]
        if not rule.rule.startswith("/api/") or bp not in OWNER:
            continue
        url = re.sub(r"<int:[^>]+>", "1", rule.rule)
        url = re.sub(r"<[^>]+>", "X", url)
        for method in sorted(rule.methods - {"HEAD", "OPTIONS"}):
            yield OWNER[bp], method, url


def test_every_api_route_enforces_its_role(app, make_client):
    clients = {"customer": make_client("priya@privcart.local"), "business": make_client("greenbasket@privcart.local"),
               "delivery": make_client("ravi@privcart.local"), "admin": make_client("admin@privcart.local")}
    anon = make_client()
    routes = list(_api_routes(app))
    assert len(routes) > 80
    failures = []
    for owner, method, url in routes:
        r = anon._call(method, url, {} if method != "GET" else None)
        if r.status_code != 401:
            failures.append(("anonymous", method, url, r.status_code))
        for role, client in clients.items():
            if role == owner:
                continue
            r = client._call(method, url, {} if method != "GET" else None)
            if r.status_code != 403:
                failures.append((role, method, url, r.status_code))
    assert failures == []


# ---------------------------------------------------------------------------
# Navigation: every link reachable from each dashboard works
# ---------------------------------------------------------------------------

def _crawl(client, start, limit=150):
    seen, queue, broken = set(), [start], []
    while queue and len(seen) < limit:
        url = queue.pop(0)
        if url in seen:
            continue
        seen.add(url)
        r = client.http.get(url)
        if r.status_code >= 400:
            broken.append((url, r.status_code))
            continue
        if r.status_code in (301, 302):
            if "/login" in r.headers["Location"]:
                broken.append((url, "redirected to login"))
            continue
        if "text/html" in r.content_type:
            for href in re.findall(r'href="(/[^"#]*)"', r.data.decode()):
                if not href.startswith(("/static", "/logout")) and not href.endswith((".pdf", ".json", ".md", ".csv")) \
                        and href not in seen:
                    queue.append(href.replace("&amp;", "&"))
    return seen, broken


def test_navigation_has_no_broken_links(app, make_client, admin, customer):
    # Real activity so dynamic pages (incidents, certificates, erasure) exist to crawl.
    data(admin.post("/api/admin/security/simulations", {"scenario": "cross_store_probe"}))
    for email, home in [("priya@privcart.local", "/customer/"), ("greenbasket@privcart.local", "/business/"),
                        ("ravi@privcart.local", "/delivery/"), ("admin@privcart.local", "/admin/")]:
        seen, broken = _crawl(make_client(email), home)
        assert broken == [], (email, broken)
        assert len(seen) >= 3, email


# ---------------------------------------------------------------------------
# Dashboards show the same numbers as the database
# ---------------------------------------------------------------------------

def test_dashboards_are_consistent_with_the_database(app, admin, business, courier, customer):
    d = data(admin.get("/api/admin/dashboard"))
    s = d["system"]
    assert s["customers"] == one(app, "SELECT COUNT(*) FROM users WHERE role = 'customer' AND is_active = 1")
    assert s["businesses"] == one(app, "SELECT COUNT(*) FROM users WHERE role = 'business' AND is_active = 1")
    assert s["orders_total"] == one(app, "SELECT COUNT(*) FROM orders")
    assert s["orders_delivered"] == one(app, "SELECT COUNT(*) FROM orders WHERE status = 'delivered'")
    assert d["consent"]["active_permissions"] == data(admin.get("/api/admin/consent/summary"))["active_permissions"]
    assert d["footprint"]["storage_locations"] == data(admin.get("/api/admin/footprint"))["storage_locations"]
    assert d["retention"]["policies"] == len(data(admin.get("/api/admin/retention/policies")))
    live = data(admin.get("/api/admin/security/summary"))["stats"]
    volatile = ("requests_24h", "denied_24h")  # every API call, including these, adds requests
    assert {k: v for k, v in d["breach"].items() if k not in volatile} == \
        {k: v for k, v in live.items() if k not in volatile}
    assert live["requests_24h"] > d["breach"]["requests_24h"]
    biz = data(business.get("/api/business/summary"))["stats"]
    gb = one(app, "SELECT id FROM business_profiles WHERE business_name = 'Green Basket Market'")
    assert biz["total_orders"] == one(app, "SELECT COUNT(*) FROM orders WHERE business_id = ?", (gb,))
    dlv = data(courier.get("/api/delivery/summary"))
    ravi = one(app, "SELECT dp.id FROM delivery_partners dp JOIN users u ON u.id = dp.user_id"
                    " WHERE u.email = 'ravi@privcart.local'")
    assert dlv["completed"] == one(app, "SELECT COUNT(*) FROM deliveries WHERE partner_id = ? AND status = 'delivered'",
                                   (ravi,))
    uid = one(app, "SELECT id FROM users WHERE email = 'priya@privcart.local'")
    assert len(data(customer.get("/api/orders"))) == one(app, "SELECT COUNT(*) FROM orders WHERE customer_id = ?",
                                                         (uid,))


def test_admin_pages_render_with_all_sections(admin):
    page = admin.get("/admin/").data.decode()
    for section in ("System overview", "Consent monitoring", "Data footprint", "Erasure management",
                    "Retention management", "Breach monitoring", "Blast-radius analysis", "Audit logs"):
        assert section in page, section
    for url in ("/admin/retention", "/admin/blast-radius", "/admin/blast-radius?view=all",
                "/admin/audit", "/admin/audit?q=auth&source=audit&role=customer", "/admin/audit?simulated=1&page=2"):
        assert admin.get(url).status_code == 200, url
    csv = admin.http.get("/admin/audit/export.csv?source=audit")
    assert csv.status_code == 200 and csv.mimetype == "text/csv" and csv.data.startswith(b"source,id,time_utc")


def test_audit_search_filters_and_privacy(admin, customer, app):
    data(customer.post("/api/consent/usage_analytics/withdraw"))
    consent_rows = data(admin.get("/api/admin/audit?source=consent&q=usage_analytics"))["rows"]
    assert consent_rows and all(r["source"] == "consent" for r in consent_rows)
    actor = consent_rows[0]["actor"]
    assert actor.startswith("CUS-")  # customers appear only by internal reference
    failed = data(admin.get("/api/admin/audit?outcome=denied"))
    assert all(r["outcome"] == "denied" for r in failed["rows"])
    assert customer.get("/api/admin/audit").status_code == 403


@pytest.mark.parametrize("url", ["/api/admin/dashboard", "/api/admin/blast-radius", "/api/admin/audit"])
def test_new_admin_apis_are_admin_only(url, customer, business, courier):
    for c in (customer, business, courier):
        assert c.get(url).status_code == 403


def test_admin_views_never_show_customer_contact_details(customer, admin):
    customer.get("/api/profile")  # the customer's sign-in and activity are in the audit log
    for url in ("/admin/", "/admin/activity", "/admin/audit"):
        page = admin.get(url).data.decode()
        assert "priya@privcart.local" not in page and "Priya Sharma" not in page, url
