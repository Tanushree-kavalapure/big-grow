"""Order lifecycle: checkout, status transitions and role-scoped reads.

This is the single place where order status changes. Every change is
validated against TRANSITIONS, persisted with a history row and an audit
event, and only then broadcast over Socket.IO.

    placed -> accepted -> preparing -> ready_for_pickup -> picked_up
           -> out_for_delivery -> delivered
    placed -> rejected (business)   placed -> cancelled (customer)
"""
from database.db import get_db, query_all, query_one, rows_to_dicts
from modules import notifications, realtime, tracking
from modules.api import ApiError, Conflict, NotFound
from modules.audit import log_event
from modules.data_access import record_access, record_denied
from modules.cart import cart_summary, get_or_create_cart
from modules.identifiers import new_order_number, prefixed_code, unique_code, utc_now
from modules.privacy import business_customer_view

STATUS_LABELS = {
    "placed": "Order Placed",
    "accepted": "Order Accepted",
    "rejected": "Rejected",
    "preparing": "Preparing",
    "ready_for_pickup": "Ready for Pickup",
    "picked_up": "Picked Up",
    "out_for_delivery": "Out for Delivery",
    "delivered": "Delivered",
    "cancelled": "Cancelled",
}

# The six-step workflow shown to customers, preceded by "placed".
TIMELINE = ["placed", "accepted", "preparing", "ready_for_pickup", "picked_up", "out_for_delivery", "delivered"]

ACTIVE_STATUSES = ("placed", "accepted", "preparing", "ready_for_pickup", "picked_up", "out_for_delivery")
CLOSED_STATUSES = ("delivered", "rejected", "cancelled")

# (from, to) -> role allowed to make the change
TRANSITIONS = {
    ("placed", "accepted"): "business",
    ("placed", "rejected"): "business",
    ("placed", "cancelled"): "customer",
    ("accepted", "preparing"): "business",
    ("preparing", "ready_for_pickup"): "business",
    ("ready_for_pickup", "picked_up"): "delivery",
    ("picked_up", "out_for_delivery"): "delivery",
    ("out_for_delivery", "delivered"): "delivery",
}

# Next step a business can take from each status (for UI buttons).
BUSINESS_NEXT = {"placed": ["accepted", "rejected"], "accepted": ["preparing"], "preparing": ["ready_for_pickup"]}


def label(status):
    return STATUS_LABELS.get(status, status.replace("_", " ").title())


# Checkout ----------------------------------------------------------------------

def place_orders(customer, address_id, notes=None):
    """Turn the customer's cart into one order per store. Returns the orders."""
    db = get_db()
    address = query_one("SELECT * FROM addresses WHERE id = ? AND user_id = ? AND is_deleted = 0",
                        (address_id, customer["id"]))
    if address is None:
        raise ApiError("Please choose one of your saved delivery addresses.", 422, "validation_error",
                       {"address_id": "Choose a delivery address."})
    summary = cart_summary(customer["id"])
    if not summary["items"]:
        raise ApiError("Your cart is empty.", 409, "empty_cart")
    if summary["has_problems"]:
        raise Conflict("Some items in your cart are unavailable or low on stock. Review your cart.")
    if notes and len(notes) > 500:
        raise ApiError("Notes must be at most 500 characters.", 422, "validation_error",
                       {"notes": "Notes must be at most 500 characters."})

    checkout_ref = unique_code(db, "orders", "checkout_ref", lambda: prefixed_code("CHK", 8))
    created = []
    try:
        for group in summary["groups"]:
            # Reserve stock atomically; the WHERE clause prevents overselling.
            for item in group["items"]:
                cur = db.execute(
                    "UPDATE inventory SET quantity = quantity - ?, updated_at = ? WHERE product_id = ? AND quantity >= ?",
                    (item["quantity"], utc_now(), item["product_id"], item["quantity"]))
                if cur.rowcount != 1:
                    raise Conflict(f"{item['name']} just sold out. Review your cart.")
            number = unique_code(db, "orders", "order_number", new_order_number)
            cur = db.execute(
                "INSERT INTO orders (order_number, checkout_ref, customer_id, business_id, address_id, status,"
                " delivery_name, delivery_phone, delivery_line1, delivery_line2, delivery_city, delivery_state,"
                " delivery_postal, delivery_instructions, customer_notes, subtotal_cents, delivery_fee_cents,"
                " total_cents) VALUES (?,?,?,?,?,'placed',?,?,?,?,?,?,?,?,?,?,?,?)",
                (number, checkout_ref, customer["id"], group["business_id"], address["id"],
                 address["recipient_name"], address["phone"], address["line1"], address["line2"], address["city"],
                 address["state"], address["postal_code"], address["instructions"], notes or None,
                 group["subtotal_cents"], group["delivery_fee_cents"], group["total_cents"]))
            order_id = cur.lastrowid
            for item in group["items"]:
                db.execute(
                    "INSERT INTO order_items (order_id, product_id, product_name, unit, unit_price_cents, quantity,"
                    " line_total_cents) VALUES (?,?,?,?,?,?,?)",
                    (order_id, item["product_id"], item["name"], item["unit"], item["price_cents"],
                     item["quantity"], item["line_total_cents"]))
            db.execute(
                "INSERT INTO order_status_history (order_id, from_status, to_status, actor_user_id, actor_role)"
                " VALUES (?,?,?,?,?)", (order_id, None, "placed", customer["id"], "customer"))
            notifications.notify_order_status(db, {"customer_id": customer["id"], "order_number": number},
                                              label("placed"))
            log_event("order.placed", "order", number,
                      {"business_id": group["business_id"], "items": len(group["items"]),
                       "total_cents": group["total_cents"], "checkout_ref": checkout_ref},
                      actor=customer, commit=False)
            created.append(order_id)
        cart = get_or_create_cart(customer["id"])
        db.execute("UPDATE carts SET status = 'converted', updated_at = ? WHERE id = ?", (utc_now(), cart["id"]))
        db.execute("DELETE FROM cache_entries WHERE user_id = ?", (customer["id"],))  # suggestions are stale
        db.commit()
    except Exception:
        db.rollback()
        raise

    orders = [dict(query_one("SELECT * FROM orders WHERE id = ?", (oid,))) for oid in created]
    for o in orders:
        realtime.notify_order_placed(o, label(o["status"]))
    notifications.push(customer["id"])
    return orders


# Transitions -------------------------------------------------------------------

def apply_transition(order, to_status, actor, note=None, partner_id=None):
    """Validate and persist a status change, then notify. Returns the updated order.

    ``order`` must already be scoped to something the actor may touch; this
    function checks only that the role may make this particular move.
    """
    from modules import deliveries  # local import: deliveries also uses this module

    from_status = order["status"]
    required_role = TRANSITIONS.get((from_status, to_status))
    if required_role is None:
        raise Conflict(f"Cannot change an order from {label(from_status)} to {label(to_status)}.")
    if actor["role"] != required_role:
        raise ApiError("Your role cannot make this status change.", 403, "forbidden")
    if to_status == "rejected" and note and len(note) > 300:
        raise ApiError("Reason must be at most 300 characters.", 422, "validation_error")

    db = get_db()
    now = utc_now()
    try:
        cur = db.execute(
            "UPDATE orders SET status = ?, status_reason = COALESCE(?, status_reason), updated_at = ?"
            " WHERE id = ? AND status = ?", (to_status, note, now, order["id"], from_status))
        if cur.rowcount != 1:
            raise Conflict("This order was updated by someone else. Refresh and try again.")
        if to_status in ("rejected", "cancelled"):
            _restock(db, order["id"])
        db.execute(
            "INSERT INTO order_status_history (order_id, from_status, to_status, actor_user_id, actor_role, note)"
            " VALUES (?,?,?,?,?,?)", (order["id"], from_status, to_status, actor["id"], actor["role"], note))
        assigned_partner = None
        if to_status == "ready_for_pickup":
            assigned_partner = deliveries.create_for_order(db, order["id"])
        notifications.notify_order_status(db, order, label(to_status))
        if to_status in tracking.IN_TRANSIT:
            # Optional: live ETA via the maps provider, only with the customer's consent.
            tracking.share_for_order(db, {**dict(order), "status": to_status}, actor=actor)
        elif to_status in CLOSED_STATUSES:
            tracking.complete_shares(db, order["order_number"])
        log_event("order.status_changed", "order", order["order_number"],
                  {"from": from_status, "to": to_status}, actor=actor, commit=False)
        db.commit()
    except Exception:
        db.rollback()
        raise

    updated = dict(query_one("SELECT * FROM orders WHERE id = ?", (order["id"],)))
    delivery = query_one("SELECT id, partner_id FROM deliveries WHERE order_id = ?", (order["id"],))
    realtime.notify_order_status(updated, label(to_status), partner_id or (delivery["partner_id"] if delivery else None))
    notifications.push(updated["customer_id"])
    if to_status == "ready_for_pickup":
        if assigned_partner:
            realtime.notify_delivery_assigned(assigned_partner, updated["order_number"], delivery["id"])
        else:
            realtime.notify_pool_changed()
    return updated


def _restock(db, order_id):
    for item in db.execute("SELECT product_id, quantity FROM order_items WHERE order_id = ?", (order_id,)):
        if item["product_id"]:
            db.execute("UPDATE inventory SET quantity = quantity + ?, updated_at = ? WHERE product_id = ?",
                       (item["quantity"], utc_now(), item["product_id"]))


# Reads ---------------------------------------------------------------------------

def order_items(order_id):
    return rows_to_dicts(query_all(
        """SELECT oi.*, p.image_url, c.slug AS category_slug, c.name AS category_name FROM order_items oi
           LEFT JOIN products p ON p.id = oi.product_id LEFT JOIN categories c ON c.id = p.category_id
           WHERE oi.order_id = ? ORDER BY oi.id""", (order_id,)))


def order_history(order_id):
    rows = rows_to_dicts(query_all(
        "SELECT from_status, to_status, actor_role, note, created_at FROM order_status_history"
        " WHERE order_id = ? ORDER BY id", (order_id,)))
    for r in rows:
        r["label"] = label(r["to_status"])
    return rows


def timeline(order, history):
    """Steps of the customer-facing workflow with their timestamps."""
    reached = {h["to_status"]: h["created_at"] for h in history}
    current = order["status"]
    steps = []
    idx = TIMELINE.index(current) if current in TIMELINE else -1
    for i, status in enumerate(TIMELINE):
        if idx == -1:  # rejected or cancelled: show only the steps actually reached
            state = "done" if status in reached else "todo"
        elif i < idx or (i == idx and current == "delivered"):
            state = "done"
        else:
            state = "current" if i == idx else "todo"
        steps.append({"status": status, "label": label(status), "at": reached.get(status), "state": state})
    return steps


def _decorate(order):
    o = dict(order)
    o["status_label"] = label(o["status"])
    o["is_active"] = o["status"] in ACTIVE_STATUSES
    return o


def list_customer_orders(customer_id):
    rows = query_all(
        """SELECT o.*, b.business_name,
                  (SELECT COUNT(*) FROM order_items oi WHERE oi.order_id = o.id) AS item_count
           FROM orders o JOIN business_profiles b ON b.id = o.business_id
           WHERE o.customer_id = ? ORDER BY o.created_at DESC, o.id DESC""", (customer_id,))
    return [_decorate(r) for r in rows]


def get_customer_order(customer_id, order_number):
    row = query_one(
        """SELECT o.*, b.business_name, b.phone AS business_phone, b.address_line AS business_address,
                  b.city AS business_city
           FROM orders o JOIN business_profiles b ON b.id = o.business_id
           WHERE o.order_number = ? AND o.customer_id = ?""", (order_number, customer_id))
    if row is None:
        raise NotFound("Order not found.")
    order = _decorate(row)
    order["items"] = order_items(order["id"])
    order["history"] = order_history(order["id"])
    order["timeline"] = timeline(order, order["history"])
    order["can_cancel"] = order["status"] == "placed"
    d = query_one("""SELECT d.status, d.picked_up_at, d.delivered_at, u.full_name AS partner_name,
                            dp.vehicle_type
                     FROM deliveries d LEFT JOIN delivery_partners dp ON dp.id = d.partner_id
                     LEFT JOIN users u ON u.id = dp.user_id WHERE d.order_id = ?""", (order["id"],))
    order["delivery"] = dict(d) if d else None
    if order["delivery"] and order["delivery"]["partner_name"]:
        # Customers see their rider's first name only.
        order["delivery"]["partner_name"] = order["delivery"]["partner_name"].split()[0]
    return order


def customer_cancel(customer, order_number):
    order = get_customer_order(customer["id"], order_number)
    return apply_transition(order, "cancelled", customer, note="Cancelled by customer")


# Business-scoped -----------------------------------------------------------------

BUSINESS_ORDER_SELECT = """
    SELECT o.*, cp.customer_code,
           (SELECT COUNT(*) FROM order_items oi WHERE oi.order_id = o.id) AS item_count,
           (SELECT COALESCE(SUM(quantity), 0) FROM order_items oi WHERE oi.order_id = o.id) AS unit_count
    FROM orders o LEFT JOIN customer_profiles cp ON cp.user_id = o.customer_id
"""


def business_order_view(row):
    """Order as a business may see it: no customer phone, email or street."""
    o = {k: row[k] for k in ("id", "order_number", "status", "subtotal_cents", "delivery_fee_cents",
                             "total_cents", "created_at", "updated_at", "status_reason")}
    o["status_label"] = label(o["status"])
    o["item_count"] = row["item_count"]
    o["unit_count"] = row["unit_count"]
    o["customer"] = business_customer_view(row, row["customer_code"])
    o["next_actions"] = [{"status": s, "label": label(s)} for s in BUSINESS_NEXT.get(o["status"], [])]
    return o


def list_business_orders(business_id, status=None, limit=200):
    sql, params = BUSINESS_ORDER_SELECT + " WHERE o.business_id = ?", [business_id]
    if status == "active":
        sql += f" AND o.status IN ({','.join('?' * len(ACTIVE_STATUSES))})"
        params += list(ACTIVE_STATUSES)
    elif status == "closed":
        sql += f" AND o.status IN ({','.join('?' * len(CLOSED_STATUSES))})"
        params += list(CLOSED_STATUSES)
    elif status:
        sql += " AND o.status = ?"
        params.append(status)
    sql += " ORDER BY o.created_at DESC, o.id DESC LIMIT ?"
    params.append(limit)
    return [business_order_view(r) for r in query_all(sql, params)]


BUSINESS_CATEGORIES = ["name", "address", "purchase_history"]


def _business_order_row(business_id, order_number):
    row = query_one(BUSINESS_ORDER_SELECT + " WHERE o.order_number = ? AND o.business_id = ?",
                    (order_number, business_id))
    if row is None:
        other = query_one("SELECT customer_id FROM orders WHERE order_number = ?", (order_number,))
        if other:  # a real order of another store: keep evidence of the attempt
            record_denied(other["customer_id"], "business_dashboard", "orders", BUSINESS_CATEGORIES, "order",
                          order_number, "Order belongs to another store")
        raise NotFound("Order not found.")
    return row


def get_business_order(business_id, order_number):
    row = _business_order_row(business_id, order_number)
    record_access(row["customer_id"], "business_dashboard", "orders", BUSINESS_CATEGORIES,
                  purpose_code="order_history", entity_type="order", entity_id=order_number,
                  fields=["delivery_name", "delivery_city", "delivery_postal", "order_items", "total_cents"])
    o = business_order_view(row)
    o["items"] = order_items(row["id"])
    o["history"] = order_history(row["id"])
    o["timeline"] = timeline(o, o["history"])
    d = query_one("""SELECT d.status, d.assigned_at, d.picked_up_at, d.delivered_at, u.full_name AS partner_name,
                            dp.partner_code, dp.vehicle_type
                     FROM deliveries d LEFT JOIN delivery_partners dp ON dp.id = d.partner_id
                     LEFT JOIN users u ON u.id = dp.user_id WHERE d.order_id = ?""", (row["id"],))
    o["delivery"] = dict(d) if d else None
    return o


def business_set_status(business_id, order_number, to_status, actor, note=None):
    row = _business_order_row(business_id, order_number)
    return apply_transition(dict(row), to_status, actor, note=note)
