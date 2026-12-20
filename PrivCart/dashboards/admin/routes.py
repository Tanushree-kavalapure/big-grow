"""Admin foundation: users, businesses, partners, products, orders, activity.

The privacy and security sections are navigation placeholders; their
engines arrive in later branches.
"""
from flask import Blueprint, abort, g, redirect, render_template, request, url_for

from database.db import get_db, query_all, query_one, rows_to_dicts
from modules import catalog
from modules.api import ApiError, NotFound, Validator, json_body, ok
from modules.audit import log_event, recent_events
from modules.authorization import ROLES, permission_required, protect_blueprint
from modules.identifiers import utc_now
from modules.orders import STATUS_LABELS, label

bp = Blueprint("admin", __name__)
protect_blueprint(bp, "admin")

# Future modules shown in the navigation. Keys are URL slugs.
PLANNED_MODULES = {
    "consent-monitoring": ("Consent Monitoring",
                           "Track consent coverage by purpose, policy version and withdrawal rates."),
    "data-footprint": ("Data Footprint",
                       "Map where each customer's personal data lives and how it flows between modules."),
    "automated-erasure": ("Automated Erasure",
                          "Process deletion requests end to end, with erasure certificates and retention rules."),
    "breach-detection": ("Breach Detection",
                         "Detect unusual access patterns across the audit trail and raise incidents."),
    "blast-radius": ("Blast-Radius Analysis",
                     "Estimate which customers and data categories an incident could affect."),
    "security-audit-logs": ("Security Audit Logs",
                            "Search, filter and export the full structured audit trail."),
}


def platform_stats():
    db = get_db()
    users = {r["role"]: r["n"] for r in db.execute("SELECT role, COUNT(*) AS n FROM users GROUP BY role")}
    o = db.execute(
        """SELECT COUNT(*) AS total,
                  SUM(CASE WHEN status IN ('placed','accepted','preparing','ready_for_pickup','picked_up',
                      'out_for_delivery') THEN 1 ELSE 0 END) AS active,
                  SUM(CASE WHEN status = 'delivered' THEN 1 ELSE 0 END) AS delivered,
                  SUM(CASE WHEN date(created_at) = date('now') THEN 1 ELSE 0 END) AS today,
                  SUM(CASE WHEN status = 'delivered' THEN total_cents ELSE 0 END) AS gmv_cents
           FROM orders""").fetchone()
    return {
        "users": {r: users.get(r, 0) for r in ROLES},
        "user_total": sum(users.values()),
        "inactive_users": db.execute("SELECT COUNT(*) FROM users WHERE is_active = 0").fetchone()[0],
        "products": db.execute("SELECT COUNT(*) FROM products").fetchone()[0],
        "orders": {k: (o[k] or 0) for k in o.keys()},
        "unassigned_deliveries": db.execute("SELECT COUNT(*) FROM deliveries WHERE status = 'unassigned'")
                                   .fetchone()[0],
        "failed_logins_24h": db.execute(
            "SELECT COUNT(*) FROM audit_logs WHERE action = 'auth.login_failed'"
            " AND created_at >= datetime('now', '-1 day')").fetchone()[0],
    }


def list_users(role=None, q=None):
    sql = """SELECT u.id, u.public_id, u.email, u.full_name, u.role, u.is_active, u.created_at, u.last_login_at,
                    cp.customer_code, cp.date_of_birth, bp.business_code, bp.business_name, dp.partner_code,
                    ei.external_id
             FROM users u
             LEFT JOIN external_identities ei ON ei.user_id = u.id
             LEFT JOIN customer_profiles cp ON cp.user_id = u.id
             LEFT JOIN business_profiles bp ON bp.user_id = u.id
             LEFT JOIN delivery_partners dp ON dp.user_id = u.id"""
    where, params = [], []
    if role in ROLES:
        where.append("u.role = ?")
        params.append(role)
    if q:
        where.append("(u.email LIKE ? OR u.full_name LIKE ? OR cp.customer_code LIKE ? OR bp.business_name LIKE ?"
                     " OR ei.external_id LIKE ?)")
        params += [f"%{q}%"] * 5
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY u.created_at DESC, u.id DESC"
    return rows_to_dicts(query_all(sql, params))


def list_businesses():
    return rows_to_dicts(query_all(
        """SELECT b.*, u.email, u.full_name AS owner_name, u.is_active,
                  (SELECT COUNT(*) FROM products p WHERE p.business_id = b.id) AS product_count,
                  (SELECT COUNT(*) FROM orders o WHERE o.business_id = b.id) AS order_count,
                  (SELECT COUNT(*) FROM orders o WHERE o.business_id = b.id AND o.status IN
                     ('placed','accepted','preparing','ready_for_pickup')) AS open_orders,
                  (SELECT COALESCE(SUM(total_cents), 0) FROM orders o WHERE o.business_id = b.id
                     AND o.status = 'delivered') AS revenue_cents
           FROM business_profiles b JOIN users u ON u.id = b.user_id ORDER BY b.business_name"""))


def list_partners():
    return rows_to_dicts(query_all(
        """SELECT dp.*, u.full_name, u.email, u.is_active,
                  (SELECT COUNT(*) FROM deliveries d WHERE d.partner_id = dp.id
                     AND d.status IN ('assigned','accepted','picked_up','out_for_delivery')) AS active_count,
                  (SELECT COUNT(*) FROM deliveries d WHERE d.partner_id = dp.id AND d.status = 'delivered')
                     AS completed_count
           FROM delivery_partners dp JOIN users u ON u.id = dp.user_id ORDER BY u.full_name"""))


def list_orders(status=None, limit=100):
    sql = """SELECT o.order_number, o.status, o.total_cents, o.created_at, o.updated_at, b.business_name,
                    cp.customer_code, d.status AS delivery_status, pu.full_name AS partner_name
             FROM orders o JOIN business_profiles b ON b.id = o.business_id
             LEFT JOIN customer_profiles cp ON cp.user_id = o.customer_id
             LEFT JOIN deliveries d ON d.order_id = o.id
             LEFT JOIN delivery_partners dp ON dp.id = d.partner_id
             LEFT JOIN users pu ON pu.id = dp.user_id"""
    params = []
    if status in STATUS_LABELS:
        sql += " WHERE o.status = ?"
        params.append(status)
    sql += " ORDER BY o.created_at DESC, o.id DESC LIMIT ?"
    params.append(limit)
    rows = rows_to_dicts(query_all(sql, params))
    for r in rows:
        r["status_label"] = label(r["status"])
    return rows


# Pages ------------------------------------------------------------------------

@bp.route("/admin/")
def overview():
    return render_template("admin/overview.html", stats=platform_stats(), events=recent_events(12),
                           orders=list_orders(limit=8))


@bp.route("/admin/users")
def users_page():
    role = request.args.get("role", "")
    q = request.args.get("q", "").strip()
    return render_template("admin/users.html", users=list_users(role or None, q or None), role=role, q=q)


@bp.route("/admin/businesses")
def businesses_page():
    return render_template("admin/businesses.html", businesses=list_businesses())


@bp.route("/admin/partners")
def partners_page():
    return render_template("admin/partners.html", partners=list_partners())


@bp.route("/admin/catalog")
def catalog_page():
    status = request.args.get("status", "")
    return render_template("admin/catalog.html",
                           products=catalog.search_products(include_unavailable=True, limit=500),
                           orders=list_orders(status or None), status=status, statuses=STATUS_LABELS)


@bp.route("/admin/activity")
def activity_page():
    prefix = request.args.get("action", "")
    return render_template("admin/activity.html", events=recent_events(150, prefix or None), action=prefix)


LIVE_MODULES = {"consent-monitoring": "admin_privacy.consent_page", "data-footprint": "admin_privacy.footprint_page",
                "automated-erasure": "admin_erasure.overview", "breach-detection": "admin_security.overview",
                "blast-radius": "admin_security.overview"}


@bp.route("/admin/modules/<slug>")
def planned_module(slug):
    if slug in LIVE_MODULES:  # implemented in this release
        return redirect(url_for(LIVE_MODULES[slug]))
    if slug not in PLANNED_MODULES:
        abort(404)
    title, description = PLANNED_MODULES[slug]
    queue = None
    if slug == "automated-erasure":
        from modules.erasure import admin_queue
        queue = admin_queue()
    return render_template("admin/planned.html", slug=slug, title=title, description=description, queue=queue)


# API ---------------------------------------------------------------------------

@bp.route("/api/admin/stats")
@permission_required("admin:dashboard")
def api_stats():
    return ok(platform_stats())


@bp.route("/api/admin/users")
@permission_required("admin:users:read")
def api_users():
    return ok(list_users(request.args.get("role"), request.args.get("q")))


@bp.route("/api/admin/users/<public_id>", methods=["PATCH"])
@permission_required("admin:users:manage")
def api_update_user(public_id):
    user = query_one("SELECT * FROM users WHERE public_id = ?", (public_id,))
    if user is None:
        raise NotFound("User not found.")
    clean = Validator(json_body()).boolean("is_active").validate()
    if clean["is_active"] is None:
        raise ApiError("is_active is required.", 422, "validation_error")
    if user["id"] == g.user["id"] and not clean["is_active"]:
        raise ApiError("You cannot deactivate your own account.", 409, "conflict")
    db = get_db()
    db.execute("UPDATE users SET is_active = ?, updated_at = ? WHERE id = ?",
               (1 if clean["is_active"] else 0, utc_now(), user["id"]))
    log_event("admin.user_status_changed", "user", public_id,
              {"is_active": clean["is_active"], "role": user["role"]}, commit=False)
    db.commit()
    return ok({"public_id": public_id, "is_active": clean["is_active"]})


@bp.route("/api/admin/businesses")
@permission_required("admin:businesses:read")
def api_businesses():
    return ok(list_businesses())


@bp.route("/api/admin/partners")
@permission_required("admin:partners:read")
def api_partners():
    return ok(list_partners())


@bp.route("/api/admin/orders")
@permission_required("admin:orders:read")
def api_orders():
    return ok(list_orders(request.args.get("status")))


@bp.route("/api/admin/activity")
@permission_required("admin:activity:read")
def api_activity():
    return ok(recent_events(100, request.args.get("action")))
