"""Notification store: order updates (contract) and store promotions (consent).

Transactional order updates are sent under `account_communication`.
Promotions are sent only to customers whose current consent for
`promotional_communication` is granted, checked per recipient at send time.
Stores learn how many customers were reached, never who.
"""
import json

from database.db import get_db, query_all, query_one
from modules import realtime
from modules.api import NotFound, Validator
from modules.audit import log_event
from modules.consent import is_permitted
from modules.data_access import record_access
from modules.identifiers import new_public_id, prefixed_code


def notify_order_status(db, order, status_label):
    """In-app order update for the customer. Caller commits."""
    db.execute(
        """INSERT INTO notifications (public_id, user_id, channel, category, purpose_code, data_category, subject,
               body, order_number) VALUES (?,?,?,?,?,?,?,?,?)""",
        (new_public_id(), order["customer_id"], "in_app", "transactional", "account_communication", "email",
         f"Order {order['order_number']}: {status_label}",
         f"Your order {order['order_number']} is now {status_label.lower()}.", order["order_number"]))


def notify_erasure(db, user_id, ref, message):
    """In-app progress update for an erasure request. Caller commits."""
    db.execute(
        """INSERT INTO notifications (public_id, user_id, channel, category, purpose_code, data_category, subject,
               body) VALUES (?,?,?,?,?,?,?,?)""",
        (new_public_id(), user_id, "in_app", "transactional", "account_communication", "email",
         f"Erasure request {ref}", message))


def push(user_id):
    realtime.notify_user(user_id, "notification:new", {"unread": unread_count(user_id)})


def list_for_user(user_id, limit=50):
    return [dict(r) for r in query_all(
        """SELECT n.public_id, n.channel, n.category, n.subject, n.body, n.order_number, n.status, n.created_at,
                  b.business_name AS sender
           FROM notifications n LEFT JOIN business_profiles b ON b.id = n.sender_business_id
           WHERE n.user_id = ? AND n.channel = 'in_app' ORDER BY n.id DESC LIMIT ?""", (user_id, limit))]


def unread_count(user_id):
    return query_one("SELECT COUNT(*) AS n FROM notifications WHERE user_id = ? AND channel = 'in_app'"
                     " AND status = 'sent'", (user_id,))["n"]


def mark_all_read(user_id):
    db = get_db()
    db.execute("UPDATE notifications SET status = 'read' WHERE user_id = ? AND status = 'sent'", (user_id,))
    db.commit()


def send_promotion(business, actor, data):
    clean = Validator(data).string("title", max_len=80, min_len=3, label="Title") \
        .string("message", max_len=500, min_len=5, label="Message").validate()
    db = get_db()
    audience = [r["customer_id"] for r in db.execute(
        "SELECT DISTINCT customer_id FROM orders WHERE business_id = ?", (business["id"],))]
    campaign = prefixed_code("CMP", 8)
    sent = suppressed = 0
    reached = []
    for customer_id in audience:
        if not is_permitted(customer_id, "promotional_communication"):
            suppressed += 1  # enforcement: no notification, no share with the email provider
            continue
        for channel in ("in_app", "email"):
            db.execute(
                """INSERT INTO notifications (public_id, user_id, channel, category, purpose_code, data_category,
                       subject, body, campaign_ref, sender_business_id) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (new_public_id(), customer_id, channel, "marketing", "promotional_communication",
                 "marketing_preferences" if channel == "in_app" else "email", clean["title"], clean["message"],
                 campaign, business["id"]))
        db.execute(
            """INSERT INTO third_party_shares (public_id, user_id, service_code, data_category, purpose_code,
                   reference, fields_shared, status, external_ref) VALUES (?,?,?,?,?,?,?,?,?)""",
            (new_public_id(), customer_id, "mailbridge", "email", "promotional_communication", campaign,
             json.dumps(["email", "preferred_name"]), "completed", prefixed_code("MB", 8)))
        record_access(customer_id, "mailbridge", "notification_store", "email",
                      purpose_code="promotional_communication", access_type="share", entity_type="campaign",
                      entity_id=campaign, actor=actor, conn=db, commit=False)
        sent += 1
        reached.append(customer_id)
    log_event("promotion.sent", "business", business["business_code"],
              {"campaign_ref": campaign, "audience": len(audience), "sent": sent, "suppressed": suppressed,
               "title": clean["title"]}, actor=actor, commit=False)
    db.commit()
    for uid in reached:
        push(uid)
    return {"campaign_ref": campaign, "audience": len(audience), "sent": sent, "suppressed": suppressed}


def campaigns(business_code, limit=20):
    rows = query_all("SELECT details, created_at FROM audit_logs WHERE action = 'promotion.sent' AND entity_id = ?"
                     " ORDER BY id DESC LIMIT ?", (business_code, limit))
    out = []
    for r in rows:
        d = json.loads(r["details"] or "{}")
        d["created_at"] = r["created_at"]
        out.append(d)
    return out


def get_for_user(user_id, public_id):
    row = query_one("SELECT * FROM notifications WHERE user_id = ? AND public_id = ?", (user_id, public_id))
    if row is None:
        raise NotFound("Notification not found.")
    return dict(row)
