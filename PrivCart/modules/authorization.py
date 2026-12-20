"""Role-based access control.

Authentication (who you are) lives in modules/authentication.py. This module
decides what a signed-in user may do: a permission table per role, route
decorators, and ownership checks that scope business and delivery users to
their own records.
"""
from functools import wraps

from flask import abort, g, redirect, request, url_for

from database.db import query_one
from modules.api import ApiError, Forbidden, is_api_request

ROLES = ("customer", "business", "delivery", "admin")

ROLE_LABELS = {
    "customer": "Customer",
    "business": "Business",
    "delivery": "Delivery Partner",
    "admin": "Admin",
}

ROLE_HOME = {
    "customer": "customer.store",
    "business": "business.overview",
    "delivery": "delivery.overview",
    "admin": "admin.overview",
}

# Permissions are named <area>:<action>. Roles do not inherit from each
# other: an admin manages the platform but cannot shop or fulfil orders on a
# user's behalf.
PERMISSIONS = {
    "customer": {
        "catalog:read",
        "cart:manage",
        "order:place",
        "order:read_own",
        "order:cancel_own",
        "profile:manage_own",
        "address:manage_own",
        "privacy:view_own",
        "consent:manage_own",
        "footprint:view_own",
        "notifications:read_own",
        "erasure:request_own",
    },
    "business": {
        "business:dashboard",
        "business:orders:read",
        "business:orders:manage",
        "business:inventory:manage",
        "business:categories:manage",
        "business:analytics:read",
        "business:promotions:send",
        "profile:manage_own",
    },
    "delivery": {
        "delivery:dashboard",
        "delivery:assignments:read",
        "delivery:assignments:manage",
        "delivery:status:update",
        "profile:manage_own",
    },
    "admin": {
        "admin:dashboard",
        "admin:users:read",
        "admin:users:manage",
        "admin:businesses:read",
        "admin:partners:read",
        "admin:catalog:read",
        "admin:orders:read",
        "admin:activity:read",
        "admin:consent:read",
        "admin:footprint:read",
        "admin:erasure:read",
        "admin:erasure:manage",
        "admin:retention:manage",
        "admin:security:read",
        "admin:security:manage",
        "profile:manage_own",
    },
}


def has_permission(user, permission):
    return bool(user) and permission in PERMISSIONS.get(user["role"], ())


def _deny(status):
    """Respond to an unauthorised request in the right format."""
    if status == 401:
        if is_api_request():
            raise ApiError("Please sign in to continue.", 401, "unauthenticated")
        return redirect(url_for("auth.login", next=request.full_path.rstrip("?")))
    _log_denial()
    if is_api_request():
        raise Forbidden()
    abort(403)


def _log_denial():
    from modules.audit import log_event
    try:
        log_event("access.denied", "route", request.endpoint,
                  {"method": request.method, "path": request.path}, outcome="denied")
    except Exception:  # never let audit failure mask the denial
        pass


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.get("user") is None:
            return _deny(401)
        return view(*args, **kwargs)
    return wrapped


def roles_required(*roles):
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            user = g.get("user")
            if user is None:
                return _deny(401)
            if user["role"] not in roles:
                return _deny(403)
            return view(*args, **kwargs)
        return wrapped
    return decorator


def permission_required(permission):
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            user = g.get("user")
            if user is None:
                return _deny(401)
            if not has_permission(user, permission):
                return _deny(403)
            return view(*args, **kwargs)
        return wrapped
    return decorator


def protect_blueprint(bp, role):
    """Require ``role`` on every route of a blueprint."""
    @bp.before_request
    def _guard():
        user = g.get("user")
        if user is None:
            return _deny(401)
        if user["role"] != role:
            return _deny(403)


# Ownership scopes -------------------------------------------------------------

def current_business():
    """Business profile of the signed-in business user (cached per request)."""
    if "business" not in g:
        user = g.get("user")
        g.business = query_one("SELECT * FROM business_profiles WHERE user_id = ?", (user["id"],)) if user else None
        if g.business is None:
            raise Forbidden("No business profile is linked to this account.")
    return g.business


def current_partner():
    if "partner" not in g:
        user = g.get("user")
        g.partner = query_one("SELECT * FROM delivery_partners WHERE user_id = ?", (user["id"],)) if user else None
        if g.partner is None:
            raise Forbidden("No delivery partner profile is linked to this account.")
    return g.partner


def home_endpoint(role):
    return ROLE_HOME.get(role, "auth.login")
