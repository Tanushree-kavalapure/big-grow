"""Admin: Consent Monitoring and Data Footprint.

Admins see consent states, counts, locations, purposes and access
relationships, looked up by internal customer ID. They never receive the
personal values themselves, and each footprint lookup is recorded as a
metadata access against the customer.
"""
from flask import Blueprint, render_template, request

from modules import consent, footprint
from modules.api import ApiError, NotFound, ok
from modules.authorization import permission_required, protect_blueprint
from modules.data_access import record_access

bp = Blueprint("admin_privacy", __name__)
protect_blueprint(bp, "admin")


def _lookup(ref, reason):
    if not ref:
        return None
    customer = footprint.resolve_customer(ref)
    record_access(customer["id"], "admin_console", "data_inventory", "metadata", access_type="metadata",
                  entity_type="customer", entity_id=customer["customer_code"], reason=reason)
    return customer


def _customer_state(customer):
    from database.db import query_one
    user = query_one("SELECT * FROM users WHERE id = ?", (customer["id"],))
    prefs = consent.preferences(user)
    # Strip nothing personal here: preferences hold purposes and statuses only.
    return {"customer_ref": customer["customer_code"], "subject_ref": customer["public_id"],
            "preferences": prefs, "history": consent.audit_feed(100, customer["id"])}


# Pages ---------------------------------------------------------------------------

@bp.route("/admin/consent")
def consent_page():
    ref = request.args.get("customer", "").strip()
    customer, error = None, None
    try:
        customer = _lookup(ref, "consent monitoring lookup")
    except NotFound as exc:
        error = exc.message
    return render_template("admin/consent.html", summary=consent.monitoring_summary(),
                           feed=consent.audit_feed(40), chain=consent.verify_chain(), ref=ref, error=error,
                           state=_customer_state(customer) if customer else None)


@bp.route("/admin/footprint")
def footprint_page():
    ref = request.args.get("customer", "").strip()
    customer, error = None, None
    try:
        customer = _lookup(ref, "data footprint lookup")
    except NotFound as exc:
        error = exc.message
    category = request.args.get("category") or None
    layer = request.args.get("layer") or None
    fp = footprint.customer_footprint(customer, category, layer) if customer else None
    return render_template("admin/footprint.html", platform=footprint.platform_summary(), fp=fp, ref=ref,
                           error=error, category=category, layer=layer, options=footprint.filter_options())


# API ------------------------------------------------------------------------------

@bp.route("/api/admin/consent/summary")
@permission_required("admin:consent:read")
def api_consent_summary():
    try:
        days = int(request.args.get("days", 30))
    except ValueError:
        days = 30
    return ok(consent.monitoring_summary(max(1, min(days, 365))))


@bp.route("/api/admin/consent/history")
@permission_required("admin:consent:read")
def api_consent_history():
    customer = _lookup(request.args.get("customer"), "consent history lookup")
    return ok(consent.audit_feed(200, customer["id"] if customer else None))


@bp.route("/api/admin/consent/customer/<ref>")
@permission_required("admin:consent:read")
def api_consent_customer(ref):
    return ok(_customer_state(_lookup(ref, "consent state lookup")))


@bp.route("/api/admin/consent/check")
@permission_required("admin:consent:read")
def api_consent_check():
    customer = _lookup(request.args.get("customer"), "permission check")
    purpose = request.args.get("purpose")
    if not customer or not purpose:
        raise ApiError("customer and purpose are required.", 422, "validation_error")
    return ok({"customer_ref": customer["customer_code"], "purpose": purpose,
               "permitted": consent.is_permitted(customer["id"], purpose)})


@bp.route("/api/admin/consent/verify")
@permission_required("admin:consent:read")
def api_consent_verify():
    return ok(consent.verify_chain())


@bp.route("/api/admin/footprint")
@permission_required("admin:footprint:read")
def api_footprint():
    ref = request.args.get("customer")
    if not ref:
        return ok(footprint.platform_summary())
    customer = _lookup(ref, "data footprint lookup")
    return ok(footprint.customer_footprint(customer, request.args.get("category") or None,
                                           request.args.get("layer") or None))


@bp.route("/api/admin/lineage")
@permission_required("admin:footprint:read")
def api_lineage():
    customer = _lookup(request.args.get("customer"), "lineage lookup")
    if not customer:
        raise ApiError("customer is required.", 422, "validation_error")
    rows = footprint.customer_footprint(customer)["lineage"]
    cat, layer = request.args.get("category"), request.args.get("layer")
    rows = [r for r in rows if (not cat or r["category"] == cat) and (not layer or r["layer"] == layer)]
    return ok(rows)


@bp.route("/api/admin/storage-locations")
@permission_required("admin:footprint:read")
def api_storage_locations():
    return ok(footprint.storage_locations(request.args.get("layer") or None, request.args.get("kind") or None))




@bp.route("/api/admin/erasure-requests")
@permission_required("admin:erasure:read")
def api_erasure_queue():
    from modules.erasure import admin_queue
    return ok(admin_queue())
