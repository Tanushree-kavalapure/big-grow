"""Erasure requests ("Delete My Data") and the hand-off to the erasure engine.

This module owns the *request workflow*: what will happen to each piece of
the customer's data (the plan), re-authentication, one active request per
customer, a unique request ID and a status history.

It does NOT delete anything. Executing the plan is the job of the Automated
Erasure Engine (Phases 7-8). Until that engine exists, `ENGINE_AVAILABLE` is
False, requests stay `pending` with engine_status `pending_implementation`,
and the UI says so plainly. The engine will drive requests through
`transition()` (pending -> processing -> completed | failed) and execute the
stored plan, which records every location, its action and its retention rule.

Actions per storage location:
  delete      remove the rows
  anonymise   keep the row (needed for integrity or the law) but replace
              personal fields
  retain      keep unchanged, with the legal reason and retention period
  notify      ask an external processor to delete its copy
"""
import json

from flask import current_app
from werkzeug.security import check_password_hash

from database.db import get_db, query_all, query_one
from modules.api import ApiError, Conflict, NotFound
from modules.audit import log_event
from modules.identifiers import random_code, unique_code, utc_now

ENGINE_AVAILABLE = False
PLAN_VERSION = "1.0"
CONFIRM_TEXT = "DELETE MY DATA"
ACTIVE = ("pending", "processing")
STATUS_LABELS = {"pending": "Pending", "processing": "Processing", "completed": "Completed", "failed": "Failed",
                 "cancelled": "Cancelled"}
TRANSITIONS = {
    "pending": {"processing", "cancelled"},
    "processing": {"completed", "failed"},
    "failed": {"pending"},          # retry
}
MAX_REAUTH_FAILURES = 5             # per 15 minutes

# location -> (action, what happens, legal basis / reason for keeping, retention)
RULES = {
    "users": ("anonymise", "Name, email and phone replaced; the account is closed and kept as an anonymous stub so "
              "retained orders stay consistent.", None, None),
    "customer_profiles": ("anonymise", "Preferred name and date of birth removed; the internal customer ID is kept "
                          "for the audit trail.", None, None),
    "addresses": ("delete", "Saved addresses deleted. Orders keep their own (anonymised) copy.", None, None),
    "shopping_preferences": ("delete", "Saved preferences deleted.", None, None),
    "recommendation_cache": ("delete", "Cached suggestions deleted.", None, None),
    "analytics_store": ("delete", "Browsing events deleted.", None, None),
    "notification_store": ("delete", "Messages in your inbox deleted.", None, None),
    "orders": ("anonymise", "Delivery name, phone, address and notes replaced; items, amounts and dates kept.",
               "Tax and accounting law requires invoices to be kept.", "7 years from the order date"),
    "order_items": ("retain", "Kept unchanged: contains no personal data once the order is anonymised.",
                    "Part of the retained invoice.", "7 years from the order date"),
    "deliveries": ("retain", "Kept unchanged: timestamps and partner only, linked to the anonymised order.",
                   "Part of the retained transaction record.", "7 years with the order"),
    "consent_records": ("retain", "Kept: proof of what you agreed to and when.",
                        "Needed to demonstrate lawful processing (accountability).", "As long as required by law"),
    "audit_logs": ("anonymise", "IP addresses and browser details removed from your audit entries.",
                   "Security events are kept, without personal details.", "12 months"),
    "maproute": ("notify", "The maps provider is asked to delete delivery locations it received.", None, None),
    "mailbridge": ("notify", "The email provider is asked to delete your address from its systems.", None, None),
    # Imported PS6 dataset
    "legacy_orders": ("anonymise", "Shipping address and phone replaced; item, amount, status and date kept.",
                      "Transaction records are kept for tax purposes.", "7 years from the order date"),
    "legacy_orders_export": ("delete", "Exported copy of your orders deleted.", None, None),
    "legacy_users_backup": ("delete", "Your record removed from the backup copy.", None, None),
    "support_desk": ("delete", "Support requests deleted, including any details you typed into them.", None, None),
    "legacy_marketing_list": ("delete", "Removed from the imported marketing list.", None, None),
    "legacy_app_log": ("anonymise", "Names, phones, emails, addresses and message text removed from log lines; "
                       "the events themselves are kept.", "Operational logs kept without personal details.", None),
    "legacy_analytics": ("delete", "Analytics events deleted.", None, None),
    "legacy_session_cache": ("delete", "Session cache entry deleted.", None, None),
}
ACTION_LABELS = {"delete": "Deleted", "anonymise": "Anonymised", "retain": "Kept", "notify": "Processor asked to delete"}


# Plan ---------------------------------------------------------------------------

def build_plan(user):
    """What erasure would do to this customer's data, from their real footprint."""
    from modules.footprint import discover
    from database.reference_data import DATA_CATEGORIES
    found = discover(user["id"])
    inventory = {r["code"]: dict(r) for r in query_all("SELECT * FROM data_inventory")}
    by_location = {}
    for (loc, cat), info in found.items():
        entry = by_location.setdefault(loc, {"records": 0, "categories": set()})
        entry["records"] = max(entry["records"], info["records"])
        entry["categories"].add(cat)
    items = []
    for loc, info in sorted(by_location.items(), key=lambda kv: inventory.get(kv[0], {}).get("sort_order", 99)):
        action, effect, basis, retention = RULES.get(
            loc, ("retain", "Kept until reviewed by the erasure engine.", "No rule defined yet.", None))
        items.append({
            "location": loc, "location_name": inventory.get(loc, {}).get("name", loc), "records": info["records"],
            "categories": sorted(info["categories"]),
            "category_labels": [DATA_CATEGORIES.get(c, (c,))[0] for c in sorted(info["categories"])],
            "action": action, "action_label": ACTION_LABELS[action], "effect": effect,
            "legal_basis": basis, "retention": retention,
        })
    active_orders = query_one(
        "SELECT COUNT(*) AS n FROM orders WHERE customer_id = ? AND status IN"
        " ('placed','accepted','preparing','ready_for_pickup','picked_up','out_for_delivery')", (user["id"],))["n"]
    summary = {a: sum(1 for i in items if i["action"] == a) for a in ACTION_LABELS}
    return {
        "version": PLAN_VERSION, "items": items, "summary": summary,
        "blockers": ([{"code": "active_orders", "count": active_orders,
                       "message": f"{active_orders} order(s) still in progress. Erasure will wait until they are "
                                  "delivered or cancelled."}] if active_orders else []),
        "engine_available": ENGINE_AVAILABLE,
    }


# Requests -----------------------------------------------------------------------------

def _view(row, include=False):
    r = dict(row)
    r["status_label"] = STATUS_LABELS[r["status"]]
    r["is_active"] = r["status"] in ACTIVE
    r["pending_implementation"] = r["engine_status"] == "pending_implementation"
    plan = json.loads(r.pop("plan"))
    r["plan_summary"] = plan["summary"]
    if include:
        r["plan"] = plan
        r["events"] = [dict(e) for e in query_all(
            "SELECT from_status, to_status, actor_role, note, created_at FROM erasure_request_events"
            " WHERE request_id = ? ORDER BY id", (r["id"],))]
    for k in ("id", "user_id"):
        r.pop(k, None)
    return r


def list_requests(user_id):
    return [_view(r) for r in query_all("SELECT * FROM erasure_requests WHERE user_id = ? ORDER BY id DESC",
                                        (user_id,))]


def active_request(user_id):
    row = query_one("SELECT * FROM erasure_requests WHERE user_id = ? AND status IN ('pending','processing')",
                    (user_id,))
    return row


def get_request(user_id, ref):
    row = query_one("SELECT * FROM erasure_requests WHERE request_ref = ? AND user_id = ?", (ref, user_id))
    if row is None:
        raise NotFound("Erasure request not found.")
    return _view(row, include=True)


def _reauthenticate(user, password):
    recent = query_one(
        "SELECT COUNT(*) AS n FROM audit_logs WHERE action = 'erasure.reauth_failed' AND entity_id = ?"
        " AND created_at >= datetime('now', '-15 minutes')", (user["public_id"],))["n"]
    if recent >= MAX_REAUTH_FAILURES:
        raise ApiError("Too many incorrect attempts. Try again in 15 minutes.", 429, "too_many_attempts")
    if not password or not check_password_hash(user["password_hash"], password):
        log_event("erasure.reauth_failed", "user", user["public_id"], outcome="failure")
        raise ApiError("Please correct the highlighted fields.", 422, "validation_error",
                       {"password": "Password is incorrect."})


def create_request(user, data):
    errors = {}
    if str(data.get("acknowledge", "")).lower() not in ("1", "true", "on", "yes"):
        errors["acknowledge"] = "Confirm that you understand what will happen."
    if (data.get("confirm_text") or "").strip().upper() != CONFIRM_TEXT:
        errors["confirm_text"] = f"Type {CONFIRM_TEXT} to confirm."
    reason = (data.get("reason") or "").strip() or None
    if reason and len(reason) > 500:
        errors["reason"] = "Reason must be at most 500 characters."
    if errors:
        raise ApiError("Please correct the highlighted fields.", 422, "validation_error", errors)
    _reauthenticate(user, data.get("password"))
    if active_request(user["id"]):
        raise Conflict("You already have an erasure request in progress.")
    plan = build_plan(user)
    db = get_db()
    now = utc_now()
    ref = unique_code(db, "erasure_requests", "request_ref", lambda: f"ER-{now[2:4]}{now[5:7]}{now[8:10]}-{random_code(6)}")
    try:
        cur = db.execute(
            """INSERT INTO erasure_requests (request_ref, user_id, subject_ref, status, engine_status, plan,
                   plan_version, reason, reauthenticated_at, requested_at, updated_at)
               VALUES (?,?,?,'pending',?,?,?,?,?,?,?)""",
            (ref, user["id"], user["public_id"], "available" if ENGINE_AVAILABLE else "pending_implementation",
             json.dumps(plan), PLAN_VERSION, reason, now, now, now))
    except Exception as exc:  # the partial unique index caught a concurrent duplicate
        db.rollback()
        if "UNIQUE" in str(exc):
            raise Conflict("You already have an erasure request in progress.")
        raise
    rid = cur.lastrowid
    note = ("Request received. Queued for the erasure engine." if ENGINE_AVAILABLE else
            "Request received and verified. Waiting for the Automated Erasure Engine (Phases 7-8); "
            "no data has been deleted yet.")
    db.execute("INSERT INTO erasure_request_events (request_id, from_status, to_status, actor_user_id, actor_role,"
               " note, created_at) VALUES (?,?,?,?,?,?,?)", (rid, None, "pending", user["id"], user["role"], note, now))
    log_event("erasure.requested", "erasure_request", ref,
              {"subject": user["public_id"], "locations": len(plan["items"]), "plan_version": PLAN_VERSION,
               "engine": "available" if ENGINE_AVAILABLE else "pending_implementation"}, commit=False)
    db.commit()
    current_app.logger.info("Erasure request %s created", ref)
    return get_request(user["id"], ref)


def transition(ref, to_status, actor, note=None, failure_reason=None):
    """Move a request through its lifecycle. The erasure engine calls this."""
    db = get_db()
    row = query_one("SELECT * FROM erasure_requests WHERE request_ref = ?", (ref,))
    if row is None:
        raise NotFound("Erasure request not found.")
    if to_status not in TRANSITIONS.get(row["status"], set()):
        raise Conflict(f"Cannot move an erasure request from {row['status']} to {to_status}.")
    if to_status in ("processing", "completed") and not ENGINE_AVAILABLE:
        raise Conflict("The Automated Erasure Engine is not implemented yet; requests cannot be processed.")
    now = utc_now()
    db.execute("UPDATE erasure_requests SET status = ?, updated_at = ?, failure_reason = COALESCE(?, failure_reason),"
               " completed_at = CASE WHEN ? = 'completed' THEN ? ELSE completed_at END WHERE id = ?",
               (to_status, now, failure_reason, to_status, now, row["id"]))
    db.execute("INSERT INTO erasure_request_events (request_id, from_status, to_status, actor_user_id, actor_role,"
               " note, created_at) VALUES (?,?,?,?,?,?,?)",
               (row["id"], row["status"], to_status, actor["id"] if actor else None,
                actor["role"] if actor else "system", note, now))
    log_event(f"erasure.{to_status}", "erasure_request", ref, {"from": row["status"]}, actor=actor, commit=False)
    db.commit()


def cancel_request(user, ref):
    row = query_one("SELECT status FROM erasure_requests WHERE request_ref = ? AND user_id = ?", (ref, user["id"]))
    if row is None:
        raise NotFound("Erasure request not found.")
    if row["status"] != "pending":
        raise Conflict("Only pending requests can be cancelled.")
    transition(ref, "cancelled", user, note="Cancelled by the customer.")
    return get_request(user["id"], ref)


def pending_locations(user_id):
    """Locations the active request will delete or anonymise (for the footprint)."""
    row = active_request(user_id)
    if row is None:
        return set()
    plan = json.loads(row["plan"])
    return {i["location"] for i in plan["items"] if i["action"] in ("delete", "anonymise", "notify")}


def admin_queue(limit=100):
    rows = query_all(
        """SELECT er.request_ref, er.status, er.engine_status, er.requested_at, er.updated_at, er.plan,
                  cp.customer_code FROM erasure_requests er
           LEFT JOIN customer_profiles cp ON cp.user_id = er.user_id ORDER BY er.id DESC LIMIT ?""", (limit,))
    out = []
    for r in rows:
        d = dict(r)
        d["plan_summary"] = json.loads(d.pop("plan"))["summary"]
        d["status_label"] = STATUS_LABELS[d["status"]]
        out.append(d)
    return out
