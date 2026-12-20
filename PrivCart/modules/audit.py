"""Structured audit logging foundation.

Each entry records who did what to which entity, and the outcome. ``details``
is JSON; callers must pass identifiers and categorical facts, never raw
personal data (no names, addresses, phone numbers or passwords). The Security
Audit Log module in a later branch builds on this table.
"""
import json

from flask import g, has_request_context, request

from database.db import get_db
from modules.identifiers import new_public_id


def mask_email(email):
    """'priya@example.com' -> 'p***@example.com' for failure logs."""
    if not email or "@" not in email:
        return None
    local, domain = email.split("@", 1)
    return f"{local[:1]}***@{domain}"


def log_event(action, entity_type=None, entity_id=None, details=None, outcome="success",
              actor=None, commit=True):
    """Append an audit record. Returns the event_id."""
    if actor is None and has_request_context():
        actor = getattr(g, "user", None)
    actor_id = actor["id"] if actor else None
    actor_role = actor["role"] if actor else None
    ip = ua = None
    if has_request_context():
        ip = request.remote_addr  # proxy headers are applied (or stripped) by modules/external_access.py
        ua = (request.user_agent.string or "")[:255]
    event_id = new_public_id()
    db = get_db()
    db.execute(
        "INSERT INTO audit_logs (event_id, actor_user_id, actor_role, action, entity_type, entity_id, outcome,"
        " details, ip_address, user_agent) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (event_id, actor_id, actor_role, action, entity_type,
         None if entity_id is None else str(entity_id), outcome,
         json.dumps(details, default=str) if details else None, ip, ua),
    )
    if commit:
        db.commit()
    return event_id


def recent_events(limit=50, action_prefix=None):
    sql = (
        "SELECT a.*, u.email AS actor_email, u.role AS actor_user_role, cp.customer_code AS actor_customer_ref"
        " FROM audit_logs a LEFT JOIN users u ON u.id = a.actor_user_id"
        " LEFT JOIN customer_profiles cp ON cp.user_id = a.actor_user_id"
    )
    params = []
    if action_prefix:
        sql += " WHERE a.action LIKE ?"
        params.append(action_prefix + "%")
    sql += " ORDER BY a.id DESC LIMIT ?"
    params.append(limit)
    rows = get_db().execute(sql, params).fetchall()
    events = []
    for r in rows:
        e = dict(r)
        e["details"] = json.loads(e["details"]) if e["details"] else {}
        # Staff are shown by email; customers only by their internal reference.
        if e.pop("actor_user_role", None) not in ("admin", "business", "delivery"):
            e["actor_email"] = e.get("actor_customer_ref")
        events.append(e)
    return events


# ---------------------------------------------------------------------------
# Unified audit search (Phase 11): general, security, consent and erasure trails
# ---------------------------------------------------------------------------

AUDIT_SOURCES = {
    "audit": ("General audit log", """
        SELECT 'audit' AS source, a.id, a.created_at, a.action AS event, a.entity_type, a.entity_id AS entity_ref,
               a.outcome, a.actor_role, a.actor_user_id, a.details, NULL AS hash, 0 AS is_simulated
        FROM audit_logs a"""),
    "security": ("Security audit log (hash-chained)", """
        SELECT 'security' AS source, s.id, s.created_at, s.event_type AS event, s.entity_type, s.entity_ref,
               'success' AS outcome, s.actor_role, s.actor_user_id, s.details, s.hash, s.is_simulated
        FROM security_audit_log s"""),
    "consent": ("Consent audit log (hash-chained)", """
        SELECT 'consent' AS source, c.id, c.created_at, 'consent.' || c.action AS event, 'consent' AS entity_type,
               c.purpose_code AS entity_ref, 'success' AS outcome, c.actor_role, c.actor_user_id,
               json_object('from', c.previous_status, 'to', c.new_status, 'version', c.policy_version,
                           'subject', c.subject_ref) AS details, c.hash, 0 AS is_simulated
        FROM consent_audit_logs c"""),
    "erasure": ("Erasure request history", """
        SELECT 'erasure' AS source, e.id, e.created_at, 'erasure.' || e.to_status AS event,
               'erasure_request' AS entity_type, r.request_ref AS entity_ref, 'success' AS outcome, e.actor_role,
               e.actor_user_id, json_object('note', e.note) AS details, NULL AS hash, 0 AS is_simulated
        FROM erasure_request_events e JOIN erasure_requests r ON r.id = e.request_id"""),
}


def search_audit(sources=None, q=None, actor_role=None, outcome=None, date_from=None, date_to=None,
                 simulated=None, limit=100, offset=0):
    """Search across trails. Actors appear as staff email or customer reference, never customer contact data."""
    chosen = [s for s in (sources or AUDIT_SOURCES) if s in AUDIT_SOURCES]
    union = " UNION ALL ".join(AUDIT_SOURCES[s][1] for s in chosen)
    where, params = [], []
    if q:
        where.append("(event LIKE ? OR entity_ref LIKE ? OR details LIKE ? OR entity_type LIKE ?)")
        params += [f"%{q}%"] * 4
    if actor_role:
        where.append("actor_role = ?")
        params.append(actor_role)
    if outcome:
        where.append("outcome = ?")
        params.append(outcome)
    if date_from:
        where.append("created_at >= ?")
        params.append(date_from)
    if date_to:
        where.append("created_at < date(?, '+1 day')")
        params.append(date_to)
    if simulated is not None:
        where.append("is_simulated = ?")
        params.append(1 if simulated else 0)
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    db = get_db()
    total = db.execute(f"SELECT COUNT(*) FROM ({union}){clause}", params).fetchone()[0]
    rows = db.execute(
        f"""SELECT t.*, u.email AS actor_email, u.role AS user_role, cp.customer_code AS actor_customer_ref
            FROM (SELECT * FROM ({union}){clause}) t
            LEFT JOIN users u ON u.id = t.actor_user_id
            LEFT JOIN customer_profiles cp ON cp.user_id = t.actor_user_id
            ORDER BY t.created_at DESC, t.id DESC LIMIT ? OFFSET ?""", (*params, int(limit), int(offset))).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["details"] = json.loads(d["details"]) if d["details"] else {}
        except (TypeError, ValueError):
            d["details"] = {"raw": d["details"]}
        # Staff are named; customers appear only by internal reference.
        d["actor"] = (d["actor_email"] if d["user_role"] in ("admin", "business", "delivery")
                      else d["actor_customer_ref"] or (d["actor_role"] or "system"))
        for k in ("actor_email", "actor_user_id", "actor_customer_ref", "user_role"):
            d.pop(k, None)
        out.append(d)
    return {"total": total, "rows": out, "sources": {k: v[0] for k, v in AUDIT_SOURCES.items()}}
