"""Live delivery tracking through a simulated maps provider ("MapRoute").

Sharing the delivery location with MapRoute is optional processing under the
`delivery_tracking` purpose. Without consent the delivery still happens (the
rider sees the address under the contract basis); only the live ETA and the
third-party share are switched off. Withdrawing consent revokes any active
share at once.
"""
import hashlib
import json
from datetime import datetime, timezone

from database.db import get_db, query_one
from modules.api import ApiError
from modules.consent import ensure_permitted, is_permitted
from modules.data_access import record_access
from modules.identifiers import new_public_id, prefixed_code, utc_now

SERVICE = "maproute"
IN_TRANSIT = ("picked_up", "out_for_delivery")
SHARED_FIELDS = ["delivery_line1", "delivery_city", "delivery_postal"]  # names only, never values


def _eta_minutes(order_number):
    return 12 + int(hashlib.sha256(order_number.encode()).hexdigest(), 16) % 18


def share_for_order(db, order, actor=None):
    """Share the delivery location with MapRoute if the customer allows it. Caller commits."""
    if order["status"] not in IN_TRANSIT or not is_permitted(order["customer_id"], "delivery_tracking"):
        return None
    existing = db.execute(
        "SELECT * FROM third_party_shares WHERE service_code = ? AND reference = ? AND status = 'active'",
        (SERVICE, order["order_number"])).fetchone()
    if existing:
        return existing
    cur = db.execute(
        """INSERT INTO third_party_shares (public_id, user_id, service_code, data_category, purpose_code, reference,
               fields_shared, status, external_ref, metadata) VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (new_public_id(), order["customer_id"], SERVICE, "location", "delivery_tracking", order["order_number"],
         json.dumps(SHARED_FIELDS), "active", prefixed_code("MR", 8),
         json.dumps({"eta_minutes": _eta_minutes(order["order_number"])})))
    record_access(order["customer_id"], SERVICE, "deliveries", "location", purpose_code="delivery_tracking",
                  access_type="share", entity_type="order", entity_id=order["order_number"], actor=actor,
                  conn=db, commit=False)
    return db.execute("SELECT * FROM third_party_shares WHERE id = ?", (cur.lastrowid,)).fetchone()


def complete_shares(db, order_number):
    db.execute("UPDATE third_party_shares SET status = 'completed', updated_at = ? WHERE service_code = ?"
               " AND reference = ? AND status = 'active'", (utc_now(), SERVICE, order_number))


def revoke_shares(db, user_id):
    db.execute("UPDATE third_party_shares SET status = 'revoked', updated_at = ? WHERE service_code = ?"
               " AND user_id = ? AND status = 'active'", (utc_now(), SERVICE, user_id))


def tracking_enabled(customer_id):
    return is_permitted(customer_id, "delivery_tracking")


def live_tracking(customer, order):
    """Live ETA for one of the customer's own orders. Requires consent."""
    ensure_permitted(customer["id"], "delivery_tracking")
    if order["status"] not in IN_TRANSIT:
        raise ApiError("Live tracking starts when your rider picks up the order.", 409, "not_in_transit")
    db = get_db()
    share = share_for_order(db, dict(order), actor=customer)
    db.commit()
    meta = json.loads(share["metadata"] or "{}")
    started = datetime.strptime(share["created_at"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    elapsed = int((datetime.now(timezone.utc) - started).total_seconds() // 60)
    remaining = max(1, meta.get("eta_minutes", 15) - elapsed)
    return {"order_number": order["order_number"], "provider": "MapRoute (simulated)",
            "tracking_ref": share["external_ref"], "eta_minutes": remaining, "status": order["status"]}


def share_status(order_number):
    row = query_one("SELECT status FROM third_party_shares WHERE service_code = ? AND reference = ?"
                    " ORDER BY id DESC LIMIT 1", (SERVICE, order_number))
    return row["status"] if row else None
