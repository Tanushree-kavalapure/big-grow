"""Optional personalisation, gated by consent.

* Recommendations   - need `personalised_recommendations`; results are cached
                      in cache_entries for 24 hours.
* Saved preferences - need `shopping_personalisation` to save or to be used.
* Browsing events   - recorded only with `usage_analytics`.

Every entry point checks consent on the server. Withdrawing consent purges
the derived cache immediately; source data (orders, saved preferences) is
kept, unused, and shown as Restricted in the data footprint.
"""
import json
from datetime import datetime, timedelta, timezone

from database.db import get_db, query_all, query_one
from modules.api import ApiError, Validator
from modules.audit import log_event
from modules.catalog import PRODUCT_SELECT, decorate
from modules.consent import ensure_permitted, is_permitted
from modules.identifiers import utc_now

CACHE_HOURS = 24
MAX_RECOMMENDATIONS = 8


def purge_cache(db, user_id):
    db.execute("DELETE FROM cache_entries WHERE user_id = ?", (user_id,))


def _expiry():
    return (datetime.now(timezone.utc) + timedelta(hours=CACHE_HOURS)).strftime("%Y-%m-%d %H:%M:%S")


# Preferences ---------------------------------------------------------------------

def get_preferences(user_id):
    row = query_one("SELECT * FROM shopping_preferences WHERE user_id = ?", (user_id,))
    return {
        "favourite_categories": json.loads(row["favourite_categories"]) if row else [],
        "dietary_notes": row["dietary_notes"] if row else None,
        "saved": row is not None,
        "updated_at": row["updated_at"] if row else None,
        "in_use": row is not None and is_permitted(user_id, "shopping_personalisation"),
    }


def save_preferences(user, data):
    ensure_permitted(user["id"], "shopping_personalisation")
    favs = data.get("favourite_categories") or []
    if isinstance(favs, str):
        favs = [f for f in favs.split(",") if f]
    if not isinstance(favs, list) or len(favs) > 10:
        raise ApiError("Choose up to 10 categories.", 422, "validation_error",
                       {"favourite_categories": "Choose up to 10 categories."})
    valid = {r["slug"] for r in query_all("SELECT slug FROM categories WHERE is_active = 1")}
    favs = [f for f in dict.fromkeys(str(f) for f in favs)]
    unknown = [f for f in favs if f not in valid]
    if unknown:
        raise ApiError("Unknown category.", 422, "validation_error",
                       {"favourite_categories": f"Unknown category: {unknown[0]}"})
    clean = Validator(data).string("dietary_notes", required=False, max_len=200, label="Dietary notes").validate()
    db = get_db()
    db.execute(
        """INSERT INTO shopping_preferences (user_id, favourite_categories, dietary_notes) VALUES (?,?,?)
           ON CONFLICT(user_id) DO UPDATE SET favourite_categories = excluded.favourite_categories,
               dietary_notes = excluded.dietary_notes, updated_at = ?""",
        (user["id"], json.dumps(favs), clean.get("dietary_notes"), utc_now()))
    purge_cache(db, user["id"])
    log_event("preferences.updated", "user", user["public_id"], {"categories": len(favs)}, commit=False)
    db.commit()
    return get_preferences(user["id"])


# Recommendations -------------------------------------------------------------------

def recommendations(user, exclude_ids=()):
    """Products suggested from the customer's own orders (and preferences, if allowed)."""
    ensure_permitted(user["id"], "personalised_recommendations")
    db = get_db()
    key = f"rec:{user['id']}"
    cached = db.execute("SELECT payload FROM cache_entries WHERE cache_key = ? AND expires_at > ?",
                        (key, utc_now())).fetchone()
    if cached:
        payload = json.loads(cached["payload"])
    else:
        payload = _compute(user["id"])
        db.execute("DELETE FROM cache_entries WHERE user_id = ?", (user["id"],))
        db.execute("INSERT INTO cache_entries (cache_key, user_id, data_category, purpose_code, payload, expires_at)"
                   " VALUES (?,?,?,?,?,?)",
                   (key, user["id"], "purchase_history", "personalised_recommendations", json.dumps(payload),
                    _expiry()))
        if payload["used_preferences"]:
            db.execute("INSERT INTO cache_entries (cache_key, user_id, data_category, purpose_code, payload,"
                       " expires_at) VALUES (?,?,?,?,?,?)",
                       (f"recpref:{user['id']}", user["id"], "shopping_preferences", "shopping_personalisation",
                        json.dumps({"categories": payload["preferred_categories"]}), _expiry()))
        db.commit()
    ids = [pid for pid in payload["product_ids"] if pid not in set(exclude_ids)]
    if not ids:
        return {"products": [], "used_preferences": payload["used_preferences"], "based_on_orders": payload["orders"]}
    rows = query_all(PRODUCT_SELECT + f" WHERE p.id IN ({','.join('?' * len(ids))}) AND p.is_available = 1"
                     " AND bu.is_active = 1", ids)
    by_id = {r["id"]: decorate(r) for r in rows}
    products = [by_id[i] for i in ids if i in by_id and by_id[i]["purchasable"]][:MAX_RECOMMENDATIONS]
    return {"products": products, "used_preferences": payload["used_preferences"], "based_on_orders": payload["orders"]}


def _compute(user_id):
    bought = query_all(
        """SELECT oi.product_id, p.category_id, SUM(oi.quantity) AS qty
           FROM order_items oi JOIN orders o ON o.id = oi.order_id JOIN products p ON p.id = oi.product_id
           WHERE o.customer_id = ? AND o.status NOT IN ('rejected','cancelled')
           GROUP BY oi.product_id ORDER BY qty DESC""", (user_id,))
    orders = query_one("SELECT COUNT(*) AS n FROM orders WHERE customer_id = ? AND status NOT IN"
                       " ('rejected','cancelled')", (user_id,))["n"]
    weights = {}
    for b in bought:
        weights[b["category_id"]] = weights.get(b["category_id"], 0) + b["qty"]
    preferred = []
    if is_permitted(user_id, "shopping_personalisation"):
        prefs = get_preferences(user_id)
        preferred = prefs["favourite_categories"]
        if preferred:
            for r in query_all(f"SELECT id FROM categories WHERE slug IN ({','.join('?' * len(preferred))})",
                               preferred):
                weights[r["id"]] = weights.get(r["id"], 0) + 5
    buy_again = [b["product_id"] for b in bought][:4]
    discover = []
    if weights:
        cats = sorted(weights, key=lambda c: -weights[c])
        rows = query_all(
            f"""SELECT p.id, p.category_id FROM products p JOIN inventory i ON i.product_id = p.id
                WHERE p.is_available = 1 AND i.quantity > 0 AND p.category_id IN ({','.join('?' * len(cats))})
                ORDER BY p.name""", cats)
        rank = {c: i for i, c in enumerate(cats)}
        seen = set(b["product_id"] for b in bought)
        discover = [r["id"] for r in sorted(rows, key=lambda r: rank[r["category_id"]]) if r["id"] not in seen]
    ids = list(dict.fromkeys(buy_again + discover))[:MAX_RECOMMENDATIONS * 2]
    return {"product_ids": ids, "used_preferences": bool(preferred), "preferred_categories": preferred,
            "orders": orders}


# Analytics ---------------------------------------------------------------------------

def track(user_id, event_type, product_id=None, category_id=None, search_term=None):
    """Record a browsing event only if the customer allows it. Returns True if stored."""
    if not is_permitted(user_id, "usage_analytics"):
        return False
    db = get_db()
    db.execute("INSERT INTO analytics_events (user_id, event_type, product_id, category_id, search_term)"
               " VALUES (?,?,?,?,?)", (user_id, event_type, product_id, category_id,
                                       (search_term or "")[:80] or None))
    db.commit()
    return True
