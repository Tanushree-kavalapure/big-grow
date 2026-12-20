"""Phase 8: configurable retention policies, expiry dates and scheduled checks."""
import os
import shutil

import pytest

from conftest import data

DATASET = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "datasets")


def one(app, sql, params=()):
    with app.app_context():
        from database.db import query_value
        return query_value(sql, params)


def policies(admin):
    return {p["code"]: p for p in data(admin.get("/api/admin/retention/policies"))}


def test_policies_are_seeded_and_report_expiry(admin):
    p = policies(admin)
    assert {"expired_cache", "analytics_events", "notifications", "audit_device_data", "order_delivery_snapshots",
            "processor_shares", "legacy_app_log", "legacy_analytics", "legacy_session_cache", "legacy_users_backup",
            "legacy_orders_export"} == set(p)
    for policy in p.values():
        assert {"retention_days", "eligible_now", "in_scope", "next_expiry", "basis", "action"} <= set(policy)
    assert p["order_delivery_snapshots"]["retention_days"] == 2555 and p["order_delivery_snapshots"]["eligible_now"] == 0


def test_policy_configuration_is_validated_and_audited(admin, app):
    r = admin.patch("/api/admin/retention/policies/notifications", {"retention_days": 0})
    assert data(r)["retention_days"] == 0 and data(r)["eligible_now"] >= 0
    bad = admin.patch("/api/admin/retention/policies/order_delivery_snapshots", {"retention_days": 30})
    assert bad.status_code == 422  # tax records must be kept 7 years
    assert data(admin.patch("/api/admin/retention/policies/notifications", {"is_active": False}))["is_active"] == 0
    assert one(app, "SELECT COUNT(*) FROM audit_logs WHERE action = 'retention.policy_updated'") == 2


def test_dry_run_changes_nothing_and_apply_deletes_eligible(customer, admin, app):
    customer.get("/api/recommendations")  # writes a cache entry
    with app.app_context():  # make it expired
        from database.db import get_db
        db = get_db()
        db.execute("UPDATE cache_entries SET expires_at = datetime('now', '-1 day')")
        db.commit()
    before = one(app, "SELECT COUNT(*) FROM cache_entries")
    assert before >= 1
    dry = data(admin.post("/api/admin/retention/run", {"policy": "expired_cache", "dry_run": True}))[0]
    assert dry["eligible"] == before and dry["affected"] == 0
    assert one(app, "SELECT COUNT(*) FROM cache_entries") == before
    run = data(admin.post("/api/admin/retention/run", {"policy": "expired_cache", "dry_run": False}))[0]
    assert run["affected"] == before and run["status"] == "completed"
    assert one(app, "SELECT COUNT(*) FROM cache_entries") == 0
    runs = data(admin.get("/api/admin/retention/runs"))
    assert runs[0]["policy_code"] == "expired_cache" and runs[0]["triggered_by"].startswith("admin:")


def test_anonymising_policy_keeps_rows(app, admin):
    with app.app_context():
        from database.db import get_db
        db = get_db()
        db.execute("UPDATE audit_logs SET ip_address = '10.0.0.1', created_at = datetime('now', '-400 days')"
                   " WHERE id IN (SELECT id FROM audit_logs LIMIT 3)")
        db.commit()
    total = one(app, "SELECT COUNT(*) FROM audit_logs")
    res = data(admin.post("/api/admin/retention/run", {"policy": "audit_device_data"}))[0]
    assert res["affected"] >= 3
    assert one(app, "SELECT COUNT(*) FROM audit_logs WHERE ip_address = '10.0.0.1'") == 0
    assert one(app, "SELECT COUNT(*) FROM audit_logs") >= total  # rows kept (plus the run's own entry)


def test_scheduled_check_runs_active_policies_only(app, admin):
    data(admin.patch("/api/admin/retention/policies/notifications", {"is_active": False}))
    with app.app_context():
        from modules.retention import run_all
        results = run_all(triggered_by="scheduler")
    codes = {r["policy"] for r in results}
    assert "notifications" not in codes and "expired_cache" in codes
    assert one(app, "SELECT COUNT(*) FROM retention_runs WHERE triggered_by = 'scheduler'") == len(results)


@pytest.mark.skipif(not os.path.exists(os.path.join(DATASET, "shop.db")), reason="no dataset")
def test_retention_on_imported_dataset_records(seeded_template, tmp_path):
    from app import create_app
    from conftest import ApiClient
    from database.dataset_import import import_dataset
    from database.db import connect
    path = tmp_path / "r.db"
    shutil.copy(seeded_template, path)
    conn = connect(str(path))
    import_dataset(conn, DATASET, "test-secret-key")
    conn.close()
    app = create_app("testing", {"DATABASE": str(path), "AUTO_SEED_DEMO": False})
    admin = ApiClient(app)
    admin.login("admin@privcart.local")
    p = policies(admin)
    # The users backup (2026-10-31) is past its 30-day period; the November export is not yet.
    assert p["legacy_users_backup"]["eligible_now"] == 500
    assert p["legacy_orders_export"]["eligible_now"] == 0 and p["legacy_orders_export"]["next_expiry"]
    old_lines = p["legacy_app_log"]["eligible_now"]
    assert old_lines > 0
    res = {r["policy"]: r for r in data(admin.post("/api/admin/retention/run", {"dry_run": False}))}
    assert res["legacy_users_backup"]["affected"] == 500
    assert one(app, "SELECT COUNT(*) FROM legacy_user_records") == 0
    assert res["legacy_app_log"]["affected"] == old_lines
    assert one(app, "SELECT COUNT(*) FROM legacy_log_entries WHERE source_code = 'app.log'") == 1289  # kept
    redacted = one(app, "SELECT raw_line FROM legacy_log_entries WHERE source_code = 'app.log'"
                        " AND pii_categories = '[]' AND event = 'order_created' LIMIT 1")
    assert "name=[erased]" in redacted and "phone=[erased]" in redacted
    assert one(app, "SELECT COUNT(*) FROM legacy_orders WHERE source_code != 'shop_db.orders'") == 1037  # not due
