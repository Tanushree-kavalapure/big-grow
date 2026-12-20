from conftest import PASSWORDS, data


def test_customer_registration_creates_profile_and_consent(make_client, app):
    c = make_client()
    r = c.post("/api/auth/register", {
        "full_name": "Neha Joshi", "email": "neha@example.com", "phone": "+91 99000 11122",
        "password": "Secure123", "confirm_password": "Secure123", "accept_terms": True,
    })
    assert r.status_code == 201, r.get_json()
    body = data(r)
    assert body["user"]["role"] == "customer"
    assert body["redirect"] == "/customer/"
    me = data(c.get("/api/auth/me"))
    assert me["user"]["email"] == "neha@example.com"
    with app.app_context():
        from database.db import query_one
        row = query_one("SELECT u.password_hash, cp.customer_code FROM users u JOIN customer_profiles cp"
                        " ON cp.user_id = u.id WHERE u.email = 'neha@example.com'")
        assert row["password_hash"] != "Secure123" and row["password_hash"].startswith(("scrypt:", "pbkdf2:"))
        assert row["customer_code"].startswith("CUS-")
        consent = query_one("SELECT * FROM consent_records cr JOIN users u ON u.id = cr.user_id"
                            " WHERE u.email = 'neha@example.com'")
        assert consent["purpose"] == "terms_of_service" and consent["status"] == "granted"


def test_registration_validation(make_client):
    c = make_client()
    r = c.post("/api/auth/register", {"full_name": "X", "email": "bad", "password": "short"})
    assert r.status_code == 422
    fields = r.get_json()["error"]["fields"]
    assert {"full_name", "email", "password", "accept_terms"} <= set(fields)
    dup = c.post("/api/auth/register", {"full_name": "Priya Two", "email": "PRIYA@privcart.local",
                                         "password": "Secure123", "accept_terms": True})
    assert dup.status_code == 422 and "email" in dup.get_json()["error"]["fields"]


def test_business_and_delivery_registration(make_client, app):
    c = make_client()
    r = c.post("/api/auth/register", {"role": "business", "full_name": "Store Owner", "email": "shop@example.com",
                                       "password": "Secure123", "accept_terms": "on", "business_name": "Corner Shop",
                                       "business_city": "Pune"})
    assert r.status_code == 201, r.get_json()
    assert c.get("/business/").status_code == 200
    d = make_client()
    r = d.post("/api/auth/register", {"role": "delivery", "full_name": "Rider One", "email": "rider@example.com",
                                       "password": "Secure123", "accept_terms": True, "vehicle_type": "bicycle"})
    assert r.status_code == 201, r.get_json()
    assert d.get("/delivery/").status_code == 200
    # Admin accounts cannot be self-registered.
    e = make_client()
    r = e.post("/api/auth/register", {"role": "admin", "full_name": "Sneaky", "email": "sneaky@example.com",
                                       "password": "Secure123", "accept_terms": True})
    assert r.status_code == 422


def test_each_role_logs_in_and_lands_on_its_dashboard(make_client):
    for email, home in [("priya@privcart.local", "/customer/"), ("greenbasket@privcart.local", "/business/"),
                        ("ravi@privcart.local", "/delivery/"), ("admin@privcart.local", "/admin/")]:
        c = make_client()
        assert c.login(email)["redirect"] == home
        assert c.get(home).status_code == 200


def test_invalid_credentials(make_client, app):
    c = make_client()
    r = c.post("/api/auth/login", {"email": "priya@privcart.local", "password": "wrong-password"})
    assert r.status_code == 401
    assert r.get_json()["error"]["message"] == "Invalid email or password."
    r = c.post("/api/auth/login", {"email": "nobody@privcart.local", "password": "whatever1"})
    assert r.status_code == 401
    assert r.get_json()["error"]["message"] == "Invalid email or password."  # no account enumeration
    assert c.get("/api/auth/me").status_code == 401
    with app.app_context():
        from database.db import query_all
        rows = query_all("SELECT details FROM audit_logs WHERE action = 'auth.login_failed'")
        assert len(rows) == 2
        assert all("wrong-password" not in (r["details"] or "") for r in rows)
        assert any("n***@privcart.local" in (r["details"] or "") for r in rows)


def test_html_login_form_and_logout(make_client):
    c = make_client()
    page = c.http.get("/login")
    assert page.status_code == 200 and b"csrf_token" in page.data
    with c.http.session_transaction() as s:
        token = s["_csrf"]
    r = c.http.post("/login", data={"email": "priya@privcart.local", "password": PASSWORDS["priya@privcart.local"],
                                    "csrf_token": token})
    assert r.status_code == 302 and r.headers["Location"].endswith("/customer/")
    bad = c.http.post("/login?next=https://evil.example/", data={"email": "priya@privcart.local",
                      "password": PASSWORDS["priya@privcart.local"], "csrf_token": token})
    assert "evil" not in bad.headers["Location"]
    out = c.http.post("/logout", data={"csrf_token": token})
    assert out.status_code == 302
    assert c.get("/customer/").status_code == 302


def test_csrf_required_for_state_changes(customer):
    r = customer.post("/api/cart/items", {"product_id": 1}, csrf=False)
    assert r.status_code == 400
    assert r.get_json()["error"]["code"] == "csrf_failed"


def test_anonymous_access_is_rejected(make_client):
    c = make_client()
    assert c.get("/api/cart").status_code == 401
    assert c.get("/api/business/orders").status_code == 401
    r = c.get("/customer/orders")
    assert r.status_code == 302 and "/login" in r.headers["Location"]


def test_role_restrictions(customer, business, courier, admin):
    # Customer cannot reach other dashboards or their APIs.
    for url in ("/api/business/orders", "/api/delivery/assignments", "/api/admin/users"):
        assert customer.get(url).status_code == 403, url
    for url in ("/business/", "/delivery/", "/admin/"):
        assert customer.get(url).status_code == 403, url
    # Business cannot shop, deliver or administer.
    assert business.post("/api/cart/items", {"product_id": 1}).status_code == 403
    assert business.get("/api/delivery/pool").status_code == 403
    assert business.get("/api/admin/stats").status_code == 403
    # Delivery partner cannot manage inventory or see admin data.
    assert courier.post("/api/business/products", {}).status_code == 403
    assert courier.get("/api/orders").status_code == 403
    assert courier.get("/admin/users").status_code == 403
    # Admin manages the platform but cannot place orders.
    assert admin.post("/api/orders", {"address_id": 1}).status_code == 403
    assert admin.get("/api/business/summary").status_code == 403


def test_denied_access_is_audited(customer, app):
    customer.get("/api/admin/users")
    with app.app_context():
        from database.db import query_one
        row = query_one("SELECT * FROM audit_logs WHERE action = 'access.denied' ORDER BY id DESC")
        assert row["outcome"] == "denied" and row["actor_role"] == "customer"


def test_deactivated_user_loses_access_immediately(make_client, admin, app):
    c = make_client("arjun@privcart.local")
    assert c.get("/api/cart").status_code == 200
    with app.app_context():
        from database.db import query_value
        pid = query_value("SELECT public_id FROM users WHERE email = 'arjun@privcart.local'")
    r = admin.patch(f"/api/admin/users/{pid}", {"is_active": False})
    assert r.status_code == 200
    assert c.get("/api/cart").status_code == 401
    r = make_client().post("/api/auth/login", {"email": "arjun@privcart.local", "password": "Customer@123"})
    assert r.status_code == 403
    # Admin cannot lock themselves out.
    with app.app_context():
        from database.db import query_value
        own = query_value("SELECT public_id FROM users WHERE email = 'admin@privcart.local'")
    assert admin.patch(f"/api/admin/users/{own}", {"is_active": False}).status_code == 409


def test_password_change(make_client):
    c = make_client("arjun@privcart.local")
    assert c.post("/api/account/password", {"current_password": "nope", "new_password": "Another123"}).status_code == 422
    assert c.post("/api/account/password", {"current_password": "Customer@123", "new_password": "weak"}).status_code == 422
    assert c.post("/api/account/password", {"current_password": "Customer@123",
                                            "new_password": "Another123"}).status_code == 200
    fresh = make_client()
    assert fresh.post("/api/auth/login", {"email": "arjun@privcart.local", "password": "Another123"}).status_code == 200
