"""Erasure certificates (Phase 8).

Issued only for a completed request whose every task is verified. The
certificate names the request, the pseudonymous customer reference, each
storage location with its action, record counts and verification result, the
data categories affected, external processor confirmations, and every
exception (data kept by law, with basis and retention date).

It never contains names, emails, phone numbers, addresses or other values.
The content is hashed (SHA-256) and the hash printed in the PDF so a copy can
be checked against PrivCart's record.
"""
import hashlib
import json

from database.db import get_db, query_all, query_one
from database.reference_data import DATA_CATEGORIES
from modules.api import Conflict, NotFound
from modules.identifiers import random_code, unique_code, utc_now
from modules.pdf import Document


def _content(req):
    tasks = query_all("SELECT * FROM erasure_tasks WHERE request_id = ? ORDER BY sequence, id", (req["id"],))
    unverified = [t["location_code"] for t in tasks if not t["verified"] or t["status"] != "completed"]
    if req["status"] != "completed" or unverified or not tasks:
        raise Conflict("A certificate can only be issued after every location is erased and verified.")
    inventory = {r["code"]: r["name"] for r in query_all("SELECT code, name FROM data_inventory")}
    profile = query_one("SELECT customer_code FROM customer_profiles WHERE user_id = ?", (req["user_id"],))
    locations, exceptions, categories = [], [], set()
    for t in tasks:
        cats = json.loads(t["categories"] or "[]")
        verification = json.loads(t["verification"] or "{}")
        entry = {"location": inventory.get(t["location_code"], t["location_code"]), "code": t["location_code"],
                 "action": t["action"], "records_found": t["records_before"] or 0,
                 "records_changed": t["records_affected"] or 0, "verified": bool(t["verified"]),
                 "verification": verification, "categories": cats}
        locations.append(entry)
        if t["action"] in ("delete", "anonymise", "notify"):
            categories.update(cats)
        if t["action"] in ("retain", "anonymise") and t["legal_basis"]:
            exceptions.append({"location": entry["location"], "kept": "anonymised record" if t["action"] == "anonymise"
                               else "record unchanged (no personal data once linked records are anonymised)",
                               "legal_basis": t["legal_basis"], "retained_until": t["retention_until"]})
    processors = [dict(p) for p in query_all(
        "SELECT service_code, processor_ref, status, confirmed_at FROM processor_deletion_requests WHERE request_id = ?",
        (req["id"],))]
    return {
        "request_ref": req["request_ref"],
        "customer_ref": profile["customer_code"] if profile else None,
        "subject_ref": req["subject_ref"],
        "requested_at": req["requested_at"],
        "completed_at": req["completed_at"],
        "data_categories": sorted(DATA_CATEGORIES.get(c, (c,))[0] for c in categories),
        "locations": locations,
        "processors": processors,
        "exceptions": exceptions,
        "verification_summary": {"locations": len(locations), "verified": sum(1 for x in locations if x["verified"]),
                                 "failed": 0},
    }


def issue(ref):
    db = get_db()
    req = query_one("SELECT * FROM erasure_requests WHERE request_ref = ?", (ref,))
    if req is None:
        raise NotFound("Erasure request not found.")
    existing = query_one("SELECT certificate_id FROM erasure_certificates WHERE request_id = ?", (req["id"],))
    if existing:
        return dict(existing)
    content = _content(req)
    now = utc_now()
    cert_id = unique_code(db, "erasure_certificates", "certificate_id",
                          lambda: f"EC-{now[2:4]}{now[5:7]}{now[8:10]}-{random_code(6)}")
    content.update(certificate_id=cert_id, issued_at=now)
    body = json.dumps(content, sort_keys=True, separators=(",", ":"))
    content_hash = hashlib.sha256(body.encode()).hexdigest()
    pdf = render_pdf(content, content_hash)
    db.execute("INSERT INTO erasure_certificates (certificate_id, request_id, issued_at, content, content_sha256, pdf,"
               " pdf_sha256) VALUES (?,?,?,?,?,?,?)",
               (cert_id, req["id"], now, body, content_hash, pdf, hashlib.sha256(pdf).hexdigest()))
    return {"certificate_id": cert_id, "content_sha256": content_hash}


def render_pdf(c, content_hash):
    doc = Document(f"PrivCart erasure certificate {c['certificate_id']}")
    doc.text("PrivCart", size=11, bold=True, color=(0.12, 0.42, 0.26))
    doc.text("Certificate of Data Erasure", size=20, bold=True, gap=8)
    doc.text("This certifies that the personal data described below was erased or anonymised and that each "
             "storage location was verified afterwards. Records the law requires us to keep are listed as "
             "exceptions.", size=10, gap=6)
    doc.rule()
    for label, value in (("Certificate ID", c["certificate_id"]), ("Erasure request ID", c["request_ref"]),
                         ("Customer reference", c["customer_ref"] or "-"), ("Subject reference", c["subject_ref"]),
                         ("Requested", f"{c['requested_at']} UTC"), ("Completed", f"{c['completed_at']} UTC"),
                         ("Issued", f"{c['issued_at']} UTC")):
        doc.pair(label, value)
    doc.rule()
    doc.text("Data categories erased or anonymised", size=12, bold=True, gap=6)
    doc.text(", ".join(c["data_categories"]) or "None", size=10)
    doc.space()
    doc.text("Storage locations and verification", size=12, bold=True, gap=6)
    for loc in c["locations"]:
        v = ", ".join(f"{k.replace('_', ' ')}: {val}" for k, val in loc["verification"].items()) or "checked"
        doc.text(f"{loc['location']} - {loc['action']} - {loc['records_found']} found, {loc['records_changed']} "
                 f"changed - {'VERIFIED' if loc['verified'] else 'NOT VERIFIED'}", size=9, bold=True, gap=3)
        doc.text(f"Verification: {v}", size=8, indent=12, gap=2)
    if c["processors"]:
        doc.space()
        doc.text("External processors", size=12, bold=True, gap=6)
        for p in c["processors"]:
            doc.text(f"{p['service_code']}: deletion {p['status']} (ref {p['processor_ref']}) on {p['confirmed_at']}",
                     size=9)
    doc.space()
    doc.text("Exceptions (kept by law)", size=12, bold=True, gap=6)
    if c["exceptions"]:
        for e in c["exceptions"]:
            doc.text(f"{e['location']}: {e['kept']}. Basis: {e['legal_basis']}"
                     + (f" Kept until {e['retained_until']}." if e["retained_until"] else ""), size=9)
    else:
        doc.text("None.", size=9)
    doc.rule()
    s = c["verification_summary"]
    doc.text(f"Verification summary: {s['verified']} of {s['locations']} locations verified, {s['failed']} failed.",
             size=10, bold=True)
    doc.text(f"Content SHA-256: {content_hash}", size=8)
    doc.text("This certificate contains no personal data. Verify it in PrivCart with the certificate ID.", size=8)
    return doc.render()


def get_pdf(certificate_id):
    row = query_one("SELECT certificate_id, pdf FROM erasure_certificates WHERE certificate_id = ?", (certificate_id,))
    if row is None:
        raise NotFound("Certificate not found.")
    return row["pdf"]


def list_certificates(limit=100):
    return [dict(r) for r in query_all(
        """SELECT c.certificate_id, c.issued_at, c.content_sha256, c.pdf_sha256, er.request_ref, cp.customer_code
           FROM erasure_certificates c JOIN erasure_requests er ON er.id = c.request_id
           LEFT JOIN customer_profiles cp ON cp.user_id = er.user_id ORDER BY c.id DESC LIMIT ?""", (limit,))]


def verify_certificate(certificate_id):
    row = query_one("SELECT content, content_sha256, pdf, pdf_sha256 FROM erasure_certificates WHERE certificate_id = ?",
                    (certificate_id,))
    if row is None:
        raise NotFound("Certificate not found.")
    return {"certificate_id": certificate_id,
            "content_valid": hashlib.sha256(row["content"].encode()).hexdigest() == row["content_sha256"],
            "pdf_valid": hashlib.sha256(row["pdf"]).hexdigest() == row["pdf_sha256"]}
