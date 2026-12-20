"""Customer dashboard: store, cart, checkout, orders, profile, privacy centre."""
from flask import Blueprint, g, redirect, render_template, request, url_for

from database.db import get_db, query_all, query_one, query_value, rows_to_dicts
from modules import cart as cart_service
from modules import catalog, orders
from modules.api import PHONE_RE, POSTAL_RE, ApiError, NotFound, Validator, json_body, ok
from modules.audit import log_event
from modules.authentication import public_user
from modules.authorization import permission_required, protect_blueprint
from modules.identifiers import utc_now

bp = Blueprint("customer", __name__)
protect_blueprint(bp, "customer")



def _customer_profile():
    return query_one("SELECT * FROM customer_profiles WHERE user_id = ?", (g.user["id"],))


def _addresses():
    return rows_to_dicts(query_all(
        "SELECT * FROM addresses WHERE user_id = ? AND is_deleted = 0 ORDER BY is_default DESC, id",
        (g.user["id"],)))


# Pages ------------------------------------------------------------------------

@bp.route("/customer/")
def store():
    q = request.args.get("q", "").strip()
    category = request.args.get("category", "").strip()
    products = catalog.search_products(q=q or None, category=category or None)
    categories = catalog.list_categories(only_with_products=True)
    active = next((c for c in categories if c["slug"] == category), None)
    in_cart = {i["product_id"]: i["quantity"] for i in cart_service.cart_summary(g.user["id"])["items"]}
    current = [o for o in orders.list_customer_orders(g.user["id"]) if o["is_active"]][:3]
    return render_template("customer/store.html", products=products, categories=categories, q=q,
                           category=category, active_category=active, in_cart=in_cart, current_orders=current)


@bp.route("/customer/products/<int:product_id>")
def product_detail(product_id):
    product = catalog.get_product(product_id)
    in_cart = {i["product_id"]: i["quantity"] for i in cart_service.cart_summary(g.user["id"])["items"]}
    return render_template("customer/product.html", product=product, related=catalog.related_products(product),
                           in_cart=in_cart)


@bp.route("/customer/cart")
def cart_page():
    return render_template("customer/cart.html", cart=cart_service.cart_summary(g.user["id"]))


@bp.route("/customer/checkout")
def checkout_page():
    summary = cart_service.cart_summary(g.user["id"])
    if not summary["items"]:
        return redirect(url_for("customer.cart_page"))
    return render_template("customer/checkout.html", cart=summary, addresses=_addresses())


@bp.route("/customer/orders/confirmation/<checkout_ref>")
def confirmation(checkout_ref):
    rows = query_all("SELECT order_number FROM orders WHERE checkout_ref = ? AND customer_id = ? ORDER BY id",
                     (checkout_ref, g.user["id"]))
    if not rows:
        raise NotFound("Order not found.")
    placed = [orders.get_customer_order(g.user["id"], r["order_number"]) for r in rows]
    return render_template("customer/confirmation.html", orders=placed, checkout_ref=checkout_ref,
                           grand_total=sum(o["total_cents"] for o in placed))


@bp.route("/customer/orders")
def orders_page():
    all_orders = orders.list_customer_orders(g.user["id"])
    return render_template("customer/orders.html",
                           current=[o for o in all_orders if o["is_active"]],
                           previous=[o for o in all_orders if not o["is_active"]])


@bp.route("/customer/orders/<order_number>")
def order_detail(order_number):
    return render_template("customer/order_detail.html",
                           order=orders.get_customer_order(g.user["id"], order_number))


@bp.route("/customer/profile")
def profile_page():
    return render_template("customer/profile.html", profile=_customer_profile(), addresses=_addresses())


@bp.route("/customer/privacy")
def privacy_page():
    uid = g.user["id"]
    overview = {
        "profile": _customer_profile(),
        "address_count": query_value("SELECT COUNT(*) FROM addresses WHERE user_id = ? AND is_deleted = 0", (uid,), 0),
        "order_count": query_value("SELECT COUNT(*) FROM orders WHERE customer_id = ?", (uid,), 0),
        "consents": rows_to_dicts(query_all(
            "SELECT purpose, status, lawful_basis, policy_version, recorded_at FROM consent_records"
            " WHERE user_id = ? ORDER BY id DESC", (uid,))),
    }
    return render_template("customer/privacy.html", overview=overview)


# Catalogue API ---------------------------------------------------------------------

@bp.route("/api/catalog/categories")
@permission_required("catalog:read")
def api_categories():
    return ok(catalog.list_categories(only_with_products=True))


@bp.route("/api/catalog/products")
@permission_required("catalog:read")
def api_products():
    return ok(catalog.search_products(q=request.args.get("q"), category=request.args.get("category")))


@bp.route("/api/catalog/products/<int:product_id>")
@permission_required("catalog:read")
def api_product(product_id):
    return ok(catalog.get_product(product_id))


# Cart API -------------------------------------------------------------------------

def _qty(data, field="quantity", default=None):
    v = Validator(data)
    if default is not None and field not in data:
        return default
    return v.integer(field, min_value=0, max_value=cart_service.MAX_LINE_QTY, label="Quantity").validate()[field]


@bp.route("/api/cart")
@permission_required("cart:manage")
def api_cart():
    return ok(cart_service.cart_summary(g.user["id"]))


@bp.route("/api/cart/items", methods=["POST"])
@permission_required("cart:manage")
def api_cart_add():
    data = json_body()
    product_id = Validator(data).integer("product_id", min_value=1, label="Product").validate()["product_id"]
    qty = _qty(data, default=1)
    if qty < 1:
        raise ApiError("Quantity must be at least 1.", 422, "validation_error")
    return ok(cart_service.add_item(g.user["id"], product_id, qty), 201)


@bp.route("/api/cart/items/<int:product_id>", methods=["PATCH"])
@permission_required("cart:manage")
def api_cart_update(product_id):
    return ok(cart_service.set_quantity(g.user["id"], product_id, _qty(json_body())))


@bp.route("/api/cart/items/<int:product_id>", methods=["DELETE"])
@permission_required("cart:manage")
def api_cart_remove(product_id):
    return ok(cart_service.remove_item(g.user["id"], product_id))


# Orders API -------------------------------------------------------------------------

@bp.route("/api/orders", methods=["POST"])
@permission_required("order:place")
def api_place_order():
    data = json_body()
    v = Validator(data).integer("address_id", min_value=1, label="Delivery address") \
        .string("notes", required=False, max_len=500, label="Notes")
    clean = v.validate()
    placed = orders.place_orders(g.user, clean["address_id"], clean.get("notes"))
    ref = placed[0]["checkout_ref"]
    return ok({
        "checkout_ref": ref,
        "orders": [{"order_number": o["order_number"], "status": o["status"], "total_cents": o["total_cents"]}
                   for o in placed],
        "redirect": url_for("customer.confirmation", checkout_ref=ref),
    }, 201)


@bp.route("/api/orders")
@permission_required("order:read_own")
def api_orders():
    return ok(orders.list_customer_orders(g.user["id"]))


@bp.route("/api/orders/<order_number>")
@permission_required("order:read_own")
def api_order(order_number):
    return ok(orders.get_customer_order(g.user["id"], order_number))


@bp.route("/api/orders/<order_number>/cancel", methods=["POST"])
@permission_required("order:cancel_own")
def api_cancel_order(order_number):
    order = orders.customer_cancel(g.user, order_number)
    return ok({"order_number": order["order_number"], "status": order["status"]})


# Profile & addresses API --------------------------------------------------------------

@bp.route("/api/profile")
@permission_required("profile:manage_own")
def api_profile():
    profile = _customer_profile()
    return ok({"user": public_user(g.user), "customer_code": profile["customer_code"],
               "preferred_name": profile["preferred_name"], "preferred_contact": profile["preferred_contact"]})


@bp.route("/api/profile", methods=["PATCH"])
@permission_required("profile:manage_own")
def api_update_profile():
    data = json_body()
    v = Validator(data)
    v.string("full_name", max_len=100, min_len=2, label="Full name")
    v.string("phone", required=False, max_len=20, pattern=PHONE_RE, message="Enter a valid phone number.",
             label="Phone")
    v.string("preferred_name", required=False, max_len=50, label="Preferred name")
    v.choice("preferred_contact", ("email", "phone"), required=False, label="Preferred contact")
    clean = v.validate()
    if clean.get("preferred_contact") == "phone" and not clean.get("phone"):
        raise ApiError("Please correct the highlighted fields.", 422, "validation_error",
                       {"phone": "Add a phone number to use it as your preferred contact."})
    db = get_db()
    now = utc_now()
    db.execute("UPDATE users SET full_name = ?, phone = ?, updated_at = ? WHERE id = ?",
               (clean["full_name"], clean.get("phone"), now, g.user["id"]))
    db.execute("UPDATE customer_profiles SET preferred_name = ?, preferred_contact = COALESCE(?, preferred_contact),"
               " updated_at = ? WHERE user_id = ?",
               (clean.get("preferred_name"), clean.get("preferred_contact"), now, g.user["id"]))
    log_event("profile.updated", "user", g.user["public_id"], {"fields": sorted(clean)}, commit=False)
    db.commit()
    return ok({"message": "Profile saved."})


def _validate_address(data):
    v = Validator(data)
    v.string("label", required=False, max_len=30, label="Label")
    v.string("recipient_name", max_len=100, min_len=2, label="Recipient name")
    v.string("phone", max_len=20, pattern=PHONE_RE, message="Enter a valid phone number.", label="Phone")
    v.string("line1", max_len=150, label="Address line 1")
    v.string("line2", required=False, max_len=150, label="Address line 2")
    v.string("city", max_len=60, label="City")
    v.string("state", required=False, max_len=60, label="State")
    v.string("postal_code", max_len=10, pattern=POSTAL_RE, message="Enter a valid postal code.",
             label="Postal code")
    v.string("instructions", required=False, max_len=200, label="Delivery instructions")
    v.boolean("is_default", default=False)
    return v.validate()


def _own_address(address_id):
    row = query_one("SELECT * FROM addresses WHERE id = ? AND user_id = ? AND is_deleted = 0",
                    (address_id, g.user["id"]))
    if row is None:
        raise NotFound("Address not found.")
    return row


@bp.route("/api/addresses")
@permission_required("address:manage_own")
def api_addresses():
    return ok(_addresses())


@bp.route("/api/addresses", methods=["POST"])
@permission_required("address:manage_own")
def api_add_address():
    clean = _validate_address(json_body())
    db = get_db()
    has_any = query_value("SELECT COUNT(*) FROM addresses WHERE user_id = ? AND is_deleted = 0",
                          (g.user["id"],), 0)
    make_default = clean["is_default"] or not has_any
    if make_default:
        db.execute("UPDATE addresses SET is_default = 0 WHERE user_id = ?", (g.user["id"],))
    cur = db.execute(
        "INSERT INTO addresses (user_id, label, recipient_name, phone, line1, line2, city, state, postal_code,"
        " instructions, is_default) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (g.user["id"], clean.get("label") or "Home", clean["recipient_name"], clean["phone"], clean["line1"],
         clean.get("line2"), clean["city"], clean.get("state"), clean["postal_code"], clean.get("instructions"),
         1 if make_default else 0))
    log_event("address.created", "address", cur.lastrowid, commit=False)
    db.commit()
    return ok(dict(_own_address(cur.lastrowid)), 201)


@bp.route("/api/addresses/<int:address_id>", methods=["PATCH"])
@permission_required("address:manage_own")
def api_update_address(address_id):
    _own_address(address_id)
    clean = _validate_address(json_body())
    db = get_db()
    if clean["is_default"]:
        db.execute("UPDATE addresses SET is_default = 0 WHERE user_id = ?", (g.user["id"],))
    db.execute(
        "UPDATE addresses SET label = ?, recipient_name = ?, phone = ?, line1 = ?, line2 = ?, city = ?, state = ?,"
        " postal_code = ?, instructions = ?, is_default = CASE WHEN ? THEN 1 ELSE is_default END, updated_at = ?"
        " WHERE id = ?",
        (clean.get("label") or "Home", clean["recipient_name"], clean["phone"], clean["line1"], clean.get("line2"),
         clean["city"], clean.get("state"), clean["postal_code"], clean.get("instructions"),
         1 if clean["is_default"] else 0, utc_now(), address_id))
    log_event("address.updated", "address", address_id, commit=False)
    db.commit()
    return ok(dict(_own_address(address_id)))


@bp.route("/api/addresses/<int:address_id>", methods=["DELETE"])
@permission_required("address:manage_own")
def api_delete_address(address_id):
    addr = _own_address(address_id)
    db = get_db()
    # Soft delete: past orders keep their own snapshot of the address.
    db.execute("UPDATE addresses SET is_deleted = 1, is_default = 0, updated_at = ? WHERE id = ?",
               (utc_now(), address_id))
    if addr["is_default"]:
        nxt = query_one("SELECT id FROM addresses WHERE user_id = ? AND is_deleted = 0 ORDER BY id LIMIT 1",
                        (g.user["id"],))
        if nxt:
            db.execute("UPDATE addresses SET is_default = 1 WHERE id = ?", (nxt["id"],))
    log_event("address.deleted", "address", address_id, commit=False)
    db.commit()
    return ok({"deleted": True})
