"""Data Footprint & Lineage engine.

For one customer, every storage location in `data_inventory` is queried for
rows that actually hold that customer's data. The declared flows in
`data_lineage` are kept only where real records support both ends, and real
accesses from `data_access_records` are overlaid on them.

The result describes *where* data is, *why*, *who uses it* and *its status*:
counts, categories, purposes and timestamps, never the personal values
themselves. That keeps the admin lineage view from becoming a back door to
raw personal data.

Statuses come from records, not assumptions:
  stored               rows exist, nothing is actively using them
  active_processing    rows are in use now (active order or delivery, live
                       cache, active third-party share) under a valid basis
  restricted           rows exist but the consent their purpose needs is
                       withdrawn or missing, so processing has stopped
  unauthorised_access  a denied access attempt is on record
  pending_erasure / erased   reserved for the erasure engine (later branch);
                       never shown until records support them
"""
import json

from database.db import query_all, query_one
from database.reference_data import DATA_CATEGORIES
from modules.api import NotFound
from modules.erasure import ERASED
from modules.consent import current_records, is_minor, list_purposes, permissions

STATUSES = {
    "stored": {"label": "Stored", "supported": True},
    "active_processing": {"label": "Active Processing", "supported": True},
    "restricted": {"label": "Restricted", "supported": True},
    "pending_erasure": {"label": "Pending Erasure", "supported": True},
    "erased": {"label": "Erased", "supported": True},
    "unauthorised_access": {"label": "Unauthorised Access", "supported": True},
}
PRECEDENCE = ["unauthorised_access", "pending_erasure", "restricted", "active_processing", "stored", "erased"]
ACTIVE_ORDER = "('placed','accepted','preparing','ready_for_pickup','picked_up','out_for_delivery')"
ACTIVE_DELIVERY = "('assigned','accepted','picked_up','out_for_delivery')"


def resolve_customer(ref):
    """Find a customer by internal ID (CUS-XXXXXX), public UUID or imported source ID (user_402)."""
    ref = (ref or "").strip()
    row = query_one(
        """SELECT u.id, u.public_id, u.created_at, u.is_active, cp.customer_code, e.external_id FROM users u
           JOIN customer_profiles cp ON cp.user_id = u.id
           LEFT JOIN external_identities e ON e.user_id = u.id
           WHERE u.role = 'customer' AND (cp.customer_code = ? COLLATE NOCASE OR u.public_id = ?
                                          OR e.external_id = ? COLLATE NOCASE)""", (ref, ref, ref))
    if row is None:
        raise NotFound("No customer with that ID.")
    return row


def _one(sql, params):
    row = query_one(sql, params)
    return (row[0] or 0) if row else 0


# ---------------------------------------------------------------------------
# Discovery: (location, category) -> {records, active}
# ---------------------------------------------------------------------------

def discover(uid):
    found = {}

    def add(location, category, records, active=0, note=None):
        if records:
            found[(location, category)] = {"records": records, "active": active, "note": note}

    user = query_one("SELECT full_name, email, phone, is_active FROM users WHERE id = ?", (uid,))
    if user:
        live = 1 if user["is_active"] else 0
        add("users", "name", 1 if user["full_name"] and user["full_name"] != ERASED else 0, live)
        add("users", "email", 1 if user["email"] and not user["email"].endswith("@erased.invalid") else 0, live)
        add("users", "phone", 1 if user["phone"] else 0, live)
    add("customer_profiles", "name",
        _one("SELECT COUNT(*) FROM customer_profiles WHERE user_id = ? AND preferred_name IS NOT NULL", (uid,)), 1)
    add("customer_profiles", "date_of_birth",
        _one("SELECT COUNT(*) FROM customer_profiles WHERE user_id = ? AND date_of_birth IS NOT NULL", (uid,)), 1)

    live_addr = _one("SELECT COUNT(*) FROM addresses WHERE user_id = ? AND is_deleted = 0", (uid,))
    all_addr = _one("SELECT COUNT(*) FROM addresses WHERE user_id = ?", (uid,))
    note = f"{all_addr - live_addr} deleted address(es) kept for order history" if all_addr > live_addr else None
    for cat in ("address", "phone", "name"):
        add("addresses", cat, all_addr, live_addr, note)

    add("shopping_preferences", "shopping_preferences",
        _one("SELECT COUNT(*) FROM shopping_preferences WHERE user_id = ?", (uid,)), 1)
    add("consent_records", "marketing_preferences",
        _one("SELECT COUNT(*) FROM consent_records WHERE user_id = ? AND purpose = 'promotional_communication'",
             (uid,)), 1)

    orders = _one("SELECT COUNT(*) FROM orders WHERE customer_id = ?", (uid,))
    active_orders = _one(f"SELECT COUNT(*) FROM orders WHERE customer_id = ? AND status IN {ACTIVE_ORDER}", (uid,))
    identifiable = _one("SELECT COUNT(*) FROM orders WHERE customer_id = ? AND delivery_name != ?", (uid, ERASED))
    for cat in ("name", "phone", "address"):
        add("orders", cat, identifiable, active_orders)
    add("orders", "purchase_history", orders, active_orders)
    add("order_items", "purchase_history",
        _one("SELECT COUNT(*) FROM order_items oi JOIN orders o ON o.id = oi.order_id WHERE o.customer_id = ?", (uid,)),
        _one(f"SELECT COUNT(*) FROM order_items oi JOIN orders o ON o.id = oi.order_id WHERE o.customer_id = ?"
             f" AND o.status IN {ACTIVE_ORDER}", (uid,)))
    add("deliveries", "address",
        _one("SELECT COUNT(*) FROM deliveries d JOIN orders o ON o.id = d.order_id WHERE o.customer_id = ?", (uid,)),
        _one(f"SELECT COUNT(*) FROM deliveries d JOIN orders o ON o.id = d.order_id WHERE o.customer_id = ?"
             f" AND d.status IN {ACTIVE_DELIVERY}", (uid,)))
    add("audit_logs", "device_data",
        _one("""SELECT COUNT(*) FROM audit_logs WHERE ip_address IS NOT NULL AND (actor_user_id = ?
                OR (entity_type = 'user' AND entity_id = (SELECT public_id FROM users WHERE id = ?)))""",
             (uid, uid)), 0)

    for r in query_all("""SELECT data_category, COUNT(*) AS n,
                                 SUM(CASE WHEN expires_at > datetime('now') THEN 1 ELSE 0 END) AS live
                          FROM cache_entries WHERE user_id = ? GROUP BY data_category""", (uid,)):
        add("recommendation_cache", r["data_category"], r["n"], r["live"] or 0)
    add("analytics_store", "browsing_activity",
        _one("SELECT COUNT(*) FROM analytics_events WHERE user_id = ?", (uid,)),
        _one("SELECT COUNT(*) FROM analytics_events WHERE user_id = ? AND created_at >= datetime('now', '-1 day')",
             (uid,)))
    for r in query_all("SELECT data_category, COUNT(*) AS n FROM notifications WHERE user_id = ?"
                       " GROUP BY data_category", (uid,)):
        add("notification_store", r["data_category"], r["n"], 0)
    for r in query_all("""SELECT service_code, data_category, COUNT(*) AS n,
                                 SUM(CASE WHEN status = 'active' THEN 1 ELSE 0 END) AS live,
                                 SUM(CASE WHEN status = 'revoked' THEN 1 ELSE 0 END) AS revoked
                          FROM third_party_shares WHERE user_id = ? GROUP BY service_code, data_category""", (uid,)):
        add(r["service_code"], r["data_category"], r["n"], r["live"] or 0,
            f"{r['revoked']} share(s) revoked after consent was withdrawn" if r["revoked"] else None)
    _discover_imported(uid, add)
    return found


def _with_category(table, uid, category, extra=""):
    return _one(f"SELECT COUNT(*) FROM {table} WHERE user_id = ? {extra} AND EXISTS"
                f" (SELECT 1 FROM json_each(pii_categories) WHERE value = ?)", (uid, category))


def _discover_imported(uid, add):
    """Locations holding records imported from the PS6 dataset."""
    orders = _one("SELECT COUNT(*) FROM legacy_orders WHERE user_id = ? AND source_code = 'shop_db.orders'", (uid,))
    shipped = _one("SELECT COUNT(*) FROM legacy_orders WHERE user_id = ? AND source_code = 'shop_db.orders'"
                   " AND status = 'shipped'", (uid,))
    add("legacy_orders", "purchase_history", orders, shipped)
    contact = _one("SELECT COUNT(*) FROM legacy_orders WHERE user_id = ? AND source_code = 'shop_db.orders'"
                   " AND ship_address != ?", (uid, ERASED))
    for cat in ("address", "phone"):
        add("legacy_orders", cat, contact, shipped)
    exported = _one("SELECT COUNT(*) FROM legacy_orders WHERE user_id = ? AND source_code != 'shop_db.orders'", (uid,))
    for cat in ("purchase_history", "address", "phone"):
        add("legacy_orders_export", cat, exported, 0)
    tickets = _one("SELECT COUNT(*) FROM support_tickets WHERE user_id = ?", (uid,))
    add("support_desk", "support_messages", tickets, 0)
    for cat in ("phone", "email", "address", "health_information", "name"):
        add("support_desk", cat, _with_category("support_tickets", uid, cat), 0)
    mkt = _one("SELECT COUNT(*) FROM legacy_marketing_list WHERE user_id = ?", (uid,))
    for cat in ("name", "email", "phone", "marketing_preferences"):
        add("legacy_marketing_list", cat, mkt, 0)
    for cat in ("name", "phone", "address", "email", "purchase_history", "support_messages", "health_information",
                "device_data"):
        add("legacy_app_log", cat, _with_category("legacy_log_entries", uid, cat, "AND source_code = 'app.log'"), 0)
    events = _one("SELECT COUNT(*) FROM legacy_analytics_events WHERE user_id = ?", (uid,))
    for cat in ("browsing_activity", "device_data", "phone", "address"):
        add("legacy_analytics", cat, events, 0)
    cache = _one("SELECT COUNT(*) FROM legacy_session_cache WHERE user_id = ?", (uid,))
    for cat in ("name", "email", "cart_contents"):
        add("legacy_session_cache", cat, cache, 0)
    backup = _one("SELECT COUNT(*) FROM legacy_user_records WHERE user_id = ?", (uid,))
    for cat in ("name", "email", "phone", "date_of_birth", "address"):
        add("legacy_users_backup", cat, backup, 0)


def _service_access(uid):
    """Services that currently have a legitimate reason to see this customer."""
    access = {}
    if _one("SELECT COUNT(*) FROM orders WHERE customer_id = ?", (uid,)):
        access["business_dashboard"] = bool(
            _one(f"SELECT COUNT(*) FROM orders WHERE customer_id = ? AND status IN {ACTIVE_ORDER}", (uid,)))
        access["store_analytics"] = False  # aggregates only
    if _one("SELECT COUNT(*) FROM deliveries d JOIN orders o ON o.id = d.order_id WHERE o.customer_id = ?"
            " AND d.partner_id IS NOT NULL", (uid,)):
        access["delivery_dashboard"] = bool(_one(
            f"SELECT COUNT(*) FROM deliveries d JOIN orders o ON o.id = d.order_id WHERE o.customer_id = ?"
            f" AND d.status IN {ACTIVE_DELIVERY}", (uid,)))
    access["admin_console"] = False
    return access


def _access_stats(uid):
    rows = query_all(
        """SELECT service_code, location_code, data_category, authorized, access_type, COUNT(*) AS n,
                  MAX(created_at) AS last_at
           FROM data_access_records WHERE subject_user_id = ? AND is_simulated = 0
           GROUP BY service_code, location_code, data_category, authorized, access_type""", (uid,))
    return [dict(r) for r in rows]


# ---------------------------------------------------------------------------
# Footprint
# ---------------------------------------------------------------------------

def customer_footprint(customer, category=None, layer=None):
    uid = customer["id"]
    inventory = {r["code"]: dict(r) for r in query_all("SELECT * FROM data_inventory ORDER BY sort_order")}
    purposes = {p["code"]: p for p in list_purposes(visible_only=False)}
    allowed = permissions(uid)
    records = current_records(uid)
    minor = is_minor(uid)
    from modules.erasure import pending_locations
    erasing = pending_locations(uid)  # set only while an erasure request is pending/processing
    lineage = [dict(r) for r in query_all("SELECT * FROM data_lineage ORDER BY id")]
    found = discover(uid)
    service_access = _service_access(uid)
    access = _access_stats(uid)

    def purpose_for(location, cat):
        for e in lineage:
            if e["target_code"] == location and e["data_category"] == cat:
                return e["purpose_code"]
        for e in lineage:
            if e["source_code"] == location and e["data_category"] == cat:
                return e["purpose_code"]
        return None

    denied = {(a["location_code"], a["data_category"]) for a in access if not a["authorized"]}
    denied_services = {a["service_code"] for a in access if not a["authorized"]}

    # Per (location, category) entries with status
    entries = []
    for (loc, cat), info in found.items():
        pcode = purpose_for(loc, cat)
        p = purposes.get(pcode)
        consent_status = "not_applicable"
        if p is not None:
            if not p["is_optional"]:
                consent_status = "required"
            elif allowed.get(pcode):
                consent_status = "granted"
            elif minor:
                consent_status = "restricted_minor"
            elif records.get(pcode) is not None and records[pcode]["status"] == "withdrawn":
                consent_status = "withdrawn"
            else:
                consent_status = "not_granted"
        if (loc, cat) in denied:
            status = "unauthorised_access"
        elif loc in erasing:
            status = "pending_erasure"
        elif consent_status in ("withdrawn", "not_granted", "restricted_minor"):
            status = "restricted"
        elif info["active"]:
            status = "active_processing"
        else:
            status = "stored"
        entries.append({
            "location": loc, "category": cat, "records": info["records"], "active_records": info["active"],
            "note": info["note"], "purpose": pcode, "purpose_title": p["title"] if p else None,
            "lawful_basis": p["lawful_basis"] if p else None, "consent_status": consent_status, "status": status,
        })

    # Nodes
    rows_by_location = {}
    for e in entries:
        rows_by_location[e["location"]] = max(rows_by_location.get(e["location"], 0), e["records"])
    total_rows = sum(rows_by_location.values())
    nodes = {"customer": {"id": "customer", "label": customer["customer_code"], "kind": "subject", "tier": 0,
                          "layer": "subject", "categories": sorted({e["category"] for e in entries}),
                          "records": total_rows, "status": "stored"}}
    for code, inv in inventory.items():
        node_entries = [e for e in entries if e["location"] == code]
        is_service = inv["kind"] == "service"
        has_access = code in service_access or code in denied_services or any(
            a["service_code"] == code for a in access)
        if not node_entries and not (is_service and has_access):
            continue
        statuses = [e["status"] for e in node_entries]
        if is_service:
            if code in denied_services:
                statuses.append("unauthorised_access")
            statuses.append("active_processing" if service_access.get(code) else "stored")
        status = next((s for s in PRECEDENCE if s in statuses), "stored")
        svc_cats = sorted({e["data_category"] for e in lineage if e["target_code"] == code
                           and (e["source_code"], e["data_category"]) in found})
        nodes[code] = {
            "id": code, "label": inv["name"], "kind": inv["kind"], "tier": inv["tier"], "layer": inv["layer"],
            "dashboard": inv["dashboard"], "description": inv["description"], "retention": inv["retention"],
            "source_table": inv["source_table"], "status": status,
            "categories": sorted({e["category"] for e in node_entries}) or svc_cats,
            # One row usually holds several categories, so count rows, not row x category.
            "records": max((e["records"] for e in node_entries), default=0),
            "entries": node_entries,
            "access": [a for a in access if a["service_code"] == code or a["location_code"] == code],
            "has_current_access": bool(service_access.get(code)),
        }

    # Locations a completed erasure request emptied: shown as Erased, backed by its task records.
    from modules.erasure import erased_locations
    for code, task in erased_locations(uid).items():
        inv = inventory.get(code)
        if inv is None:
            continue
        cats = json.loads(task["categories"] or "[]")
        if code in nodes and nodes[code]["records"]:
            nodes[code]["erasure"] = {"action": task["action"], "records_changed": task["records_affected"]}
            continue
        nodes[code] = {
            "id": code, "label": inv["name"], "kind": inv["kind"], "tier": inv["tier"], "layer": inv["layer"],
            "dashboard": inv["dashboard"], "description": inv["description"], "retention": inv["retention"],
            "source_table": inv["source_table"], "status": "erased", "categories": cats, "records": 0,
            "entries": [], "access": [], "has_current_access": False,
            "erasure": {"action": task["action"], "records_changed": task["records_affected"]},
        }

    # Edges supported by records
    edges = []
    held = {c for (_, c) in found}
    for e in lineage:
        src, tgt, cat = e["source_code"], e["target_code"], e["data_category"]
        if tgt not in nodes or (src != "customer" and src not in nodes):
            continue
        if nodes[tgt]["kind"] == "storage":
            src_has = src == "customer" or (src, cat) in found
            tgt_has = (tgt, cat) in found
        else:
            # Services and processors read through a location (e.g. riders see the
            # order's delivery snapshot via the delivery record), so the category
            # only has to be held for this customer somewhere upstream.
            src_has = src == "customer" or (src in nodes and cat in held)
            tgt_has = (tgt, cat) in found or nodes[tgt]["kind"] == "service"
        if not (src_has and tgt_has):
            continue
        p = purposes.get(e["purpose_code"])
        consent_ok = True if p is None or not p["is_optional"] else allowed.get(e["purpose_code"], False)
        hits = [a for a in access if a["service_code"] == tgt and a["data_category"] == cat and a["authorized"]]
        edges.append({
            "id": f"{src}>{tgt}:{cat}:{e['purpose_code']}", "source": src, "target": tgt, "category": cat,
            "purpose": e["purpose_code"], "purpose_title": p["title"] if p else e["purpose_code"],
            "relationship": e["relationship"], "description": e["description"],
            "status": "active" if consent_ok else "restricted",
            "access_count": sum(a["n"] for a in hits),
            "last_access": max((a["last_at"] for a in hits), default=None),
        })
    for a in access:
        if a["authorized"] or a["service_code"] not in nodes:
            continue
        src = a["location_code"] if a["location_code"] in nodes else "customer"
        edges.append({
            "id": f"denied:{src}>{a['service_code']}:{a['data_category']}", "source": src,
            "target": a["service_code"], "category": a["data_category"], "purpose": None,
            "purpose_title": "Denied access attempt", "relationship": "denied",
            "description": "Access was refused by role-based checks", "status": "unauthorised",
            "access_count": a["n"], "last_access": a["last_at"],
        })

    graph = _filter({"nodes": list(nodes.values()), "edges": edges}, category, layer)
    present_statuses = sorted({n["status"] for n in graph["nodes"] if n["id"] != "customer"},
                              key=PRECEDENCE.index)
    return {
        "customer": {"customer_ref": customer["customer_code"], "subject_ref": customer["public_id"],
                     "source_ref": customer["external_id"] if "external_id" in customer.keys() else None,
                     "minor": minor},
        "summary": {
            "storage_locations": len([n for n in nodes.values() if n["kind"] == "storage"]),
            "services": len([n for n in nodes.values() if n["kind"] != "storage" and n["id"] != "customer"]),
            "records": total_rows,
            "categories": sorted({e["category"] for e in entries}),
            "restricted": len([e for e in entries if e["status"] == "restricted"]),
            "imported_locations": len({e["location"] for e in entries if e["location"].startswith("legacy_")
                                       or e["location"] == "support_desk"}),
            "unauthorised_attempts": sum(a["n"] for a in access if not a["authorized"]),
        },
        "graph": graph,
        "lineage": lineage_table(entries, edges, inventory, nodes),
        "statuses": [{"code": s, **STATUSES[s]} for s in present_statuses],
        "filters": filter_options(),
        "applied": {"category": category, "layer": layer},
    }


def lineage_table(entries, edges, inventory, nodes):
    rows = []
    for e in sorted(entries, key=lambda x: (inventory[x["location"]]["sort_order"], x["category"])):
        services = sorted({nodes[ed["target"]]["label"] for ed in edges
                           if ed["source"] == e["location"] and ed["category"] == e["category"]
                           and ed["target"] in nodes})
        inv = inventory[e["location"]]
        rows.append({
            "category": e["category"], "category_label": DATA_CATEGORIES.get(e["category"], (e["category"],))[0],
            "location": e["location"], "location_name": inv["name"], "layer": inv["layer"],
            "purpose": e["purpose"], "purpose_title": e["purpose_title"], "lawful_basis": e["lawful_basis"],
            "accessing_services": services, "dashboard": inv["dashboard"], "consent_status": e["consent_status"],
            "retention": inv["retention"], "records": e["records"], "status": e["status"],
            "status_label": STATUSES[e["status"]]["label"], "note": e["note"],
        })
    return rows


def _filter(graph, category, layer):
    nodes, edges = graph["nodes"], graph["edges"]
    if category:
        edges = [e for e in edges if e["category"] == category]
        keep = {"customer"} | {e["source"] for e in edges} | {e["target"] for e in edges}
        nodes = [n for n in nodes if n["id"] in keep and (n["id"] == "customer" or category in n["categories"]
                                                          or n["kind"] != "storage")]
        ids = {n["id"] for n in nodes}
        edges = [e for e in edges if e["source"] in ids and e["target"] in ids]
    if layer:
        core = {n["id"] for n in nodes if n["layer"] == layer}
        context = {e["source"] for e in edges if e["target"] in core} | {e["target"] for e in edges
                                                                          if e["source"] in core}
        keep = core | context | {"customer"}
        nodes = [dict(n, context=n["id"] not in core and n["id"] != "customer") for n in nodes if n["id"] in keep]
        edges = [e for e in edges if e["source"] in keep and e["target"] in keep
                 and (e["source"] in core or e["target"] in core)]
    return {"nodes": nodes, "edges": edges}


def filter_options():
    layers = [r["layer"] for r in query_all("SELECT DISTINCT layer FROM data_inventory ORDER BY layer")]
    return {
        "categories": [{"code": c, "label": v[0]} for c, v in DATA_CATEGORIES.items()],
        "layers": [{"code": lyr, "label": lyr.replace("_", " ").title()} for lyr in layers],
    }


# ---------------------------------------------------------------------------
# Platform-wide view (admin)
# ---------------------------------------------------------------------------

def storage_locations(layer=None, kind=None):
    """Inventory with the number of customer-linked records held in each location."""
    counts = {
        "users": _one("SELECT COUNT(*) FROM users WHERE role = 'customer'", ()),
        "customer_profiles": _one("SELECT COUNT(*) FROM customer_profiles", ()),
        "addresses": _one("SELECT COUNT(*) FROM addresses", ()),
        "shopping_preferences": _one("SELECT COUNT(*) FROM shopping_preferences", ()),
        "consent_records": _one("SELECT COUNT(*) FROM consent_records cr JOIN users u ON u.id = cr.user_id"
                                " WHERE u.role = 'customer'", ()),
        "orders": _one("SELECT COUNT(*) FROM orders", ()),
        "order_items": _one("SELECT COUNT(*) FROM order_items", ()),
        "deliveries": _one("SELECT COUNT(*) FROM deliveries", ()),
        "audit_logs": _one("SELECT COUNT(*) FROM audit_logs a JOIN users u ON u.id = a.actor_user_id"
                           " WHERE u.role = 'customer' AND a.ip_address IS NOT NULL", ()),
        "recommendation_cache": _one("SELECT COUNT(*) FROM cache_entries", ()),
        "analytics_store": _one("SELECT COUNT(*) FROM analytics_events", ()),
        "notification_store": _one("SELECT COUNT(*) FROM notifications", ()),
        "maproute": _one("SELECT COUNT(*) FROM third_party_shares WHERE service_code = 'maproute'", ()),
        "mailbridge": _one("SELECT COUNT(*) FROM third_party_shares WHERE service_code = 'mailbridge'", ()),
        "legacy_orders": _one("SELECT COUNT(*) FROM legacy_orders WHERE source_code = 'shop_db.orders'", ()),
        "legacy_orders_export": _one("SELECT COUNT(*) FROM legacy_orders WHERE source_code != 'shop_db.orders'", ()),
        "support_desk": _one("SELECT COUNT(*) FROM support_tickets", ()),
        "legacy_marketing_list": _one("SELECT COUNT(*) FROM legacy_marketing_list", ()),
        "legacy_app_log": _one("SELECT COUNT(*) FROM legacy_log_entries WHERE source_code = 'app.log'", ()),
        "legacy_analytics": _one("SELECT COUNT(*) FROM legacy_analytics_events", ()),
        "legacy_session_cache": _one("SELECT COUNT(*) FROM legacy_session_cache", ()),
        "legacy_users_backup": _one("SELECT COUNT(*) FROM legacy_user_records", ()),
    }
    access = {r["service_code"]: dict(r) for r in query_all(
        """SELECT service_code, COUNT(*) AS total, SUM(CASE WHEN authorized = 0 THEN 1 ELSE 0 END) AS denied,
                  COUNT(DISTINCT subject_user_id) AS subjects, MAX(created_at) AS last_at
           FROM data_access_records WHERE is_simulated = 0 GROUP BY service_code""")}
    cats = {}
    for r in query_all("SELECT target_code, data_category FROM data_lineage"):
        cats.setdefault(r["target_code"], set()).add(r["data_category"])
    sql, params = "SELECT * FROM data_inventory", []
    where = []
    if layer:
        where.append("layer = ?")
        params.append(layer)
    if kind:
        where.append("kind = ?")
        params.append(kind)
    if where:
        sql += " WHERE " + " AND ".join(where)
    out = []
    for r in query_all(sql + " ORDER BY sort_order", params):
        d = dict(r)
        d["records"] = counts.get(d["code"], 0)
        d["categories"] = sorted(cats.get(d["code"], set()))
        a = access.get(d["code"], {})
        d["access_total"] = a.get("total", 0)
        d["access_denied"] = a.get("denied", 0) or 0
        d["subjects_accessed"] = a.get("subjects", 0)
        d["last_access"] = a.get("last_at")
        out.append(d)
    return out


def platform_summary():
    locations = storage_locations()
    storage = [loc for loc in locations if loc["kind"] == "storage"]
    category_spread = {}
    for r in query_all("SELECT data_category, COUNT(DISTINCT target_code) AS n FROM data_lineage"
                       " GROUP BY data_category"):
        category_spread[r["data_category"]] = r["n"]
    relationships = [dict(r) for r in query_all(
        """SELECT a.service_code, i.name AS service_name, a.data_category, a.access_type,
                  SUM(CASE WHEN a.authorized = 1 THEN 1 ELSE 0 END) AS allowed,
                  SUM(CASE WHEN a.authorized = 0 THEN 1 ELSE 0 END) AS denied,
                  COUNT(DISTINCT a.subject_user_id) AS customers, MAX(a.created_at) AS last_at
           FROM data_access_records a LEFT JOIN data_inventory i ON i.code = a.service_code
           WHERE a.is_simulated = 0
           GROUP BY a.service_code, a.data_category, a.access_type ORDER BY allowed + denied DESC""")]
    sources = [dict(r) for r in query_all("SELECT * FROM dataset_sources ORDER BY id")]
    return {
        "dataset_sources": sources,
        "storage_locations": len(storage),
        "locations_with_data": len([s for s in storage if s["records"]]),
        "services": len(locations) - len(storage),
        "records": sum(s["records"] for s in storage),
        "locations": locations,
        "categories": [{"code": c, "label": DATA_CATEGORIES.get(c, (c,))[0], "locations": n}
                       for c, n in sorted(category_spread.items(), key=lambda kv: -kv[1])],
        "relationships": relationships,
    }
