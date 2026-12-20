"""Breach Blast-Radius analysis (Phase 10).

Everything is computed from an incident's linked evidence (alert_evidence ->
data_access_records / security_request_log), never estimated:

* exposed  = data actually returned (authorized access records)
* blocked  = attempts refused by access control (authorized = 0) or
             rejected requests (401/403/404/429)
* connected (not accessed) = downstream locations that the declared lineage
             (data_lineage) says receive copies of exposed categories; shown
             for context, never counted as exposed
* unaffected = every other registered location or service

Customers are identified only by their internal reference (CUS-...).
Reports are drafts; simulated incidents are stamped as such on every output.
"""
import json
import re
from collections import defaultdict

from database.db import query_all
from database.reference_data import DATA_CATEGORIES
from modules.api import NotFound
from modules.breach import get_incident
from modules.pdf import Document

SIM_BANNER = "SIMULATION - NOT A REAL INCIDENT - DO NOT SEND"
ID_PATTERNS = [(re.compile(r"PC-\d{6}-[0-9A-Z]{6}"), "<order>"), (re.compile(r"/\d+(?=/|$)"), "/<id>"),
               (re.compile(r"user_\d+"), "<user>"), (re.compile(r"[0-9a-f]{8}-[0-9a-f-]{27}"), "<uuid>")]


def _label(cat):
    return DATA_CATEGORIES.get(cat, (cat.replace("_", " ").capitalize(),))[0]


def normalise_path(path):
    for rx, repl in ID_PATTERNS:
        path = rx.sub(repl, path)
    return path


def _evidence(incident_id):
    access = [dict(r) for r in query_all(
        """SELECT a.*, cp.customer_code FROM data_access_records a
           JOIN alert_evidence e ON e.source = 'access' AND e.source_id = a.id
           JOIN security_alerts s ON s.id = e.alert_id
           LEFT JOIN customer_profiles cp ON cp.user_id = a.subject_user_id
           WHERE s.incident_id = ? GROUP BY a.id ORDER BY a.created_at""", (incident_id,))]
    requests = [dict(r) for r in query_all(
        """SELECT r.* FROM security_request_log r
           JOIN alert_evidence e ON e.source = 'request' AND e.source_id = r.id
           JOIN security_alerts s ON s.id = e.alert_id
           WHERE s.incident_id = ? GROUP BY r.id ORDER BY r.created_at""", (incident_id,))]
    return access, requests


def compute(ref):
    inc = get_incident(ref)
    access, requests = _evidence(inc["id"])
    inventory = {r["code"]: dict(r) for r in query_all("SELECT * FROM data_inventory ORDER BY sort_order")}

    exposed = [a for a in access if a["authorized"]]
    blocked = [a for a in access if not a["authorized"]]
    exposed_customers = {a["subject_user_id"] for a in exposed}
    blocked_only = {a["subject_user_id"] for a in blocked} - exposed_customers

    def fields(rows):
        out = set()
        for r in rows:
            out.update(json.loads(r["fields"] or "[]"))
        return sorted(out)

    exposed_cats = sorted({a["data_category"] for a in exposed if a["data_category"] != "metadata"})
    blocked_cats = sorted({a["data_category"] for a in blocked} - set(exposed_cats))

    # Storage locations and services touched
    loc = defaultdict(lambda: {"exposed": 0, "blocked": 0, "categories": set(), "customers": set()})
    svc = defaultdict(lambda: {"exposed": 0, "blocked": 0, "locations": set()})
    for a in access:
        key = "exposed" if a["authorized"] else "blocked"
        loc[a["location_code"]][key] += 1
        loc[a["location_code"]]["categories"].add(a["data_category"])
        loc[a["location_code"]]["customers"].add(a["subject_user_id"])
        svc[a["service_code"]][key] += 1
        svc[a["service_code"]]["locations"].add(a["location_code"])

    endpoints = defaultdict(lambda: {"requests": 0, "statuses": defaultdict(int), "records": 0})
    for r in requests:
        e = endpoints[(r["method"], normalise_path(r["path"]))]
        e["requests"] += 1
        e["statuses"][r["status"]] += 1
        e["records"] += r["records_returned"] or 0

    exposed_locs = {code for code, v in loc.items() if v["exposed"]}
    downstream = {}
    for e in query_all("SELECT * FROM data_lineage"):
        if e["source_code"] in exposed_locs and e["data_category"] in exposed_cats \
                and e["target_code"] not in loc and e["target_code"] not in svc:
            d = downstream.setdefault(e["target_code"], {"categories": set(), "via": set()})
            d["categories"].add(e["data_category"])
            d["via"].add(e["source_code"])
    touched = set(loc) | set(svc) | set(downstream)
    unaffected = [c for c in inventory if c not in touched]

    sources = sorted({f"{a['source_type']}:{a['source_ref']}" for a in inc["alerts"]})
    customers = []
    per_customer = defaultdict(lambda: {"exposed": set(), "blocked": set(), "records": 0, "code": None})
    for a in access:
        pc = per_customer[a["subject_user_id"]]
        pc["code"] = a["customer_code"]
        pc["exposed" if a["authorized"] else "blocked"].add(a["data_category"])
        pc["records"] += 1
    for uid, pc in sorted(per_customer.items(), key=lambda kv: (not kv[1]["exposed"], kv[1]["code"] or "")):
        customers.append({"customer_ref": pc["code"] or "(no customer profile)",
                          "outcome": "exposed" if pc["exposed"] else "blocked",
                          "exposed_categories": sorted(_label(c) for c in pc["exposed"]),
                          "blocked_categories": sorted(_label(c) for c in pc["blocked"] - pc["exposed"]),
                          "events": pc["records"]})

    times = [a["created_at"] for a in access] + [r["created_at"] for r in requests]
    result = {
        "incident": {k: inc[k] for k in ("incident_ref", "title", "severity", "status", "is_simulated", "opened_at",
                                         "contained_at", "resolved_at", "summary")},
        "simulation": inc["simulation"],
        "summary": {
            "affected_customers": len(exposed_customers),
            "attempted_customers": len(blocked_only),
            "exposed_records": len(exposed),
            "blocked_attempts": len(blocked) + sum(1 for r in requests if r["status"] in (401, 403, 404, 429)),
            "exposed_categories": [_label(c) for c in exposed_cats],
            "blocked_categories": [_label(c) for c in blocked_cats],
            "exposed_fields": fields(exposed),
            "blocked_fields": sorted(set(fields(blocked)) - set(fields(exposed))),
            "storage_locations": sorted(inventory.get(c, {}).get("name", c) for c in loc),
            "services": sorted(inventory.get(c, {}).get("name", c) for c in svc),
            "endpoints": len(endpoints),
            "connected_not_accessed": sorted(inventory.get(c, {}).get("name", c) for c in downstream),
            "unaffected": len(unaffected),
            "sources": sources,
            "first_event": min(times) if times else None,
            "last_event": max(times) if times else None,
            "containment_status": inc["status"],
        },
        "locations": [{"code": c, "name": inventory.get(c, {}).get("name", c), "exposed": v["exposed"],
                       "blocked": v["blocked"], "customers": len(v["customers"]),
                       "categories": sorted(_label(x) for x in v["categories"])} for c, v in sorted(loc.items())],
        "endpoints": [{"method": m, "path": p, "requests": v["requests"], "records_returned": v["records"],
                       "statuses": dict(v["statuses"])} for (m, p), v in sorted(endpoints.items())],
        "customers": customers,
        "unaffected": [{"code": c, "name": inventory[c]["name"], "layer": inventory[c]["layer"]} for c in unaffected],
        "timeline": timeline(inc, access, requests),
        "actions": inc["actions"],
        "alerts": [{k: a[k] for k in ("alert_ref", "rule_label", "severity", "outcome", "status", "first_seen",
                                       "last_seen", "event_count", "summary")} for a in inc["alerts"]],
    }
    result["graph"] = _graph(inc, sources, loc, svc, endpoints, downstream, unaffected, inventory)
    return result


def timeline(inc, access, requests):
    events = []
    if access or requests:
        first = min([a["created_at"] for a in access] + [r["created_at"] for r in requests])
        events.append({"at": first, "kind": "activity", "text": "First suspicious activity recorded"})
    for a in inc["alerts"]:
        events.append({"at": a["first_seen"], "kind": "alert",
                       "text": f"{a['alert_ref']} {a['rule_label']} ({a['severity']}, {a['outcome']})"})
    for c in inc["actions"]:
        events.append({"at": c["created_at"], "kind": "containment",
                       "text": f"{'Automatic' if c['automatic'] else 'Manual'} containment: {c['action'].replace('_', ' ')}"
                               + (f" ({c['note']})" if c["note"] else "")})
    events.append({"at": inc["opened_at"], "kind": "incident", "text": f"Incident {inc['incident_ref']} opened"})
    if inc["contained_at"]:
        events.append({"at": inc["contained_at"], "kind": "incident", "text": "Incident marked contained"})
    if inc["resolved_at"]:
        events.append({"at": inc["resolved_at"], "kind": "incident", "text": "Incident resolved"})
    if access or requests:
        last = max([a["created_at"] for a in access] + [r["created_at"] for r in requests])
        events.append({"at": last, "kind": "activity", "text": "Last suspicious activity recorded"})
    return sorted(events, key=lambda e: e["at"] or "")


def _graph(inc, sources, loc, svc, endpoints, downstream, unaffected, inventory):
    """Graph in the lineage component's format (static/js/lineage.js)."""
    nodes, edges = [], []

    def node(id_, label, kind, tier, status, records=0, cats=(), desc=None, layer=None, entries=None, context=False):
        nodes.append({"id": id_, "label": label, "kind": kind, "tier": tier, "status": status, "records": records,
                      "categories": sorted(cats), "description": desc, "layer": layer or kind, "entries": entries or [],
                      "access": [], "has_current_access": False, "context": context})

    for s in sources:
        node(f"src:{s}", s.split(":", 1)[1][:24], "subject", 0, "exposed" if any(v["exposed"] for v in loc.values())
             else "blocked", desc=f"Source of the activity ({s.split(':')[0].replace('_', ' ')})")
    for code, v in svc.items():
        inv = inventory.get(code, {})
        node(f"svc:{code}", inv.get("name", code), "service", 1, "exposed" if v["exposed"] else "blocked",
             records=v["exposed"] + v["blocked"], desc=inv.get("description"), layer=inv.get("layer"))
        for s in sources:
            edges.append(_edge(f"src:{s}", f"svc:{code}", "exposed" if v["exposed"] else "blocked",
                               f"{v['exposed']} exposed / {v['blocked']} blocked access events"))
        for lc in v["locations"]:
            lv = loc[lc]
            edges.append(_edge(f"svc:{code}", f"loc:{lc}", "exposed" if lv["exposed"] else "blocked",
                               f"Read {', '.join(sorted(_label(c) for c in lv['categories']))}"))
    for (method, path), v in endpoints.items():
        nid = f"api:{method} {path}"
        status = "exposed" if v["records"] else "blocked"
        node(nid, f"{method} {path}"[:30], "service", 1, status, records=v["requests"],
             desc=f"{v['requests']} request(s); statuses {dict(v['statuses'])}", layer="api")
        for s in sources:
            edges.append(_edge(f"src:{s}", nid, status, f"{v['requests']} request(s)"))
    for code, v in loc.items():
        inv = inventory.get(code, {})
        entries = [{"location": code, "category": c, "records": v["exposed"] + v["blocked"],
                    "active_records": 0, "note": None, "purpose_title": None, "lawful_basis": None,
                    "consent_status": "exposed" if v["exposed"] else "blocked",
                    "status": "exposed" if v["exposed"] else "blocked"} for c in sorted(v["categories"])]
        node(f"loc:{code}", inv.get("name", code), "storage", 2, "exposed" if v["exposed"] else "blocked",
             records=len(v["customers"]), cats=v["categories"], desc=inv.get("description"), layer=inv.get("layer"),
             entries=entries)
    for code, d in downstream.items():
        inv = inventory[code]
        node(f"loc:{code}", inv["name"], inv["kind"], 3, "connected", cats=d["categories"],
             desc="Receives copies of exposed categories per the data lineage. Not accessed in this incident.",
             layer=inv["layer"])
        for via in d["via"]:
            edges.append(_edge(f"loc:{via}", f"loc:{code}", "connected", "Lineage copy (not accessed)"))
    for code in unaffected:
        inv = inventory[code]
        node(f"loc:{code}", inv["name"], inv["kind"], 2 if inv["kind"] == "storage" else 3, "unaffected", desc="Not involved in this incident.", layer=inv["layer"], context=True)
    return {"nodes": nodes, "edges": edges}


def _edge(src, tgt, status, description):
    css = {"exposed": "unauthorised", "blocked": "restricted", "connected": "active"}[status]
    kind = "request" if tgt.startswith("api:") else ("lineage copy" if status == "connected" else "data access")
    return {"id": f"{src}>{tgt}", "source": src, "target": tgt, "category": kind, "purpose": None,
            "purpose_title": {"exposed": "Exposed", "blocked": "Blocked", "connected": "Connected"}[status],
            "relationship": status, "description": description, "status": css, "access_count": 0, "last_access": None}


def graph_payload(ref):
    data = compute(ref)
    return {"customer": {"customer_ref": data["incident"]["incident_ref"]}, "graph": data["graph"],
            "tier_titles": ["Source", "Entry points", "Storage locations", "Connected / unaffected"]}


# ---------------------------------------------------------------------------
# Reports
# ---------------------------------------------------------------------------

def customer_notifications(ref):
    data = compute(ref)
    inc = data["incident"]
    sim = bool(inc["is_simulated"])
    drafts = []
    for c in data["customers"]:
        if c["outcome"] != "exposed":
            continue  # refused attempts exposed nothing: no breach notice is owed
        body = (f"We are writing to tell you about a security incident ({inc['incident_ref']}) affecting your "
                f"PrivCart account. Between {data['summary']['first_event']} and {data['summary']['last_event']} UTC, "
                f"some of your information was accessed without proper authorisation: "
                f"{', '.join(c['exposed_categories'])}. No passwords or payment details were involved. "
                f"We contained the incident ({inc['status']}) and are reviewing access controls. "
                "You do not need to take any action, but you can review your data and permissions in the "
                "Privacy Centre and contact our privacy team with any questions.")
        drafts.append({"customer_ref": c["customer_ref"], "channel": "Account email on file (address not included)",
                       "subject": f"Important: security incident {inc['incident_ref']} affecting your data",
                       "exposed_categories": c["exposed_categories"], "body": body, "simulated": sim,
                       "status": "draft"})
    return {"incident_ref": inc["incident_ref"], "simulated": sim, "banner": SIM_BANNER if sim else None,
            "drafts": drafts, "not_notified_blocked_only": sum(1 for c in data["customers"] if c["outcome"] == "blocked")}


def regulator_report(ref):
    data = compute(ref)
    inc, s = data["incident"], data["summary"]
    sim = bool(inc["is_simulated"])
    return {
        "banner": SIM_BANNER if sim else None,
        "report_type": "Personal data breach intimation (draft) - DPDP Act 2023 s.8(6) / CERT-In cyber incident report",
        "reporting_entity": "PrivCart (data fiduciary)",
        "incident_ref": inc["incident_ref"],
        "simulated": sim,
        "title": inc["title"],
        "severity": inc["severity"],
        "detected_at": inc["opened_at"],
        "activity_window": {"first_event": s["first_event"], "last_event": s["last_event"]},
        "nature_of_breach": [a["rule_label"] + ": " + a["summary"] for a in data["alerts"]],
        "systems_affected": {"storage_locations": s["storage_locations"], "services": s["services"],
                             "api_endpoints": [f"{e['method']} {e['path']}" for e in data["endpoints"]],
                             "connected_not_accessed": s["connected_not_accessed"]},
        "personal_data_categories_exposed": s["exposed_categories"],
        "fields_exposed": s["exposed_fields"],
        "data_principals_affected": s["affected_customers"],
        "data_principals_targeted_but_protected": s["attempted_customers"],
        "blocked_attempts": s["blocked_attempts"],
        "likely_consequences": ("Exposure of the listed categories could enable targeted phishing or unwanted contact. "
                                "No authentication secrets or payment data were included." if s["affected_customers"]
                                else "No personal data was disclosed; all recorded attempts were refused."),
        "containment_status": s["containment_status"],
        "measures_taken": [f"{a['created_at']}: {a['action'].replace('_', ' ')}"
                           f"{' (automatic)' if a['automatic'] else ''}" for a in data["actions"]],
        "timeline": data["timeline"],
        "contact": "Privacy and security team, PrivCart",
    }


def render_markdown(report, kind):
    lines = []
    if report.get("banner"):
        lines += [f"> **{report['banner']}**", ""]
    if kind == "regulator":
        lines += [f"# {report['report_type']}", "", f"**Incident:** {report['incident_ref']} - {report['title']}",
                  f"**Severity:** {report['severity']}  ", f"**Detected:** {report['detected_at']} UTC  ",
                  f"**Activity:** {report['activity_window']['first_event']} to {report['activity_window']['last_event']} UTC  ",
                  f"**Containment:** {report['containment_status']}", "", "## Nature of the breach"]
        lines += [f"- {n}" for n in report["nature_of_breach"]]
        lines += ["", "## Personal data", f"- Categories exposed: {', '.join(report['personal_data_categories_exposed']) or 'none'}",
                  f"- Fields exposed: {', '.join(report['fields_exposed']) or 'none'}",
                  f"- Data principals affected: {report['data_principals_affected']}",
                  f"- Targeted but protected: {report['data_principals_targeted_but_protected']}",
                  f"- Blocked attempts: {report['blocked_attempts']}", "", "## Systems"]
        for k, v in report["systems_affected"].items():
            lines.append(f"- {k.replace('_', ' ').capitalize()}: {', '.join(v) or 'none'}")
        lines += ["", "## Likely consequences", report["likely_consequences"], "", "## Measures taken"]
        lines += [f"- {m}" for m in report["measures_taken"]] or ["- none yet"]
        lines += ["", "## Timeline"] + [f"- {e['at']} - {e['text']}" for e in report["timeline"]]
        lines += ["", f"Contact: {report['contact']}"]
    else:
        lines += [f"# Customer notification drafts - {report['incident_ref']}", "",
                  f"{len(report['drafts'])} draft(s). {report['not_notified_blocked_only']} customer(s) were targeted "
                  "but nothing was exposed, so no notice is drafted for them.", ""]
        for d in report["drafts"]:
            lines += [f"## {d['customer_ref']}", f"**Channel:** {d['channel']}  ", f"**Subject:** {d['subject']}", "",
                      d["body"], ""]
    return "\n".join(lines) + "\n"


def render_pdf(report, kind):
    title = (f"Regulator incident report {report['incident_ref']}" if kind == "regulator"
             else f"Customer notification drafts {report['incident_ref']}")
    doc = Document(title)
    for line in render_markdown(report, kind).splitlines():
        if line.startswith("> "):
            doc.text(line[2:].strip("*"), size=11, bold=True, color=(0.7, 0.15, 0.1))
        elif line.startswith("# "):
            doc.text(line[2:], size=16, bold=True, gap=8)
        elif line.startswith("## "):
            doc.space(4)
            doc.text(line[3:], size=12, bold=True, gap=6)
        elif line.strip():
            doc.text(line.replace("**", "").rstrip(), size=9)
    return doc.render()


def report(ref, kind):
    if kind == "regulator":
        return regulator_report(ref)
    if kind == "customer-notifications":
        return customer_notifications(ref)
    raise NotFound("Unknown report.")

