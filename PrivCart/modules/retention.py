"""Data retention policies (Phase 8).

Each policy names a storage location, a period in days counted from a basis
date, and an action (delete or anonymise). Periods and on/off switches are
stored in `retention_policies` and editable by admins; the SQL that finds
eligible rows lives here. Every run (scheduled, admin or CLI) is recorded in
`retention_runs` and the audit log with counts only.

Expiry date of a row = basis date + retention_days. A row is eligible once
that date has passed.
"""
import json

from flask import current_app

from database.db import get_db, query_all, query_one
from modules.api import ApiError, NotFound, Validator
from modules.audit import log_event
from modules.erasure import ERASED
from modules.identifiers import utc_now

# code -> definition. `basis_sql` is the per-row date expression; `where` limits candidates.
POLICIES = {
    "expired_cache": dict(
        location="recommendation_cache", title="Expired recommendation cache", action="delete", days=0,
        basis="cache expiry time", table="cache_entries", basis_sql="expires_at", where="1=1",
        description="Cached suggestions are removed once they expire."),
    "analytics_events": dict(
        location="analytics_store", title="Browsing analytics", action="delete", days=395,
        basis="event time", table="analytics_events", basis_sql="created_at", where="1=1",
        description="Customer-linked browsing events are deleted after 13 months."),
    "notifications": dict(
        location="notification_store", title="Inbox messages", action="delete", days=365,
        basis="message time", table="notifications", basis_sql="created_at", where="1=1",
        description="Order updates and promotions are deleted after 12 months."),
    "audit_device_data": dict(
        location="audit_logs", title="IP and browser in audit logs", action="anonymise", days=365,
        basis="event time", table="audit_logs", basis_sql="created_at",
        where="(ip_address IS NOT NULL OR user_agent IS NOT NULL)",
        description="Audit events are kept but lose IP and browser details after 12 months."),
    "order_delivery_snapshots": dict(
        location="orders", title="Delivery details on old orders", action="anonymise", days=2555,
        basis="order date", table="orders", basis_sql="created_at",
        where=f"status IN ('delivered','rejected','cancelled') AND delivery_name != '{ERASED}'",
        description="Invoices are kept 7 years for tax; after that the delivery name, phone and address are removed."),
    "processor_shares": dict(
        location="maproute", title="Closed third-party shares", action="delete", days=30,
        basis="share closed", table="third_party_shares", basis_sql="updated_at",
        where="status IN ('completed','revoked')",
        description="Records of closed shares with external processors are removed after 30 days."),
    "legacy_app_log": dict(
        location="legacy_app_log", title="Imported application log", action="anonymise", days=90,
        basis="log line time", table="legacy_log_entries", basis_sql="logged_at",
        where="source_code = 'app.log' AND pii_categories != '[]'",
        description="Names, phones, emails, addresses, message text and IPs are removed from log lines after 90 days."),
    "legacy_analytics": dict(
        location="legacy_analytics", title="Imported analytics files", action="delete", days=395,
        basis="event time", table="legacy_analytics_events", basis_sql="replace(ts, 'T', ' ')", where="1=1",
        description="Imported analytics events are deleted 13 months after they were recorded."),
    "legacy_session_cache": dict(
        location="legacy_session_cache", title="Imported session cache", action="delete", days=30,
        basis="import date", table="legacy_session_cache",
        basis_sql="(SELECT imported_at FROM dataset_sources s WHERE s.source_code = legacy_session_cache.source_code)",
        where="1=1", description="Imported session cache entries are deleted 30 days after import."),
    "legacy_users_backup": dict(
        location="legacy_users_backup", title="Imported users backup", action="delete", days=30,
        basis="backup date", table="legacy_user_records", basis_sql="date(substr(source_code, -10))", where="1=1",
        description="Backup copies of customer records are deleted 30 days after the backup was taken."),
    "legacy_orders_export": dict(
        location="legacy_orders_export", title="Imported orders export", action="delete", days=30,
        basis="end of export month", table="legacy_orders",
        basis_sql="date(substr(source_code, -7) || '-01', '+1 month')", where="source_code != 'shop_db.orders'",
        description="Exported order copies are deleted 30 days after the month they cover."),
}

ANONYMISE_SQL = {
    "audit_logs": "UPDATE audit_logs SET ip_address = NULL, user_agent = NULL WHERE id IN ({ids})",
    "orders": (f"UPDATE orders SET delivery_name = '{ERASED}', delivery_phone = '{ERASED}', "
               f"delivery_line1 = '{ERASED}', delivery_line2 = NULL, delivery_city = '{ERASED}', "
               f"delivery_postal = '{ERASED}', delivery_instructions = NULL, customer_notes = NULL WHERE id IN ({{ids}})"),
}


def ensure_policies(conn):
    for code, p in POLICIES.items():
        conn.execute(
            """INSERT INTO retention_policies (code, location_code, title, description, action, retention_days, basis)
               VALUES (?,?,?,?,?,?,?)
               ON CONFLICT(code) DO UPDATE SET location_code = excluded.location_code, title = excluded.title,
                   description = excluded.description, action = excluded.action, basis = excluded.basis""",
            (code, p["location"], p["title"], p["description"], p["action"], p["days"], p["basis"]))
    conn.commit()


def _eligible_sql(p, days):
    return (f"SELECT id FROM {p['table']} WHERE {p['where']} AND {p['basis_sql']} IS NOT NULL"
            f" AND datetime({p['basis_sql']}, '+{int(days)} days') <= datetime('now')")


def policy_status(row):
    p = POLICIES[row["code"]]
    days = row["retention_days"]
    db = get_db()
    eligible = db.execute(f"SELECT COUNT(*) FROM ({_eligible_sql(p, days)})").fetchone()[0]
    total = db.execute(f"SELECT COUNT(*) FROM {p['table']} WHERE {p['where']}").fetchone()[0]
    nxt = db.execute(f"SELECT MIN(datetime({p['basis_sql']}, '+{int(days)} days')) FROM {p['table']}"
                     f" WHERE {p['where']} AND datetime({p['basis_sql']}, '+{int(days)} days') > datetime('now')"
                     ).fetchone()[0]
    d = dict(row)
    d.update(table=p["table"], in_scope=total, eligible_now=eligible, next_expiry=nxt)
    last = query_one("SELECT * FROM retention_runs WHERE policy_code = ? ORDER BY id DESC LIMIT 1", (row["code"],))
    d["last_run"] = dict(last) if last else None
    return d


def list_policies():
    return [policy_status(r) for r in query_all("SELECT * FROM retention_policies ORDER BY id")]


def get_policy(code):
    row = query_one("SELECT * FROM retention_policies WHERE code = ?", (code,))
    if row is None or code not in POLICIES:
        raise NotFound("Retention policy not found.")
    return row


def update_policy(code, data, actor):
    row = get_policy(code)
    v = Validator(data)
    if "retention_days" in data:
        v.integer("retention_days", min_value=0, max_value=36500, label="Retention period")
    if "is_active" in data:
        v.boolean("is_active")
    clean = v.validate()
    if code == "order_delivery_snapshots" and clean.get("retention_days") is not None \
            and clean["retention_days"] < 2555:
        raise ApiError("Please correct the highlighted fields.", 422, "validation_error",
                       {"retention_days": "Tax records must be kept at least 7 years (2555 days)."})
    db = get_db()
    days = clean.get("retention_days", row["retention_days"])
    active = row["is_active"] if clean.get("is_active") is None else (1 if clean["is_active"] else 0)
    db.execute("UPDATE retention_policies SET retention_days = ?, is_active = ?, updated_at = ?, updated_by = ?"
               " WHERE code = ?", (days, active, utc_now(), actor["id"] if actor else None, code))
    log_event("retention.policy_updated", "retention_policy", code,
              {"retention_days": {"from": row["retention_days"], "to": days}, "active": bool(active)},
              actor=actor, commit=False)
    db.commit()
    return policy_status(get_policy(code))


def run_policy(code, dry_run=False, triggered_by="scheduler", actor=None):
    row = get_policy(code)
    p = POLICIES[code]
    db = get_db()
    ids = [r[0] for r in db.execute(_eligible_sql(p, row["retention_days"])).fetchall()]
    affected, status, error = 0, "completed", None
    if ids and not dry_run:
        try:
            db.execute("SAVEPOINT retention")
            for i in range(0, len(ids), 500):
                chunk = ",".join(str(int(x)) for x in ids[i:i + 500])
                if p["action"] == "delete":
                    if p["table"] == "legacy_log_entries":
                        raise ApiError("Log lines are anonymised, not deleted.")
                    db.execute(f"DELETE FROM {p['table']} WHERE id IN ({chunk})")
                elif p["table"] == "legacy_log_entries":
                    _anonymise_log_lines(db, chunk)
                else:
                    db.execute(ANONYMISE_SQL[p["table"]].format(ids=chunk))
            affected = len(ids)
            db.execute("RELEASE retention")
        except Exception as exc:
            db.execute("ROLLBACK TO retention")
            db.execute("RELEASE retention")
            status, error, affected = "failed", type(exc).__name__, 0
            current_app.logger.warning("Retention policy %s failed: %s", code, type(exc).__name__)
    db.execute("INSERT INTO retention_runs (policy_code, dry_run, eligible, affected, status, error, triggered_by)"
               " VALUES (?,?,?,?,?,?,?)", (code, 1 if dry_run else 0, len(ids), affected, status, error, triggered_by))
    if not dry_run:
        db.execute("UPDATE retention_policies SET last_run_at = ? WHERE code = ?", (utc_now(), code))
        log_event("retention.applied", "retention_policy", code,
                  {"eligible": len(ids), "affected": affected, "action": p["action"], "status": status,
                   "triggered_by": triggered_by}, actor=actor, outcome="success" if status == "completed" else "failure",
                  commit=False)
    db.commit()
    return {"policy": code, "dry_run": dry_run, "eligible": len(ids), "affected": affected, "status": status,
            "error": error}


def _anonymise_log_lines(db, chunk):
    from modules.erasure_engine import redact_log_entry
    for r in db.execute(f"SELECT id, fields, raw_line FROM legacy_log_entries WHERE id IN ({chunk})").fetchall():
        fields, raw = redact_log_entry(json.loads(r["fields"]), r["raw_line"])
        db.execute("UPDATE legacy_log_entries SET fields = ?, raw_line = ?, pii_categories = '[]' WHERE id = ?",
                   (json.dumps(fields), raw, r["id"]))


def run_all(dry_run=False, triggered_by="scheduler", actor=None):
    return [run_policy(r["code"], dry_run, triggered_by, actor)
            for r in query_all("SELECT code FROM retention_policies WHERE is_active = 1 ORDER BY id")
            if r["code"] in POLICIES]


def recent_runs(limit=50):
    return [dict(r) for r in query_all("SELECT * FROM retention_runs ORDER BY id DESC LIMIT ?", (limit,))]
