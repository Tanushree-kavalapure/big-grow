/* Data lineage graph.
 *
 * Renders the footprint returned by /api/privacy/footprint or
 * /api/admin/footprint (embedded in the page as JSON) as a left-to-right
 * layered SVG graph:
 *
 *   Customer -> primary storage -> consumers (dashboards, cache, analytics,
 *   notifications) -> connected services (third parties, admin)
 *
 * Edges between the same two nodes are merged; clicking a node or an edge
 * opens its details. Nothing here is hard-coded: every node and edge comes
 * from the server, which builds them from real records.
 */
(function () {
  "use strict";
  const NS = "http://www.w3.org/2000/svg";
  const STATUS_LABEL = {
    stored: "Stored", active_processing: "Active Processing", restricted: "Restricted",
    pending_erasure: "Pending Erasure", erased: "Erased", unauthorised_access: "Unauthorised Access",
    exposed: "Exposed", blocked: "Blocked", connected: "Connected (not accessed)", unaffected: "Unaffected",
  };
  const TIER_TITLES = ["Customer", "Primary storage", "Dashboards & processing", "Connected services"];

  function el(tag, attrs, parent) {
    const n = document.createElementNS(NS, tag);
    Object.entries(attrs || {}).forEach(([k, v]) => n.setAttribute(k, v));
    if (parent) parent.appendChild(n);
    return n;
  }
  function h(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = text;
    return n;
  }
  const human = (s) => (s || "").replace(/_/g, " ");

  function render(root) {
    const dataEl = document.getElementById(root.dataset.source);
    if (!dataEl) return;
    const fp = JSON.parse(dataEl.textContent);
    const graph = fp.graph;
    const detail = document.getElementById(root.dataset.detail);
    root.innerHTML = "";
    if (!graph.nodes.length || graph.nodes.length === 1) {
      root.appendChild(h("div", "empty small", root.dataset.empty || "No data locations match these filters."));
      return;
    }

    // --- layout -----------------------------------------------------------
    const W = 960, COLW = 206, NODE_H = 54, GAP = 14, TOP = 40;
    const xs = [8, 258, 508, 748];
    const tiers = [[], [], [], []];
    graph.nodes.forEach((n) => tiers[Math.min(3, n.tier)].push(n));
    const pos = {};
    tiers.forEach((col, t) => col.forEach((n, i) => { pos[n.id] = { x: xs[t], y: TOP + i * (NODE_H + GAP), n }; }));
    const H = TOP + Math.max(...tiers.map((c) => c.length)) * (NODE_H + GAP) + 10;
    // vertically centre short columns
    tiers.forEach((col) => {
      const colH = col.length * (NODE_H + GAP) - GAP;
      const off = (H - TOP - 10 - colH) / 2;
      col.forEach((n) => { pos[n.id].y += Math.max(0, off); });
    });

    const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, class: "lineage-svg", role: "img",
      "aria-label": `Graph for ${fp.customer.customer_ref}` }, root);
    tiers.forEach((col, t) => {
      if (!col.length) return;
      const tt = el("text", { x: xs[t], y: 18, class: "lg-tier" }, svg);
      tt.textContent = (fp.tier_titles || TIER_TITLES)[t];
    });

    // --- merged edges -----------------------------------------------------
    const merged = {};
    graph.edges.forEach((e) => {
      if (!pos[e.source] || !pos[e.target]) return;
      const k = e.source + ">" + e.target;
      (merged[k] = merged[k] || { source: e.source, target: e.target, items: [] }).items.push(e);
    });
    const edgeLayer = el("g", { class: "lg-edges" }, svg);
    const nodeLayer = el("g", { class: "lg-nodes" }, svg);
    const edgeEls = [];
    Object.values(merged).forEach((m) => {
      const a = pos[m.source], b = pos[m.target];
      const x1 = a.x + COLW, y1 = a.y + NODE_H / 2, x2 = b.x, y2 = b.y + NODE_H / 2;
      const sameCol = Math.abs(a.x - b.x) < 5;
      let d;
      if (sameCol) { // vertical link inside a column: loop out to the right
        const xr = a.x + COLW + 24;
        d = `M${x1},${y1} C${xr},${y1} ${xr},${y2} ${a.x + COLW},${y2}`;
      } else {
        const mx = (x1 + x2) / 2;
        d = `M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2},${y2}`;
      }
      const status = m.items.some((i) => i.status === "unauthorised") ? "unauthorised"
        : m.items.every((i) => i.status === "restricted") ? "restricted" : "active";
      const path = el("path", { d, class: `lg-edge is-${status}`, tabindex: "0",
        "aria-label": `${m.source} to ${m.target}` }, edgeLayer);
      path.__edge = m;
      edgeEls.push(path);
      const hit = el("path", { d, class: "lg-edge-hit" }, edgeLayer);
      hit.__edge = m;
      [path, hit].forEach((p) => {
        p.addEventListener("click", () => showEdge(m));
        p.addEventListener("keydown", (ev) => { if (ev.key === "Enter") showEdge(m); });
      });
    });

    // --- nodes ------------------------------------------------------------
    const nodeEls = {};
    graph.nodes.forEach((n) => {
      const p = pos[n.id];
      const g = el("g", { class: `lg-node kind-${n.kind} st-${n.status}${n.context ? " is-context" : ""}`,
        transform: `translate(${p.x},${p.y})`, tabindex: "0", role: "button",
        "aria-label": `${n.label}: ${STATUS_LABEL[n.status] || n.status}` }, nodeLayer);
      el("rect", { width: COLW, height: NODE_H, rx: 9, class: "lg-box" }, g);
      el("rect", { width: 4, height: NODE_H - 16, x: 8, y: 8, rx: 2, class: "lg-stripe" }, g);
      const t1 = el("text", { x: 22, y: 22, class: "lg-label" }, g);
      t1.textContent = n.label.length > 25 ? n.label.slice(0, 24) + "…" : n.label;
      const t2 = el("text", { x: 22, y: 40, class: "lg-sub" }, g);
      t2.textContent = n.kind === "storage" || n.kind === "subject"
        ? `${n.records} record${n.records === 1 ? "" : "s"} · ${n.categories.length} categor${n.categories.length === 1 ? "y" : "ies"}`
        : (n.has_current_access ? "Has access now" : (n.kind === "third_party" ? "External processor" : "Service"));
      nodeEls[n.id] = g;
      g.addEventListener("click", () => showNode(n));
      g.addEventListener("keydown", (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); showNode(n); } });
      g.addEventListener("mouseenter", () => highlight(n.id));
      g.addEventListener("mouseleave", () => highlight(null));
    });

    function highlight(id) {
      root.classList.toggle("is-focusing", !!id);
      edgeEls.forEach((p) => {
        const on = id && (p.__edge.source === id || p.__edge.target === id);
        p.classList.toggle("is-hot", !!on);
      });
      Object.entries(nodeEls).forEach(([nid, g]) => {
        const linked = id && (nid === id || edgeEls.some((p) => p.classList.contains("is-hot") &&
          (p.__edge.source === nid || p.__edge.target === nid)));
        g.classList.toggle("is-hot", !!linked);
      });
    }

    // --- detail panel -------------------------------------------------------
    function select(id) {
      Object.values(nodeEls).forEach((g) => g.classList.remove("is-selected"));
      if (id && nodeEls[id]) nodeEls[id].classList.add("is-selected");
    }

    function badge(status) {
      const b = h("span", `badge fp-${status}`, STATUS_LABEL[status] || human(status));
      return b;
    }

    function showNode(n) {
      select(n.id);
      if (!detail) return;
      detail.innerHTML = "";
      const head = h("div", "row-between");
      head.appendChild(h("h3", null, n.label));
      if (n.kind !== "subject") head.appendChild(badge(n.status));
      detail.appendChild(head);
      if (n.description) detail.appendChild(h("p", "small muted", n.description));
      const dl = h("dl", "dl small");
      const add = (k, v) => { if (v === null || v === undefined || v === "") return; dl.appendChild(h("dt", null, k)); dl.appendChild(h("dd", null, v)); };
      add("Type", n.kind === "subject" ? "Data subject" : human(n.kind));
      add("Layer", human(n.layer));
      add("Dashboard", n.dashboard);
      add("Source table", n.source_table);
      add("Retention", n.retention);
      if (n.kind === "storage" || n.kind === "subject") add("Records", String(n.records));
      detail.appendChild(dl);

      if (n.entries && n.entries.length) {
        detail.appendChild(h("h4", "fp-sub", "Data held here"));
        n.entries.forEach((e) => {
          const d = h("details", "fp-entry");
          const s = h("summary");
          s.appendChild(h("span", "strong", human(e.category)));
          s.appendChild(h("span", "muted small", ` ${e.records} record${e.records === 1 ? "" : "s"}`));
          s.appendChild(badge(e.status));
          d.appendChild(s);
          const inner = h("dl", "dl small");
          const add2 = (k, v) => { if (v === null || v === undefined) return; inner.appendChild(h("dt", null, k)); inner.appendChild(h("dd", null, v)); };
          add2("Purpose", e.purpose_title);
          add2("Lawful basis", human(e.lawful_basis));
          add2("Consent", human(e.consent_status));
          add2("In active use", String(e.active_records));
          add2("Note", e.note);
          d.appendChild(inner);
          detail.appendChild(d);
        });
      }
      const access = (n.access || []).filter((a) => a.data_category !== "metadata");
      if (access.length) {
        detail.appendChild(h("h4", "fp-sub", "Access records"));
        const t = h("table", "table table-compact small");
        const head2 = h("tr");
        ["Service", "Category", "Type", "Count", "Allowed"].forEach((c) => head2.appendChild(h("th", null, c)));
        t.appendChild(h("thead")).appendChild(head2);
        const tb = h("tbody");
        access.forEach((a) => {
          const tr = h("tr");
          [human(a.service_code), human(a.data_category), a.access_type, String(a.n)].forEach((c) => tr.appendChild(h("td", null, c)));
          const ok = h("td");
          ok.appendChild(h("span", `badge ${a.authorized ? "badge-ok" : "badge-bad"}`, a.authorized ? "Allowed" : "Denied"));
          tr.appendChild(ok);
          tb.appendChild(tr);
        });
        t.appendChild(tb);
        detail.appendChild(t);
      }
      const links = graph.edges.filter((e) => e.source === n.id || e.target === n.id);
      if (links.length) {
        detail.appendChild(h("h4", "fp-sub", `Connections (${links.length})`));
        const ul = h("ul", "fp-links");
        links.forEach((e) => {
          const other = graph.nodes.find((x) => x.id === (e.source === n.id ? e.target : e.source));
          const li = h("li", `small is-${e.status}`);
          li.textContent = `${e.source === n.id ? "→" : "←"} ${other ? other.label : ""} · ${human(e.category)} · ${e.relationship}`;
          ul.appendChild(li);
        });
        detail.appendChild(ul);
      }
    }

    function showEdge(m) {
      select(null);
      if (!detail) return;
      const a = pos[m.source].n, b = pos[m.target].n;
      detail.innerHTML = "";
      detail.appendChild(h("h3", null, `${a.label} → ${b.label}`));
      m.items.forEach((e) => {
        const box = h("div", `fp-edge is-${e.status}`);
        const top = h("div", "row-between");
        top.appendChild(h("span", "strong", human(e.category)));
        top.appendChild(h("span", `badge ${e.status === "unauthorised" ? "badge-bad" : e.status === "restricted" ? "badge-warn" : "badge-ok"}`,
          e.status === "active" ? "Permitted" : human(e.status)));
        box.appendChild(top);
        box.appendChild(h("div", "small", `${e.relationship} · ${e.purpose_title}`));
        box.appendChild(h("div", "small muted", e.description));
        if (e.access_count) box.appendChild(h("div", "xsmall muted", `${e.access_count} recorded access${e.access_count === 1 ? "" : "es"}`));
        detail.appendChild(box);
      });
    }

    const first = graph.nodes.find((n) => n.status === "unauthorised_access") || graph.nodes[0];
    if (first) showNode(first);
  }

  document.addEventListener("DOMContentLoaded", () => {
    document.querySelectorAll("[data-lineage]").forEach(render);
  });
  // Re-render after live region refreshes (app.js replaces innerHTML).
  window.PrivCartLineage = { renderAll: () => document.querySelectorAll("[data-lineage]").forEach(render) };
})();
