"""PrivCart application factory and entry point.

    python app.py                 # run the dev server with Socket.IO
    flask --app app init-db       # create / seed the database
"""
import os
import sys

from flask import Flask, g, render_template
from markupsafe import Markup, escape

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from config import CONFIGS, resolve_secret_key  # noqa: E402
from database.db import ensure_database, query_value, register_db  # noqa: E402
from modules.api import ApiError, error_response, is_api_request  # noqa: E402
from modules.authentication import bp as auth_bp, load_current_user  # noqa: E402
from modules.authorization import ROLE_LABELS, has_permission  # noqa: E402
from modules.realtime import init_realtime, socketio  # noqa: E402
from modules.security import register_security  # noqa: E402


def create_app(config_name=None, overrides=None):
    app = Flask(__name__, instance_path=os.path.join(os.path.dirname(os.path.abspath(__file__)), "instance"))
    config_name = config_name or os.environ.get("PRIVCART_ENV", "development")
    app.config.from_object(CONFIGS[config_name])
    if overrides:
        app.config.update(overrides)
    app.config["SECRET_KEY"] = resolve_secret_key(app.config)

    register_db(app)
    ensure_database(app)
    register_security(app)
    from modules import external_access
    external_access.configure(app)
    init_realtime(app)

    app.before_request(load_current_user)
    from modules import breach
    breach.register(app)  # after the user is loaded: blocks, revocations, rate limits, telemetry

    from dashboards.admin.routes import bp as admin_bp
    from dashboards.business.routes import bp as business_bp
    from dashboards.customer.privacy_routes import bp as privacy_bp
    from dashboards.customer.routes import bp as customer_bp
    from dashboards.delivery.routes import bp as delivery_bp

    from dashboards.admin.erasure_routes import bp as admin_erasure_bp
    from dashboards.admin.security_routes import bp as admin_security_bp
    from dashboards.admin.privacy_routes import bp as admin_privacy_bp
    from dashboards.customer.erasure_public import bp as erasure_public_bp

    for bp in (auth_bp, customer_bp, privacy_bp, business_bp, delivery_bp, admin_bp, admin_privacy_bp,
               admin_erasure_bp, erasure_public_bp, admin_security_bp):
        app.register_blueprint(bp)

    _register_errors(app)
    _register_template_helpers(app)
    from modules import scheduler
    scheduler.start(app)
    return app


def _register_errors(app):
    @app.errorhandler(ApiError)
    def _api_error(err):
        if is_api_request():
            return error_response(err)
        code = err.status if err.status in (400, 401, 403, 404, 409) else 400
        return render_template("errors/error.html", code=code, message=err.message), code

    def _page(code, title, message):
        def handler(_e):
            if is_api_request():
                return error_response(ApiError(message, code, title.lower().replace(" ", "_")))
            return render_template("errors/error.html", code=code, title=title, message=message), code
        return handler

    app.register_error_handler(403, _page(403, "Forbidden", "You do not have access to this page."))
    app.register_error_handler(404, _page(404, "Not found", "We couldn't find that page."))
    app.register_error_handler(405, _page(405, "Method not allowed", "That action isn't supported here."))
    app.register_error_handler(500, _page(500, "Server error", "Something went wrong on our side."))


def money(cents):
    cents = cents or 0
    rupees, paise = divmod(abs(int(cents)), 100)
    # Indian digit grouping: 12,34,567
    s = str(rupees)
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        s = ",".join(parts) + "," + tail
    sign = "-" if cents < 0 else ""
    return f"{sign}₹{s}.{paise:02d}"


def datetime_tag(value, fmt="datetime"):
    """Render a UTC timestamp as <time>; static/js/app.js localises it."""
    if not value:
        return Markup('<span class="muted">—</span>')
    iso = str(value).replace(" ", "T") + "Z"
    return Markup(f'<time datetime="{escape(iso)}" data-format="{escape(fmt)}">{escape(value)} UTC</time>')


def _register_template_helpers(app):
    app.jinja_env.filters["money"] = money
    app.jinja_env.filters["dt"] = datetime_tag

    @app.context_processor
    def _globals():
        user = g.get("user")
        ctx = {
            "current_user": user,
            "role_labels": ROLE_LABELS,
            "can": lambda perm: has_permission(user, perm),
            "app_name": app.config["APP_NAME"],
            "tagline": app.config["TAGLINE"],
        }
        if user is not None and user["role"] == "customer":
            from modules.cart import item_count
            ctx["cart_count"] = item_count(user["id"])
            ctx["customer_code"] = query_value(
                "SELECT customer_code FROM customer_profiles WHERE user_id = ?", (user["id"],))
            ctx["unread_notifications"] = query_value(
                "SELECT COUNT(*) FROM notifications WHERE user_id = ? AND channel = 'in_app' AND status = 'sent'",
                (user["id"],), 0)
        elif user is not None and user["role"] == "business":
            ctx["new_orders"] = query_value(
                "SELECT COUNT(*) FROM orders o JOIN business_profiles b ON b.id = o.business_id"
                " WHERE b.user_id = ? AND o.status = 'placed'", (user["id"],), 0)
        return ctx


if __name__ == "__main__":
    app = create_app()
    port = int(os.environ.get("PORT", 5000))
    socketio.run(app, host="127.0.0.1", port=port, debug=app.config.get("DEBUG", False),
                 allow_unsafe_werkzeug=True, use_reloader=False)
