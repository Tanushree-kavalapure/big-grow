"""Admin: erasure requests, failed operations, retries, processors,
certificates and retention policies (Phases 7-8)."""
from flask import Blueprint, g, render_template, request

from database.db import query_all, query_one
from dashboards.customer.erasure_public import _pdf
from modules import certificates, erasure, erasure_engine, retention
from modules.api import NotFound, json_body, ok
from modules.authorization import permission_required, protect_blueprint

bp = Blueprint("admin_erasure", __name__)
protect_blueprint(bp, "admin")


def _request_detail(ref):
    row = query_one("SELECT user_id FROM erasure_requests WHERE request_ref = ?", (ref,))
    if row is None:
        raise NotFound("Erasure request not found.")
    detail = erasure.get_request(row["user_id"], ref)
    detail.pop("reason", None)  # free text from the customer stays out of the admin view
    cp = query_one("SELECT customer_code FROM customer_profiles WHERE user_id = ?", (row["user_id"],))
    detail["customer_ref"] = cp["customer_code"] if cp else None
    return detail


def _failed_tasks():
    return [dict(r) for r in query_all(
        """SELECT er.request_ref, t.location_code, t.action, t.attempts, t.last_error, t.started_at
           FROM erasure_tasks t JOIN erasure_requests er ON er.id = t.request_id
           WHERE t.status = 'failed' ORDER BY t.id DESC LIMIT 100""")]


def _stats():
    rows = {r["status"]: r["n"] for r in query_all("SELECT status, COUNT(*) AS n FROM erasure_requests GROUP BY status")}
    awaiting = query_one("SELECT COUNT(*) AS n FROM erasure_requests WHERE engine_status = 'awaiting_third_party'")["n"]
    certs = query_one("SELECT COUNT(*) AS n FROM erasure_certificates")["n"]
    return {**{s: rows.get(s, 0) for s in erasure.STATUS_LABELS}, "awaiting_third_party": awaiting,
            "certificates": certs}


# Pages ---------------------------------------------------------------------------

@bp.route("/admin/erasure")
def overview():
    return render_template("admin/erasure.html", stats=_stats(), queue=erasure.admin_queue(),
                           failed=_failed_tasks(), certs=certificates.list_certificates(20))


@bp.route("/admin/retention")
def retention_page():
    from flask import current_app
    return render_template("admin/retention.html", policies=retention.list_policies(), runs=retention.recent_runs(30),
                           interval=current_app.config.get("RETENTION_CHECK_INTERVAL_SECONDS"),
                           scheduler=current_app.config.get("BACKGROUND_JOBS"))


@bp.route("/admin/erasure/<ref>")
def request_page(ref):
    return render_template("admin/erasure_request.html", req=_request_detail(ref))


@bp.route("/admin/erasure/certificates/<certificate_id>.pdf")
def certificate_pdf(certificate_id):
    return _pdf(certificate_id)


# API -------------------------------------------------------------------------------

@bp.route("/api/admin/erasure/requests")
@permission_required("admin:erasure:read")
def api_requests():
    return ok({"stats": _stats(), "requests": erasure.admin_queue(), "failed_tasks": _failed_tasks()})


@bp.route("/api/admin/erasure/requests/<ref>")
@permission_required("admin:erasure:read")
def api_request(ref):
    return ok(_request_detail(ref))


@bp.route("/api/admin/erasure/requests/<ref>/process", methods=["POST"])
@permission_required("admin:erasure:manage")
def api_process(ref):
    erasure_engine.process_request(ref, g.user)
    return ok(_request_detail(ref))


@bp.route("/api/admin/erasure/requests/<ref>/retry", methods=["POST"])
@permission_required("admin:erasure:manage")
def api_retry(ref):
    erasure_engine.retry_request(ref, g.user)
    return ok(_request_detail(ref))


@bp.route("/api/admin/erasure/run-worker", methods=["POST"])
@permission_required("admin:erasure:manage")
def api_run_worker():
    return ok({"processed": erasure_engine.run_queue()})


@bp.route("/api/admin/certificates")
@permission_required("admin:erasure:read")
def api_certificates():
    return ok(certificates.list_certificates())


@bp.route("/api/admin/certificates/<certificate_id>/verify")
@permission_required("admin:erasure:read")
def api_verify_certificate(certificate_id):
    return ok(certificates.verify_certificate(certificate_id))


@bp.route("/api/admin/retention/policies")
@permission_required("admin:retention:manage")
def api_policies():
    return ok(retention.list_policies())


@bp.route("/api/admin/retention/policies/<code>", methods=["PATCH"])
@permission_required("admin:retention:manage")
def api_update_policy(code):
    return ok(retention.update_policy(code, json_body(), g.user))


@bp.route("/api/admin/retention/run", methods=["POST"])
@permission_required("admin:retention:manage")
def api_run_retention():
    data = json_body()
    dry = str(data.get("dry_run", "")).lower() in ("1", "true", "yes", "on")
    who = f"admin:{g.user['public_id']}"
    if data.get("policy"):
        return ok([retention.run_policy(data["policy"], dry, who, g.user)])
    return ok(retention.run_all(dry, who, g.user))


@bp.route("/api/admin/retention/runs")
@permission_required("admin:retention:manage")
def api_runs():
    return ok(retention.recent_runs(int(request.args.get("limit", 50))))
