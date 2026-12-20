"""Business dashboard: overview, orders, inventory, categories, analytics.

Every query is scoped to current_business(); a business can never read
another business's orders or products, and sees only the customer details
needed to fulfil an order (see modules/privacy.py).
"""
from datetime import datetime, timedelta, timezone

from flask import Blueprint, g, render_template, request

from database.db import query_all, query_one, rows_to_dicts
from modules import catalog, notifications, orders
from modules.api import ApiError, Validator, json_body, ok
from modules.authorization import current_business, permission_required, protect_blueprint

bp = Blueprint("business", __name__)
protect_blueprint(bp, "business")


# Reusable data functions -----------------------------------------------------------

def overview_stats(business_id):
    row = query_one(
        """SELECT COUNT(*) AS total_orders,
                  SUM(CASE WHEN status = 'placed' THEN 1 ELSE 0 END) AS new_orders,
                  SUM(CASE WHEN status IN ('placed','accepted','preparing','ready_for_pickup') THEN 1 ELSE 0 END)
                      AS pending_orders,
                  SUM(CASE WHEN status IN ('picked_up','out_for_delivery') THEN 1 ELSE 0 END) AS in_transit,
                  SUM(CASE WHEN status = 'delivered' THEN 1 ELSE 0 END) AS completed_orders,
                  SUM(CASE WHEN status IN ('rejected','cancelled') THEN 1 ELSE 0 END) AS closed_unfulfilled,
                  SUM(CASE WHEN status = 'delivered' THEN total_cents ELSE 0 END) AS revenue_cents
           FROM orders WHERE business_id = ?""", (business_id,))
    stats = {k: (row[k] or 0) for k in row.keys()}
    stats.update(inventory_status(business_id))
    return stats


def inventory_status(business_id):
    products = catalog.business_products(business_id)
    counts = {"in_stock": 0, "low_stock": 0, "out_of_stock": 0, "unavailable": 0}
    for p in products:
        counts[p["stock_state"]] += 1
    return {
        "product_count": len(products),
        "available_products": counts["in_stock"] + counts["low_stock"],
        "inventory": counts,
        "stock_units": sum(p["stock"] for p in products),
        "attention": [p for p in products if p["stock_state"] in ("low_stock", "out_of_stock")][:8],
    }


def analytics(business_id, days=7):
    days = max(1, min(days, 90))
    today = datetime.now(timezone.utc).date()
    start = today - timedelta(days=days - 1)
    rows = query_all(
        """SELECT date(created_at) AS day, COUNT(*) AS orders,
                  SUM(CASE WHEN status NOT IN ('rejected','cancelled') THEN total_cents ELSE 0 END) AS revenue_cents
           FROM orders WHERE business_id = ? AND date(created_at) >= ? GROUP BY day""",
        (business_id, start.isoformat()))
    by_day = {r["day"]: r for r in rows}
    daily = []
    for i in range(days):
        d = start + timedelta(days=i)
        r = by_day.get(d.isoformat())
        daily.append({"day": d.isoformat(), "label": d.strftime("%a %d"),
                      "orders": r["orders"] if r else 0, "revenue_cents": (r["revenue_cents"] or 0) if r else 0})
    popular = rows_to_dicts(query_all(
        """SELECT oi.product_name, SUM(oi.quantity) AS units, SUM(oi.line_total_cents) AS revenue_cents,
                  COUNT(DISTINCT o.id) AS orders
           FROM order_items oi JOIN orders o ON o.id = oi.order_id
           WHERE o.business_id = ? AND o.status NOT IN ('rejected','cancelled') AND date(o.created_at) >= ?
           GROUP BY oi.product_name ORDER BY units DESC, revenue_cents DESC LIMIT 5""",
        (business_id, start.isoformat())))
    total_orders = sum(d["orders"] for d in daily)
    revenue = sum(d["revenue_cents"] for d in daily)
    fulfilled = query_one(
        """SELECT COUNT(*) AS n FROM orders WHERE business_id = ? AND status NOT IN ('rejected','cancelled')
           AND date(created_at) >= ?""", (business_id, start.isoformat()))["n"]
    return {
        "days": days,
        "daily": daily,
        "total_orders": total_orders,
        "revenue_cents": revenue,
        "average_order_cents": revenue // fulfilled if fulfilled else 0,
        "popular": popular,
        "inventory": inventory_status(business_id),
    }


def business_categories(business_id):
    cats = catalog.list_categories()
    for c in cats:
        c["editable"] = c["created_by_business_id"] == business_id
        c["own_product_count"] = sum(1 for _ in query_all(
            "SELECT 1 FROM products WHERE category_id = ? AND business_id = ?", (c["id"], business_id)))
    return cats


# Pages ---------------------------------------------------------------------------

@bp.route("/business/")
def overview():
    biz = current_business()
    return render_template("business/overview.html", biz=biz, stats=overview_stats(biz["id"]),
                           incoming=orders.list_business_orders(biz["id"], status="active", limit=6))


@bp.route("/business/orders")
def orders_page():
    biz = current_business()
    status = request.args.get("status", "active")
    if status not in ("active", "closed", "all", *orders.STATUS_LABELS):
        status = "active"
    return render_template("business/orders.html", biz=biz, status=status,
                           orders=orders.list_business_orders(biz["id"], None if status == "all" else status),
                           counts=overview_stats(biz["id"]))


@bp.route("/business/orders/<order_number>")
def order_detail(order_number):
    biz = current_business()
    return render_template("business/order_detail.html", biz=biz,
                           order=orders.get_business_order(biz["id"], order_number))


@bp.route("/business/inventory")
def inventory_page():
    biz = current_business()
    return render_template("business/inventory.html", biz=biz, products=catalog.business_products(biz["id"]),
                           categories=catalog.list_categories(), stats=inventory_status(biz["id"]),
                           filter=request.args.get("filter", "all"))


@bp.route("/business/categories")
def categories_page():
    biz = current_business()
    return render_template("business/categories.html", biz=biz, categories=business_categories(biz["id"]))


@bp.route("/business/analytics")
def analytics_page():
    biz = current_business()
    try:
        days = int(request.args.get("days", 7))
    except ValueError:
        days = 7
    days = days if days in (7, 14, 30) else 7
    return render_template("business/analytics.html", biz=biz, data=analytics(biz["id"], days))


# API -------------------------------------------------------------------------------

@bp.route("/api/business/summary")
@permission_required("business:dashboard")
def api_summary():
    biz = current_business()
    stats = overview_stats(biz["id"])
    stats.pop("attention", None)
    return ok({"business": {"business_code": biz["business_code"], "business_name": biz["business_name"]},
               "stats": stats})


@bp.route("/api/business/orders")
@permission_required("business:orders:read")
def api_orders():
    status = request.args.get("status")
    return ok(orders.list_business_orders(current_business()["id"], status))


@bp.route("/api/business/orders/<order_number>")
@permission_required("business:orders:read")
def api_order(order_number):
    return ok(orders.get_business_order(current_business()["id"], order_number))


@bp.route("/api/business/orders/<order_number>/status", methods=["POST"])
@permission_required("business:orders:manage")
def api_order_status(order_number):
    data = json_body()
    clean = Validator(data).choice("status", ("accepted", "rejected", "preparing", "ready_for_pickup"),
                                   label="Status") \
        .string("reason", required=False, max_len=300, label="Reason").validate()
    if clean["status"] == "rejected" and not clean.get("reason"):
        clean["reason"] = "Rejected by store"
    updated = orders.business_set_status(current_business()["id"], order_number, clean["status"], g.user,
                                         note=clean.get("reason") if clean["status"] == "rejected" else None)
    return ok({"order_number": updated["order_number"], "status": updated["status"],
               "status_label": orders.label(updated["status"])})


@bp.route("/api/business/products")
@permission_required("business:inventory:manage")
def api_products():
    return ok(catalog.business_products(current_business()["id"]))


@bp.route("/api/business/products", methods=["POST"])
@permission_required("business:inventory:manage")
def api_create_product():
    return ok(catalog.create_product(current_business()["id"], json_body()), 201)


@bp.route("/api/business/products/<int:product_id>", methods=["PATCH"])
@permission_required("business:inventory:manage")
def api_update_product(product_id):
    return ok(catalog.update_product(current_business()["id"], product_id, json_body()))


@bp.route("/api/business/products/<int:product_id>/stock", methods=["POST"])
@permission_required("business:inventory:manage")
def api_stock(product_id):
    data = json_body()
    v = Validator(data)
    if "quantity" in data:
        v.integer("quantity", min_value=0, max_value=100000, label="Quantity")
    elif "delta" in data:
        v.integer("delta", min_value=-100000, max_value=100000, label="Change")
    else:
        raise ApiError("Provide quantity or delta.", 422, "validation_error")
    clean = v.validate()
    return ok(catalog.adjust_stock(current_business()["id"], product_id, clean.get("quantity"), clean.get("delta")))


@bp.route("/api/business/categories")
@permission_required("business:categories:manage")
def api_categories():
    return ok(business_categories(current_business()["id"]))


@bp.route("/api/business/categories", methods=["POST"])
@permission_required("business:categories:manage")
def api_create_category():
    return ok(catalog.create_category(current_business()["id"], json_body()), 201)


@bp.route("/api/business/categories/<int:category_id>", methods=["PATCH"])
@permission_required("business:categories:manage")
def api_update_category(category_id):
    return ok(catalog.update_category(current_business()["id"], category_id, json_body()))


@bp.route("/api/business/analytics")
@permission_required("business:analytics:read")
def api_analytics():
    try:
        days = int(request.args.get("days", 7))
    except ValueError:
        days = 7
    data = analytics(current_business()["id"], days)
    data["inventory"].pop("attention", None)
    return ok(data)


# Promotions (consent-gated marketing) -------------------------------------------------

@bp.route("/business/promotions")
def promotions_page():
    biz = current_business()
    audience = query_one("SELECT COUNT(DISTINCT customer_id) AS n FROM orders WHERE business_id = ?",
                         (biz["id"],))["n"]
    return render_template("business/promotions.html", biz=biz, audience=audience,
                           campaigns=notifications.campaigns(biz["business_code"]))


@bp.route("/api/business/promotions")
@permission_required("business:promotions:send")
def api_promotions():
    return ok(notifications.campaigns(current_business()["business_code"]))


@bp.route("/api/business/promotions", methods=["POST"])
@permission_required("business:promotions:send")
def api_send_promotion():
    return ok(notifications.send_promotion(current_business(), g.user, json_body()), 201)
