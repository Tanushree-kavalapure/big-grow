"""Data access records: who touched a customer's personal data, through which
service, for what purpose, and whether it was allowed.

Read access from dashboards is de-duplicated (one row per accessor, subject,
location and category within a short window) so live page refreshes do not
flood the table. Denied attempts are always kept: they are what the footprint
shows as "Unauthorised Access".
"""
import json

from flask import g, has_request_context

from database.db import get_db

DEDUPE_MINUTES = 10


def record_access(subject_user_id, service_code, location_code, categories, *, purpose_code=None,
                  access_type="read", entity_type=None, entity_id=None, authorized=True, reason=None,
                  actor=None, conn=None, commit=True, fields=None, simulation_id=None, created_at=None):
    if subject_user_id is None:
        return
    db = conn or get_db()
    if actor is None and has_request_context():
        actor = g.get("user")
    actor_id = actor["id"] if actor else None
    actor_role = actor["role"] if actor else "system"
    if isinstance(categories, str):
        categories = [categories]
    for category in categories:
        if authorized and access_type == "read" and simulation_id is None:
            recent = db.execute(
                f"""SELECT 1 FROM data_access_records WHERE subject_user_id = ? AND accessor_user_id IS ?
                       AND service_code = ? AND location_code = ? AND data_category = ? AND authorized = 1
                       AND IFNULL(entity_id, '') = IFNULL(?, '')
                       AND created_at >= datetime('now', '-{DEDUPE_MINUTES} minutes') LIMIT 1""",
                (subject_user_id, actor_id, service_code, location_code, category, entity_id)).fetchone()
            if recent:
                continue
        db.execute(
            """INSERT INTO data_access_records (subject_user_id, accessor_user_id, accessor_role, service_code,
                   location_code, data_category, purpose_code, access_type, entity_type, entity_id, authorized,
                   reason, fields, is_simulated, simulation_id, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,COALESCE(?, datetime('now')))""",
            (subject_user_id, actor_id, actor_role, service_code, location_code, category, purpose_code,
             access_type, entity_type, None if entity_id is None else str(entity_id), 1 if authorized else 0,
             reason, json.dumps(FIELDS_BY_CATEGORY.get(category, []) if fields is None else
                                [f for f in fields if f in FIELDS_BY_CATEGORY.get(category, fields)]),
             1 if simulation_id else 0, simulation_id, created_at))
    if commit:
        db.commit()


# Which concrete fields each category maps to (used when a caller does not list them).
FIELDS_BY_CATEGORY = {
    "name": ["delivery_name", "full_name", "recipient_name"],
    "phone": ["delivery_phone", "phone"],
    "email": ["email"],
    "address": ["delivery_line1", "delivery_line2", "delivery_city", "delivery_postal", "line1", "city",
                "postal_code"],
    "purchase_history": ["order_items", "total_cents"],
    "date_of_birth": ["date_of_birth"],
    "location": ["delivery_line1", "delivery_city", "delivery_postal"],
    "metadata": [],
}


def record_denied(subject_user_id, service_code, location_code, categories, entity_type, entity_id, reason):
    record_access(subject_user_id, service_code, location_code, categories, access_type="read",
                  entity_type=entity_type, entity_id=entity_id, authorized=False, reason=reason)
