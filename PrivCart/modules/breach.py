"""Breach Detection Engine (Phase 9).

Telemetry
  * security_request_log   every API/dashboard request (method, path, status,
                           actor, IP, records returned). No bodies or queries.
  * data_access_records    which customer, which data category and which fields
                           were returned (authorized=1) or refused (authorized=0).
  * audit_logs             existing denials and failed sign-ins.

Detectors (run inline for rate limits, and on schedule / on demand):
  bulk_access          one source reads personal data of many customers
  bulk_export          one response returns many customers' records
  excessive_requests   request rate above the limit (auto rate-limit)
  restricted_access    refused attempts to read customers' personal data
  out_of_role          requests into another role's dashboard/API (403)
  repeated_suspicious  repeated 401/404s, including failed sign-ins

Alerts group repeats by fingerprint (rule + source) and link the exact events
they are based on (alert_evidence). High/critical alerts open an incident.
Containment blocks users or IPs, revokes sessions and rate-limits; blocks are
enforced on every request. Every alert, incident change and containment step
is written to the hash-chained security_audit_log.

Simulation mode injects tagged telemetry (is_simulated = 1) against real
customer records from a documentation-range IP (RFC 5737), runs the same
detectors in an isolated scope, and never blocks real accounts or counts as
real access anywhere else (footprint, monitoring).
"""
import hashlib
import json
import random
from datetime import datetime, timedelta, timezone

from flask import current_app, g, has_request_context, jsonify, request, session

from database.db import get_db, query_all, query_one
from modules.api import ApiError, Conflict, NotFound, is_api_request
from modules.audit import log_event
from modules.identifiers import new_public_id, random_code, unique_code, utc_now

SEVERITY_ORDER = ["low", "medium", "high", "critical"]
RULE_LABELS = {
    "bulk_access": "Unusual bulk access to personal data",
    "bulk_export": "Bulk export of customer records",
    "excessive_requests": "Excessive API requests",
    "restricted_access": "Attempted access to restricted personal data",
    "out_of_role": "Out-of-role dashboard or API access",
    "repeated_suspicious": "Repeated suspicious requests",
}
ROLE_AREAS = {"customer": ("/customer", "/api/cart", "/api/orders", "/api/consent", "/api/privacy", "/api/profile",
                           "/api/addresses", "/api/erasure", "/api/preferences", "/api/recommendations"),
              "business": ("/business", "/api/business"), "delivery": ("/delivery", "/api/delivery"),
              "admin": ("/admin", "/api/admin")}
SIM_IP_PREFIX = "203.0.113."   # RFC 5737 TEST-NET-3: never a real client
GENESIS = "0" * 64
# List endpoints whose JSON responses carry customer personal data:
# endpoint -> (service, location, categories, fields, key in each row, how to resolve it to a customer)
WATCHED_LISTS = {
    "business.api_orders": ("business_dashboard", "orders", ["name", "address"],
                            ["delivery_name", "delivery_city", "delivery_postal"], "order_number",
                            "SELECT order_number AS k, customer_id AS uid FROM orders WHERE order_number IN"),
    "admin.api_users": ("admin_console", "users", ["name", "email"], ["full_name", "email"], "public_id",
                        "SELECT public_id AS k, id AS uid FROM users WHERE role = 'customer' AND public_id IN"),
}


def rules():
    defaults = {"window_minutes": 10, "bulk_access_customers": 20, "bulk_export_records": 50,
                "rate_limit_per_minute": 120, "out_of_role_requests": 3, "repeated_failures": 10,
                "restricted_attempts_high": 3, "auto_contain": True, "auto_block_minutes": 30}
    defaults.update(current_app.config.get("BREACH_RULES") or {})
    return defaults


def _now():
    return datetime.now(timezone.utc).replace(microsecond=0)


def _ts(dt):
    return dt.strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------------------
# Tamper-evident security audit log
# ---------------------------------------------------------------------------

_HASHED = ("event_id", "event_type", "entity_type", "entity_ref", "actor_role", "details", "is_simulated", "created_at")


def _hash(prev, row):
    canonical = json.dumps({k: row.get(k) for k in _HASHED}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256((prev + "|" + canonical).encode()).hexdigest()


def sec_audit(event_type, entity_type, entity_ref, details=None, actor=None, simulated=False, db=None):
    db = db or get_db()
    if actor is None and has_request_context():
        actor = g.get("user")
    row = {"event_id": new_public_id(), "event_type": event_type, "entity_type": entity_type, "entity_ref": entity_ref,
           "actor_role": actor["role"] if actor else "system",
           "details": json.dumps(details, sort_keys=True, default=str) if details else None,
           "is_simulated": 1 if simulated else 0, "created_at": utc_now()}
    last = db.execute("SELECT hash FROM security_audit_log ORDER BY id DESC LIMIT 1").fetchone()
    prev = last[0] if last else GENESIS
    db.execute("""INSERT INTO security_audit_log (event_id, event_type, entity_type, entity_ref, actor_user_id,
                      actor_role, details, is_simulated, created_at, prev_hash, hash) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
               (row["event_id"], event_type, entity_type, entity_ref, actor["id"] if actor else None,
                row["actor_role"], row["details"], row["is_simulated"], row["created_at"], prev, _hash(prev, row)))
    # Mirror into the general audit log (counts and references only).
    log_event(f"security.{event_type}", entity_type, entity_ref, {"simulated": bool(simulated)},
              actor=actor, commit=False)


def verify_security_chain():
    prev, n = GENESIS, 0
    for row in get_db().execute("SELECT * FROM security_audit_log ORDER BY id"):
        n += 1
        if row["prev_hash"] != prev:
            return {"valid": False, "entries": n, "broken_at": row["id"], "reason": "entry removed or reordered"}
        if _hash(prev, dict(row)) != row["hash"]:
            return {"valid": False, "entries": n, "broken_at": row["id"], "reason": "entry modified"}
        prev = row["hash"]
    return {"valid": True, "entries": n, "broken_at": None, "reason": None}


def security_audit_feed(limit=50, entity_ref=None):
    sql, params = "SELECT * FROM security_audit_log", []
    if entity_ref:
        sql += " WHERE entity_ref = ? OR details LIKE ?"
        params += [entity_ref, f'%"{entity_ref}"%']
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(limit)
    out = []
    for r in query_all(sql, params):
        d = dict(r)
        d["details"] = json.loads(d["details"]) if d["details"] else {}
        out.append(d)
    return out


# ---------------------------------------------------------------------------
# Request telemetry, enforcement and inline rate limiting
# ---------------------------------------------------------------------------

def _client_ip():
    return request.remote_addr or "unknown"  # set from trusted proxy headers only (modules/external_access.py)


def _tracked():
    return not request.path.startswith("/static/") and request.path != "/favicon.ico" \
        and not request.path.startswith("/socket.io")


def _blocked_response(message, status, code):
    if is_api_request():
        resp = jsonify({"ok": False, "error": {"code": code, "message": message}})
    else:
        resp = current_app.response_class(f"<h1>{status}</h1><p>{message}</p>", mimetype="text/html")
    resp.status_code = status
    return resp


def active_block(kind, target):
    return query_one("SELECT * FROM security_blocks WHERE kind = ? AND target = ? AND lifted_at IS NULL"
                     " AND is_simulated = 0 AND (expires_at IS NULL OR expires_at > ?) ORDER BY id DESC LIMIT 1",
                     (kind, str(target), utc_now()))


def before_request():
    if not current_app.config.get("BREACH_DETECTION_ENABLED", True) or not _tracked():
        return None
    ip = _client_ip()
    user = g.get("user")
    # Revoked sessions end immediately.
    if user is not None:
        rev = query_one("SELECT MAX(revoked_at) AS t FROM session_revocations WHERE user_id = ?", (user["id"],))
        if rev and rev["t"] and (session.get("auth_at") or "") < rev["t"]:
            session.clear()
            g.user = None
            user = None
    block = active_block("ip", ip) or (active_block("user", user["id"]) if user is not None else None)
    if block is not None:
        g.security_blocked = True
        return _blocked_response("Access from this account or network is temporarily blocked by security.", 403,
                                 "security_blocked")
    limit = rules()["rate_limit_per_minute"]
    key_sql, key = ("user_id = ?", user["id"]) if user is not None else ("ip_address = ? AND user_id IS NULL", ip)
    recent = get_db().execute(
        f"SELECT COUNT(*) FROM security_request_log WHERE {key_sql} AND is_simulated = 0"
        " AND created_at >= datetime('now', '-60 seconds')", (key,)).fetchone()[0]
    if recent >= limit:
        g.rate_limited = True
        return _blocked_response("Too many requests. Slow down and try again shortly.", 429, "rate_limited")
    return None


def after_request(resp):
    if not current_app.config.get("BREACH_DETECTION_ENABLED", True) or not _tracked():
        return resp
    try:
        user = g.get("user")
        records = None
        if request.endpoint in WATCHED_LISTS and resp.status_code == 200 and resp.is_json:
            records = _record_list_exposure(resp.get_json(silent=True) or {}, user)
        db = get_db()
        db.execute("""INSERT INTO security_request_log (user_id, role, ip_address, method, path, endpoint, status,
                          records_returned) VALUES (?,?,?,?,?,?,?,?)""",
                   (user["id"] if user is not None else None, user["role"] if user is not None else None,
                    _client_ip(), request.method, request.path[:300], request.endpoint, resp.status_code, records))
        db.commit()
        if getattr(g, "rate_limited", False):
            run_inline_rate_check(user, _client_ip())
    except Exception:  # telemetry must never break a response
        current_app.logger.exception("Security telemetry failed")
        try:
            get_db().rollback()
        except Exception:
            pass
    return resp


def _record_list_exposure(payload, user):
    """Record which customers a list endpoint actually returned."""
    from modules.data_access import record_access
    rows = payload.get("data") or []
    if not isinstance(rows, list) or not rows:
        return 0
    service, location, categories, fields, key, sql = WATCHED_LISTS[request.endpoint]
    keys = [r.get(key) for r in rows if isinstance(r, dict) and r.get(key)]
    if not keys:
        return 0
    found = []
    for i in range(0, len(keys), 500):
        chunk = keys[i:i + 500]
        found += query_all(f"{sql} ({','.join('?' * len(chunk))})", chunk)
    for r in found:
        record_access(r["uid"], service, location, categories, entity_type=key, entity_id=r["k"], actor=user,
                      commit=False, fields=fields)
    return len({r["uid"] for r in found})


def run_inline_rate_check(user, ip):
    """Immediate excessive-request alert and automatic rate limit."""
    detect_excessive_requests(None, _now(), only_source=("user", user["id"]) if user is not None else ("ip", ip))
    get_db().commit()


# ---------------------------------------------------------------------------
# Alerts, incidents
# ---------------------------------------------------------------------------

def _access_source(row):
    """Who performed a data access: a user, an imported staff account, or a (simulated) network source."""
    reason = row["reason"] or ""
    if row["accessor_user_id"]:
        return _source_of(row["accessor_user_id"], row["accessor_role"], None)
    if row["accessor_role"] == "legacy_staff" and reason:
        return ("legacy_staff", reason.split()[0], None, "legacy_staff")
    if reason.startswith("sim:"):
        return ("ip", reason[4:].split()[0], None, row["accessor_role"])
    return ("ip", "system", None, row["accessor_role"])


def _source_of(user_id, role, ip, reason=None):
    if user_id:
        u = query_one("SELECT public_id, role FROM users WHERE id = ?", (user_id,))
        return ("user", u["public_id"] if u else str(user_id), user_id, role or (u["role"] if u else None))
    if role == "legacy_staff" and reason:
        return ("legacy_staff", reason.split()[0], None, role)
    return ("ip", ip or "unknown", None, role)


def _max_sev(a, b):
    return a if SEVERITY_ORDER.index(a) >= SEVERITY_ORDER.index(b) else b


def upsert_alert(rule, source, severity, outcome, summary, details, evidence, simulation_id=None, when=None):
    """Create or extend an alert. `evidence` = [(source, id)]. Returns alert id."""
    db = get_db()
    source_type, source_ref, actor_id, role = source
    fp = f"{rule}|{source_type}:{source_ref}"
    simulated = 1 if simulation_id else 0
    existing = db.execute(
        "SELECT * FROM security_alerts WHERE fingerprint = ? AND status IN ('open','acknowledged','contained')"
        " AND IFNULL(simulation_id, 0) = ? ORDER BY id DESC LIMIT 1", (fp, simulation_id or 0)).fetchone()
    when = when or utc_now()
    if existing:
        aid = existing["id"]
        new_sev = _max_sev(existing["severity"], severity)
        outcome = existing["outcome"] if existing["outcome"] == outcome else "mixed"
        db.execute("UPDATE security_alerts SET severity = ?, outcome = ?, summary = ?, details = ?, last_seen = ?"
                   " WHERE id = ?", (new_sev, outcome, summary, json.dumps(details), when, aid))
        if new_sev != existing["severity"]:
            sec_audit("alert_escalated", "alert", existing["alert_ref"], {"from": existing["severity"], "to": new_sev},
                      simulated=simulated, db=db)
    else:
        now = utc_now()
        ref = unique_code(db, "security_alerts", "alert_ref", lambda: f"SA-{now[2:4]}{now[5:7]}{now[8:10]}-{random_code(6)}")
        cur = db.execute(
            """INSERT INTO security_alerts (alert_ref, rule, fingerprint, severity, outcome, source_type, source_ref,
                   actor_user_id, actor_role, summary, details, first_seen, last_seen, is_simulated, simulation_id)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (ref, rule, fp, severity, outcome, source_type, source_ref, actor_id, role, summary, json.dumps(details),
             when, when, simulated, simulation_id))
        aid = cur.lastrowid
        sec_audit("alert_raised", "alert", ref, {"rule": rule, "severity": severity, "outcome": outcome,
                                                 "source_type": source_type}, simulated=simulated, db=db)
    for src, sid in evidence:
        db.execute("INSERT OR IGNORE INTO alert_evidence (alert_id, source, source_id) VALUES (?,?,?)", (aid, src, sid))
    first = db.execute(
        """SELECT MIN(t) FROM (
             SELECT created_at AS t FROM data_access_records WHERE id IN
               (SELECT source_id FROM alert_evidence WHERE alert_id = ? AND source = 'access')
             UNION ALL SELECT created_at FROM security_request_log WHERE id IN
               (SELECT source_id FROM alert_evidence WHERE alert_id = ? AND source = 'request'))""",
        (aid, aid)).fetchone()[0]
    db.execute("UPDATE security_alerts SET event_count = (SELECT COUNT(*) FROM alert_evidence WHERE alert_id = ?),"
               " first_seen = COALESCE(?, first_seen) WHERE id = ?", (aid, first, aid))
    alert = db.execute("SELECT * FROM security_alerts WHERE id = ?", (aid,)).fetchone()
    if alert["severity"] in ("high", "critical") and alert["incident_id"] is None:
        _attach_incident(alert)
    if rules()["auto_contain"] and (rule == "excessive_requests" or
                                    (rule in ("bulk_access", "bulk_export") and alert["severity"] == "critical")):
        _auto_contain(db.execute("SELECT * FROM security_alerts WHERE id = ?", (aid,)).fetchone())
    return aid


def _attach_incident(alert):
    db = get_db()
    inc = db.execute(
        """SELECT i.* FROM security_incidents i WHERE i.status = 'open' AND IFNULL(i.simulation_id, 0) = ? AND EXISTS
             (SELECT 1 FROM security_alerts a WHERE a.incident_id = i.id AND a.source_type = ? AND a.source_ref = ?)
           ORDER BY i.id DESC LIMIT 1""", (alert["simulation_id"] or 0, alert["source_type"], alert["source_ref"])
    ).fetchone()
    if inc is None:
        now = utc_now()
        ref = unique_code(db, "security_incidents", "incident_ref",
                          lambda: f"INC-{now[2:4]}{now[5:7]}{now[8:10]}-{random_code(6)}")
        title = ("[SIMULATION] " if alert["is_simulated"] else "") + RULE_LABELS[alert["rule"]]
        cur = db.execute("""INSERT INTO security_incidents (incident_ref, title, severity, is_simulated, simulation_id,
                                summary) VALUES (?,?,?,?,?,?)""",
                         (ref, title, alert["severity"], alert["is_simulated"], alert["simulation_id"],
                          alert["summary"]))
        iid = cur.lastrowid
        sec_audit("incident_opened", "incident", ref, {"alert": alert["alert_ref"], "severity": alert["severity"]},
                  simulated=alert["is_simulated"], db=db)
    else:
        iid = inc["id"]
        db.execute("UPDATE security_incidents SET severity = ? WHERE id = ?",
                   (_max_sev(inc["severity"], alert["severity"]), iid))
        sec_audit("alert_linked", "incident", inc["incident_ref"], {"alert": alert["alert_ref"]},
                  simulated=alert["is_simulated"], db=db)
    db.execute("UPDATE security_alerts SET incident_id = ? WHERE id = ?", (iid, alert["id"]))


def _auto_contain(alert):
    db = get_db()
    if alert["source_type"] not in ("user", "ip"):
        return
    if alert["actor_role"] == "admin":
        return  # never lock out security staff automatically; the alert is raised for review
    target_kind = "user" if alert["source_type"] == "user" else "ip"
    target = str(alert["actor_user_id"]) if target_kind == "user" else alert["source_ref"]
    already = db.execute("SELECT 1 FROM security_blocks WHERE kind = ? AND target = ? AND lifted_at IS NULL"
                         " AND is_simulated = ? AND (expires_at IS NULL OR expires_at > ?)",
                         (target_kind, target, alert["is_simulated"], utc_now())).fetchone()
    if already:
        return
    minutes = rules()["auto_block_minutes"]
    _apply_containment("rate_limit" if alert["rule"] == "excessive_requests" else f"block_{target_kind}",
                       target_kind, target, actor=None, automatic=True, minutes=minutes, alert=alert,
                       incident_id=alert["incident_id"], note=f"Automatic: {RULE_LABELS[alert['rule']]}")


# ---------------------------------------------------------------------------
# Detectors
# ---------------------------------------------------------------------------

def _scope(simulation_id, alias=""):
    p = f"{alias}." if alias else ""
    return (f"{p}simulation_id = ?", (simulation_id,)) if simulation_id else (f"{p}is_simulated = 0", ())


def detect_bulk_access(simulation_id, now):
    r = rules()
    since = _ts(now - timedelta(minutes=r["window_minutes"]))
    scope, sp = _scope(simulation_id)
    groups = {}
    for row in query_all(f"""SELECT id, subject_user_id, accessor_user_id, accessor_role, reason, created_at
                             FROM data_access_records WHERE authorized = 1 AND access_type IN ('read', 'share')
                               AND data_category != 'metadata' AND created_at >= ? AND {scope}""", (since, *sp)):
        groups.setdefault(_access_source(row), []).append(row)
    touched = []
    for src, rows in groups.items():
        customers = {x["subject_user_id"] for x in rows}
        if len(customers) < r["bulk_access_customers"]:
            continue
        sev = "critical" if len(customers) >= 2 * r["bulk_access_customers"] else "high"
        touched.append(upsert_alert(
            "bulk_access", src, sev, "exposed",
            f"{len(customers)} customers' personal data read within {r['window_minutes']} minutes",
            {"customers": len(customers), "records": len(rows), "threshold": r["bulk_access_customers"]},
            [("access", x["id"]) for x in rows], simulation_id, rows[-1]["created_at"]))
    return touched


def detect_bulk_export(simulation_id, now):
    r = rules()
    since = _ts(now - timedelta(minutes=r["window_minutes"]))
    scope, sp = _scope(simulation_id)
    touched = []
    for row in query_all(f"""SELECT * FROM security_request_log WHERE records_returned >= ? AND created_at >= ?
                             AND {scope}""", (r["bulk_export_records"], since, *sp)):
        src = _source_of(row["user_id"], row["role"], row["ip_address"])
        sev = "critical" if row["records_returned"] >= 2 * r["bulk_export_records"] else "high"
        touched.append(upsert_alert(
            "bulk_export", src, sev, "exposed" if row["status"] == 200 else "blocked",
            f"One response returned {row['records_returned']} customers' records ({row['endpoint']})",
            {"records": row["records_returned"], "endpoint": row["endpoint"], "threshold": r["bulk_export_records"]},
            [("request", row["id"])], simulation_id, row["created_at"]))
    return touched


def detect_excessive_requests(simulation_id, now, only_source=None):
    r = rules()
    since = _ts(now - timedelta(seconds=60))
    scope, sp = _scope(simulation_id)
    extra, ep = "", ()
    if only_source:
        extra, ep = ((" AND user_id = ?", (only_source[1],)) if only_source[0] == "user"
                     else (" AND user_id IS NULL AND ip_address = ?", (only_source[1],)))
    groups = {}
    for row in query_all(f"SELECT * FROM security_request_log WHERE created_at >= ? AND {scope}{extra}",
                         (since, *sp, *ep)):
        groups.setdefault(_source_of(row["user_id"], row["role"], row["ip_address"]), []).append(row)
    touched = []
    for src, rows in groups.items():
        if len(rows) < r["rate_limit_per_minute"]:
            continue
        limited = sum(1 for x in rows if x["status"] == 429)
        sev = "high" if len(rows) >= 2 * r["rate_limit_per_minute"] else "medium"
        touched.append(upsert_alert(
            "excessive_requests", src, sev, "blocked" if limited else "attempted",
            f"{len(rows)} requests in 60 seconds (limit {r['rate_limit_per_minute']}); {limited} rejected",
            {"requests": len(rows), "rejected": limited, "limit": r["rate_limit_per_minute"]},
            [("request", x["id"]) for x in rows], simulation_id, rows[-1]["created_at"]))
    return touched


def detect_restricted_access(simulation_id, now):
    r = rules()
    since = _ts(now - timedelta(minutes=r["window_minutes"]))
    scope, sp = _scope(simulation_id)
    groups = {}
    for row in query_all(f"""SELECT * FROM data_access_records WHERE authorized = 0 AND created_at >= ? AND {scope}""",
                         (since, *sp)):
        groups.setdefault(_access_source(row), []).append(row)
    touched = []
    for src, rows in groups.items():
        attempts = {(x["entity_id"], x["subject_user_id"]) for x in rows}
        sev = "high" if len(attempts) >= r["restricted_attempts_high"] else "medium"
        touched.append(upsert_alert(
            "restricted_access", src, sev, "blocked",
            f"{len(attempts)} refused attempt(s) to read other customers' personal data",
            {"attempts": len(attempts), "customers": len({x["subject_user_id"] for x in rows})},
            [("access", x["id"]) for x in rows], simulation_id, rows[-1]["created_at"]))
    return touched


def _other_area(role, path):
    if not role:
        return False
    for other, prefixes in ROLE_AREAS.items():
        if other != role and any(path.startswith(p) for p in prefixes):
            return True
    return False


def detect_out_of_role(simulation_id, now):
    r = rules()
    since = _ts(now - timedelta(minutes=r["window_minutes"]))
    scope, sp = _scope(simulation_id)
    groups = {}
    for row in query_all(f"SELECT * FROM security_request_log WHERE status = 403 AND created_at >= ? AND {scope}",
                         (since, *sp)):
        if _other_area(row["role"], row["path"]):
            groups.setdefault(_source_of(row["user_id"], row["role"], row["ip_address"]), []).append(row)
    touched = []
    for src, rows in groups.items():
        if len(rows) < r["out_of_role_requests"]:
            continue
        sev = "high" if len(rows) >= 3 * r["out_of_role_requests"] else "medium"
        areas = sorted({x["path"].split("/")[2] if x["path"].startswith("/api/") else x["path"].split("/")[1]
                        for x in rows})
        touched.append(upsert_alert(
            "out_of_role", src, sev, "blocked", f"{len(rows)} refused requests into other roles' areas ({', '.join(areas)})",
            {"requests": len(rows), "areas": areas, "threshold": r["out_of_role_requests"]},
            [("request", x["id"]) for x in rows], simulation_id, rows[-1]["created_at"]))
    return touched


def detect_repeated_suspicious(simulation_id, now):
    r = rules()
    since = _ts(now - timedelta(minutes=r["window_minutes"]))
    scope, sp = _scope(simulation_id)
    groups = {}
    for row in query_all(f"SELECT * FROM security_request_log WHERE status IN (401, 404) AND created_at >= ?"
                         f" AND {scope}", (since, *sp)):
        groups.setdefault(_source_of(row["user_id"], row["role"], row["ip_address"]), []).append(row)
    touched = []
    for src, rows in groups.items():
        if len(rows) < r["repeated_failures"]:
            continue
        logins = sum(1 for x in rows if x["path"] in ("/login", "/api/auth/login"))
        sev = "high" if len(rows) >= 3 * r["repeated_failures"] else "medium"
        touched.append(upsert_alert(
            "repeated_suspicious", src, sev, "blocked",
            f"{len(rows)} failed requests in {r['window_minutes']} minutes ({logins} failed sign-ins)",
            {"requests": len(rows), "failed_sign_ins": logins, "not_found": sum(1 for x in rows if x["status"] == 404),
             "threshold": r["repeated_failures"]},
            [("request", x["id"]) for x in rows], simulation_id, rows[-1]["created_at"]))
    return touched


DETECTORS = (detect_bulk_access, detect_bulk_export, detect_excessive_requests, detect_restricted_access,
             detect_out_of_role, detect_repeated_suspicious)


def run_detection(simulation_id=None, now=None):
    now = now or _now()
    touched = set()
    for detector in DETECTORS:
        touched.update(detector(simulation_id, now))
    get_db().commit()
    return sorted(touched)


# ---------------------------------------------------------------------------
# Containment
# ---------------------------------------------------------------------------

CONTAIN_ACTIONS = ("block_user", "block_ip", "revoke_sessions", "mark_contained", "mark_resolved")


def _apply_containment(action, target_type, target, actor, automatic=False, minutes=None, alert=None,
                       incident_id=None, note=None):
    db = get_db()
    simulated = 1 if (alert is not None and alert["is_simulated"]) else 0
    if incident_id and not simulated:
        inc = db.execute("SELECT is_simulated FROM security_incidents WHERE id = ?", (incident_id,)).fetchone()
        simulated = inc["is_simulated"] if inc else 0
    now = utc_now()
    ref = unique_code(db, "containment_actions", "action_ref", lambda: f"CA-{random_code(8)}")
    cur = db.execute("""INSERT INTO containment_actions (action_ref, incident_id, alert_id, action, target_type,
                            target_ref, automatic, note, created_by) VALUES (?,?,?,?,?,?,?,?,?)""",
                     (ref, incident_id, alert["id"] if alert is not None else None, action, target_type,
                      None if target is None else str(target), 1 if automatic else 0, note,
                      actor["id"] if actor else None))
    aid = cur.lastrowid
    if action in ("block_user", "block_ip", "rate_limit"):
        expires = (_now() + timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S") if minutes else None
        db.execute("INSERT INTO security_blocks (kind, target, reason, action_id, is_simulated, expires_at)"
                   " VALUES (?,?,?,?,?,?)", (target_type, str(target), note or action, aid, simulated, expires))
    if action in ("block_user", "revoke_sessions") and target_type == "user" and not simulated:
        db.execute("INSERT INTO session_revocations (user_id, revoked_at, action_id) VALUES (?,?,?)",
                   (int(target), now, aid))
    target_label = None
    if target_type == "user" and target is not None:
        u = db.execute("SELECT public_id FROM users WHERE id = ?", (int(target),)).fetchone()
        target_label = u["public_id"] if u else None
    elif target_type == "ip":
        target_label = target
    sec_audit("containment_" + action, "incident" if incident_id else "alert",
              _ref_of(db, incident_id, alert), {"action_ref": ref, "target_type": target_type, "target": target_label,
                                               "automatic": bool(automatic), "minutes": minutes},
              actor=actor, simulated=simulated, db=db)
    return aid


def _ref_of(db, incident_id, alert):
    if incident_id:
        return db.execute("SELECT incident_ref FROM security_incidents WHERE id = ?", (incident_id,)).fetchone()[0]
    return alert["alert_ref"] if alert is not None else "-"


def contain_incident(ref, action, actor, minutes=None, note=None, target=None):
    db = get_db()
    inc = query_one("SELECT * FROM security_incidents WHERE incident_ref = ?", (ref,))
    if inc is None:
        raise NotFound("Incident not found.")
    if action not in CONTAIN_ACTIONS:
        raise ApiError("Unknown containment action.", 422, "validation_error")
    if action in ("mark_contained", "mark_resolved"):
        new = "contained" if action == "mark_contained" else "resolved"
        if inc["status"] == "resolved" or (new == "contained" and inc["status"] == "contained"):
            raise Conflict(f"Incident is already {inc['status']}.")
        col = "contained_at" if new == "contained" else "resolved_at"
        db.execute(f"UPDATE security_incidents SET status = ?, {col} = ?,"
                   f" contained_at = COALESCE(contained_at, ?) WHERE id = ?", (new, utc_now(), utc_now(), inc["id"]))
        alert_status = "contained" if new == "contained" else "resolved"
        db.execute("UPDATE security_alerts SET status = ? WHERE incident_id = ? AND status IN ('open','acknowledged',"
                   "'contained')", (alert_status, inc["id"]))
        _apply_containment(action, None, None, actor, incident_id=inc["id"], note=note)
        db.commit()
        return get_incident(ref)
    sources = query_all("SELECT DISTINCT source_type, source_ref, actor_user_id FROM security_alerts"
                        " WHERE incident_id = ?", (inc["id"],))
    applied = 0
    for s in sources:
        if action in ("block_user", "revoke_sessions") and s["source_type"] == "user" and s["actor_user_id"]:
            if target and str(target) != s["source_ref"]:
                continue
            _apply_containment(action, "user", s["actor_user_id"], actor, minutes=minutes, incident_id=inc["id"],
                               note=note)
            applied += 1
        elif action == "block_ip" and s["source_type"] == "ip":
            if target and str(target) != s["source_ref"]:
                continue
            _apply_containment("block_ip", "ip", s["source_ref"], actor, minutes=minutes, incident_id=inc["id"],
                               note=note)
            applied += 1
    if action == "block_ip" and target and not applied:  # explicit IP from the admin (e.g. from request evidence)
        _apply_containment("block_ip", "ip", target, actor, minutes=minutes, incident_id=inc["id"], note=note)
        applied = 1
    if not applied:
        raise Conflict("No matching source for that action in this incident.")
    db.commit()
    return get_incident(ref)


def lift_block(block_id, actor):
    db = get_db()
    b = query_one("SELECT * FROM security_blocks WHERE id = ?", (block_id,))
    if b is None or b["lifted_at"]:
        raise NotFound("Active block not found.")
    db.execute("UPDATE security_blocks SET lifted_at = ? WHERE id = ?", (utc_now(), block_id))
    action = query_one("SELECT incident_id, alert_id FROM containment_actions WHERE id = ?", (b["action_id"],)) \
        if b["action_id"] else None
    _apply_containment("lift_block", b["kind"], b["target"], actor,
                       incident_id=action["incident_id"] if action else None, note=f"Lifted block #{block_id}")
    db.commit()


def set_alert_status(ref, status, actor):
    if status not in ("acknowledged", "resolved", "false_positive"):
        raise ApiError("Unknown status.", 422, "validation_error")
    db = get_db()
    a = query_one("SELECT * FROM security_alerts WHERE alert_ref = ?", (ref,))
    if a is None:
        raise NotFound("Alert not found.")
    db.execute("UPDATE security_alerts SET status = ? WHERE id = ?", (status, a["id"]))
    sec_audit("alert_" + status, "alert", ref, {"from": a["status"]}, actor=actor, simulated=a["is_simulated"], db=db)
    db.commit()
    return get_alert(ref)


def escalate_alert(ref, actor):
    db = get_db()
    a = query_one("SELECT * FROM security_alerts WHERE alert_ref = ?", (ref,))
    if a is None:
        raise NotFound("Alert not found.")
    if a["incident_id"] is None:
        _attach_incident(a)
        db.commit()
    return get_alert(ref)


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------

def _alert_view(row):
    d = dict(row)
    d["details"] = json.loads(d["details"] or "{}")
    d["rule_label"] = RULE_LABELS.get(d["rule"], d["rule"])
    inc = query_one("SELECT incident_ref FROM security_incidents WHERE id = ?", (d["incident_id"],)) \
        if d["incident_id"] else None
    d["incident_ref"] = inc["incident_ref"] if inc else None
    sim = query_one("SELECT simulation_ref FROM breach_simulations WHERE id = ?", (d["simulation_id"],)) \
        if d["simulation_id"] else None
    d["simulation_ref"] = sim["simulation_ref"] if sim else None
    for k in ("fingerprint", "actor_user_id", "incident_id", "simulation_id"):
        d.pop(k, None)
    return d


def list_alerts(simulated=None, status=None, severity=None, limit=200):
    sql, params, where = "SELECT * FROM security_alerts", [], []
    if simulated is not None:
        where.append("is_simulated = ?")
        params.append(1 if simulated else 0)
    if status:
        where.append("status = ?")
        params.append(status)
    if severity:
        where.append("severity = ?")
        params.append(severity)
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY last_seen DESC, id DESC LIMIT ?"
    params.append(limit)
    return [_alert_view(r) for r in query_all(sql, params)]


def get_alert(ref):
    row = query_one("SELECT * FROM security_alerts WHERE alert_ref = ?", (ref,))
    if row is None:
        raise NotFound("Alert not found.")
    d = _alert_view(row)
    d["evidence"] = evidence_summary(row["id"])
    return d


def evidence_summary(alert_id):
    access = query_all("""SELECT a.id, a.created_at, a.service_code, a.location_code, a.data_category, a.fields,
                                 a.authorized, a.entity_type, a.entity_id, cp.customer_code
                          FROM alert_evidence e JOIN data_access_records a ON a.id = e.source_id
                          LEFT JOIN customer_profiles cp ON cp.user_id = a.subject_user_id
                          WHERE e.alert_id = ? AND e.source = 'access' ORDER BY a.id LIMIT 200""", (alert_id,))
    requests = query_all("""SELECT r.id, r.created_at, r.method, r.path, r.endpoint, r.status, r.records_returned,
                                   r.ip_address FROM alert_evidence e JOIN security_request_log r ON r.id = e.source_id
                            WHERE e.alert_id = ? AND e.source = 'request' ORDER BY r.id LIMIT 200""", (alert_id,))
    out = {"access": [], "requests": [dict(r) for r in requests]}
    for a in access:
        d = dict(a)
        d["fields"] = json.loads(d["fields"] or "[]")
        d["outcome"] = "exposed" if d.pop("authorized") else "blocked"
        out["access"].append(d)
    return out


def list_incidents(simulated=None, limit=100):
    sql, params = "SELECT * FROM security_incidents", []
    if simulated is not None:
        sql += " WHERE is_simulated = ?"
        params.append(1 if simulated else 0)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(limit)
    out = []
    for r in query_all(sql, params):
        d = dict(r)
        d["alerts"] = query_one("SELECT COUNT(*) AS n FROM security_alerts WHERE incident_id = ?", (r["id"],))["n"]
        out.append(d)
    return out


def get_incident(ref):
    inc = query_one("SELECT * FROM security_incidents WHERE incident_ref = ?", (ref,))
    if inc is None:
        raise NotFound("Incident not found.")
    d = dict(inc)
    d["alerts"] = [_alert_view(a) for a in query_all("SELECT * FROM security_alerts WHERE incident_id = ? ORDER BY id",
                                                     (inc["id"],))]
    d["actions"] = [dict(a) for a in query_all(
        """SELECT c.action_ref, c.action, c.target_type, c.automatic, c.note, c.created_at, u.email AS by_email
           FROM containment_actions c LEFT JOIN users u ON u.id = c.created_by WHERE c.incident_id = ? ORDER BY c.id""",
        (inc["id"],))]
    sim = query_one("SELECT simulation_ref, scenario FROM breach_simulations WHERE id = ?", (inc["simulation_id"],)) \
        if inc["simulation_id"] else None
    d["simulation"] = dict(sim) if sim else None
    return d


def list_blocks(include_lifted=False):
    sql = """SELECT b.*, u.public_id AS user_ref, u.role AS user_role FROM security_blocks b
             LEFT JOIN users u ON b.kind = 'user' AND u.id = CAST(b.target AS INTEGER)"""
    if not include_lifted:
        sql += " WHERE b.lifted_at IS NULL AND (b.expires_at IS NULL OR b.expires_at > datetime('now'))"
    return [dict(r) for r in query_all(sql + " ORDER BY b.id DESC")]


def stats():
    def n(sql, p=()):
        return query_one(sql, p)[0]
    return {
        "open_alerts": n("SELECT COUNT(*) FROM security_alerts WHERE is_simulated = 0 AND status IN ('open','acknowledged')"),
        "critical": n("SELECT COUNT(*) FROM security_alerts WHERE is_simulated = 0 AND severity IN ('high','critical')"
                      " AND status IN ('open','acknowledged')"),
        "open_incidents": n("SELECT COUNT(*) FROM security_incidents WHERE is_simulated = 0 AND status = 'open'"),
        "active_blocks": n("SELECT COUNT(*) FROM security_blocks WHERE is_simulated = 0 AND lifted_at IS NULL"
                           " AND (expires_at IS NULL OR expires_at > datetime('now'))"),
        "simulated_alerts": n("SELECT COUNT(*) FROM security_alerts WHERE is_simulated = 1"),
        "requests_24h": n("SELECT COUNT(*) FROM security_request_log WHERE is_simulated = 0"
                          " AND created_at >= datetime('now', '-1 day')"),
        "denied_24h": n("SELECT COUNT(*) FROM security_request_log WHERE is_simulated = 0 AND status IN (401, 403)"
                        " AND created_at >= datetime('now', '-1 day')"),
    }


# ---------------------------------------------------------------------------
# Simulation mode
# ---------------------------------------------------------------------------

SCENARIOS = {
    "bulk_export": "Compromised staff session exports every customer account through the admin users API",
    "credential_stuffing": "Burst of failed sign-ins from one network address",
    "cross_store_probe": "A store account probes other stores' orders (refused by access control)",
    "api_flood": "Automated client floods the API",
    "privilege_escalation": "Customer-level session repeatedly tries admin APIs",
}


def _sim_request(db, sim_id, ip, method, path, endpoint, status, when, role=None, records=None):
    cur = db.execute("""INSERT INTO security_request_log (user_id, role, ip_address, method, path, endpoint, status,
                            records_returned, is_simulated, simulation_id, created_at) VALUES (NULL,?,?,?,?,?,?,?,1,?,?)""",
                     (role, ip, method, path, endpoint, status, records, sim_id, when))
    return cur.lastrowid


def start_simulation(scenario, actor, size=None):
    """Inject tagged telemetry against real records and run the detectors in an isolated scope."""
    from modules.data_access import record_access
    if scenario not in SCENARIOS:
        raise ApiError("Unknown scenario.", 422, "validation_error",
                       {"scenario": "Choose one of: " + ", ".join(SCENARIOS)})
    db = get_db()
    now = utc_now()
    ref = unique_code(db, "breach_simulations", "simulation_ref",
                      lambda: f"SIM-{now[2:4]}{now[5:7]}{now[8:10]}-{random_code(6)}")
    r = rules()
    cur = db.execute("INSERT INTO breach_simulations (simulation_ref, scenario, parameters, started_by) VALUES (?,?,?,?)",
                     (ref, scenario, json.dumps({"size": size}), actor["id"] if actor else None))
    sim_id = cur.lastrowid
    sec_audit("simulation_started", "simulation", ref, {"scenario": scenario}, actor=actor, simulated=True, db=db)
    ip = SIM_IP_PREFIX + str(random.randint(10, 250))
    base = _now() - timedelta(minutes=4)
    at = lambda s: _ts(base + timedelta(seconds=s))  # noqa: E731
    sim_actor = {"id": None, "role": "simulated_attacker"}
    reason = f"sim:{ip} {SCENARIOS[scenario]}"

    # Real customers with real orders; nothing about them is changed.
    orders = query_all("""SELECT o.order_number, o.customer_id, o.business_id FROM orders o
                          JOIN users u ON u.id = o.customer_id WHERE u.is_active = 1 ORDER BY o.id DESC""")
    if scenario == "bulk_export":
        customers = query_all("SELECT id, public_id FROM users WHERE role = 'customer' AND is_active = 1 ORDER BY id")
        if not customers:
            raise Conflict("No customers exist to simulate against.")
        if size:
            customers = customers[:size]
        _sim_request(db, sim_id, ip, "GET", "/api/admin/users", "admin.api_users", 200, at(1), "admin", len(customers))
        for c in customers:  # every row the export would have returned
            record_access(c["id"], "admin_console", "users", ["name", "email"], entity_type="public_id",
                          entity_id=c["public_id"], actor=sim_actor, reason=reason, commit=False,
                          simulation_id=sim_id, created_at=at(1), fields=["full_name", "email"])
    elif scenario == "credential_stuffing":
        n = size or r["repeated_failures"] * 3
        for i in range(n):
            _sim_request(db, sim_id, ip, "POST", "/api/auth/login", "auth.api_login", 401, at(i * 3))
    elif scenario == "cross_store_probe":
        n = size or max(r["repeated_failures"], r["restricted_attempts_high"]) + 2
        for i, o in enumerate(orders[:n]):
            _sim_request(db, sim_id, ip, "GET", f"/api/business/orders/{o['order_number']}", "business.api_order", 404,
                         at(i * 4), "business")
            record_access(o["customer_id"], "business_dashboard", "orders", ["name", "address", "purchase_history"],
                          entity_type="order", entity_id=o["order_number"], authorized=False, actor=sim_actor,
                          reason=reason, commit=False, simulation_id=sim_id, created_at=at(i * 4))
    elif scenario == "api_flood":
        n = size or r["rate_limit_per_minute"] * 2 + 10
        for i in range(n):
            status = 200 if i < r["rate_limit_per_minute"] else 429
            _sim_request(db, sim_id, ip, "GET", "/api/catalog/products", "customer.api_products", status,
                         _ts(_now() - timedelta(seconds=50) + timedelta(milliseconds=i * 150)), "customer")
    elif scenario == "privilege_escalation":
        n = size or r["out_of_role_requests"] * 3
        paths = ["/api/admin/users", "/api/admin/stats", "/api/admin/footprint", "/api/admin/consent/summary"]
        for i in range(n):
            _sim_request(db, sim_id, ip, "GET", paths[i % len(paths)], None, 403, at(i * 5), "customer")
    db.commit()
    alerts = run_detection(simulation_id=sim_id)
    db.execute("UPDATE breach_simulations SET status = 'completed', ended_at = ? WHERE id = ?", (utc_now(), sim_id))
    sec_audit("simulation_completed", "simulation", ref, {"alerts": len(alerts)}, actor=actor, simulated=True, db=db)
    db.commit()
    return get_simulation(ref)


def get_simulation(ref):
    s = query_one("SELECT * FROM breach_simulations WHERE simulation_ref = ?", (ref,))
    if s is None:
        raise NotFound("Simulation not found.")
    d = dict(s)
    d["alerts"] = [_alert_view(a) for a in query_all("SELECT * FROM security_alerts WHERE simulation_id = ?", (s["id"],))]
    d["incidents"] = [r["incident_ref"] for r in query_all(
        "SELECT incident_ref FROM security_incidents WHERE simulation_id = ?", (s["id"],))]
    d.pop("started_by", None)
    return d


def list_simulations(limit=20):
    return [dict(r) for r in query_all("SELECT simulation_ref, scenario, status, started_at, ended_at"
                                       " FROM breach_simulations ORDER BY id DESC LIMIT ?", (limit,))]


def register(app):
    app.before_request(before_request)
    app.after_request(after_request)

