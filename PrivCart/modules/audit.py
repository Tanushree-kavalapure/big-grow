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
        ip = request.headers.get("X-Forwarded-For", request.remote_addr)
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
        "SELECT a.*, u.email AS actor_email, u.full_name AS actor_name FROM audit_logs a"
        " LEFT JOIN users u ON u.id = a.actor_user_id"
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
        events.append(e)
    return events
