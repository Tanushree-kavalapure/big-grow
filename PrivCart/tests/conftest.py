import os
import shutil
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app import create_app  # noqa: E402
from database.db import connect, init_schema  # noqa: E402
from database.seed import seed_demo_data  # noqa: E402
from modules.realtime import socketio  # noqa: E402

PASSWORDS = {
    "admin@privcart.local": "Admin@1234",
    "priya@privcart.local": "Customer@123",
    "arjun@privcart.local": "Customer@123",
    "greenbasket@privcart.local": "Business@123",
    "dailyfresh@privcart.local": "Business@123",
    "ravi@privcart.local": "Delivery@123",
    "meena@privcart.local": "Delivery@123",
}


@pytest.fixture(scope="session")
def seeded_template(tmp_path_factory):
    """Seed once (password hashing is slow), copy per test."""
    path = tmp_path_factory.mktemp("tpl") / "template.db"
    conn = connect(str(path))
    init_schema(conn)
    seed_demo_data(conn)
    conn.close()
    return path


@pytest.fixture
def app(seeded_template, tmp_path):
    db_path = tmp_path / "test.db"
    shutil.copy(seeded_template, db_path)
    return create_app("testing", {"DATABASE": str(db_path), "AUTO_SEED_DEMO": False})


class ApiClient:
    """Flask test client that sends the CSRF header and unwraps JSON."""

    def __init__(self, app):
        self.app = app
        self.http = app.test_client()
        with self.http.session_transaction() as s:
            s["_csrf"] = "test-csrf-token"

    def _call(self, method, url, json=None, csrf=True):
        headers = {"X-CSRF-Token": "test-csrf-token"} if csrf else {}
        return self.http.open(url, method=method, json=json, headers=headers)

    def get(self, url):
        return self.http.get(url, headers={"Accept": "application/json"} if url.startswith("/api/") else {})

    def post(self, url, json=None, **kw):
        return self._call("POST", url, json if json is not None else {}, **kw)

    def patch(self, url, json=None, **kw):
        return self._call("PATCH", url, json if json is not None else {}, **kw)

    def delete(self, url, **kw):
        return self._call("DELETE", url, None, **kw)

    def login(self, email):
        r = self.post("/api/auth/login", {"email": email, "password": PASSWORDS[email]})
        assert r.status_code == 200, r.get_json()
        return r.get_json()["data"]

    def socket(self):
        return socketio.test_client(self.app, flask_test_client=self.http)


@pytest.fixture
def make_client(app):
    def factory(email=None):
        c = ApiClient(app)
        if email:
            c.login(email)
        return c
    return factory


@pytest.fixture
def customer(make_client):
    return make_client("priya@privcart.local")


@pytest.fixture
def business(make_client):
    return make_client("greenbasket@privcart.local")


@pytest.fixture
def other_business(make_client):
    return make_client("dailyfresh@privcart.local")


@pytest.fixture
def courier(make_client):
    return make_client("ravi@privcart.local")


@pytest.fixture
def other_courier(make_client):
    return make_client("meena@privcart.local")


@pytest.fixture
def admin(make_client):
    return make_client("admin@privcart.local")


def data(resp):
    body = resp.get_json()
    assert body is not None, resp.data[:300]
    assert body["ok"], body
    return body["data"]


def product_id(app, sku):
    with app.app_context():
        from database.db import query_value
        return query_value("SELECT id FROM products WHERE sku = ?", (sku,))


def place_order(client, items, notes=None):
    """items: [(product_id, qty)] -> placed order dicts."""
    for pid, qty in items:
        r = client.post("/api/cart/items", {"product_id": pid, "quantity": qty})
        assert r.status_code == 201, r.get_json()
    addresses = data(client.get("/api/addresses"))
    r = client.post("/api/orders", {"address_id": addresses[0]["id"], "notes": notes})
    assert r.status_code == 201, r.get_json()
    return data(r)["orders"]
