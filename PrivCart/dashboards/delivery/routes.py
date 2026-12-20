"""Delivery partner dashboard.

Partners see full customer contact details only for deliveries they are
actively handling; the open pool shows the delivery area only.
"""
from flask import Blueprint, g, render_template, request

from modules import deliveries
from modules.api import Validator, json_body, ok
from modules.authorization import current_partner, permission_required, protect_blueprint

bp = Blueprint("delivery", __name__)
protect_blueprint(bp, "delivery")


@bp.route("/delivery/")
def overview():
    partner = current_partner()
    tab = request.args.get("tab", "active")
    if tab not in ("active", "available", "history"):
        tab = "active"
    return render_template("delivery/overview.html", partner=partner, tab=tab,
                           summary=deliveries.summary(partner["id"]),
                           active=deliveries.list_active(partner["id"]),
                           pool=deliveries.list_pool() if partner["is_available"] else [],
                           history=deliveries.list_history(partner["id"]) if tab == "history" else [])


@bp.route("/delivery/history")
def history_page():
    partner = current_partner()
    return render_template("delivery/history.html", partner=partner,
                           history=deliveries.list_history(partner["id"]),
                           summary=deliveries.summary(partner["id"]))


@bp.route("/delivery/<int:delivery_id>")
def delivery_detail(delivery_id):
    partner = current_partner()
    return render_template("delivery/detail.html", partner=partner,
                           d=deliveries.get_delivery(partner["id"], delivery_id))


# API -----------------------------------------------------------------------------

@bp.route("/api/delivery/summary")
@permission_required("delivery:dashboard")
def api_summary():
    partner = current_partner()
    return ok({"partner_code": partner["partner_code"], "is_available": bool(partner["is_available"]),
               **deliveries.summary(partner["id"])})


@bp.route("/api/delivery/assignments")
@permission_required("delivery:assignments:read")
def api_assignments():
    return ok(deliveries.list_active(current_partner()["id"]))


@bp.route("/api/delivery/pool")
@permission_required("delivery:assignments:read")
def api_pool():
    return ok(deliveries.list_pool())


@bp.route("/api/delivery/history")
@permission_required("delivery:assignments:read")
def api_history():
    return ok(deliveries.list_history(current_partner()["id"]))


@bp.route("/api/delivery/<int:delivery_id>")
@permission_required("delivery:assignments:read")
def api_delivery(delivery_id):
    return ok(deliveries.get_delivery(current_partner()["id"], delivery_id))


@bp.route("/api/delivery/<int:delivery_id>/accept", methods=["POST"])
@permission_required("delivery:assignments:manage")
def api_accept(delivery_id):
    return ok(deliveries.accept(current_partner(), g.user, delivery_id))


@bp.route("/api/delivery/<int:delivery_id>/decline", methods=["POST"])
@permission_required("delivery:assignments:manage")
def api_decline(delivery_id):
    return ok(deliveries.decline(current_partner(), g.user, delivery_id))


@bp.route("/api/delivery/<int:delivery_id>/claim", methods=["POST"])
@permission_required("delivery:assignments:manage")
def api_claim(delivery_id):
    return ok(deliveries.claim(current_partner(), g.user, delivery_id))


@bp.route("/api/delivery/<int:delivery_id>/status", methods=["POST"])
@permission_required("delivery:status:update")
def api_status(delivery_id):
    clean = Validator(json_body()).choice("status", ("picked_up", "out_for_delivery", "delivered"),
                                          label="Status").validate()
    return ok(deliveries.advance(current_partner(), g.user, delivery_id, clean["status"]))


@bp.route("/api/delivery/availability", methods=["PATCH"])
@permission_required("delivery:dashboard")
def api_availability():
    clean = Validator(json_body()).boolean("is_available").validate()
    available = deliveries.set_availability(current_partner(), g.user, bool(clean["is_available"]))
    return ok({"is_available": available})
