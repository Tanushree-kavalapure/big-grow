"""Delivery assignment and partner workflow.

When a business marks an order ready for pickup, a delivery record is
created and offered to the available partner with the fewest active jobs.
The partner accepts (or declines, returning it to the open pool where any
available partner can claim it), then moves it through picked up, out for
delivery and delivered. Each step also advances the order via
modules.orders.apply_transition, so the customer and business see it.
"""
from database.db import get_db, query_all, query_one
from modules import realtime, tracking
from modules.api import Conflict, NotFound
from modules.audit import log_event
from modules.data_access import record_access, record_denied
from modules.identifiers import utc_now
from modules.orders import apply_transition, label, order_items
from modules.privacy import ACTIVE_DELIVERY_STATUSES, delivery_customer_view, pool_view

DELIVERY_LABELS = {
    "unassigned": "Awaiting partner",
    "assigned": "Assigned to you",
    "accepted": "Accepted",
    "picked_up": "Picked Up",
    "out_for_delivery": "Out for Delivery",
    "delivered": "Delivered",
}

# delivery status -> (next delivery status, order status it sets)
PARTNER_NEXT = {
    "accepted": ("picked_up", "picked_up"),
    "picked_up": ("out_for_delivery", "out_for_delivery"),
    "out_for_delivery": ("delivered", "delivered"),
}
TIMESTAMP_COLUMN = {"picked_up": "picked_up_at", "out_for_delivery": "out_for_delivery_at",
                    "delivered": "delivered_at"}


def _pick_partner(db, exclude=None):
    params = []
    sql = """SELECT dp.id,
                    (SELECT COUNT(*) FROM deliveries d WHERE d.partner_id = dp.id
                      AND d.status IN ('assigned','accepted','picked_up','out_for_delivery')) AS load
             FROM delivery_partners dp JOIN users u ON u.id = dp.user_id
             WHERE dp.is_available = 1 AND u.is_active = 1"""
    if exclude:
        sql += " AND dp.id != ?"
        params.append(exclude)
    sql += " ORDER BY load ASC, dp.id ASC LIMIT 1"
    row = db.execute(sql, params).fetchone()
    return row["id"] if row else None


def create_for_order(db, order_id):
    """Create the delivery for an order and auto-assign it. Caller commits.

    Returns the assigned partner id, or None if it went to the open pool.
    """
    partner_id = _pick_partner(db)
    now = utc_now()
    existing = db.execute("SELECT id FROM deliveries WHERE order_id = ?", (order_id,)).fetchone()
    status = "assigned" if partner_id else "unassigned"
    if existing:
        db.execute("UPDATE deliveries SET partner_id = ?, status = ?, assigned_at = ?, updated_at = ? WHERE id = ?",
                   (partner_id, status, now if partner_id else None, now, existing["id"]))
    else:
        db.execute("INSERT INTO deliveries (order_id, partner_id, status, assigned_at) VALUES (?,?,?,?)",
                   (order_id, partner_id, status, now if partner_id else None))
    if partner_id:
        log_event("delivery.assigned", "order", _order_number(db, order_id), {"partner_id": partner_id,
                  "method": "auto"}, commit=False)
    return partner_id


def _order_number(db, order_id):
    return db.execute("SELECT order_number FROM orders WHERE id = ?", (order_id,)).fetchone()[0]


DELIVERY_SELECT = """
    SELECT d.*, o.order_number, o.customer_id, o.status AS order_status, o.total_cents, o.created_at AS order_created_at,
           o.delivery_name, o.delivery_phone, o.delivery_line1, o.delivery_line2, o.delivery_city,
           o.delivery_state, o.delivery_postal, o.delivery_instructions, o.customer_notes,
           b.business_name, b.address_line AS pickup_address, b.city AS pickup_city, b.phone AS pickup_phone,
           (SELECT COALESCE(SUM(quantity), 0) FROM order_items oi WHERE oi.order_id = o.id) AS unit_count
    FROM deliveries d
    JOIN orders o ON o.id = d.order_id
    JOIN business_profiles b ON b.id = o.business_id
"""


def _view(row, include_items=False):
    d = {k: row[k] for k in ("id", "status", "order_number", "order_status", "total_cents", "assigned_at",
                             "accepted_at", "picked_up_at", "out_for_delivery_at", "delivered_at",
                             "order_created_at", "business_name", "pickup_address", "pickup_city",
                             "pickup_phone", "unit_count")}
    d["status_label"] = DELIVERY_LABELS[row["status"]]
    d["order_status_label"] = label(row["order_status"])
    d["customer"] = delivery_customer_view(row, row["status"])
    nxt = PARTNER_NEXT.get(row["status"])
    d["next_action"] = {"status": nxt[0], "label": label(nxt[0])} if nxt else None
    d["can_respond"] = row["status"] == "assigned"
    # The partner may only pick up once the store has the order ready.
    d["waiting_for_store"] = row["status"] == "accepted" and row["order_status"] != "ready_for_pickup"
    # Consent-dependent extra: is the customer's location shared for live ETA?
    d["live_tracking"] = row["status"] in ACTIVE_DELIVERY_STATUSES and tracking.tracking_enabled(row["customer_id"])
    if not d["customer"]["masked"]:
        record_access(row["customer_id"], "delivery_dashboard", "deliveries", ["name", "phone", "address"],
                      purpose_code="grocery_delivery", entity_type="order", entity_id=row["order_number"],
                      fields=["delivery_name", "delivery_phone", "delivery_line1", "delivery_line2", "delivery_city",
                              "delivery_postal"])
    if include_items:
        d["items"] = order_items(row["order_id"])
    return d


def _pool_item(row):
    return {"id": row["id"], "order_number": row["order_number"], "business_name": row["business_name"],
            "pickup_address": row["pickup_address"], "pickup_city": row["pickup_city"],
            "unit_count": row["unit_count"], "ready_since": row["created_at"], **pool_view(row)}


def list_active(partner_id):
    rows = query_all(DELIVERY_SELECT + " WHERE d.partner_id = ? AND d.status IN"
                     " ('assigned','accepted','picked_up','out_for_delivery') ORDER BY d.assigned_at",
                     (partner_id,))
    return [_view(r) for r in rows]


def list_history(partner_id, limit=100):
    rows = query_all(DELIVERY_SELECT + " WHERE d.partner_id = ? AND d.status = 'delivered'"
                     " ORDER BY d.delivered_at DESC LIMIT ?", (partner_id, limit))
    return [_view(r) for r in rows]


def list_pool():
    rows = query_all(DELIVERY_SELECT + " WHERE d.status = 'unassigned' AND o.status = 'ready_for_pickup'"
                     " ORDER BY d.created_at")
    return [_pool_item(r) for r in rows]


def summary(partner_id):
    row = query_one(
        """SELECT
             SUM(CASE WHEN status = 'assigned' THEN 1 ELSE 0 END) AS pending,
             SUM(CASE WHEN status IN ('accepted','picked_up','out_for_delivery') THEN 1 ELSE 0 END) AS in_progress,
             SUM(CASE WHEN status = 'delivered' THEN 1 ELSE 0 END) AS completed,
             SUM(CASE WHEN status = 'delivered' AND date(delivered_at) = date('now') THEN 1 ELSE 0 END) AS today,
             COUNT(*) AS total
           FROM deliveries WHERE partner_id = ?""", (partner_id,))
    data = {k: (row[k] or 0) for k in row.keys()}
    data["assigned"] = data["pending"] + data["in_progress"]
    data["pool"] = len(list_pool())
    return data


def _own_row(partner_id, delivery_id):
    row = query_one(DELIVERY_SELECT + " WHERE d.id = ? AND d.partner_id = ?", (delivery_id, partner_id))
    if row is None:
        other = query_one(DELIVERY_SELECT + " WHERE d.id = ?", (delivery_id,))
        if other and other["partner_id"] is not None:  # assigned to someone else
            record_denied(other["customer_id"], "delivery_dashboard", "deliveries", ["name", "phone", "address"],
                          "order", other["order_number"], "Delivery assigned to another partner")
        raise NotFound("Delivery not found.")  # covers other partners' deliveries
    return row


def get_delivery(partner_id, delivery_id):
    return _view(_own_row(partner_id, delivery_id), include_items=True)


def accept(partner, actor, delivery_id):
    row = _own_row(partner["id"], delivery_id)
    if row["status"] != "assigned":
        raise Conflict("This delivery is not waiting for your response.")
    db = get_db()
    now = utc_now()
    db.execute("UPDATE deliveries SET status = 'accepted', accepted_at = ?, updated_at = ? WHERE id = ?",
               (now, now, delivery_id))
    log_event("delivery.accepted", "order", row["order_number"], {"partner_id": partner["id"]}, actor=actor,
              commit=False)
    db.commit()
    _notify_partner_change(row["order_id"], partner["id"])
    return get_delivery(partner["id"], delivery_id)


def decline(partner, actor, delivery_id):
    row = _own_row(partner["id"], delivery_id)
    if row["status"] != "assigned":
        raise Conflict("Only new assignments can be declined.")
    db = get_db()
    now = utc_now()
    other = _pick_partner(db, exclude=partner["id"])
    db.execute("UPDATE deliveries SET partner_id = ?, status = ?, assigned_at = ?, updated_at = ? WHERE id = ?",
               (other, "assigned" if other else "unassigned", now if other else None, now, delivery_id))
    log_event("delivery.declined", "order", row["order_number"], {"partner_id": partner["id"],
              "reassigned_to": other}, actor=actor, commit=False)
    db.commit()
    if other:
        realtime.notify_delivery_assigned(other, row["order_number"], delivery_id)
    else:
        realtime.notify_pool_changed()
    return {"declined": True, "reassigned": bool(other)}


def claim(partner, actor, delivery_id):
    if not partner["is_available"]:
        raise Conflict("Go online to claim deliveries.")
    row = query_one(DELIVERY_SELECT + " WHERE d.id = ?", (delivery_id,))
    if row is None or row["status"] != "unassigned":
        raise Conflict("This delivery is no longer available.")
    db = get_db()
    now = utc_now()
    cur = db.execute("UPDATE deliveries SET partner_id = ?, status = 'accepted', assigned_at = ?, accepted_at = ?,"
                     " updated_at = ? WHERE id = ? AND status = 'unassigned'",
                     (partner["id"], now, now, now, delivery_id))
    if cur.rowcount != 1:
        db.rollback()
        raise Conflict("Another partner claimed this delivery first.")
    log_event("delivery.claimed", "order", row["order_number"], {"partner_id": partner["id"]}, actor=actor,
              commit=False)
    db.commit()
    realtime.notify_pool_changed()
    _notify_partner_change(row["order_id"], partner["id"])
    return get_delivery(partner["id"], delivery_id)


def advance(partner, actor, delivery_id, to_status):
    row = _own_row(partner["id"], delivery_id)
    nxt = PARTNER_NEXT.get(row["status"])
    if nxt is None or nxt[0] != to_status:
        raise Conflict(f"Cannot move this delivery from {DELIVERY_LABELS[row['status']]} to {label(to_status)}.")
    if to_status == "picked_up" and row["order_status"] != "ready_for_pickup":
        raise Conflict("The store has not marked this order ready for pickup yet.")
    order = dict(query_one("SELECT * FROM orders WHERE id = ?", (row["order_id"],)))
    db = get_db()
    now = utc_now()
    # Delivery row first (not committed); apply_transition commits both together.
    db.execute(f"UPDATE deliveries SET status = ?, {TIMESTAMP_COLUMN[to_status]} = ?, updated_at = ?"
               f" WHERE id = ?", (to_status, now, now, delivery_id))
    try:
        apply_transition(order, nxt[1], actor, partner_id=partner["id"])
    except Exception:
        db.rollback()
        raise
    return get_delivery(partner["id"], delivery_id)


def set_availability(partner, actor, available):
    db = get_db()
    db.execute("UPDATE delivery_partners SET is_available = ?, updated_at = ? WHERE id = ?",
               (1 if available else 0, utc_now(), partner["id"]))
    log_event("delivery.availability_changed", "delivery_partner", partner["partner_code"],
              {"available": bool(available)}, actor=actor, commit=False)
    db.commit()
    return bool(available)


def _notify_partner_change(order_id, partner_id):
    order = query_one("SELECT * FROM orders WHERE id = ?", (order_id,))
    realtime.notify_order_status(dict(order), label(order["status"]), partner_id)


def partner_can_see_order(partner_id, order_id):
    row = query_one("SELECT status FROM deliveries WHERE order_id = ? AND partner_id = ?", (order_id, partner_id))
    return bool(row) and row["status"] in ACTIVE_DELIVERY_STATUSES
