"""Shopping cart for customers. One active cart per customer."""
from flask import current_app

from database.db import get_db, query_all, query_one
from modules.api import ApiError
from modules.catalog import get_product, stock_state
from modules.identifiers import utc_now

MAX_LINE_QTY = 50


def get_or_create_cart(customer_id):
    db = get_db()
    cart = query_one("SELECT * FROM carts WHERE customer_id = ? AND status = 'active'", (customer_id,))
    if cart is None:
        cur = db.execute("INSERT INTO carts (customer_id) VALUES (?)", (customer_id,))
        db.commit()
        cart = query_one("SELECT * FROM carts WHERE id = ?", (cur.lastrowid,))
    return cart


def delivery_fee_for(subtotal_cents):
    cfg = current_app.config
    if subtotal_cents == 0 or subtotal_cents >= cfg["FREE_DELIVERY_THRESHOLD_CENTS"]:
        return 0
    return cfg["DELIVERY_FEE_CENTS"]


def cart_summary(customer_id):
    """Cart lines grouped by business, with per-store and overall totals.

    Each store's order is delivered separately, so the delivery fee is
    worked out per store.
    """
    cart = get_or_create_cart(customer_id)
    rows = query_all(
        """SELECT ci.product_id, ci.quantity, p.name, p.unit, p.price_cents, p.is_available, p.business_id, p.image_url,
                  COALESCE(i.quantity, 0) AS stock, COALESCE(i.low_stock_threshold, 5) AS low_stock_threshold,
                  b.business_name, c.name AS category_name, c.slug AS category_slug
           FROM cart_items ci
           JOIN products p ON p.id = ci.product_id
           JOIN business_profiles b ON b.id = p.business_id
           LEFT JOIN inventory i ON i.product_id = p.id
           LEFT JOIN categories c ON c.id = p.category_id
           WHERE ci.cart_id = ? ORDER BY b.business_name, ci.id""",
        (cart["id"],),
    )
    groups, items = {}, []
    for r in rows:
        item = dict(r)
        item["stock_state"] = stock_state(item)
        item["line_total_cents"] = item["price_cents"] * item["quantity"]
        item["problem"] = None
        if not item["is_available"]:
            item["problem"] = "No longer available"
        elif item["quantity"] > item["stock"]:
            item["problem"] = f"Only {item['stock']} left" if item["stock"] else "Out of stock"
        items.append(item)
        g = groups.setdefault(item["business_id"], {
            "business_id": item["business_id"], "business_name": item["business_name"], "items": [],
            "subtotal_cents": 0,
        })
        g["items"].append(item)
        g["subtotal_cents"] += item["line_total_cents"]
    for g in groups.values():
        g["delivery_fee_cents"] = delivery_fee_for(g["subtotal_cents"])
        g["total_cents"] = g["subtotal_cents"] + g["delivery_fee_cents"]
    subtotal = sum(g["subtotal_cents"] for g in groups.values())
    fees = sum(g["delivery_fee_cents"] for g in groups.values())
    return {
        "cart_id": cart["id"],
        "items": items,
        "groups": list(groups.values()),
        "item_count": sum(i["quantity"] for i in items),
        "subtotal_cents": subtotal,
        "delivery_fee_cents": fees,
        "total_cents": subtotal + fees,
        "has_problems": any(i["problem"] for i in items),
        "free_delivery_threshold_cents": current_app.config["FREE_DELIVERY_THRESHOLD_CENTS"],
    }


def item_count(customer_id):
    row = query_one(
        "SELECT COALESCE(SUM(ci.quantity), 0) FROM cart_items ci JOIN carts c ON c.id = ci.cart_id"
        " WHERE c.customer_id = ? AND c.status = 'active'", (customer_id,))
    return row[0] if row else 0


def _check_qty(product, quantity):
    if quantity < 1 or quantity > MAX_LINE_QTY:
        raise ApiError(f"Quantity must be between 1 and {MAX_LINE_QTY}.", 422, "validation_error",
                       {"quantity": f"Quantity must be between 1 and {MAX_LINE_QTY}."})
    if not product["purchasable"]:
        raise ApiError(f"{product['name']} is currently unavailable.", 409, "unavailable")
    if quantity > product["stock"]:
        raise ApiError(f"Only {product['stock']} of {product['name']} in stock.", 409, "insufficient_stock")


def add_item(customer_id, product_id, quantity=1):
    product = get_product(product_id)
    cart = get_or_create_cart(customer_id)
    existing = query_one("SELECT quantity FROM cart_items WHERE cart_id = ? AND product_id = ?",
                         (cart["id"], product_id))
    new_qty = quantity + (existing["quantity"] if existing else 0)
    _check_qty(product, new_qty)
    db = get_db()
    if existing:
        db.execute("UPDATE cart_items SET quantity = ? WHERE cart_id = ? AND product_id = ?",
                   (new_qty, cart["id"], product_id))
    else:
        db.execute("INSERT INTO cart_items (cart_id, product_id, quantity) VALUES (?,?,?)",
                   (cart["id"], product_id, new_qty))
    db.execute("UPDATE carts SET updated_at = ? WHERE id = ?", (utc_now(), cart["id"]))
    db.commit()
    return cart_summary(customer_id)


def set_quantity(customer_id, product_id, quantity):
    cart = get_or_create_cart(customer_id)
    if not query_one("SELECT 1 FROM cart_items WHERE cart_id = ? AND product_id = ?", (cart["id"], product_id)):
        raise ApiError("That product is not in your cart.", 404, "not_found")
    if quantity == 0:
        return remove_item(customer_id, product_id)
    _check_qty(get_product(product_id, include_unavailable=True), quantity)
    db = get_db()
    db.execute("UPDATE cart_items SET quantity = ? WHERE cart_id = ? AND product_id = ?",
               (quantity, cart["id"], product_id))
    db.execute("UPDATE carts SET updated_at = ? WHERE id = ?", (utc_now(), cart["id"]))
    db.commit()
    return cart_summary(customer_id)


def remove_item(customer_id, product_id):
    cart = get_or_create_cart(customer_id)
    db = get_db()
    db.execute("DELETE FROM cart_items WHERE cart_id = ? AND product_id = ?", (cart["id"], product_id))
    db.execute("UPDATE carts SET updated_at = ? WHERE id = ?", (utc_now(), cart["id"]))
    db.commit()
    return cart_summary(customer_id)
