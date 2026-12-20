"""Product catalogue: reads for customers, writes for businesses."""
import re

from database.db import get_db, query_all, query_one, rows_to_dicts
from modules.api import ApiError, NotFound, Validator
from modules.audit import log_event
from modules.identifiers import utc_now

PRODUCT_SELECT = """
    SELECT p.id, p.business_id, p.category_id, p.sku, p.name, p.description, p.unit, p.price_cents,
           p.is_available, p.image_url, p.created_at, p.updated_at,
           COALESCE(i.quantity, 0) AS stock, COALESCE(i.low_stock_threshold, 5) AS low_stock_threshold,
           c.name AS category_name, c.slug AS category_slug,
           b.business_name, b.is_open AS business_open
    FROM products p
    JOIN business_profiles b ON b.id = p.business_id
    JOIN users bu ON bu.id = b.user_id
    LEFT JOIN inventory i ON i.product_id = p.id
    LEFT JOIN categories c ON c.id = p.category_id
"""


def stock_state(product):
    if not product["is_available"]:
        return "unavailable"
    if product["stock"] <= 0:
        return "out_of_stock"
    if product["stock"] <= product["low_stock_threshold"]:
        return "low_stock"
    return "in_stock"


def decorate(product):
    p = dict(product)
    p["stock_state"] = stock_state(p)
    p["purchasable"] = p["stock_state"] in ("in_stock", "low_stock") and bool(p.get("business_open", 1))
    return p


# Customer-facing --------------------------------------------------------------

def list_categories(only_with_products=False):
    sql = """
        SELECT c.id, c.name, c.slug, c.description, c.created_by_business_id,
               (SELECT COUNT(*) FROM products p JOIN business_profiles b ON b.id = p.business_id
                 JOIN users u ON u.id = b.user_id
                 WHERE p.category_id = c.id AND p.is_available = 1 AND u.is_active = 1) AS product_count
        FROM categories c WHERE c.is_active = 1 ORDER BY c.name
    """
    cats = rows_to_dicts(query_all(sql))
    if only_with_products:
        cats = [c for c in cats if c["product_count"]]
    return cats


def search_products(q=None, category=None, business_id=None, include_unavailable=False, limit=200):
    where, params = ["bu.is_active = 1"], []
    if not include_unavailable:
        where.append("p.is_available = 1")
    if q:
        where.append("(p.name LIKE ? OR p.description LIKE ? OR c.name LIKE ?)")
        like = f"%{q.strip()}%"
        params += [like, like, like]
    if category:
        if str(category).isdigit():
            where.append("p.category_id = ?")
            params.append(int(category))
        else:
            where.append("c.slug = ?")
            params.append(category)
    if business_id:
        where.append("p.business_id = ?")
        params.append(business_id)
    sql = PRODUCT_SELECT + " WHERE " + " AND ".join(where) + " ORDER BY c.name, p.name LIMIT ?"
    params.append(limit)
    return [decorate(r) for r in query_all(sql, params)]


def get_product(product_id, include_unavailable=False):
    row = query_one(PRODUCT_SELECT + " WHERE p.id = ? AND bu.is_active = 1", (product_id,))
    if row is None or (not include_unavailable and not row["is_available"]):
        raise NotFound("Product not found.")
    return decorate(row)


def related_products(product, limit=4):
    rows = query_all(PRODUCT_SELECT + " WHERE p.category_id = ? AND p.id != ? AND p.is_available = 1"
                     " AND bu.is_active = 1 ORDER BY p.name LIMIT ?",
                     (product["category_id"], product["id"], limit))
    return [decorate(r) for r in rows]


# Business-facing --------------------------------------------------------------

def business_products(business_id):
    rows = query_all(PRODUCT_SELECT + " WHERE p.business_id = ? ORDER BY p.name", (business_id,))
    return [decorate(r) for r in rows]


def get_business_product(business_id, product_id):
    row = query_one(PRODUCT_SELECT + " WHERE p.id = ? AND p.business_id = ?", (product_id, business_id))
    if row is None:
        raise NotFound("Product not found.")  # 404, not 403: don't reveal other businesses' products
    return decorate(row)


def _validate_product(data, partial=False):
    v = Validator(data)
    req = not partial
    if req or v.present("name"):
        v.string("name", required=True, max_len=120, min_len=2, label="Name")
    if req or v.present("sku"):
        v.string("sku", required=True, max_len=40, pattern=re.compile(r"^[A-Za-z0-9\-_]+$"),
                 message="SKU may contain letters, numbers, - and _.", label="SKU")
    if req or v.present("price"):
        v.money("price", required=True, label="Price")
    if req or v.present("unit"):
        v.string("unit", required=True, max_len=40, label="Unit")
    if v.present("description"):
        v.string("description", required=False, max_len=1000, label="Description")
    if req or v.present("category_id"):
        v.integer("category_id", required=False, min_value=1, label="Category")
    if req or v.present("stock"):
        v.integer("stock", required=req, min_value=0, max_value=100000, label="Stock")
    if v.present("low_stock_threshold"):
        v.integer("low_stock_threshold", required=False, min_value=0, max_value=10000, label="Low-stock alert")
    if v.present("is_available"):
        v.boolean("is_available")
    clean = v.validate()
    if clean.get("category_id") and not query_one("SELECT 1 FROM categories WHERE id = ? AND is_active = 1",
                                                  (clean["category_id"],)):
        raise ApiError("Please correct the highlighted fields.", 422, "validation_error",
                       {"category_id": "Choose a valid category."})
    return clean


def create_product(business_id, data):
    clean = _validate_product(data)
    db = get_db()
    if query_one("SELECT 1 FROM products WHERE business_id = ? AND sku = ?", (business_id, clean["sku"])):
        raise ApiError("Please correct the highlighted fields.", 422, "validation_error",
                       {"sku": "You already have a product with this SKU."})
    cur = db.execute(
        "INSERT INTO products (business_id, category_id, sku, name, description, unit, price_cents, is_available)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (business_id, clean.get("category_id"), clean["sku"], clean["name"], clean.get("description"),
         clean["unit"], clean["price"], 1 if clean.get("is_available", True) is not False else 0),
    )
    pid = cur.lastrowid
    db.execute("INSERT INTO inventory (product_id, quantity, low_stock_threshold) VALUES (?,?,?)",
               (pid, clean["stock"], clean.get("low_stock_threshold") if clean.get("low_stock_threshold") is not None
                else 5))
    log_event("product.created", "product", pid, {"business_id": business_id, "sku": clean["sku"]}, commit=False)
    db.commit()
    return get_business_product(business_id, pid)


def update_product(business_id, product_id, data):
    product = get_business_product(business_id, product_id)
    clean = _validate_product(data, partial=True)
    db = get_db()
    if "sku" in clean and clean["sku"] != product["sku"] and query_one(
            "SELECT 1 FROM products WHERE business_id = ? AND sku = ? AND id != ?",
            (business_id, clean["sku"], product_id)):
        raise ApiError("Please correct the highlighted fields.", 422, "validation_error",
                       {"sku": "You already have a product with this SKU."})
    columns = {"name": "name", "sku": "sku", "price": "price_cents", "unit": "unit",
               "description": "description", "category_id": "category_id"}
    sets, params, changed = [], [], []
    for field, col in columns.items():
        if field in clean:
            sets.append(f"{col} = ?")
            params.append(clean[field])
            changed.append(field)
    if clean.get("is_available") is not None:
        sets.append("is_available = ?")
        params.append(1 if clean["is_available"] else 0)
        changed.append("is_available")
    if sets:
        sets.append("updated_at = ?")
        params += [utc_now(), product_id]
        db.execute(f"UPDATE products SET {', '.join(sets)} WHERE id = ?", params)
    inv_sets, inv_params = [], []
    if clean.get("stock") is not None:
        inv_sets.append("quantity = ?")
        inv_params.append(clean["stock"])
        changed.append("stock")
    if clean.get("low_stock_threshold") is not None:
        inv_sets.append("low_stock_threshold = ?")
        inv_params.append(clean["low_stock_threshold"])
        changed.append("low_stock_threshold")
    if inv_sets:
        inv_sets.append("updated_at = ?")
        inv_params += [utc_now(), product_id]
        db.execute(f"UPDATE inventory SET {', '.join(inv_sets)} WHERE product_id = ?", inv_params)
    if changed:
        details = {"fields": changed}
        if "price" in clean:
            details["price_cents"] = {"from": product["price_cents"], "to": clean["price"]}
        if "stock" in changed:
            details["stock"] = {"from": product["stock"], "to": clean["stock"]}
        log_event("product.updated", "product", product_id, details, commit=False)
    db.commit()
    return get_business_product(business_id, product_id)


def adjust_stock(business_id, product_id, quantity=None, delta=None):
    product = get_business_product(business_id, product_id)
    if quantity is None and delta is None:
        raise ApiError("Provide quantity or delta.", 422, "validation_error")
    new_qty = quantity if quantity is not None else product["stock"] + delta
    if new_qty < 0 or new_qty > 100000:
        raise ApiError("Stock must be between 0 and 100000.", 422, "validation_error",
                       {"quantity": "Stock must be between 0 and 100000."})
    db = get_db()
    db.execute("UPDATE inventory SET quantity = ?, updated_at = ? WHERE product_id = ?",
               (new_qty, utc_now(), product_id))
    log_event("inventory.updated", "product", product_id, {"from": product["stock"], "to": new_qty}, commit=False)
    db.commit()
    return get_business_product(business_id, product_id)


def slugify(name):
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "category"


def create_category(business_id, data):
    clean = Validator(data).string("name", max_len=60, min_len=2, label="Name") \
        .string("description", required=False, max_len=200, label="Description").validate()
    if query_one("SELECT 1 FROM categories WHERE name = ?", (clean["name"],)):
        raise ApiError("Please correct the highlighted fields.", 422, "validation_error",
                       {"name": "A category with this name already exists."})
    db = get_db()
    slug = slugify(clean["name"])
    base, n = slug, 2
    while query_one("SELECT 1 FROM categories WHERE slug = ?", (slug,)):
        slug, n = f"{base}-{n}", n + 1
    cur = db.execute("INSERT INTO categories (name, slug, description, created_by_business_id) VALUES (?,?,?,?)",
                     (clean["name"], slug, clean.get("description"), business_id))
    log_event("category.created", "category", cur.lastrowid, {"business_id": business_id}, commit=False)
    db.commit()
    return dict(query_one("SELECT * FROM categories WHERE id = ?", (cur.lastrowid,)))


def update_category(business_id, category_id, data):
    cat = query_one("SELECT * FROM categories WHERE id = ?", (category_id,))
    if cat is None:
        raise NotFound("Category not found.")
    if cat["created_by_business_id"] != business_id:
        raise ApiError("Platform categories and other businesses' categories cannot be edited.", 403, "forbidden")
    clean = Validator(data).string("name", max_len=60, min_len=2, label="Name") \
        .string("description", required=False, max_len=200, label="Description").validate()
    if query_one("SELECT 1 FROM categories WHERE name = ? AND id != ?", (clean["name"], category_id)):
        raise ApiError("Please correct the highlighted fields.", 422, "validation_error",
                       {"name": "A category with this name already exists."})
    db = get_db()
    db.execute("UPDATE categories SET name = ?, description = ? WHERE id = ?",
               (clean["name"], clean.get("description"), category_id))
    log_event("category.updated", "category", category_id, {"business_id": business_id}, commit=False)
    db.commit()
    return dict(query_one("SELECT * FROM categories WHERE id = ?", (category_id,)))
