"""Import of the CodeBharat PS6 dataset (datasets/): completeness, field fidelity,
identity linking, privacy behaviour and footprint coverage.

Every comparison reads the source files directly, so the tests prove that each
record and each field arrived unchanged.
"""
import glob
import json
import os
import shutil
import sqlite3

import pytest

from conftest import ApiClient, data

DATASET = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "datasets")
pytestmark = pytest.mark.skipif(not os.path.exists(os.path.join(DATASET, "shop.db")),
                                reason="datasets/ folder not present")


def _shop():
    c = sqlite3.connect(f"file:{os.path.join(DATASET, 'shop.db')}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    return c


@pytest.fixture(scope="session")
def imported_template(seeded_template, tmp_path_factory):
    from database.dataset_import import import_dataset
    from database.db import connect
    path = tmp_path_factory.mktemp("imp") / "imported.db"
    shutil.copy(seeded_template, path)
    conn = connect(str(path))
    report = import_dataset(conn, DATASET)
    conn.close()
    return path, report


@pytest.fixture
def iapp(imported_template, tmp_path):
    from app import create_app
    db_path = tmp_path / "i.db"
    shutil.copy(imported_template[0], db_path)
    return create_app("testing", {"DATABASE": str(db_path), "AUTO_SEED_DEMO": False, "DATASET_DIR": DATASET})


def q(app, sql, params=()):
    with app.app_context():
        from database.db import query_all
        return [dict(r) for r in query_all(sql, params)]


def uid_of(app, external):
    return q(app, "SELECT user_id FROM external_identities WHERE external_id = ?", (external,))[0]["user_id"]


# --- completeness & fidelity -----------------------------------------------------------

def test_every_source_is_imported_and_fully_linked(imported_template, iapp):
    report = imported_template[1]
    assert report["warnings"] == []
    sources = {s["source_code"]: s for s in q(iapp, "SELECT * FROM dataset_sources")}
    shop = _shop()
    expected = {
        "shop_db.users": shop.execute("SELECT COUNT(*) FROM users").fetchone()[0],
        "shop_db.orders": shop.execute("SELECT COUNT(*) FROM orders").fetchone()[0],
        "shop_db.tickets": shop.execute("SELECT COUNT(*) FROM tickets").fetchone()[0],
        "shop_db.marketing_list": shop.execute("SELECT COUNT(*) FROM marketing_list").fetchone()[0],
        "app.log": sum(1 for _ in open(os.path.join(DATASET, "logs", "app.log"), encoding="utf-8")),
        "access.log": sum(1 for _ in open(os.path.join(DATASET, "logs", "access.log"), encoding="utf-8")),
    }
    for f in glob.glob(os.path.join(DATASET, "data", "*", "*.json")):
        name = os.path.basename(f)[:-5]
        code = "analytics_" + name[len("events_"):] if name.startswith("events_") else name
        expected[code] = len(json.load(open(f, encoding="utf-8")))
    assert set(sources) == set(expected)  # every file and table, nothing extra
    for code, n in expected.items():
        assert sources[code]["record_count"] == n, code
        assert sources[code]["linked_count"] == n, code  # every record tied to a customer
        assert len(sources[code]["file_sha256"]) == 64


def test_users_mapped_to_native_customers_with_every_field(iapp):
    shop = _shop()
    rows = {r["external_id"]: r for r in q(iapp, """
        SELECT e.external_id, e.source_created_at, e.phone_normalised, u.full_name, u.email, u.phone, u.role,
               u.created_at, cp.date_of_birth, cp.customer_code, a.line1, a.city, a.postal_code, a.recipient_name,
               a.phone AS address_phone
        FROM external_identities e JOIN users u ON u.id = e.user_id
        JOIN customer_profiles cp ON cp.user_id = u.id JOIN addresses a ON a.user_id = u.id""")}
    src = shop.execute("SELECT * FROM users").fetchall()
    assert len(rows) == len(src) == 500
    for s in src:
        r = rows[s["id"]]
        assert (r["full_name"], r["email"], r["phone"], r["date_of_birth"], r["city"], r["postal_code"], r["line1"],
                r["source_created_at"]) == (s["name"], s["email"], s["phone"], s["dob"], s["city"], s["pincode"],
                                            s["address"], s["created_at"])
        assert r["role"] == "customer" and r["customer_code"].startswith("CUS-")
        assert r["created_at"] == s["created_at"].replace("T", " ") + ":00"[: 19 - len(s["created_at"])]
        assert r["recipient_name"] == s["name"] and r["address_phone"] == s["phone"]


def test_orders_tickets_marketing_kept_field_for_field(iapp):
    shop = _shop()
    orders = {r["source_order_id"]: r for r in q(iapp, "SELECT * FROM legacy_orders WHERE source_code = 'shop_db.orders'")}
    for s in shop.execute("SELECT * FROM orders"):
        r = orders[s["id"]]
        assert [r[k] for k in ("external_user_id", "item", "amount", "status", "ship_address", "ship_phone",
                               "created_at")] == [s[k] for k in ("user_id", "item", "amount", "status",
                                                                 "ship_address", "ship_phone", "created_at")]
    tickets = {r["source_ticket_id"]: r for r in q(iapp, "SELECT * FROM support_tickets")}
    for s in shop.execute("SELECT * FROM tickets"):
        r = tickets[s["id"]]
        assert (r["external_user_id"], r["subject"], r["message"], r["created_at"]) == \
               (s["user_id"], s["subject"], s["message"], s["created_at"])
    mkt = {r["row_number"]: r for r in q(iapp, "SELECT * FROM legacy_marketing_list")}
    for s in shop.execute("SELECT rowid AS n, * FROM marketing_list"):
        r = mkt[s["n"]]
        assert (r["email"], r["name"], r["phone"], r["segment"]) == (s["email"], s["name"], s["phone"], s["segment"])
        assert r["match_method"] == "email" and r["user_id"] is not None


def test_json_layers_kept_field_for_field(iapp):
    events = {(r["source_code"], r["position"]): r for r in q(iapp, "SELECT * FROM legacy_analytics_events")}
    for f in sorted(glob.glob(os.path.join(DATASET, "data", "analytics", "*.json"))):
        code = "analytics_" + os.path.basename(f)[7:-5]
        for i, e in enumerate(json.load(open(f, encoding="utf-8"))):
            r = events[(code, i)]
            assert {k: r[k if k != "user" else "external_user_id"] for k in e} == e
    export = {r["source_order_id"]: r for r in q(iapp, "SELECT * FROM legacy_orders WHERE source_code = ?",
                                                ("orders_export_2026-11",))}
    for e in json.load(open(os.path.join(DATASET, "data", "exports", "orders_export_2026-11.json"), encoding="utf-8")):
        r = export[e["order_id"]]
        assert {k: (r["source_order_id"] if k == "order_id" else r["external_user_id"] if k == "user_id" else r[k])
                for k in e} == e
    cache = {r["external_user_id"]: r for r in q(iapp, "SELECT * FROM legacy_session_cache")}
    for k, v in json.load(open(os.path.join(DATASET, "data", "cache", "session_cache.json"), encoding="utf-8")).items():
        r = cache[k]
        assert {"name": r["name"], "email": r["email"], "cart": json.loads(r["cart"])} == v
    backup = {r["external_user_id"]: r for r in q(iapp, "SELECT * FROM legacy_user_records")}
    for u in json.load(open(os.path.join(DATASET, "data", "backups", "users_backup_2026-10-31.json"), encoding="utf-8")):
        r = backup[u["id"]]
        assert {k: (r["external_user_id"] if k == "id" else r[k]) for k in u} == u


def test_logs_kept_line_for_line_with_parsed_fields(iapp):
    for name in ("app.log", "access.log"):
        lines = open(os.path.join(DATASET, "logs", name), encoding="utf-8").read().splitlines()
        stored = q(iapp, "SELECT * FROM legacy_log_entries WHERE source_code = ? ORDER BY line_number", (name,))
        assert [s["raw_line"] for s in stored] == lines
        assert all(json.loads(s["fields"]) for s in stored)
    app_rows = q(iapp, "SELECT event, fields FROM legacy_log_entries WHERE source_code = 'app.log'")
    keys = {r["event"]: set(json.loads(r["fields"])) for r in app_rows}
    assert keys["order_created"] == {"order", "user", "name", "phone", "total", "address"}
    assert keys["ticket_opened"] == {"ticket", "user", "email", "msg"}
    assert keys["login_failed"] == {"user", "ip", "phone"}
    first = json.loads(next(r["fields"] for r in app_rows if r["event"] == "order_created"))
    assert first["name"] == "Meera Singh" and first["address"] == "3, 4th Cross, Hubballi"


# --- identity, mirrors, idempotency ------------------------------------------------------

def test_same_person_linked_across_formats_and_files(iapp):
    uid = uid_of(iapp, "user_402")
    phones = {r["ship_phone"] for r in q(iapp, "SELECT ship_phone FROM legacy_orders WHERE user_id = ?", (uid,))}
    assert {"099999-12402", "+91-9999912402", "+91 99999 12402"} <= phones
    assert {r["ship_phone_normalised"] for r in q(iapp, "SELECT ship_phone_normalised FROM legacy_orders"
                                                       " WHERE user_id = ?", (uid,))} == {"9999912402"}
    counts = {
        "orders": "SELECT COUNT(*) AS n FROM legacy_orders WHERE user_id = ? AND source_code = 'shop_db.orders'",
        "export": "SELECT COUNT(*) AS n FROM legacy_orders WHERE user_id = ? AND source_code != 'shop_db.orders'",
        "tickets": "SELECT COUNT(*) AS n FROM support_tickets WHERE user_id = ?",
        "marketing": "SELECT COUNT(*) AS n FROM legacy_marketing_list WHERE user_id = ?",
        "cache": "SELECT COUNT(*) AS n FROM legacy_session_cache WHERE user_id = ?",
        "backup": "SELECT COUNT(*) AS n FROM legacy_user_records WHERE user_id = ?",
        "app_log": "SELECT COUNT(*) AS n FROM legacy_log_entries WHERE user_id = ? AND source_code = 'app.log'",
        "access_log": "SELECT COUNT(*) AS n FROM legacy_log_entries WHERE user_id = ? AND source_code = 'access.log'",
    }
    got = {k: q(iapp, sql, (uid,))[0]["n"] for k, sql in counts.items()}
    assert got == {"orders": 5, "export": 5, "tickets": 2, "marketing": 1, "cache": 1, "backup": 1,
                   "app_log": 8, "access_log": 1}


def test_real_access_and_sign_in_events_are_mirrored(iapp):
    audit = q(iapp, "SELECT * FROM audit_logs WHERE action = 'auth.login_failed' AND details LIKE '%ps6%'")
    assert len(audit) == 61 and all(a["ip_address"].startswith("10.") for a in audit)
    assert all("99999" not in (a["details"] or "") for a in audit)  # phone stays in the log table only
    access = q(iapp, "SELECT * FROM data_access_records WHERE service_code = 'legacy_staff_console'")
    assert len(access) == 300 * 5
    assert {a["data_category"] for a in access} == {"name", "email", "phone", "date_of_birth", "address"}
    assert {a["reason"].split()[0] for a in access} == {"staff_1", "staff_2", "staff_3", "staff_4"}


def test_import_is_idempotent(iapp):
    from database.dataset_import import import_dataset
    from database.db import connect
    before = {t: q(iapp, f"SELECT COUNT(*) AS n FROM {t}")[0]["n"] for t in (
        "users", "legacy_orders", "support_tickets", "legacy_marketing_list", "legacy_analytics_events",
        "legacy_session_cache", "legacy_user_records", "legacy_log_entries", "audit_logs", "data_access_records")}
    conn = connect(iapp.config["DATABASE"])
    report = import_dataset(conn, DATASET)
    conn.close()
    assert report["customers_created"] == 0 and report["warnings"] == []
    after = {t: q(iapp, f"SELECT COUNT(*) AS n FROM {t}")[0]["n"] for t in before}
    assert after == before


# --- privacy behaviour --------------------------------------------------------------------

def test_marketing_list_is_not_treated_as_consent(iapp):
    with iapp.app_context():
        from modules.consent import is_permitted
        listed = q(iapp, "SELECT user_id FROM legacy_marketing_list")
        assert not q(iapp, "SELECT 1 FROM consent_records WHERE user_id IN (SELECT user_id FROM legacy_marketing_list)")
        assert not any(is_permitted(r["user_id"], "promotional_communication") for r in listed)


def test_minors_cannot_have_optional_processing(iapp):
    with iapp.app_context():
        from modules.consent import age_on, is_minor
        shop = _shop()
        minors = [r["id"] for r in shop.execute("SELECT id, dob FROM users") if age_on(r["dob"]) < 18]
        assert minors  # the dataset contains under-18s
        assert all(is_minor(uid_of(iapp, m)) for m in minors)
        assert not is_minor(uid_of(iapp, "user_402"))  # born 1998
    from database.dataset_import import set_password
    from database.db import connect
    conn = connect(iapp.config["DATABASE"])
    conn.row_factory = sqlite3.Row
    set_password(conn, minors[0], "Minor12345")
    set_password(conn, "user_402", "Ananya12345")
    conn.close()
    email = q(iapp, "SELECT email FROM users WHERE id = ?", (uid_of(iapp, minors[0]),))[0]["email"]
    kid = ApiClient(iapp)
    data(kid.post("/api/auth/login", {"email": email, "password": "Minor12345"}))
    r = kid.post("/api/consent/promotional_communication/grant")
    assert r.status_code == 409 and r.get_json()["error"]["code"] == "minor_restricted"
    prefs = {p["code"]: p for p in data(kid.get("/api/consent"))}
    assert prefs["usage_analytics"]["status"] == "restricted_minor" and not prefs["usage_analytics"]["permitted"]
    assert prefs["grocery_delivery"]["permitted"]  # essential processing unaffected
    adult = ApiClient(iapp)
    data(adult.post("/api/auth/login", {"email": "ananya.kulkarni402@example.com", "password": "Ananya12345"}))
    assert data(adult.post("/api/consent/promotional_communication/grant"))["permitted"]


def test_imported_customer_needs_a_password_to_sign_in(iapp):
    c = ApiClient(iapp)
    r = c.post("/api/auth/login", {"email": "ananya.kulkarni402@example.com", "password": "anything123"})
    assert r.status_code == 401
    assert q(iapp, "SELECT credentials FROM external_identities WHERE external_id = 'user_402'")[0]["credentials"] \
        == "not_set"


# --- footprint & UI --------------------------------------------------------------------------

def test_user_402_footprint_covers_every_imported_location(iapp):
    from database.dataset_import import set_password
    from database.db import connect
    conn = connect(iapp.config["DATABASE"])
    set_password(conn, "user_402", "Ananya12345")
    conn.close()
    c = ApiClient(iapp)
    data(c.post("/api/auth/login", {"email": "ananya.kulkarni402@example.com", "password": "Ananya12345"}))
    fp = data(c.get("/api/privacy/footprint"))
    nodes = {n["id"]: n for n in fp["graph"]["nodes"]}
    for loc in ("users", "customer_profiles", "addresses", "legacy_orders", "legacy_orders_export", "support_desk",
                "legacy_marketing_list", "legacy_app_log", "legacy_session_cache", "legacy_users_backup",
                "audit_logs", "legacy_staff_console"):
        assert loc in nodes, loc
    assert "legacy_analytics" not in nodes  # user_402 has no analytics events in the dataset
    entries = {(e["location"], e["category"]): e for n in nodes.values() for e in n.get("entries", [])}
    assert entries[("legacy_orders", "purchase_history")]["records"] == 5
    assert entries[("legacy_orders", "purchase_history")]["active_records"] == 2  # two 'shipped'
    assert entries[("support_desk", "health_information")]["records"] == 1  # "my son is unwell"
    assert entries[("support_desk", "email")]["records"] == 1
    assert entries[("customer_profiles", "date_of_birth")]["records"] == 1
    assert entries[("audit_logs", "device_data")]["records"] >= 1  # mirrored failed sign-in
    # Held without consent -> restricted, not erased.
    assert nodes["legacy_marketing_list"]["status"] == "restricted"
    assert entries[("legacy_marketing_list", "email")]["consent_status"] == "not_granted"
    staff = nodes["legacy_staff_console"]
    assert sum(a["n"] for a in staff["access"]) == 5
    assert fp["summary"]["imported_locations"] >= 7
    assert ("users", "legacy_staff_console", "phone") in {(e["source"], e["target"], e["category"])
                                                         for e in fp["graph"]["edges"]}
    page = c.get("/customer/orders").data.decode()
    assert "Imported order history" in page and "Yoga mat" in page
    profile = c.get("/customer/profile").data.decode()
    assert "1998-06-14" in profile and "my son is unwell" in profile and "user_402" in profile


def test_admin_finds_imported_customer_without_raw_values(iapp):
    admin = ApiClient(iapp)
    admin.login("admin@privcart.local")
    fp = data(admin.get("/api/admin/footprint?customer=user_402"))
    assert fp["customer"]["source_ref"] == "user_402"
    blob = json.dumps(fp)
    for secret in ("Ananya", "ananya.kulkarni402", "9999912402", "99999 12402", "12, 4th Cross", "1998-06-14",
                   "unwell"):
        assert secret not in blob, secret
    users = data(admin.get("/api/admin/users?q=user_402"))
    assert len(users) == 1 and users[0]["external_id"] == "user_402"
    summary = data(admin.get("/api/admin/footprint"))
    assert len(summary["dataset_sources"]) == 20
    locs = {loc["code"]: loc for loc in summary["locations"]}
    assert locs["legacy_orders"]["records"] == 1037 and locs["legacy_app_log"]["records"] == 1289
    assert locs["legacy_staff_console"]["access_total"] == 1500
    for url in ("/admin/footprint", "/admin/footprint?customer=user_402", "/admin/consent?customer=user_402",
                "/admin/users?q=user_402"):
        assert admin.get(url).status_code == 200, url
    assert "Imported data sources" in admin.get("/admin/footprint").data.decode()
