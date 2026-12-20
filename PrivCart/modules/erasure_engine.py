"""Automated Erasure Engine (Phase 7).

Executes erasure requests created by modules/erasure.py:

1. Waits while the customer has orders in progress (fulfilment needs the data).
2. Re-discovers the customer's data across every registered storage location
   with the lineage module (modules/footprint.discover), merged with the plan
   the customer saw, and creates one task per location.
3. Runs each task in its own SAVEPOINT: delete, anonymise, retain (with legal
   basis and retention date) or notify an external processor. A failure rolls
   back that location only and is recorded; nothing is reported as done
   until it is.
4. Verifies every task: row counts for deletions, placeholder checks for
   anonymisation, and a leak scan for the customer's own identifiers.
5. Orders the work so that the account itself (users, customer_profiles) is
   anonymised last, and only when everything else has succeeded, which keeps
   retries possible and the person identifiable to the engine until the end.
6. External processors confirm asynchronously; the request stays
   "awaiting third party" until they do.
7. On verified completion: certificate (modules/certificates.py), tombstone
   so re-imports cannot restore the person, and a completion notice.

Errors are stored as class names and fixed messages, never with personal data.
"""
import json
import re
from datetime import datetime, timedelta, timezone

from flask import current_app
from werkzeug.security import generate_password_hash

from database.db import get_db, query_all, query_one
from modules import erasure, realtime
from modules.audit import log_event
from modules.identifiers import prefixed_code, utc_now

ERASED = erasure.ERASED
ACTIVE_ORDER = "('placed','accepted','preparing','ready_for_pickup','picked_up','out_for_delivery')"
SEQUENCE = {"notify": 10, "delete": 20, "anonymise": 30, "retain": 40}
LAST = {"customer_profiles": 90, "users": 100}      # identity goes last
ALWAYS = ("users", "customer_profiles", "consent_records")
LEGACY_PII_FIELDS = ("name", "phone", "email", "address", "msg", "ip")


class VerificationFailed(Exception):
    pass


class InjectedFailure(Exception):
    """Raised by tests and drills via config ERASURE_FAULT_INJECTION."""


# ---------------------------------------------------------------------------
# Identifiers used for leak scans (held in memory only for the run)
# ---------------------------------------------------------------------------

def _digits(value):
    d = re.sub(r"\D", "", value or "")
    if len(d) == 12 and d.startswith("91"):
        d = d[2:]
    elif len(d) == 11 and d.startswith("0"):
        d = d[1:]
    return d


def capture_identifiers(db, uid):
    u = db.execute("SELECT full_name, email, phone FROM users WHERE id = ?", (uid,)).fetchone()
    names, emails, phones, addresses = set(), set(), set(), set()
    if u and u["full_name"] != ERASED:
        names.add(u["full_name"])
    if u and u["email"] and not u["email"].endswith("@erased.invalid"):
        emails.add(u["email"].lower())
    if u and u["phone"]:
        phones.add(_digits(u["phone"]))
    for a in db.execute("SELECT recipient_name, phone, line1 FROM addresses WHERE user_id = ?", (uid,)):
        names.add(a["recipient_name"])
        phones.add(_digits(a["phone"]))
        addresses.add(a["line1"])
    for o in db.execute("SELECT delivery_name, delivery_phone, delivery_line1 FROM orders WHERE customer_id = ?"
                        " AND delivery_name != ?", (uid, ERASED)):
        names.add(o["delivery_name"])
        phones.add(_digits(o["delivery_phone"]))
        addresses.add(o["delivery_line1"])
    for r in db.execute("SELECT name, email, phone, address FROM legacy_user_records WHERE user_id = ?", (uid,)):
        names.add(r["name"])
        emails.add((r["email"] or "").lower())
        phones.add(_digits(r["phone"]))
        addresses.add(r["address"])
    for r in db.execute("SELECT ship_address FROM legacy_orders WHERE user_id = ? AND ship_address != ?",
                        (uid, ERASED)):
        addresses.add(r["ship_address"])
    clean = lambda s: {x for x in s if x and x != ERASED and len(x) >= 4}  # noqa: E731
    return {"names": clean(names), "emails": clean(emails), "phones": clean(phones), "addresses": clean(addresses)}


def leak_count(texts, ids):
    """How many identifier occurrences remain in a set of strings (count only)."""
    hits = 0
    for t in texts:
        if not t:
            continue
        low = str(t).lower()
        digits = re.sub(r"\D", "", low)
        hits += sum(1 for n in ids["names"] if n.lower() in low)
        hits += sum(1 for e in ids["emails"] if e in low)
        hits += sum(1 for a in ids["addresses"] if a.lower() in low)
        hits += sum(1 for p in ids["phones"] if p and p in digits)
    return hits


def _texts(db, sql, params):
    out = []
    for row in db.execute(sql, params):
        out.extend(str(v) for v in row if v is not None)
    return out


# ---------------------------------------------------------------------------
# Location handlers: run(db, ctx) -> (records_before, records_affected)
#                    verify(db, ctx) -> dict (raises VerificationFailed)
# ---------------------------------------------------------------------------

def _count(db, sql, params):
    return db.execute(sql, params).fetchone()[0]


def _delete(table, where):
    def run(db, ctx):
        n = _count(db, f"SELECT COUNT(*) FROM {table} WHERE {where}", ctx["params"](where))
        db.execute(f"DELETE FROM {table} WHERE {where}", ctx["params"](where))
        return n, n

    def verify(db, ctx):
        left = _count(db, f"SELECT COUNT(*) FROM {table} WHERE {where}", ctx["params"](where))
        if left:
            raise VerificationFailed(f"{left} row(s) remain")
        return {"remaining_rows": 0}
    return run, verify


def _addresses():
    def run(db, ctx):
        uid = ctx["uid"]
        n = _count(db, "SELECT COUNT(*) FROM addresses WHERE user_id = ?", (uid,))
        # Orders reference saved addresses; detach first to keep referential integrity.
        db.execute("UPDATE orders SET address_id = NULL WHERE address_id IN (SELECT id FROM addresses WHERE user_id = ?)",
                   (uid,))
        db.execute("DELETE FROM addresses WHERE user_id = ?", (uid,))
        return n, n

    def verify(db, ctx):
        left = _count(db, "SELECT COUNT(*) FROM addresses WHERE user_id = ?", (ctx["uid"],))
        dangling = _count(db, "SELECT COUNT(*) FROM orders o LEFT JOIN addresses a ON a.id = o.address_id"
                              " WHERE o.address_id IS NOT NULL AND a.id IS NULL", ())
        if left or dangling:
            raise VerificationFailed(f"{left} address(es) remain, {dangling} dangling reference(s)")
        return {"remaining_rows": 0, "dangling_references": 0}
    return run, verify


def _orders():
    cols = ("delivery_name", "delivery_phone", "delivery_line1", "delivery_city", "delivery_postal")

    def run(db, ctx):
        uid = ctx["uid"]
        n = _count(db, "SELECT COUNT(*) FROM orders WHERE customer_id = ?", (uid,))
        hit = _count(db, "SELECT COUNT(*) FROM orders WHERE customer_id = ? AND delivery_name != ?", (uid, ERASED))
        db.execute(f"""UPDATE orders SET {', '.join(f"{c} = ?" for c in cols)}, delivery_line2 = NULL,
                       delivery_instructions = NULL, customer_notes = NULL, updated_at = ?
                       WHERE customer_id = ?""", (*([ERASED] * len(cols)), utc_now(), uid))
        return n, hit

    def verify(db, ctx):
        uid = ctx["uid"]
        left = _count(db, "SELECT COUNT(*) FROM orders WHERE customer_id = ? AND (" +
                      " OR ".join(f"{c} != ?" for c in cols) + " OR delivery_line2 IS NOT NULL"
                      " OR delivery_instructions IS NOT NULL OR customer_notes IS NOT NULL)", (uid, *[ERASED] * len(cols)))
        leaks = leak_count(_texts(db, "SELECT delivery_name, delivery_phone, delivery_line1, delivery_line2,"
                                      " delivery_instructions, customer_notes FROM orders WHERE customer_id = ?",
                                  (uid,)), ctx["ids"])
        if left or leaks:
            raise VerificationFailed(f"{left} order(s) not anonymised, {leaks} identifier match(es)")
        kept = _count(db, "SELECT COUNT(*) FROM orders WHERE customer_id = ?", (uid,))
        return {"rows_retained": kept, "personal_fields_remaining": 0, "identifier_matches": 0}
    return run, verify


def _retain(table, where):
    def run(db, ctx):
        n = _count(db, f"SELECT COUNT(*) FROM {table} WHERE {where}", ctx["params"](where))
        return n, 0

    def verify(db, ctx):
        n = _count(db, f"SELECT COUNT(*) FROM {table} WHERE {where}", ctx["params"](where))
        return {"rows_retained": n}
    return run, verify


def _consent():
    def run(db, ctx):
        from modules.consent import record_decision
        uid = ctx["uid"]
        user = db.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
        n = _count(db, "SELECT COUNT(*) FROM consent_records WHERE user_id = ?", (uid,))
        granted = db.execute(
            """SELECT cr.purpose FROM consent_records cr JOIN consent_purposes p ON p.code = cr.purpose
               WHERE cr.id IN (SELECT MAX(id) FROM consent_records WHERE user_id = ? GROUP BY purpose)
                 AND cr.status = 'granted' AND p.is_optional = 1""", (uid,)).fetchall()
        for g in granted:  # append-only: withdrawals are new, hash-chained records
            record_decision(db, user, g["purpose"], "withdrawn", actor=user, source="erasure")
        return n, len(granted)

    def verify(db, ctx):
        still = _count(db, """SELECT COUNT(*) FROM consent_records cr JOIN consent_purposes p ON p.code = cr.purpose
                              WHERE cr.id IN (SELECT MAX(id) FROM consent_records WHERE user_id = ? GROUP BY purpose)
                                AND cr.status = 'granted' AND p.is_optional = 1""", (ctx["uid"],))
        if still:
            raise VerificationFailed(f"{still} optional permission(s) still granted")
        return {"optional_permissions_granted": 0,
                "rows_retained": _count(db, "SELECT COUNT(*) FROM consent_records WHERE user_id = ?", (ctx["uid"],))}
    return run, verify


AUDIT_WHERE = "(actor_user_id = ? OR (entity_type = 'user' AND entity_id = ?))"


def _audit():
    def run(db, ctx):
        p = (ctx["uid"], ctx["public_id"])
        n = _count(db, f"SELECT COUNT(*) FROM audit_logs WHERE {AUDIT_WHERE}", p)
        hit = _count(db, f"SELECT COUNT(*) FROM audit_logs WHERE {AUDIT_WHERE} AND (ip_address IS NOT NULL"
                         " OR user_agent IS NOT NULL)", p)
        db.execute(f"UPDATE audit_logs SET ip_address = NULL, user_agent = NULL WHERE {AUDIT_WHERE}", p)
        return n, hit

    def verify(db, ctx):
        left = _count(db, f"SELECT COUNT(*) FROM audit_logs WHERE {AUDIT_WHERE} AND (ip_address IS NOT NULL"
                          " OR user_agent IS NOT NULL)", (ctx["uid"], ctx["public_id"]))
        if left:
            raise VerificationFailed(f"{left} entr(ies) still hold IP/browser data")
        return {"device_fields_remaining": 0}
    return run, verify


def _legacy_orders():
    where = "user_id = ? AND source_code = 'shop_db.orders'"

    def run(db, ctx):
        n = _count(db, f"SELECT COUNT(*) FROM legacy_orders WHERE {where}", (ctx["uid"],))
        db.execute(f"UPDATE legacy_orders SET ship_address = ?, ship_phone = ?, ship_phone_normalised = NULL"
                   f" WHERE {where}", (ERASED, ERASED, ctx["uid"]))
        return n, n

    def verify(db, ctx):
        left = _count(db, f"SELECT COUNT(*) FROM legacy_orders WHERE {where} AND (ship_address != ? OR ship_phone != ?"
                          " OR ship_phone_normalised IS NOT NULL)", (ctx["uid"], ERASED, ERASED))
        leaks = leak_count(_texts(db, f"SELECT ship_address, ship_phone FROM legacy_orders WHERE {where}",
                                  (ctx["uid"],)), ctx["ids"])
        if left or leaks:
            raise VerificationFailed(f"{left} order(s) not anonymised, {leaks} identifier match(es)")
        return {"rows_retained": _count(db, f"SELECT COUNT(*) FROM legacy_orders WHERE {where}", (ctx["uid"],)),
                "identifier_matches": 0}
    return run, verify


def redact_log_entry(fields, raw):
    """Replace personal values in a parsed log line and its raw text."""
    for key in LEGACY_PII_FIELDS:
        value = fields.get(key)
        if value and value != ERASED:
            raw = raw.replace(value, ERASED)
            fields[key] = ERASED
    return fields, raw


def _legacy_app_log():
    where = "user_id = ? AND source_code = 'app.log'"

    def run(db, ctx):
        rows = db.execute(f"SELECT id, fields, raw_line FROM legacy_log_entries WHERE {where}", (ctx["uid"],)).fetchall()
        for r in rows:
            fields, raw = redact_log_entry(json.loads(r["fields"]), r["raw_line"])
            db.execute("UPDATE legacy_log_entries SET fields = ?, raw_line = ?, pii_categories = '[]' WHERE id = ?",
                       (json.dumps(fields), raw, r["id"]))
        return len(rows), len(rows)

    def verify(db, ctx):
        leaks = leak_count(_texts(db, f"SELECT fields, raw_line FROM legacy_log_entries WHERE {where}",
                                  (ctx["uid"],)), ctx["ids"])
        tagged = _count(db, f"SELECT COUNT(*) FROM legacy_log_entries WHERE {where} AND pii_categories != '[]'",
                        (ctx["uid"],))
        if leaks or tagged:
            raise VerificationFailed(f"{leaks} identifier match(es), {tagged} line(s) still tagged")
        return {"identifier_matches": 0, "lines_retained": _count(
            db, f"SELECT COUNT(*) FROM legacy_log_entries WHERE {where}", (ctx["uid"],))}
    return run, verify


def _profile():
    def run(db, ctx):
        n = _count(db, "SELECT COUNT(*) FROM customer_profiles WHERE user_id = ?", (ctx["uid"],))
        db.execute("UPDATE customer_profiles SET preferred_name = NULL, date_of_birth = NULL,"
                   " preferred_contact = 'email', updated_at = ? WHERE user_id = ?", (utc_now(), ctx["uid"]))
        return n, n

    def verify(db, ctx):
        left = _count(db, "SELECT COUNT(*) FROM customer_profiles WHERE user_id = ? AND (preferred_name IS NOT NULL"
                          " OR date_of_birth IS NOT NULL)", (ctx["uid"],))
        if left:
            raise VerificationFailed("profile still holds personal fields")
        return {"personal_fields_remaining": 0}
    return run, verify


def _users():
    def run(db, ctx):
        uid, ref = ctx["uid"], ctx["ref"]
        db.execute("DELETE FROM cart_items WHERE cart_id IN (SELECT id FROM carts WHERE customer_id = ?)", (uid,))
        db.execute("DELETE FROM carts WHERE customer_id = ?", (uid,))
        db.execute("UPDATE users SET full_name = ?, email = ?, phone = NULL, password_hash = ?, is_active = 0,"
                   " last_login_at = NULL, updated_at = ? WHERE id = ?",
                   (ERASED, f"erased+{ref.lower()}@erased.invalid", generate_password_hash(prefixed_code("X", 24)),
                    utc_now(), uid))
        from database.dataset_import import suppression_hash
        key = current_app.config["SECRET_KEY"]
        values = [("email", e) for e in ctx["ids"]["emails"]] + [("phone", p) for p in ctx["ids"]["phones"]]
        values += [("external_id", r["external_id"]) for r in
                   db.execute("SELECT external_id FROM external_identities WHERE user_id = ?", (uid,))]
        for kind, value in values:
            db.execute("INSERT OR IGNORE INTO erasure_suppressions (identifier_hash, kind, request_id) VALUES (?,?,?)",
                       (suppression_hash(key, kind, value), kind, ctx["request_id"]))
        db.execute("UPDATE external_identities SET phone_normalised = NULL, credentials = 'not_set', erased_at = ?"
                   " WHERE user_id = ?", (utc_now(), uid))
        return 1, 1

    def verify(db, ctx):
        u = db.execute("SELECT full_name, email, phone, is_active FROM users WHERE id = ?", (ctx["uid"],)).fetchone()
        leaks = leak_count([u["full_name"], u["email"], u["phone"]], ctx["ids"])
        carts = _count(db, "SELECT COUNT(*) FROM carts WHERE customer_id = ?", (ctx["uid"],))
        if u["full_name"] != ERASED or u["phone"] or u["is_active"] or leaks or carts:
            raise VerificationFailed("account still identifiable or active")
        return {"account_active": False, "identifier_matches": 0, "sign_in_possible": False}
    return run, verify


def _processor(service):
    def run(db, ctx):
        shares = _count(db, "SELECT COUNT(*) FROM third_party_shares WHERE user_id = ? AND service_code = ?",
                        (ctx["uid"], service))
        if shares:
            db.execute("INSERT OR IGNORE INTO processor_deletion_requests (request_id, service_code, shares,"
                       " processor_ref) VALUES (?,?,?,?)", (ctx["request_id"], service, shares, prefixed_code("DEL", 8)))
        return shares, 0

    def verify(db, ctx):
        req = db.execute("SELECT status FROM processor_deletion_requests WHERE request_id = ? AND service_code = ?",
                         (ctx["request_id"], service)).fetchone()
        if req is None:
            return {"shares": 0, "processor_confirmation": "not_needed"}
        if req["status"] == "failed":
            raise VerificationFailed("processor reported a failure")
        if req["status"] != "confirmed":
            return None  # awaiting confirmation
        return {"processor_confirmation": "confirmed"}
    return run, verify


U = "user_id = ?"
HANDLERS = {
    "recommendation_cache": _delete("cache_entries", U),
    "analytics_store": _delete("analytics_events", U),
    "notification_store": _delete("notifications", U),
    "shopping_preferences": _delete("shopping_preferences", U),
    "addresses": _addresses(),
    "orders": _orders(),
    "order_items": _retain("order_items", "order_id IN (SELECT id FROM orders WHERE customer_id = ?)"),
    "deliveries": _retain("deliveries", "order_id IN (SELECT id FROM orders WHERE customer_id = ?)"),
    "consent_records": _consent(),
    "audit_logs": _audit(),
    "maproute": _processor("maproute"),
    "mailbridge": _processor("mailbridge"),
    "legacy_orders": _legacy_orders(),
    "legacy_orders_export": _delete("legacy_orders", "user_id = ? AND source_code != 'shop_db.orders'"),
    "legacy_users_backup": _delete("legacy_user_records", U),
    "support_desk": _delete("support_tickets", U),
    "legacy_marketing_list": _delete("legacy_marketing_list", U),
    "legacy_app_log": _legacy_app_log(),
    "legacy_analytics": _delete("legacy_analytics_events", U),
    "legacy_session_cache": _delete("legacy_session_cache", U),
    "customer_profiles": _profile(),
    "users": _users(),
}


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

def _retention_until(db, uid, location):
    rule = erasure.RULES.get(location)
    if not rule or rule[0] not in ("retain", "anonymise") or not rule[3]:
        return None
    if location in ("orders", "order_items", "deliveries"):
        last = db.execute("SELECT MAX(created_at) FROM orders WHERE customer_id = ?", (uid,)).fetchone()[0]
        days = 2555
    elif location == "legacy_orders":
        last = db.execute("SELECT MAX(created_at) FROM legacy_orders WHERE user_id = ?", (uid,)).fetchone()[0]
        days = 2555
    elif location == "audit_logs":
        last, days = utc_now(), 365
    else:
        return None
    if not last:
        return None
    base = datetime.fromisoformat(str(last).replace("T", " ")[:19])
    return (base + timedelta(days=days)).strftime("%Y-%m-%d")


def _ensure_tasks(db, req, uid):
    from modules.footprint import discover
    plan = json.loads(req["plan"])
    locations = {i["location"]: i["categories"] for i in plan["items"]}
    for (loc, cat) in discover(uid):  # re-discover: data may have appeared since the request
        locations.setdefault(loc, [])
        if cat not in locations[loc]:
            locations[loc].append(cat)
    for loc in ALWAYS:
        locations.setdefault(loc, [])
    for loc, cats in locations.items():
        if loc not in HANDLERS:
            continue
        action = erasure.RULES[loc][0]
        db.execute(
            """INSERT OR IGNORE INTO erasure_tasks (request_id, location_code, action, categories, sequence,
                   legal_basis, retention_until) VALUES (?,?,?,?,?,?,?)""",
            (req["id"], loc, action, json.dumps(sorted(cats)), LAST.get(loc, SEQUENCE[action]),
             erasure.RULES[loc][2], _retention_until(db, uid, loc)))
    unknown = sorted(set(locations) - set(HANDLERS))
    return unknown


def _fault(location):
    injected = current_app.config.get("ERASURE_FAULT_INJECTION") or set()
    if location in injected:
        raise InjectedFailure("simulated storage failure")


def _run_task(db, task, ctx):
    run, verify = HANDLERS[task["location_code"]]
    now = utc_now()
    db.execute("UPDATE erasure_tasks SET status = 'running', attempts = attempts + 1, started_at = ?,"
               " last_error = NULL WHERE id = ?", (now, task["id"]))
    db.commit()
    db.execute("SAVEPOINT erasure_task")
    try:
        _fault(task["location_code"])
        before, affected = run(db, ctx)
        result = verify(db, ctx)
    except Exception as exc:  # roll back this location only
        db.execute("ROLLBACK TO erasure_task")
        db.execute("RELEASE erasure_task")
        message = str(exc) if isinstance(exc, (VerificationFailed, InjectedFailure)) else "storage error"
        db.execute("UPDATE erasure_tasks SET status = 'failed', last_error = ? WHERE id = ?",
                   (f"{type(exc).__name__}: {message}", task["id"]))
        db.commit()
        current_app.logger.warning("Erasure task %s/%s failed: %s", ctx["ref"], task["location_code"],
                                   type(exc).__name__)
        return "failed"
    db.execute("RELEASE erasure_task")
    if result is None:
        status, verified, completed = "awaiting_third_party", 0, None
    else:
        status, verified, completed = "completed", 1, utc_now()
    db.execute("UPDATE erasure_tasks SET status = ?, records_before = ?, records_affected = ?, verified = ?,"
               " verification = ?, completed_at = ? WHERE id = ?",
               (status, before, affected, verified, json.dumps(result) if result else None, completed, task["id"]))
    db.commit()
    return status


def _event(db, request_id, note, status):
    db.execute("INSERT INTO erasure_request_events (request_id, from_status, to_status, actor_role, note, created_at)"
               " VALUES (?,?,?,?,?,?)", (request_id, status, status, "system", note, utc_now()))


def process_request(ref, actor=None):
    """Run (or continue) one request. Returns the request view for its owner."""
    db = get_db()
    req = query_one("SELECT * FROM erasure_requests WHERE request_ref = ?", (ref,))
    if req is None:
        raise erasure.NotFound("Erasure request not found.")
    uid = req["user_id"]
    if req["status"] not in ("pending", "processing"):
        return erasure.get_request(uid, ref)

    if req["status"] == "pending":
        active = _count(db, f"SELECT COUNT(*) FROM orders WHERE customer_id = ? AND status IN {ACTIVE_ORDER}", (uid,))
        if active:
            if req["engine_status"] != "waiting_active_orders":
                db.execute("UPDATE erasure_requests SET engine_status = 'waiting_active_orders', updated_at = ?"
                           " WHERE id = ?", (utc_now(), req["id"]))
                _event(db, req["id"], f"Waiting: {active} order(s) still in progress need your delivery details.",
                       "pending")
                db.commit()
            return erasure.get_request(uid, ref)
        erasure.transition(ref, "processing", actor, note="Erasure started.")
        from modules import notifications
        notifications.notify_erasure(db, uid, ref, "We've started erasing your data.")
        db.commit()
        notifications.push(uid)
        req = query_one("SELECT * FROM erasure_requests WHERE id = ?", (req["id"],))

    unknown = _ensure_tasks(db, req, uid)
    if unknown:
        _event(db, req["id"], f"No erasure handler for {len(unknown)} location(s); kept for review.", "processing")
    db.commit()
    ctx = {"uid": uid, "public_id": req["subject_ref"], "ref": ref, "request_id": req["id"],
           "ids": capture_identifiers(db, uid), "params": lambda where: (uid,) * where.count("?")}

    tasks = query_all("SELECT * FROM erasure_tasks WHERE request_id = ? AND status IN ('pending', 'failed')"
                      " ORDER BY sequence, id", (req["id"],))
    for task in tasks:
        if task["location_code"] in LAST:
            blocking = _count(db, "SELECT COUNT(*) FROM erasure_tasks WHERE request_id = ? AND sequence < ?"
                                  " AND status NOT IN ('completed', 'awaiting_third_party')",
                              (req["id"], task["sequence"]))
            if blocking:
                continue  # keep the account intact until everything before it has succeeded
        _run_task(db, task, ctx)
    return _finalise(ref, actor)


def _finalise(ref, actor=None):
    db = get_db()
    req = query_one("SELECT * FROM erasure_requests WHERE request_ref = ?", (ref,))
    counts = {r["status"]: r["n"] for r in query_all(
        "SELECT status, COUNT(*) AS n FROM erasure_tasks WHERE request_id = ? GROUP BY status", (req["id"],))}
    violations = db.execute("PRAGMA foreign_key_check").fetchall()
    if counts.get("failed") or counts.get("pending") or violations:
        reason = (f"{counts.get('failed', 0)} location(s) failed" +
                  (f", {counts.get('pending', 0)} not started" if counts.get("pending") else "") +
                  (", referential integrity check failed" if violations else "") + ". Retry scheduled.")
        erasure.transition(ref, "failed", actor, note=reason, failure_reason=reason)
        from modules import notifications
        user_active = query_one("SELECT is_active FROM users WHERE id = ?", (req["user_id"],))["is_active"]
        if user_active:
            notifications.notify_erasure(db, req["user_id"], ref,
                                         "Part of your erasure request could not be completed yet. We'll retry; "
                                         "nothing has been reported as done that isn't.")
            db.commit()
        _push(req)
        return erasure.get_request(req["user_id"], ref)
    if counts.get("awaiting_third_party"):
        if req["engine_status"] != "awaiting_third_party":
            db.execute("UPDATE erasure_requests SET engine_status = 'awaiting_third_party', updated_at = ? WHERE id = ?",
                       (utc_now(), req["id"]))
            _event(db, req["id"], f"Waiting for {counts['awaiting_third_party']} external processor(s) to confirm "
                                  "deletion.", "processing")
            db.commit()
        _push(req)
        return erasure.get_request(req["user_id"], ref)
    # The customer's free-text reason is personal data too; it goes with everything else.
    db.execute("UPDATE erasure_requests SET reason = NULL WHERE id = ?", (req["id"],))
    erasure.transition(ref, "completed", actor, note="All locations erased and verified.")
    from modules import certificates
    cert = certificates.issue(ref)
    _event(db, req["id"], f"Certificate {cert['certificate_id']} issued. Completion notice sent to the email "
                          "address on file (simulated); the address itself was not kept.", "completed")
    log_event("erasure.completed", "erasure_request", ref,
              {"certificate": cert["certificate_id"], "locations": sum(counts.values())}, actor=actor, commit=False)
    db.commit()
    _push(req)
    return erasure.get_request(req["user_id"], ref)


def _push(req):
    realtime.socketio_emit("erasure:status", {"request_ref": req["request_ref"]}, f"user:{req['user_id']}")
    realtime.socketio_emit("erasure:status", {"request_ref": req["request_ref"]}, "role:admin")


def retry_request(ref, actor=None):
    db = get_db()
    req = query_one("SELECT * FROM erasure_requests WHERE request_ref = ?", (ref,))
    if req is None:
        raise erasure.NotFound("Erasure request not found.")
    if req["status"] != "failed":
        raise erasure.Conflict("Only failed requests can be retried.")
    erasure.transition(ref, "pending", actor, note="Retry requested.")
    db.execute("UPDATE erasure_tasks SET status = 'pending' WHERE request_id = ? AND status = 'failed'", (req["id"],))
    db.commit()
    return process_request(ref, actor)


def process_processor_confirmations(now=None):
    """Simulated processors confirm deletion after a configurable delay."""
    db = get_db()
    delay = int(current_app.config.get("PROCESSOR_ACK_DELAY_SECONDS", 60))
    failing = current_app.config.get("ERASURE_PROCESSOR_FAILURES") or set()
    cutoff = ((now or datetime.now(timezone.utc)) - timedelta(seconds=delay)).strftime("%Y-%m-%d %H:%M:%S")
    rows = query_all("SELECT * FROM processor_deletion_requests WHERE status = 'requested' AND requested_at <= ?",
                     (cutoff,))
    touched = set()
    for r in rows:
        status = "failed" if r["service_code"] in failing else "confirmed"
        db.execute("UPDATE processor_deletion_requests SET status = ?, confirmed_at = ? WHERE id = ?",
                   (status, utc_now() if status == "confirmed" else None, r["id"]))
        touched.add(r["request_id"])
    db.commit()
    for rid in touched:
        req = query_one("SELECT request_ref FROM erasure_requests WHERE id = ?", (rid,))
        recheck_awaiting(req["request_ref"])
    return len(rows)


def recheck_awaiting(ref):
    db = get_db()
    req = query_one("SELECT * FROM erasure_requests WHERE request_ref = ?", (ref,))
    ctx = {"uid": req["user_id"], "public_id": req["subject_ref"], "ref": ref, "request_id": req["id"],
           "ids": {"names": set(), "emails": set(), "phones": set(), "addresses": set()},
           "params": lambda where: (req["user_id"],) * where.count("?")}
    for t in query_all("SELECT * FROM erasure_tasks WHERE request_id = ? AND status = 'awaiting_third_party'",
                       (req["id"],)):
        _, verify = HANDLERS[t["location_code"]]
        try:
            result = verify(db, ctx)
        except VerificationFailed as exc:
            db.execute("UPDATE erasure_tasks SET status = 'failed', last_error = ? WHERE id = ?",
                       (f"VerificationFailed: {exc}", t["id"]))
            continue
        if result is not None:
            db.execute("UPDATE erasure_tasks SET status = 'completed', verified = 1, verification = ?, completed_at = ?"
                       " WHERE id = ?", (json.dumps(result), utc_now(), t["id"]))
    db.commit()
    if req["status"] == "processing":
        # Identity tasks may have been held back behind processors; run them now.
        return process_request(ref) if _count(db, "SELECT COUNT(*) FROM erasure_tasks WHERE request_id = ?"
                                                  " AND status = 'pending'", (req["id"],)) else _finalise(ref)
    return None


def run_queue(limit=20):
    """Worker entry point: start queued requests, re-check waiting ones, retry failed ones."""
    done = []
    for r in query_all("SELECT request_ref, status FROM erasure_requests WHERE status IN ('pending', 'processing')"
                       " ORDER BY id LIMIT ?", (limit,)):
        try:
            process_request(r["request_ref"])
            done.append(r["request_ref"])
        except Exception:  # one bad request must not stop the queue
            current_app.logger.exception("Erasure worker failed on %s", r["request_ref"])
            get_db().rollback()
    retry_after = int(current_app.config.get("ERASURE_RETRY_AFTER_SECONDS", 900))
    for r in query_all(f"SELECT request_ref FROM erasure_requests WHERE status = 'failed' AND attempts < ?"
                       f" AND updated_at <= datetime('now', '-{retry_after} seconds')",
                       (int(current_app.config.get("ERASURE_MAX_ATTEMPTS", 5)),)):
        try:
            retry_request(r["request_ref"])
            done.append(r["request_ref"])
        except Exception:
            current_app.logger.exception("Erasure retry failed on %s", r["request_ref"])
            get_db().rollback()
    process_processor_confirmations()
    return done

