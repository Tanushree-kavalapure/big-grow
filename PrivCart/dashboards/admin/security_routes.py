"""Admin: Breach Detection (Phase 9) and Blast-Radius Analysis (Phase 10).

Admin-only. Pages and APIs show references, counts, categories and field
names; personal values never appear. Simulated items are flagged everywhere.
"""
import json

from flask import Blueprint, Response, g, render_template, request

from modules import blast_radius, breach
from modules.api import ApiError, json_body, ok
from modules.authorization import permission_required, protect_blueprint

bp = Blueprint("admin_security", __name__)
protect_blueprint(bp, "admin")


def _flag(value):
    return None if value in (None, "", "all") else value in ("1", "true", "simulated")


# Pages ----------------------------------------------------------------------------

@bp.route("/admin/security")
def overview():
    view = request.args.get("view", "real")
    simulated = None if view == "all" else view == "simulated"
    return render_template("admin/security.html", stats=breach.stats(), view=view,
                           alerts=breach.list_alerts(simulated=simulated, limit=100),
                           incidents=breach.list_incidents(simulated=simulated), blocks=breach.list_blocks(),
                           rules=breach.rules(), rule_labels=breach.RULE_LABELS, scenarios=breach.SCENARIOS,
                           simulations=breach.list_simulations(), chain=breach.verify_security_chain(),
                           feed=breach.security_audit_feed(15))


@bp.route("/admin/security/alerts/<ref>")
def alert_page(ref):
    return render_template("admin/security_alert.html", alert=breach.get_alert(ref))


@bp.route("/admin/security/incidents/<ref>")
def incident_page(ref):
    data = blast_radius.compute(ref)
    return render_template("admin/incident.html", br=data, inc=breach.get_incident(ref),
                           graph=blast_radius.graph_payload(ref), feed=breach.security_audit_feed(40, ref))


@bp.route("/admin/security/incidents/<ref>/report/<kind>.<fmt>")
def download_report(ref, kind, fmt):
    rep = blast_radius.report(ref, kind)
    name = f"{ref}-{kind}"
    if fmt == "json":
        body, mime = json.dumps(rep, indent=2, default=str), "application/json"
    elif fmt == "md":
        body, mime = blast_radius.render_markdown(rep, "regulator" if kind == "regulator" else "customers"), "text/markdown"
    elif fmt == "pdf":
        body, mime = blast_radius.render_pdf(rep, "regulator" if kind == "regulator" else "customers"), "application/pdf"
    else:
        raise ApiError("Unknown format.", 404, "not_found")
    breach.sec_audit("report_downloaded", "incident", ref, {"kind": kind, "format": fmt},
                     simulated=bool(rep.get("simulated")))
    from database.db import get_db
    get_db().commit()
    resp = Response(body, mimetype=mime)
    resp.headers["Content-Disposition"] = f'attachment; filename="{name}.{fmt}"'
    resp.headers["Cache-Control"] = "no-store"
    return resp


# API --------------------------------------------------------------------------------

@bp.route("/api/admin/security/summary")
@permission_required("admin:security:read")
def api_summary():
    return ok({"stats": breach.stats(), "rules": breach.rules(), "chain": breach.verify_security_chain()})


@bp.route("/api/admin/security/alerts")
@permission_required("admin:security:read")
def api_alerts():
    return ok(breach.list_alerts(simulated=_flag(request.args.get("simulated")), status=request.args.get("status"),
                                 severity=request.args.get("severity")))


@bp.route("/api/admin/security/alerts/<ref>")
@permission_required("admin:security:read")
def api_alert(ref):
    return ok(breach.get_alert(ref))


@bp.route("/api/admin/security/alerts/<ref>/status", methods=["POST"])
@permission_required("admin:security:manage")
def api_alert_status(ref):
    return ok(breach.set_alert_status(ref, json_body().get("status"), g.user))


@bp.route("/api/admin/security/alerts/<ref>/escalate", methods=["POST"])
@permission_required("admin:security:manage")
def api_escalate(ref):
    return ok(breach.escalate_alert(ref, g.user))


@bp.route("/api/admin/security/incidents")
@permission_required("admin:security:read")
def api_incidents():
    return ok(breach.list_incidents(simulated=_flag(request.args.get("simulated"))))


@bp.route("/api/admin/security/incidents/<ref>")
@permission_required("admin:security:read")
def api_incident(ref):
    out = breach.get_incident(ref)
    out.pop("id", None)
    return ok(out)


@bp.route("/api/admin/security/incidents/<ref>/blast-radius")
@permission_required("admin:security:read")
def api_blast_radius(ref):
    data = blast_radius.compute(ref)
    return ok(data)


@bp.route("/api/admin/security/incidents/<ref>/contain", methods=["POST"])
@permission_required("admin:security:manage")
def api_contain(ref):
    data = json_body()
    minutes = data.get("minutes")
    try:
        minutes = int(minutes) if minutes not in (None, "") else None
    except ValueError:
        raise ApiError("minutes must be a whole number.", 422, "validation_error")
    out = breach.contain_incident(ref, data.get("action"), g.user, minutes=minutes, note=data.get("note"),
                                  target=data.get("target"))
    out.pop("id", None)
    return ok(out)


@bp.route("/api/admin/security/incidents/<ref>/reports/<kind>")
@permission_required("admin:security:read")
def api_report(ref, kind):
    return ok(blast_radius.report(ref, kind))


@bp.route("/api/admin/security/blocks")
@permission_required("admin:security:read")
def api_blocks():
    return ok(breach.list_blocks(include_lifted=request.args.get("all") == "1"))


@bp.route("/api/admin/security/blocks/<int:block_id>/lift", methods=["POST"])
@permission_required("admin:security:manage")
def api_lift(block_id):
    breach.lift_block(block_id, g.user)
    return ok({"lifted": block_id})


@bp.route("/api/admin/security/detect", methods=["POST"])
@permission_required("admin:security:manage")
def api_detect():
    touched = breach.run_detection()
    return ok({"alerts_touched": len(touched)})


@bp.route("/api/admin/security/simulations", methods=["GET"])
@permission_required("admin:security:read")
def api_simulations():
    return ok(breach.list_simulations())


@bp.route("/api/admin/security/simulations", methods=["POST"])
@permission_required("admin:security:manage")
def api_simulate():
    data = json_body()
    size = data.get("size")
    return ok(breach.start_simulation(data.get("scenario"), g.user, int(size) if size else None), 201)


@bp.route("/api/admin/security/audit/verify")
@permission_required("admin:security:read")
def api_verify():
    return ok(breach.verify_security_chain())
