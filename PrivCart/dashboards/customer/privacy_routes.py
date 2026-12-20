"""Customer Privacy Control Centre APIs: consent, footprint, preferences,
recommendations, live tracking and notifications.

Every optional feature is checked against consent on the server; the
Privacy Centre toggles only call these endpoints.
"""
from flask import Blueprint, g, request

from database.db import query_one
from modules import consent, erasure, footprint, notifications, personalisation, tracking
from modules.api import ApiError, NotFound, json_body, ok
from modules.authorization import permission_required, protect_blueprint

bp = Blueprint("privacy", __name__)
protect_blueprint(bp, "customer")


def _me():
    return footprint.resolve_customer(g.user["public_id"])


# Consent ---------------------------------------------------------------------------

@bp.route("/api/consent")
@permission_required("consent:manage_own")
def api_preferences():
    return ok(consent.preferences(g.user))


@bp.route("/api/consent/<code>/grant", methods=["POST"])
@permission_required("consent:manage_own")
def api_grant(code):
    return ok(consent.set_consent(g.user, code, True))


@bp.route("/api/consent/<code>/withdraw", methods=["POST"])
@permission_required("consent:manage_own")
def api_withdraw(code):
    return ok(consent.set_consent(g.user, code, False))


@bp.route("/api/consent/history")
@permission_required("consent:manage_own")
def api_history():
    return ok(consent.history(g.user["id"]))


@bp.route("/api/consent/history/<event_id>", methods=["PUT", "PATCH", "DELETE"])
@permission_required("consent:manage_own")
def api_history_immutable(event_id):
    raise ApiError("Consent history is append-only and cannot be changed.", 405, "immutable")


@bp.route("/api/consent/permissions")
@permission_required("consent:manage_own")
def api_permissions():
    return ok(consent.permissions(g.user["id"]))


@bp.route("/api/consent/check/<code>")
@permission_required("consent:manage_own")
def api_check(code):
    if query_one("SELECT 1 FROM consent_purposes WHERE code = ?", (code,)) is None:
        raise NotFound("Unknown consent purpose.")
    return ok({"purpose": code, "permitted": consent.is_permitted(g.user["id"], code)})


# Footprint ---------------------------------------------------------------------------

@bp.route("/api/privacy/footprint")
@permission_required("footprint:view_own")
def api_footprint():
    return ok(footprint.customer_footprint(_me(), request.args.get("category") or None,
                                           request.args.get("layer") or None))


@bp.route("/api/privacy/lineage")
@permission_required("footprint:view_own")
def api_lineage():
    return ok(footprint.customer_footprint(_me())["lineage"])


# Optional processing ------------------------------------------------------------------

@bp.route("/api/preferences")
@permission_required("privacy:view_own")
def api_get_preferences():
    return ok(personalisation.get_preferences(g.user["id"]))


@bp.route("/api/preferences", methods=["PUT"])
@permission_required("privacy:view_own")
def api_save_preferences():
    return ok(personalisation.save_preferences(g.user, json_body()))


@bp.route("/api/recommendations")
@permission_required("catalog:read")
def api_recommendations():
    return ok(personalisation.recommendations(g.user))


@bp.route("/api/orders/<order_number>/tracking")
@permission_required("order:read_own")
def api_tracking(order_number):
    order = query_one("SELECT * FROM orders WHERE order_number = ? AND customer_id = ?",
                      (order_number, g.user["id"]))
    if order is None:
        raise NotFound("Order not found.")
    return ok(tracking.live_tracking(g.user, order))


@bp.route("/api/notifications")
@permission_required("notifications:read_own")
def api_notifications():
    return ok({"unread": notifications.unread_count(g.user["id"]),
               "items": notifications.list_for_user(g.user["id"])})


@bp.route("/api/notifications/read", methods=["POST"])
@permission_required("notifications:read_own")
def api_notifications_read():
    notifications.mark_all_read(g.user["id"])
    return ok({"unread": 0})


# Erasure requests ("Delete My Data") ---------------------------------------------------

@bp.route("/api/erasure/plan")
@permission_required("erasure:request_own")
def api_erasure_plan():
    return ok(erasure.build_plan(g.user))


@bp.route("/api/erasure-requests")
@permission_required("erasure:request_own")
def api_erasure_requests():
    return ok(erasure.list_requests(g.user["id"]))


@bp.route("/api/erasure-requests", methods=["POST"])
@permission_required("erasure:request_own")
def api_create_erasure_request():
    req = erasure.create_request(g.user, json_body())
    req["redirect"] = f"/customer/privacy/erasure/{req['request_ref']}"
    return ok(req, 201)


@bp.route("/api/erasure-requests/<ref>")
@permission_required("erasure:request_own")
def api_erasure_request(ref):
    return ok(erasure.get_request(g.user["id"], ref))


@bp.route("/api/erasure-requests/<ref>/certificate.pdf")
@permission_required("erasure:request_own")
def api_erasure_certificate(ref):
    from dashboards.customer.erasure_public import _pdf
    req = erasure.get_request(g.user["id"], ref)
    if not req.get("certificate"):
        raise NotFound("No certificate has been issued for this request yet.")
    return _pdf(req["certificate"]["certificate_id"])


@bp.route("/api/erasure-requests/<ref>/cancel", methods=["POST"])
@permission_required("erasure:request_own")
def api_cancel_erasure_request(ref):
    return ok(erasure.cancel_request(g.user, ref))
