"""Unified Admin/Security dashboard (Phase 11).

Aggregates the existing modules; nothing here computes its own version of a
figure another module already owns. Every number comes from the database.
"""
from database.db import query_all, query_one
from modules import blast_radius, breach, certificates, consent, erasure, footprint, retention


def _n(sql, params=()):
    row = query_one(sql, params)
    return (row[0] or 0) if row else 0


def system_overview():
    users = {r["role"]: r["n"] for r in query_all(
        "SELECT role, COUNT(*) AS n FROM users WHERE is_active = 1 GROUP BY role")}
    orders = {r["status"]: r["n"] for r in query_all("SELECT status, COUNT(*) AS n FROM orders GROUP BY status")}
    active = ("placed", "accepted", "preparing", "ready_for_pickup", "picked_up", "out_for_delivery")
    return {
        "active_users_15m": _n("SELECT COUNT(DISTINCT user_id) FROM security_request_log WHERE is_simulated = 0"
                               " AND user_id IS NOT NULL AND created_at >= datetime('now', '-15 minutes')"),
        "active_users_24h": _n("SELECT COUNT(DISTINCT user_id) FROM security_request_log WHERE is_simulated = 0"
                               " AND user_id IS NOT NULL AND created_at >= datetime('now', '-1 day')"),
        "customers": users.get("customer", 0), "businesses": users.get("business", 0),
        "delivery_partners": users.get("delivery", 0), "admins": users.get("admin", 0),
        "inactive_accounts": _n("SELECT COUNT(*) FROM users WHERE is_active = 0"),
        "orders_total": sum(orders.values()), "orders_active": sum(orders.get(s, 0) for s in active),
        "orders_delivered": orders.get("delivered", 0), "orders_by_status": orders,
        "orders_today": _n("SELECT COUNT(*) FROM orders WHERE date(created_at) = date('now')"),
        "deliveries_unassigned": _n("SELECT COUNT(*) FROM deliveries WHERE status = 'unassigned'"),
        "partners_online": _n("SELECT COUNT(*) FROM delivery_partners dp JOIN users u ON u.id = dp.user_id"
                              " WHERE dp.is_available = 1 AND u.is_active = 1"),
        "products": _n("SELECT COUNT(*) FROM products"),
        "requests_24h": _n("SELECT COUNT(*) FROM security_request_log WHERE is_simulated = 0"
                           " AND created_at >= datetime('now', '-1 day')"),
        "audit_events_24h": _n("SELECT COUNT(*) FROM audit_logs WHERE created_at >= datetime('now', '-1 day')"),
        "imported_records": _n("SELECT COALESCE(SUM(record_count), 0) FROM dataset_sources"),
    }


def erasure_overview():
    rows = {r["status"]: r["n"] for r in query_all("SELECT status, COUNT(*) AS n FROM erasure_requests GROUP BY status")}
    return {**{s: rows.get(s, 0) for s in erasure.STATUS_LABELS},
            "awaiting_third_party": _n("SELECT COUNT(*) FROM erasure_requests WHERE engine_status = 'awaiting_third_party'"),
            "failed_tasks": _n("SELECT COUNT(*) FROM erasure_tasks WHERE status = 'failed'"),
            "certificates": _n("SELECT COUNT(*) FROM erasure_certificates"),
            "latest_certificates": certificates.list_certificates(5)}


def retention_overview():
    policies = retention.list_policies()
    expiries = [p["next_expiry"] for p in policies if p["next_expiry"] and p["is_active"]]
    runs = retention.recent_runs(1)
    return {"policies": len(policies), "active": sum(1 for p in policies if p["is_active"]),
            "eligible_now": sum(p["eligible_now"] for p in policies if p["is_active"]),
            "next_expiry": min(expiries) if expiries else None, "last_run": runs[0] if runs else None,
            "policy_rows": policies}


def blast_overview(limit=5):
    out = []
    for inc in breach.list_incidents(limit=limit):
        s = blast_radius.compute(inc["incident_ref"])["summary"]
        out.append({"incident_ref": inc["incident_ref"], "title": inc["title"], "severity": inc["severity"],
                    "status": inc["status"], "is_simulated": inc["is_simulated"], "opened_at": inc["opened_at"],
                    "affected_customers": s["affected_customers"], "attempted_customers": s["attempted_customers"],
                    "exposed_fields": s["exposed_fields"], "services": s["services"],
                    "storage_locations": s["storage_locations"]})
    return out


def audit_overview():
    return {"consent_chain": consent.verify_chain(), "security_chain": breach.verify_security_chain(),
            "audit_events": _n("SELECT COUNT(*) FROM audit_logs"),
            "denied_24h": _n("SELECT COUNT(*) FROM audit_logs WHERE outcome != 'success'"
                             " AND created_at >= datetime('now', '-1 day')")}


def dashboard():
    fp = footprint.platform_summary()
    return {
        "system": system_overview(),
        "consent": consent.monitoring_summary(),
        "footprint": {"storage_locations": fp["storage_locations"], "locations_with_data": fp["locations_with_data"],
                      "services": fp["services"], "records": fp["records"], "categories": len(fp["categories"]),
                      "access_relationships": len(fp["relationships"]),
                      "denied_access": sum(r["denied"] or 0 for r in fp["relationships"])},
        "erasure": erasure_overview(),
        "retention": retention_overview(),
        "breach": breach.stats(),
        "blast": blast_overview(),
        "audit": audit_overview(),
    }
