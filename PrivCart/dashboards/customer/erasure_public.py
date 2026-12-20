"""Erasure tracking for customers whose account has been closed by erasure.

Access needs the request ID and the one-time tracking code shown when the
request was made (only its SHA-256 is stored). Pages show statuses, counts
and the certificate, never personal data.
"""
from flask import Blueprint, Response, render_template, request

from modules import certificates, erasure

bp = Blueprint("erasure_public", __name__)


@bp.route("/erasure/track/<ref>")
def track(ref):
    req = erasure.get_by_token(ref, request.args.get("token"))
    return render_template("customer/erasure_public.html", req=req, token=request.args.get("token"))


@bp.route("/erasure/track/<ref>/certificate.pdf")
def certificate(ref):
    req = erasure.get_by_token(ref, request.args.get("token"))
    if not req.get("certificate"):
        raise erasure.NotFound("No certificate has been issued for this request yet.")
    return _pdf(req["certificate"]["certificate_id"])


def _pdf(certificate_id):
    resp = Response(certificates.get_pdf(certificate_id), mimetype="application/pdf")
    resp.headers["Content-Disposition"] = f'attachment; filename="{certificate_id}.pdf"'
    resp.headers["Cache-Control"] = "no-store"
    return resp
