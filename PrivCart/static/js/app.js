/* PrivCart front-end behaviour, shared by all dashboards.
 *
 * Pages are rendered on the server. This file wires declarative attributes
 * to the JSON API, so templates need no inline script (the CSP forbids it):
 *
 *   <form data-api-form data-method="POST" action="/api/...">   submit as JSON
 *   <button data-api data-method="POST" data-url="..." data-body='{}'>
 *   data-success="refresh|reload|redirect|none"   what to do afterwards
 *   [data-region="id"]   parts of the page re-fetched after changes and on
 *                        real-time events, without a full reload
 */
(function () {
  "use strict";

  const csrf = () => document.querySelector('meta[name="csrf-token"]')?.content || "";
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  // ---------------------------------------------------------------- API
  async function api(method, url, body) {
    const opts = {
      method,
      credentials: "same-origin",
      headers: { "Accept": "application/json", "X-CSRF-Token": csrf() },
    };
    if (body !== undefined && method !== "GET") {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    let res, json;
    try {
      res = await fetch(url, opts);
      json = await res.json();
    } catch (e) {
      throw { message: "Network error. Check your connection and try again.", code: "network" };
    }
    if (!res.ok || !json.ok) {
      const err = (json && json.error) || { message: "Something went wrong." };
      err.status = res.status;
      throw err;
    }
    return json.data;
  }
  window.PrivCart = { api };

  // ---------------------------------------------------------------- toasts
  function toast(message, kind) {
    let host = $("#toasts");
    if (!host) {
      host = document.createElement("div");
      host.id = "toasts";
      host.setAttribute("role", "status");
      host.setAttribute("aria-live", "polite");
      document.body.appendChild(host);
    }
    const el = document.createElement("div");
    el.className = "toast" + (kind === "error" ? " is-error" : "");
    el.textContent = message;
    host.appendChild(el);
    setTimeout(() => {
      el.classList.add("is-leaving");
      setTimeout(() => el.remove(), 250);
    }, kind === "error" ? 5000 : 3200);
  }
  window.PrivCart.toast = toast;

  // ---------------------------------------------------------------- enhancers (run on load and after region refresh)
  function localizeTimes(root) {
    $$("time[datetime]", root).forEach((t) => {
      const d = new Date(t.getAttribute("datetime"));
      if (isNaN(d)) return;
      const fmt = t.dataset.format;
      const opts = fmt === "date" ? { day: "numeric", month: "short", year: "numeric" }
        : fmt === "time" ? { hour: "numeric", minute: "2-digit" }
        : { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" };
      t.textContent = d.toLocaleString(undefined, opts);
      t.title = d.toLocaleString();
    });
  }

  function sizeBars(root) {
    requestAnimationFrame(() => {
      $$("[data-height]", root).forEach((el) => { el.style.height = Math.max(0, Math.min(100, +el.dataset.height)) + "%"; });
      $$("[data-width]", root).forEach((el) => { el.style.width = Math.max(0, Math.min(100, +el.dataset.width)) + "%"; });
    });
  }

  let liveState = null; // null = not started, true = connected, false = reconnecting
  function paintLive(root) {
    if (liveState === null) return;
    $$("[data-live-indicator]", root).forEach((el) => {
      el.classList.toggle("is-live", liveState);
      el.textContent = liveState ? "Live" : "Reconnecting";
    });
  }

  function enhance(root) {
    localizeTimes(root);
    sizeBars(root);
    paintLive(root);
  }

  // ---------------------------------------------------------------- live regions
  let refreshing = null;
  async function refreshRegions() {
    if (refreshing) return refreshing;
    refreshing = (async () => {
      try {
        const res = await fetch(location.href, { credentials: "same-origin", headers: { "Accept": "text/html" } });
        if (!res.ok) return;
        const doc = new DOMParser().parseFromString(await res.text(), "text/html");
        $$("[data-region]").forEach((el) => {
          const fresh = doc.querySelector(`[data-region="${el.dataset.region}"]`);
          if (fresh && fresh.innerHTML !== el.innerHTML) {
            el.innerHTML = fresh.innerHTML;
            enhance(el);
          }
        });
        if (window.PrivCartLineage) window.PrivCartLineage.renderAll();
        $$("[data-unread-count]").forEach((el) => {
          const fresh = doc.querySelector("[data-unread-count]");
          if (fresh) { el.textContent = fresh.textContent; el.classList.toggle("hidden", fresh.classList.contains("hidden")); }
        });
        $$("[data-cart-count]").forEach((el) => {
          const fresh = doc.querySelector("[data-cart-count]");
          if (fresh) { el.textContent = fresh.textContent; el.classList.toggle("hidden", fresh.classList.contains("hidden")); }
        });
      } finally {
        refreshing = null;
      }
    })();
    return refreshing;
  }
  window.PrivCart.refresh = refreshRegions;

  let lastLocalAction = 0;
  function afterSuccess(mode, data, el) {
    lastLocalAction = Date.now();
    const msg = el?.dataset.successMessage;
    if (msg) toast(msg);
    if (mode === "reload") return location.reload();
    if (mode === "redirect") {
      const target = (data && data.redirect) || el?.dataset.redirect;
      if (target) return (location.href = target);
    }
    if (mode === "none") return;
    return refreshRegions();
  }

  // ---------------------------------------------------------------- forms
  function formToJson(form) {
    const out = {};
    $$("input, select, textarea", form).forEach((f) => {
      if (!f.name || f.disabled || f.name === "csrf_token" || f.closest(".hidden")) return;
      if (f.type === "checkbox") out[f.name] = f.checked;
      else if (f.type === "radio") { if (f.checked) out[f.name] = f.value; }
      else out[f.name] = f.value;
    });
    // Groups of checkboxes collected into one list field (e.g. favourite categories).
    $$("[data-collect-checks]", form).forEach((hidden) => {
      const prefix = hidden.dataset.collectChecks;
      out[hidden.name] = $$(`input[type="checkbox"][name^="${prefix}"]`, form).filter((c) => c.checked && !c.disabled).map((c) => c.value);
      Object.keys(out).forEach((k) => { if (k.startsWith(prefix)) delete out[k]; });
    });
    return out;
  }

  function clearErrors(form) {
    $$(".field.has-error", form).forEach((f) => f.classList.remove("has-error"));
    $$(".field-error", form).forEach((e) => (e.textContent = ""));
    const fe = $(".form-error", form);
    if (fe) { fe.textContent = ""; fe.classList.add("hidden"); }
  }

  function showErrors(form, err) {
    const fields = err.fields || {};
    let placed = false;
    Object.entries(fields).forEach(([name, msg]) => {
      const input = form.querySelector(`[name="${name}"]`);
      const field = input?.closest(".field");
      if (field) {
        field.classList.add("has-error");
        let slot = $(".field-error", field);
        if (!slot) { slot = document.createElement("div"); slot.className = "field-error"; field.appendChild(slot); }
        slot.textContent = msg;
        placed = true;
      }
    });
    const fe = $(".form-error", form);
    if (fe && (!placed || !Object.keys(fields).length)) { fe.textContent = err.message; fe.classList.remove("hidden"); }
    else if (!placed) toast(err.message, "error");
    const first = $(".has-error input, .has-error select, .has-error textarea", form);
    if (first) first.focus();
  }

  document.addEventListener("submit", async (ev) => {
    const form = ev.target.closest("form[data-api-form]");
    if (!form) return;
    ev.preventDefault();
    clearErrors(form);
    const btn = form.querySelector('[type="submit"]');
    btn?.classList.add("is-busy");
    try {
      const data = await api((form.dataset.method || "POST").toUpperCase(), form.getAttribute("action"), formToJson(form));
      const dialog = form.closest("dialog");
      if (dialog && form.dataset.success !== "reload" && form.dataset.success !== "redirect") dialog.close();
      if (form.dataset.reset !== undefined) form.reset();
      await afterSuccess(form.dataset.success || "refresh", data, form);
    } catch (err) {
      showErrors(form, err);
    } finally {
      btn?.classList.remove("is-busy");
    }
  });

  // ---------------------------------------------------------------- action buttons
  document.addEventListener("click", async (ev) => {
    const el = ev.target.closest("[data-api]");
    if (!el) return;
    ev.preventDefault();
    if (el.dataset.confirm && !window.confirm(el.dataset.confirm)) return;
    let body = {};
    try { body = el.dataset.body ? JSON.parse(el.dataset.body) : {}; } catch (e) { body = {}; }
    if (el.dataset.prompt) {
      const answer = window.prompt(el.dataset.prompt, el.dataset.promptDefault || "");
      if (answer === null) return;
      body[el.dataset.promptField || "reason"] = answer;
    }
    el.classList.add("is-busy");
    try {
      const data = await api((el.dataset.method || "POST").toUpperCase(), el.dataset.url, body);
      await afterSuccess(el.dataset.success || "refresh", data, el);
    } catch (err) {
      toast(err.message || "Something went wrong.", "error");
    } finally {
      el.classList.remove("is-busy");
    }
  });

  // ---------------------------------------------------------------- quantity steppers (cart)
  async function setQty(stepper, qty) {
    const url = stepper.dataset.url;
    const input = $("input", stepper);
    const max = +(input.max || 50);
    qty = Math.max(0, Math.min(max, qty));
    if (qty === 0 && stepper.dataset.confirmRemove && !confirm(stepper.dataset.confirmRemove)) {
      input.value = input.defaultValue;
      return;
    }
    stepper.classList.add("is-busy");
    try {
      await api("PATCH", url, { quantity: qty });
      lastLocalAction = Date.now();
      await refreshRegions();
    } catch (err) {
      toast(err.message, "error");
      input.value = input.defaultValue;
    } finally {
      stepper.classList.remove("is-busy");
    }
  }

  document.addEventListener("click", (ev) => {
    const b = ev.target.closest(".stepper [data-step]");
    if (!b) return;
    const stepper = b.closest(".stepper");
    const input = $("input", stepper);
    setQty(stepper, (+input.value || 0) + (+b.dataset.step));
  });
  document.addEventListener("change", (ev) => {
    const input = ev.target.closest(".stepper input");
    if (input) setQty(input.closest(".stepper"), parseInt(input.value, 10) || 0);
  });

  // ---------------------------------------------------------------- toggles (PATCH a boolean)
  document.addEventListener("change", async (ev) => {
    const input = ev.target.closest("input[data-toggle-url]");
    if (!input) return;
    const field = input.dataset.field || "is_active";
    try {
      if (input.dataset.onUrl) {
        // Separate endpoints for switching on and off (e.g. grant / withdraw consent).
        await api("POST", input.checked ? input.dataset.onUrl : input.dataset.offUrl, {});
        lastLocalAction = Date.now();
      } else {
        await api(input.dataset.method || "PATCH", input.dataset.toggleUrl, { [field]: input.checked });
      }
      if (input.dataset.successMessage) toast(input.checked ? input.dataset.successMessage : (input.dataset.offMessage || input.dataset.successMessage));
      await afterSuccess(input.dataset.success || "refresh", null, null);
    } catch (err) {
      input.checked = !input.checked;
      toast(err.message, "error");
    }
  });

  // ---------------------------------------------------------------- dialogs and form prefill
  document.addEventListener("click", (ev) => {
    const opener = ev.target.closest("[data-open-dialog]");
    if (opener) {
      const dialog = $(opener.dataset.openDialog);
      const form = dialog && $("form", dialog);
      if (form) {
        // Remember create-mode settings the first time.
        if (!form.dataset.defaultAction) {
          form.dataset.defaultAction = form.getAttribute("action");
          form.dataset.defaultMethod = form.dataset.method || "POST";
          const title = $("[data-dialog-title]", dialog);
          if (title) form.dataset.defaultTitle = title.textContent;
        }
        clearErrors(form);
        form.reset();
        let values = null;
        try { values = opener.dataset.values ? JSON.parse(opener.dataset.values) : null; } catch (e) { values = null; }
        form.setAttribute("action", opener.dataset.formUrl || form.dataset.defaultAction);
        form.dataset.method = opener.dataset.formMethod || form.dataset.defaultMethod;
        const title = $("[data-dialog-title]", dialog);
        if (title) title.textContent = opener.dataset.formTitle || form.dataset.defaultTitle;
        if (values) {
          Object.entries(values).forEach(([k, v]) => {
            const f = form.querySelector(`[name="${k}"]`);
            if (!f) return;
            if (f.type === "checkbox") f.checked = !!v;
            else f.value = v === null || v === undefined ? "" : v;
          });
        }
        $$("[data-create-only]", form).forEach((el) => el.classList.toggle("hidden", !!values));
      }
      dialog?.showModal();
      $("input:not([type=hidden]), select, textarea", dialog)?.focus();
      return;
    }
    const closer = ev.target.closest("[data-close-dialog]");
    if (closer) closer.closest("dialog")?.close();
  });

  // ---------------------------------------------------------------- misc
  document.addEventListener("click", (ev) => {
    const t = ev.target.closest("[data-nav-toggle]");
    if (t) document.body.classList.toggle("nav-open");
    const fill = ev.target.closest("[data-fill-login]");
    if (fill) {
      const form = $("#login-form");
      $('[name="email"]', form).value = fill.dataset.email;
      $('[name="password"]', form).value = fill.dataset.password;
      $('[name="password"]', form).focus();
    }
  });

  // Auto-submit filter selects (GET forms)
  document.addEventListener("change", (ev) => {
    const s = ev.target.closest("[data-autosubmit]");
    if (s) s.form.submit();
  });

  // ---------------------------------------------------------------- real-time
  const EVENT_MESSAGES = {
    customer: {
      "order:status": (p) => `Order ${p.order_number}: ${p.status_label}`,
      "consent:changed": () => null,
      "notification:new": () => null,
      "erasure:status": () => null,
    },
    business: {
      "order:new": (p) => `New order ${p.order_number}`,
      "order:status": (p) => `Order ${p.order_number}: ${p.status_label}`,
    },
    delivery: {
      "delivery:assigned": (p) => `New delivery assigned: ${p.order_number}`,
      "delivery:pool": () => null,
      "order:status": () => null,
      "consent:changed": () => null,
    },
    admin: { "order:activity": () => null, "consent:changed": () => null, "erasure:status": () => null },
  };

  function startRealtime() {
    const role = document.body.dataset.role;
    if (!role) return;
    const setLive = (on) => { liveState = on; paintLive(document); };
    let pollTimer = null;
    const startPolling = () => {
      if (pollTimer || !document.body.hasAttribute("data-live")) return;
      pollTimer = setInterval(() => { if (!document.hidden) refreshRegions(); }, 20000);
    };
    if (typeof window.io !== "function") { startPolling(); return; }

    let timer = null;
    const scheduleRefresh = () => { clearTimeout(timer); timer = setTimeout(refreshRegions, 250); };
    const socket = window.io({ transports: ["websocket", "polling"], withCredentials: true });
    socket.on("connect", () => { setLive(true); if (pollTimer) { clearInterval(pollTimer); pollTimer = null; } });
    socket.on("disconnect", () => { setLive(false); startPolling(); });
    socket.on("connect_error", () => { setLive(false); startPolling(); });
    const handlers = EVENT_MESSAGES[role] || {};
    Object.keys(handlers).forEach((evt) => {
      socket.on(evt, (payload) => {
        const msg = handlers[evt](payload || {});
        // Skip the toast when it only echoes something this tab just did.
        if (msg && Date.now() - lastLocalAction > 2500) toast(msg);
        scheduleRefresh();
      });
    });
  }

  document.addEventListener("DOMContentLoaded", () => {
    enhance(document);
    startRealtime();
  });
})();
