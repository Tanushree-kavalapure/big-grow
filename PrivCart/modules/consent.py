"""Consent Management Engine.

* Purposes live in `consent_purposes`: one use of one data category, with a
  lawful basis. Only purposes with lawful basis 'consent' are optional.
* Decisions are appended to `consent_records`; the latest row per purpose is
  the customer's current choice. Nothing is ever updated or deleted (database
  triggers enforce this).
* Every decision is also written to `consent_audit_logs`, chained with
  SHA-256 so that editing, reordering or deleting any entry is detectable.
* Other modules ask `is_permitted(user_id, purpose)` before any optional
  processing. That check, not the UI, is what enforces consent.

Consent never widens role-based access: a granted purpose only allows the
processing it describes; who may see what is still decided by
modules/authorization.py and modules/privacy.py.
"""
import hashlib
import json

from database.db import get_db, query_all, query_one
from modules import realtime
from modules.api import ApiError, NotFound
from modules.audit import log_event
from modules.identifiers import new_public_id, utc_now

GENESIS_HASH = "0" * 64
NOT_SET = "not_set"


# ---------------------------------------------------------------------------
# Hash chain
# ---------------------------------------------------------------------------

HASHED_FIELDS = ("event_id", "subject_ref", "purpose_code", "action", "previous_status", "new_status",
                 "policy_version", "lawful_basis", "actor_role", "source", "created_at")


def compute_hash(prev_hash, fields):
    canonical = json.dumps({k: fields.get(k) for k in HASHED_FIELDS}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256((prev_hash + "|" + canonical).encode("utf-8")).hexdigest()


def _last_hash(conn):
    row = conn.execute("SELECT hash FROM consent_audit_logs ORDER BY id DESC LIMIT 1").fetchone()
    return row[0] if row else GENESIS_HASH


def _append_audit(conn, *, user_id, subject_ref, purpose, action, previous_status, new_status, policy_version,
                  actor_id, actor_role, source, consent_record_id, created_at):
    fields = {
        "event_id": new_public_id(), "subject_ref": subject_ref, "purpose_code": purpose["code"],
        "action": action, "previous_status": previous_status, "new_status": new_status,
        "policy_version": policy_version, "lawful_basis": purpose["lawful_basis"], "actor_role": actor_role,
        "source": source, "created_at": created_at,
    }
    prev = _last_hash(conn)
    digest = compute_hash(prev, fields)
    conn.execute(
        """INSERT INTO consent_audit_logs (event_id, consent_record_id, user_id, subject_ref, purpose_code,
               data_category, action, previous_status, new_status, policy_version, lawful_basis, actor_user_id,
               actor_role, source, created_at, prev_hash, hash)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (fields["event_id"], consent_record_id, user_id, subject_ref, purpose["code"], purpose["data_category"],
         action, previous_status, new_status, policy_version, purpose["lawful_basis"], actor_id, actor_role,
         source, created_at, prev, digest))
    return fields["event_id"], digest


def verify_chain(conn=None):
    """Recompute every hash. Returns {'valid', 'entries', 'broken_at', 'reason'}."""
    conn = conn or get_db()
    prev = GENESIS_HASH
    count = 0
    for row in conn.execute("SELECT * FROM consent_audit_logs ORDER BY id"):
        count += 1
        if row["prev_hash"] != prev:
            return {"valid": False, "entries": count, "broken_at": row["id"],
                    "reason": "Link to previous entry does not match (an entry was removed or reordered)."}
        if compute_hash(prev, dict(row)) != row["hash"]:
            return {"valid": False, "entries": count, "broken_at": row["id"],
                    "reason": "Entry contents do not match its hash (the entry was modified)."}
        prev = row["hash"]
    return {"valid": True, "entries": count, "broken_at": None, "reason": None, "head": prev}


# ---------------------------------------------------------------------------
# Connection-level primitives (used by seed, registration and the engine)
# ---------------------------------------------------------------------------

def _purpose(conn, code):
    row = conn.execute("SELECT * FROM consent_purposes WHERE code = ? AND is_active = 1", (code,)).fetchone()
    if row is None:
        raise NotFound("Unknown consent purpose.")
    return row


def _latest(conn, user_id, code):
    return conn.execute(
        "SELECT * FROM consent_records WHERE user_id = ? AND purpose = ? ORDER BY id DESC LIMIT 1",
        (user_id, code)).fetchone()


def record_decision(conn, user, purpose_code, status, *, actor=None, source="web", created_at=None,
                    previous_status=None):
    """Append a consent record and its chained audit entry. Caller commits."""
    purpose = _purpose(conn, purpose_code)
    created_at = created_at or utc_now()
    if previous_status is None:
        last = _latest(conn, user["id"], purpose_code)
        previous_status = last["status"] if last else NOT_SET
    cur = conn.execute(
        "INSERT INTO consent_records (public_id, user_id, purpose, status, lawful_basis, policy_version, source,"
        " recorded_at) VALUES (?,?,?,?,?,?,?,?)",
        (new_public_id(), user["id"], purpose_code, status, purpose["lawful_basis"], purpose["version"], source,
         created_at))
    action = {"granted": "granted", "withdrawn": "withdrawn"}.get(status, "recorded")
    actor = actor or user
    _append_audit(conn, user_id=user["id"], subject_ref=user["public_id"], purpose=purpose, action=action,
                  previous_status=previous_status, new_status=status, policy_version=purpose["version"],
                  actor_id=actor["id"], actor_role=actor["role"], source=source, consent_record_id=cur.lastrowid,
                  created_at=created_at)
    return cur.lastrowid


def backfill_audit_chain(conn):
    """Chain consent records written before the audit log existed (Phase 1-4 data)."""
    rows = conn.execute(
        """SELECT cr.*, u.public_id, u.role FROM consent_records cr JOIN users u ON u.id = cr.user_id
           WHERE NOT EXISTS (SELECT 1 FROM consent_audit_logs a WHERE a.consent_record_id = cr.id)
           ORDER BY cr.id""").fetchall()
    if not rows:
        return 0
    for r in rows:
        purpose = conn.execute("SELECT * FROM consent_purposes WHERE code = ?", (r["purpose"],)).fetchone()
        if purpose is None:
            continue
        prev = conn.execute("SELECT status FROM consent_records WHERE user_id = ? AND purpose = ? AND id < ?"
                            " ORDER BY id DESC LIMIT 1", (r["user_id"], r["purpose"], r["id"])).fetchone()
        _append_audit(conn, user_id=r["user_id"], subject_ref=r["public_id"], purpose=purpose, action="imported",
                      previous_status=prev["status"] if prev else NOT_SET, new_status=r["status"],
                      policy_version=r["policy_version"], actor_id=r["user_id"], actor_role=r["role"],
                      source=r["source"], consent_record_id=r["id"], created_at=r["recorded_at"])
    conn.commit()
    return len(rows)


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------

def list_purposes(visible_only=True):
    sql = "SELECT * FROM consent_purposes WHERE is_active = 1"
    if visible_only:
        sql += " AND is_visible = 1"
    rows = [dict(r) for r in query_all(sql + " ORDER BY sort_order")]
    for r in rows:
        r["services"] = json.loads(r["services"] or "[]")
    return rows


def current_records(user_id):
    rows = query_all(
        """SELECT cr.* FROM consent_records cr
           JOIN (SELECT purpose, MAX(id) AS id FROM consent_records WHERE user_id = ? GROUP BY purpose) latest
             ON latest.id = cr.id""", (user_id,))
    return {r["purpose"]: r for r in rows}


ADULT_AGE = 18


def age_on(dob, today=None):
    """Whole years between an ISO date of birth and today (UTC)."""
    from datetime import date, datetime, timezone
    try:
        born = date.fromisoformat(str(dob)[:10])
    except (TypeError, ValueError):
        return None
    today = today or datetime.now(timezone.utc).date()
    return today.year - born.year - ((today.month, today.day) < (born.month, born.day))


def is_minor(user_id):
    """True if the customer's recorded date of birth makes them under 18."""
    row = query_one("SELECT date_of_birth FROM customer_profiles WHERE user_id = ?", (user_id,))
    if row is None or not row["date_of_birth"]:
        return False
    age = age_on(row["date_of_birth"])
    return age is not None and age < ADULT_AGE


def _effective(purpose, record, account_created_at, minor=False):
    """Turn a purpose plus the latest record into the status shown and enforced."""
    if not purpose["is_optional"]:
        return {"status": "required", "permitted": True, "changed_at": account_created_at,
                "version": purpose["version"], "stale": False}
    if minor:
        # DPDP Act s.9: no tracking, behavioural monitoring or targeted advertising
        # of children. Verifiable parental consent is not implemented, so optional
        # purposes stay off for under-18s whatever the records say.
        return {"status": "restricted_minor", "permitted": False,
                "changed_at": record["recorded_at"] if record else None,
                "version": record["policy_version"] if record else None, "stale": False}
    if record is None:
        return {"status": NOT_SET, "permitted": False, "changed_at": None, "version": None, "stale": False}
    stale = record["status"] == "granted" and record["policy_version"] != purpose["version"]
    return {"status": record["status"], "permitted": record["status"] == "granted" and not stale,
            "changed_at": record["recorded_at"], "version": record["policy_version"], "stale": stale}


def preferences(user):
    """Every visible purpose with its current state, grouped by data category."""
    from database.reference_data import DATA_CATEGORIES
    records = current_records(user["id"])
    labels = _service_labels()
    minor = is_minor(user["id"])
    out = []
    for p in list_purposes():
        state = _effective(p, records.get(p["code"]), user["created_at"], minor)
        out.append({
            "code": p["code"], "data_category": p["data_category"],
            "category_label": DATA_CATEGORIES.get(p["data_category"], (p["data_category"],))[0],
            "title": p["title"], "purpose": p["purpose"], "why_collected": p["why_collected"],
            "withdraw_effect": p["withdraw_effect"], "lawful_basis": p["lawful_basis"],
            "optional": bool(p["is_optional"]), "current_version": p["version"], "retention": p["retention"],
            "services": [{"code": s, "name": labels.get(s, s)} for s in p["services"]],
            **state,
        })
    return out


def permissions(user_id):
    """Map of purpose code -> permitted, for every active purpose."""
    user = query_one("SELECT * FROM users WHERE id = ?", (user_id,))
    if user is None:
        return {}
    records = current_records(user_id)
    minor = is_minor(user_id)
    return {p["code"]: (bool(user["is_active"]) and _effective(p, records.get(p["code"]), None, minor)["permitted"])
            for p in list_purposes(visible_only=False)}


def is_permitted(user_id, purpose_code):
    """The enforcement check. Unknown purposes are never permitted."""
    purpose = query_one("SELECT * FROM consent_purposes WHERE code = ? AND is_active = 1", (purpose_code,))
    if purpose is None:
        return False
    user = query_one("SELECT is_active FROM users WHERE id = ?", (user_id,))
    if user is None or not user["is_active"]:
        return False
    if not purpose["is_optional"]:
        return True
    if is_minor(user_id):
        return False
    record = query_one("SELECT status, policy_version FROM consent_records WHERE user_id = ? AND purpose = ?"
                       " ORDER BY id DESC LIMIT 1", (user_id, purpose_code))
    return bool(record) and record["status"] == "granted" and record["policy_version"] == purpose["version"]


def ensure_permitted(user_id, purpose_code):
    if not is_permitted(user_id, purpose_code):
        purpose = query_one("SELECT title FROM consent_purposes WHERE code = ?", (purpose_code,))
        title = purpose["title"] if purpose else purpose_code
        raise ApiError(f"This needs your permission for “{title}”. You can turn it on in the Privacy Centre.",
                       403, "consent_required")


def history(user_id, limit=200):
    rows = query_all(
        """SELECT a.event_id, a.purpose_code, a.data_category, a.action, a.previous_status, a.new_status,
                  a.policy_version, a.lawful_basis, a.actor_role, a.source, a.created_at, a.hash,
                  p.title AS purpose_title
           FROM consent_audit_logs a LEFT JOIN consent_purposes p ON p.code = a.purpose_code
           WHERE a.user_id = ? ORDER BY a.id DESC LIMIT ?""", (user_id, limit))
    return [dict(r) for r in rows]


def _service_labels():
    return {r["code"]: r["name"] for r in query_all("SELECT code, name FROM data_inventory")}


# ---------------------------------------------------------------------------
# Changes
# ---------------------------------------------------------------------------

def set_consent(user, purpose_code, grant, *, actor=None, source="privacy_centre"):
    """Grant or withdraw one optional purpose. Returns the updated preference."""
    db = get_db()
    purpose = _purpose(db, purpose_code)
    if not purpose["is_visible"]:
        raise NotFound("Unknown consent purpose.")
    if not purpose["is_optional"]:
        raise ApiError(f"“{purpose['title']}” is needed to provide the service ({purpose['lawful_basis']}), so it "
                       "cannot be switched off here. Account deletion will be available in the Privacy Centre.",
                       409, "not_optional")
    new_status = "granted" if grant else "withdrawn"
    if grant and is_minor(user["id"]):
        raise ApiError("Optional data processing isn't available for customers under 18 without verifiable "
                       "parental consent.", 409, "minor_restricted")
    if db.in_transaction:
        db.commit()
    db.execute("BEGIN IMMEDIATE")  # serialise writers so the hash chain stays linear
    try:
        last = _latest(db, user["id"], purpose_code)
        previous = last["status"] if last else NOT_SET
        up_to_date = last is not None and last["policy_version"] == purpose["version"]
        if previous == new_status and (up_to_date or not grant):
            db.rollback()
            return _single(user, purpose_code, changed=False)
        record_decision(db, user, purpose_code, new_status, actor=actor or user, source=source,
                        previous_status=previous)
        if not grant:
            _on_withdraw(db, user, purpose_code)
        log_event(f"consent.{new_status}", "consent", purpose_code,
                  {"subject": user["public_id"], "from": previous, "to": new_status, "version": purpose["version"]},
                  actor=actor or user, commit=False)
        db.commit()
    except Exception:
        db.rollback()
        raise
    _broadcast(user, purpose_code, new_status)
    return _single(user, purpose_code, changed=True)


def _single(user, code, changed):
    pref = next(p for p in preferences(user) if p["code"] == code)
    pref["changed"] = changed
    return pref


def _on_withdraw(db, user, code):
    """Stop optional processing immediately. Stored source data is not erased."""
    from modules import personalisation, tracking
    if code in ("personalised_recommendations", "shopping_personalisation"):
        personalisation.purge_cache(db, user["id"])
    elif code == "delivery_tracking":
        tracking.revoke_shares(db, user["id"])


def _broadcast(user, code, status):
    payload = {"purpose": code, "status": status}
    realtime.socketio_emit("consent:changed", payload, f"user:{user['id']}")
    realtime.socketio_emit("consent:changed", payload, "role:admin")
    if code == "delivery_tracking":
        # Riders on an active delivery for this customer refresh their view.
        for row in query_all(
                """SELECT DISTINCT d.partner_id FROM deliveries d JOIN orders o ON o.id = d.order_id
                   WHERE o.customer_id = ? AND d.partner_id IS NOT NULL
                     AND d.status IN ('assigned','accepted','picked_up','out_for_delivery')""", (user["id"],)):
            realtime.socketio_emit("consent:changed", {"purpose": code}, f"partner:{row['partner_id']}")


# ---------------------------------------------------------------------------
# Monitoring (admin)
# ---------------------------------------------------------------------------

def monitoring_summary(days=30):
    purposes = [p for p in list_purposes() if p["is_optional"]]
    customers = query_one("SELECT COUNT(*) AS n FROM users WHERE role = 'customer'")["n"]
    latest = query_all(
        """SELECT cr.purpose, cr.status, cr.policy_version FROM consent_records cr
           JOIN users u ON u.id = cr.user_id AND u.role = 'customer'
           JOIN (SELECT user_id, purpose, MAX(id) AS id FROM consent_records GROUP BY user_id, purpose) l
             ON l.id = cr.id""")
    by_purpose = {p["code"]: {"code": p["code"], "title": p["title"], "data_category": p["data_category"],
                              "granted": 0, "withdrawn": 0, "not_set": 0} for p in purposes}
    for r in latest:
        if r["purpose"] in by_purpose and r["status"] in ("granted", "withdrawn"):
            by_purpose[r["purpose"]][r["status"]] += 1
    for v in by_purpose.values():
        v["not_set"] = max(0, customers - v["granted"] - v["withdrawn"])
    changes = query_one(
        f"""SELECT COUNT(*) AS n,
                   SUM(CASE WHEN action = 'granted' THEN 1 ELSE 0 END) AS grants,
                   SUM(CASE WHEN action = 'withdrawn' THEN 1 ELSE 0 END) AS withdrawals
            FROM consent_audit_logs WHERE action IN ('granted','withdrawn')
              AND created_at >= datetime('now', '-{int(days)} days')""")
    return {
        "customers": customers,
        "active_permissions": sum(v["granted"] for v in by_purpose.values()),
        "withdrawn_permissions": sum(v["withdrawn"] for v in by_purpose.values()),
        "changes": changes["n"] or 0,
        "grants": changes["grants"] or 0,
        "withdrawals": changes["withdrawals"] or 0,
        "days": days,
        "by_purpose": list(by_purpose.values()),
    }


def audit_feed(limit=50, user_id=None):
    sql = """SELECT a.id, a.event_id, a.purpose_code, a.action, a.previous_status, a.new_status, a.policy_version,
                    a.actor_role, a.source, a.created_at, a.hash, a.prev_hash, cp.customer_code,
                    p.title AS purpose_title
             FROM consent_audit_logs a
             LEFT JOIN customer_profiles cp ON cp.user_id = a.user_id
             LEFT JOIN consent_purposes p ON p.code = a.purpose_code"""
    params = []
    if user_id:
        sql += " WHERE a.user_id = ?"
        params.append(user_id)
    sql += " ORDER BY a.id DESC LIMIT ?"
    params.append(limit)
    return [dict(r) for r in query_all(sql, params)]
