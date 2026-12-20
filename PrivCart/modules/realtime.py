"""Real-time updates over Flask-SocketIO.

Clients join rooms on connect, based on their authenticated session:

    user:<id>          every signed-in user (customer order updates)
    business:<id>      staff of a business (new orders, status changes)
    partner:<id>       a delivery partner (assignments, status changes)
    role:delivery      all partners (open-pool changes, no personal data)
    role:admin         admins (platform activity)

Events carry identifiers and statuses only; clients fetch details through
the REST API, where role-based access checks apply. Changes are always
persisted before an event is emitted.
"""
import logging

from flask import session
from flask_socketio import SocketIO, join_room

from database.db import query_one

socketio = SocketIO()
log = logging.getLogger(__name__)


def init_realtime(app):
    socketio.init_app(app, async_mode=app.config.get("SOCKETIO_ASYNC_MODE", "threading"),
                      manage_session=False, cors_allowed_origins=app.config.get("SOCKETIO_CORS_ORIGINS"))


@socketio.on("connect")
def on_connect(auth=None):
    user_id = session.get("user_id")
    if not user_id:
        return False  # reject anonymous sockets
    user = query_one("SELECT id, role, is_active, public_id FROM users WHERE id = ?", (user_id,))
    if user is None or not user["is_active"] or user["public_id"] != session.get("user_public_id"):
        return False
    join_room(f"user:{user['id']}")
    join_room(f"role:{user['role']}")
    if user["role"] == "business":
        biz = query_one("SELECT id FROM business_profiles WHERE user_id = ?", (user["id"],))
        if biz:
            join_room(f"business:{biz['id']}")
    elif user["role"] == "delivery":
        partner = query_one("SELECT id FROM delivery_partners WHERE user_id = ?", (user["id"],))
        if partner:
            join_room(f"partner:{partner['id']}")
    return True


def _emit(event, payload, room):
    try:
        socketio.emit(event, payload, to=room)
    except Exception:  # real-time is best effort; the DB is the source of truth
        log.exception("Failed to emit %s to %s", event, room)


def order_payload(order, status_label):
    return {
        "order_number": order["order_number"],
        "status": order["status"],
        "status_label": status_label,
        "updated_at": order["updated_at"],
    }


def notify_order_placed(order, status_label):
    payload = order_payload(order, status_label)
    _emit("order:new", payload, f"business:{order['business_id']}")
    _emit("order:status", payload, f"user:{order['customer_id']}")
    _emit("order:activity", payload, "role:admin")


def notify_order_status(order, status_label, partner_id=None):
    payload = order_payload(order, status_label)
    _emit("order:status", payload, f"user:{order['customer_id']}")
    _emit("order:status", payload, f"business:{order['business_id']}")
    if partner_id:
        _emit("order:status", payload, f"partner:{partner_id}")
    _emit("order:activity", payload, "role:admin")


def notify_delivery_assigned(partner_id, order_number, delivery_id):
    _emit("delivery:assigned", {"delivery_id": delivery_id, "order_number": order_number},
          f"partner:{partner_id}")


def notify_pool_changed():
    _emit("delivery:pool", {}, "role:delivery")


def socketio_emit(event, payload, room):
    """Public best-effort emit for other modules (consent, notifications)."""
    _emit(event, payload, room)


def notify_user(user_id, event, payload):
    _emit(event, payload, f"user:{user_id}")
