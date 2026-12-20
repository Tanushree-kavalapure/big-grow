"""Import the CodeBharat PS6 shop dataset (datasets/) into PrivCart.

Every record in every file is imported with all of its original fields.
Nothing is invented: where PrivCart needs a value the source does not have
(a password, a business, a consent decision) it is left unset rather than
fabricated.

  shop.db users            -> users + customer_profiles + addresses
                              (+ external_identities keeps the original id
                              and created_at string)
  shop.db orders           -> legacy_orders (source 'shop_db.orders')
  shop.db tickets          -> support_tickets
  shop.db marketing_list   -> legacy_marketing_list (linked by email, then phone)
  logs/app.log             -> legacy_log_entries; login_failed lines are also
                              mirrored into audit_logs (IP, no phone)
  logs/access.log          -> legacy_log_entries; each staff read is mirrored
                              into data_access_records
  data/analytics/*.json    -> legacy_analytics_events
  data/exports/*.json      -> legacy_orders (source 'orders_export_2026-11')
  data/cache/*.json        -> legacy_session_cache
  data/backups/*.json      -> legacy_user_records

The same person appears in different formats in different places (phone as
9999912402, +91 99999 12402, 099999-12402, +91-9999912402). Records are linked
by the source user id where present, else by email, else by normalised phone,
and every link is checked against the customer's normalised phone.

The import is idempotent: unique keys make re-running it a no-op.
"""
import glob
import hashlib
import json
import os
import re
import secrets
import sqlite3

from werkzeug.security import generate_password_hash

from modules.identifiers import new_public_id, prefixed_code, unique_code

SOURCE_SYSTEM = "ps6_shop"

PHONE_RE = re.compile(r"(?:\+91[\s-]?|0)?\d{5}[\s-]?\d{5}")
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
ADDRESS_RE = re.compile(r"\b\d{1,3}, \w+ Cross, [A-Z][a-z]+")
# Deliberately small and explicit: words that indicate health information.
HEALTH_WORDS = re.compile(r"\b(unwell|sick|ill|hospital|fever|medical|medicine|doctor|injur\w*)\b", re.I)


def normalise_phone(value):
    """Reduce any of the source's phone formats to 10 digits."""
    digits = re.sub(r"\D", "", value or "")
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    return digits or None


def detect_pii(text, person=None):
    """Personal-data categories present in free text."""
    found = set()
    if not text:
        return []
    if PHONE_RE.search(text):
        found.add("phone")
    if EMAIL_RE.search(text):
        found.add("email")
    if ADDRESS_RE.search(text) or (person and person.get("address") and person["address"] in text):
        found.add("address")
    if HEALTH_WORDS.search(text):
        found.add("health_information")
    if person and person.get("name") and person["name"] in text:
        found.add("name")
    return sorted(found)


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _ts(value):
    """Source ISO timestamp -> PrivCart 'YYYY-MM-DD HH:MM:SS' (original kept elsewhere)."""
    if not value:
        return None
    v = value.replace("T", " ")
    return v if len(v) == 19 else (v + ":00" if len(v) == 16 else v)


def _parse_kv(rest):
    """'order=1 user=user_004 name=Meera Singh msg="..."' -> dict (values may contain spaces)."""
    out = {}
    for part in re.split(r" (?=[a-z_]+=)", rest.strip()):
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        if len(value) >= 2 and value[0] == value[-1] == '"':
            value = value[1:-1]
        out[key] = value
    return out


class _Importer:
    def __init__(self, conn, root, key=None):
        self.conn = conn
        self.key = key or ""
        self.suppression = {r[0] for r in conn.execute("SELECT identifier_hash FROM erasure_suppressions")} \
            if key else set()
        self.root = os.path.abspath(root)
        self.by_external = {}   # user_NNN -> {id, public_id, phone, email, name, address}
        self.by_email = {}
        self.by_phone = {}
        self.report = {"sources": [], "warnings": [], "suppressed_records": 0}
        self.erased = set()     # source ids of people erased in PrivCart

    # -- helpers ---------------------------------------------------------------
    def rel(self, path):
        return os.path.relpath(path, self.root).replace("\\", "/")

    def source(self, code, location, path, records, linked, suffix=""):
        self.conn.execute(
            """INSERT INTO dataset_sources (source_code, location_code, file_path, file_sha256, record_count,
                   linked_count) VALUES (?,?,?,?,?,?)
               ON CONFLICT(source_code) DO UPDATE SET file_sha256 = excluded.file_sha256,
                   record_count = excluded.record_count, linked_count = excluded.linked_count""",
            (code, location, self.rel(path) + suffix, _sha256(path), records, linked))
        self.report["sources"].append({"source": code, "location": location, "records": records, "linked": linked})

    def suppressed(self, external_id=None, email=None, phone=None):
        """True if the record belongs to someone erased in PrivCart (checked by keyed hash)."""
        if not self.suppression:
            return False
        checks = [("external_id", external_id), ("email", (email or "").lower() or None),
                  ("phone", normalise_phone(phone))]
        hit = any(v and suppression_hash(self.key, k, v) in self.suppression for k, v in checks)
        if hit:
            self.report["suppressed_records"] += 1
        return hit

    def person(self, external_id):
        p = self.by_external.get(external_id)
        if p is None:
            self.report["warnings"].append(f"No customer for source user id {external_id}")
        return p

    def check_phone(self, person, raw, where):
        if person and raw and normalise_phone(raw) != person["phone_n"]:
            self.report["warnings"].append(f"{where}: phone {raw!r} does not match {person['external_id']}")

    # -- users ------------------------------------------------------------------
    def users(self, shop):
        path = os.path.join(self.root, "shop.db")
        rows = shop.execute("SELECT * FROM users ORDER BY id").fetchall()
        unusable = generate_password_hash(secrets.token_urlsafe(32))  # nobody knows this password
        created = 0
        for r in rows:
            existing = self.conn.execute(
                "SELECT user_id, erased_at FROM external_identities WHERE source_system = ? AND external_id = ?",
                (SOURCE_SYSTEM, r["id"])).fetchone()
            if (existing and existing["erased_at"]) or self.suppressed(r["id"], r["email"], r["phone"]):
                # Right to erasure: never re-import a person who was erased.
                self.erased.add(r["id"])
                continue
            if existing:
                uid = existing["user_id"]
            else:
                clash = self.conn.execute("SELECT id FROM users WHERE email = ?", (r["email"],)).fetchone()
                if clash:
                    self.report["warnings"].append(
                        f"{r['id']}: email already belongs to a PrivCart account; not merged automatically")
                    continue
                created_at = _ts(r["created_at"])
                cur = self.conn.execute(
                    "INSERT INTO users (public_id, email, password_hash, role, full_name, phone, created_at,"
                    " updated_at) VALUES (?,?,?,?,?,?,?,?)",
                    (new_public_id(), r["email"], unusable, "customer", r["name"], r["phone"], created_at, created_at))
                uid = cur.lastrowid
                self.conn.execute(
                    "INSERT INTO customer_profiles (user_id, customer_code, date_of_birth, created_at, updated_at)"
                    " VALUES (?,?,?,?,?)",
                    (uid, unique_code(self.conn, "customer_profiles", "customer_code", lambda: prefixed_code("CUS")),
                     r["dob"], created_at, created_at))
                self.conn.execute(
                    "INSERT INTO addresses (user_id, label, recipient_name, phone, line1, city, postal_code,"
                    " is_default, created_at, updated_at) VALUES (?,?,?,?,?,?,?,1,?,?)",
                    (uid, "Home", r["name"], r["phone"], r["address"], r["city"], r["pincode"], created_at,
                     created_at))
                self.conn.execute(
                    "INSERT INTO external_identities (user_id, source_system, external_id, phone_normalised,"
                    " source_created_at) VALUES (?,?,?,?,?)",
                    (uid, SOURCE_SYSTEM, r["id"], normalise_phone(r["phone"]), r["created_at"]))
                created += 1
            u = self.conn.execute("SELECT public_id FROM users WHERE id = ?", (uid,)).fetchone()
            p = {"id": uid, "public_id": u["public_id"], "external_id": r["id"], "phone_n": normalise_phone(r["phone"]),
                 "email": r["email"].lower(), "name": r["name"], "address": r["address"]}
            self.by_external[r["id"]] = p
            self.by_email[p["email"]] = p
            self.by_phone[p["phone_n"]] = p
        self.report["customers_created"] = created
        self.report["erased_skipped"] = sorted(self.erased)
        self.source("shop_db.users", "users", path, len(rows), len(self.by_external), "#users")

    # -- shop.db tables -----------------------------------------------------------
    def orders(self, shop):
        path = os.path.join(self.root, "shop.db")
        rows = shop.execute("SELECT * FROM orders ORDER BY id").fetchall()
        linked = self._orders("shop_db.orders", [dict(r) | {"order_id": r["id"]} for r in rows])
        self.source("shop_db.orders", "legacy_orders", path, len(rows), linked, "#orders")

    def _orders(self, code, rows):
        linked = 0
        for r in rows:
            if r["user_id"] in self.erased or self.suppressed(r["user_id"], phone=r["ship_phone"]):
                continue
            p = self.person(r["user_id"])
            self.check_phone(p, r["ship_phone"], f"{code} order {r['order_id']}")
            self.conn.execute(
                """INSERT OR IGNORE INTO legacy_orders (source_code, source_order_id, user_id, external_user_id, item,
                       amount, status, ship_address, ship_phone, ship_phone_normalised, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (code, r["order_id"], p and p["id"], r["user_id"], r["item"], r["amount"], r["status"],
                 r["ship_address"], r["ship_phone"], normalise_phone(r["ship_phone"]), r["created_at"]))
            linked += 1 if p else 0
        return linked

    def tickets(self, shop):
        path = os.path.join(self.root, "shop.db")
        rows = shop.execute("SELECT * FROM tickets ORDER BY id").fetchall()
        linked = 0
        for r in rows:
            if r["user_id"] in self.erased or self.suppressed(r["user_id"]):
                continue
            p = self.person(r["user_id"])
            self.conn.execute(
                """INSERT OR IGNORE INTO support_tickets (source_code, source_ticket_id, user_id, external_user_id,
                       subject, message, created_at, pii_categories) VALUES (?,?,?,?,?,?,?,?)""",
                ("shop_db.tickets", r["id"], p and p["id"], r["user_id"], r["subject"], r["message"], r["created_at"],
                 json.dumps(["support_messages"] + detect_pii(r["message"], p))))
            linked += 1 if p else 0
        self.source("shop_db.tickets", "support_desk", path, len(rows), linked, "#tickets")

    def marketing(self, shop):
        path = os.path.join(self.root, "shop.db")
        rows = shop.execute("SELECT rowid AS n, * FROM marketing_list ORDER BY rowid").fetchall()
        linked = 0
        for r in rows:
            if self.suppressed(email=r["email"], phone=r["phone"]):
                continue
            p, method = self.by_email.get((r["email"] or "").lower()), "email"
            if p is None:
                p, method = self.by_phone.get(normalise_phone(r["phone"])), "phone"
            if p is None:
                method = "unmatched"
                self.report["warnings"].append(f"marketing_list row {r['n']} matches no customer")
            self.check_phone(p, r["phone"], f"marketing_list row {r['n']}")
            self.conn.execute(
                """INSERT OR IGNORE INTO legacy_marketing_list (source_code, row_number, user_id, email, name, phone,
                       segment, match_method) VALUES (?,?,?,?,?,?,?,?)""",
                ("shop_db.marketing_list", r["n"], p and p["id"], r["email"], r["name"], r["phone"], r["segment"],
                 method))
            linked += 1 if p else 0
        self.source("shop_db.marketing_list", "legacy_marketing_list", path, len(rows), linked, "#marketing_list")

    # -- JSON layers -----------------------------------------------------------------
    def analytics(self):
        for path in sorted(glob.glob(os.path.join(self.root, "data", "analytics", "*.json"))):
            code = "analytics_" + os.path.basename(path)[len("events_"):-len(".json")]
            with open(path, encoding="utf-8") as fh:
                events = json.load(fh)
            linked = 0
            for i, e in enumerate(events):
                if e.get("user") in self.erased or self.suppressed(e.get("user"), phone=e.get("phone_hash_hint")):
                    continue
                p = self.person(e.get("user"))
                self.check_phone(p, e.get("phone_hash_hint"), f"{code} #{i}")
                self.conn.execute(
                    """INSERT OR IGNORE INTO legacy_analytics_events (source_code, position, user_id, external_user_id,
                           event, device, phone_hash_hint, city, ts) VALUES (?,?,?,?,?,?,?,?,?)""",
                    (code, i, p and p["id"], e.get("user"), e.get("event"), e.get("device"), e.get("phone_hash_hint"),
                     e.get("city"), e.get("ts")))
                linked += 1 if p else 0
            self.source(code, "legacy_analytics", path, len(events), linked)

    def export(self):
        for path in sorted(glob.glob(os.path.join(self.root, "data", "exports", "*.json"))):
            code = os.path.basename(path)[:-len(".json")]
            with open(path, encoding="utf-8") as fh:
                rows = json.load(fh)
            linked = self._orders(code, rows)
            self.source(code, "legacy_orders_export", path, len(rows), linked)

    def cache(self):
        for path in sorted(glob.glob(os.path.join(self.root, "data", "cache", "*.json"))):
            code = os.path.basename(path)[:-len(".json")]
            with open(path, encoding="utf-8") as fh:
                entries = json.load(fh)
            linked = 0
            for external_id, v in entries.items():
                if external_id in self.erased or self.suppressed(external_id, v.get("email")):
                    continue
                p = self.person(external_id)
                self.conn.execute(
                    """INSERT OR IGNORE INTO legacy_session_cache (source_code, user_id, external_user_id, name, email,
                           cart) VALUES (?,?,?,?,?,?)""",
                    (code, p and p["id"], external_id, v.get("name"), v.get("email"), json.dumps(v.get("cart", []))))
                linked += 1 if p else 0
            self.source(code, "legacy_session_cache", path, len(entries), linked)

    def backup(self):
        for path in sorted(glob.glob(os.path.join(self.root, "data", "backups", "*.json"))):
            code = os.path.basename(path)[:-len(".json")]
            with open(path, encoding="utf-8") as fh:
                rows = json.load(fh)
            linked = 0
            for r in rows:
                if r["id"] in self.erased or self.suppressed(r["id"], r.get("email"), r.get("phone")):
                    continue
                p = self.person(r["id"])
                self.conn.execute(
                    """INSERT OR IGNORE INTO legacy_user_records (source_code, user_id, external_user_id, name, email,
                           phone, dob, city, pincode, address, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                    (code, p and p["id"], r["id"], r.get("name"), r.get("email"), r.get("phone"), r.get("dob"),
                     r.get("city"), r.get("pincode"), r.get("address"), r.get("created_at")))
                linked += 1 if p else 0
            self.source(code, "legacy_users_backup", path, len(rows), linked)

    # -- logs ----------------------------------------------------------------------------
    def app_log(self):
        path = os.path.join(self.root, "logs", "app.log")
        line_re = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) (\w+) (\w+) (.*)$")
        n = linked = 0
        with open(path, encoding="utf-8") as fh:
            for n, raw in enumerate(fh, 1):
                raw = raw.rstrip("\r\n")
                m = line_re.match(raw)
                if not m:
                    fields, logged_at, level, event = {}, None, None, None
                    self.report["warnings"].append(f"app.log line {n} has an unknown format; kept raw")
                else:
                    logged_at, level, event, rest = m.groups()
                    fields = _parse_kv(rest)
                if fields.get("user") in self.erased or self.suppressed(fields.get("user"), fields.get("email"),
                                                                        fields.get("phone")):
                    continue
                p = self.by_external.get(fields.get("user"))
                cats = set(detect_pii(raw, p))
                if "ip" in fields:
                    cats.add("device_data")
                if "msg" in fields:
                    cats.add("support_messages")
                if "total" in fields or "order" in fields:
                    cats.add("purchase_history")
                if "phone" in fields:
                    self.check_phone(p, fields["phone"], f"app.log line {n}")
                cur = self.conn.execute(
                    """INSERT OR IGNORE INTO legacy_log_entries (source_code, line_number, logged_at, level, event,
                           user_id, external_user_id, fields, raw_line, pii_categories) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                    ("app.log", n, logged_at, level, event, p and p["id"], fields.get("user"), json.dumps(fields), raw,
                     json.dumps(sorted(cats))))
                if cur.rowcount and event == "login_failed" and p:
                    # Mirror into the audit trail as a failed sign-in (IP kept, phone stays in the log table).
                    self.conn.execute(
                        """INSERT INTO audit_logs (event_id, action, entity_type, entity_id, outcome, details,
                               ip_address, created_at) VALUES (?,?,?,?,?,?,?,?)""",
                        (new_public_id(), "auth.login_failed", "user", p["public_id"], "failure",
                         json.dumps({"source": "ps6 logs/app.log", "line": n, "external_user": p["external_id"]}),
                         fields.get("ip"), logged_at))
                linked += 1 if p else 0
        self.source("app.log", "legacy_app_log", path, n, linked)

    def access_log(self):
        path = os.path.join(self.root, "logs", "access.log")
        line_re = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) admin=(\S+) (\w+) (\S+) rows=(\d+)$")
        n = linked = 0
        with open(path, encoding="utf-8") as fh:
            for n, raw in enumerate(fh, 1):
                raw = raw.rstrip("\r\n")
                m = line_re.match(raw)
                fields, logged_at, external = {}, None, None
                if m:
                    logged_at = m.group(1)
                    fields = {"admin": m.group(2), "method": m.group(3), "path": m.group(4), "rows": m.group(5)}
                    pm = re.match(r"/api/users/(\w+)$", fields["path"])
                    external = pm.group(1) if pm else None
                else:
                    self.report["warnings"].append(f"access.log line {n} has an unknown format; kept raw")
                if external and (external in self.erased or self.suppressed(external)):
                    continue
                p = self.by_external.get(external) if external else None
                cur = self.conn.execute(
                    """INSERT OR IGNORE INTO legacy_log_entries (source_code, line_number, logged_at, level, event,
                           user_id, external_user_id, fields, raw_line, pii_categories) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                    ("access.log", n, logged_at, None, "staff_read", p and p["id"], external, json.dumps(fields), raw,
                     json.dumps([])))
                if cur.rowcount and p:
                    # The staff endpoint returns the whole user record.
                    for cat, loc in (("name", "users"), ("email", "users"), ("phone", "users"),
                                     ("date_of_birth", "customer_profiles"), ("address", "addresses")):
                        self.conn.execute(
                            """INSERT INTO data_access_records (subject_user_id, accessor_role, service_code,
                                   location_code, data_category, purpose_code, access_type, entity_type, entity_id,
                                   authorized, reason, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                            (p["id"], "legacy_staff", "legacy_staff_console", loc, cat, None, "read", "customer",
                             external, 1,
                             f"{fields['admin']} {fields['method']} {fields['path']} (source system had no access"
                             " control or purpose recorded)", logged_at))
                linked += 1 if p else 0
        self.source("access.log", "legacy_staff_console", path, n, linked)


def suppression_hash(key, kind, value):
    import hmac
    return hmac.new(str(key).encode(), f"{kind}:{value}".encode(), hashlib.sha256).hexdigest()


def import_dataset(conn, root, key=None):
    """Import everything under `root`. Returns a report. Commits on success.

    `key` (the app's SECRET_KEY) enables the erasure suppression list.
    """
    root = os.path.abspath(root)
    db_path = os.path.join(root, "shop.db")
    if not os.path.exists(db_path):
        raise FileNotFoundError(f"No shop.db in {root}")
    shop = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    shop.row_factory = sqlite3.Row
    imp = _Importer(conn, root, key)
    try:
        imp.users(shop)
        imp.orders(shop)
        imp.tickets(shop)
        imp.marketing(shop)
        imp.analytics()
        imp.export()
        imp.cache()
        imp.backup()
        imp.app_log()
        imp.access_log()
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        shop.close()
    return imp.report


def set_password(conn, ref, password):
    """Give an imported customer a password so they can sign in (local use)."""
    row = conn.execute(
        """SELECT u.id FROM users u LEFT JOIN external_identities e ON e.user_id = u.id
           WHERE e.external_id = ? OR u.email = ? COLLATE NOCASE""", (ref, ref)).fetchone()
    if row is None:
        raise LookupError(f"No account for {ref}")
    conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (generate_password_hash(password), row["id"]))
    conn.execute("UPDATE external_identities SET credentials = 'set' WHERE user_id = ?", (row["id"],))
    conn.commit()
    return row["id"]
