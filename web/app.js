"use strict";

/* ------------------------------------------------------------------ state */

const state = {
  me: null,
  clock: null,
  dashboard: null,
  notifications: [],
  view: "desk",
  loginUser: null,
  directoryLoaded: false,
  directoryLoading: false,
  woStatus: "OPEN",
  woType: "ALL",
  woAsset: "ALL",
  pendingProposal: null,
  currentWo: null,
  toastTimer: null,
};

const VIEWS = [
  { id: "desk", label: "Desk" },
  { id: "stock", label: "Stock" },
  { id: "work", label: "Work orders" },
  { id: "replenishment", label: "Replenishment" },
  { id: "metrics", label: "Reliability" },
  { id: "alerts", label: "Alerts" },
];

const OPEN_STATUSES = ["OPEN", "IN_PROGRESS", "WAITING_FOR_PARTS"];

/* ------------------------------------------------------------------ dom */

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key === "dataset") Object.assign(node.dataset, value);
    else if (key.startsWith("on") && typeof value === "function") {
      node.addEventListener(key.slice(2), value);
    } else {
      node.setAttribute(key, value === true ? "" : String(value));
    }
  }
  append(node, children);
  return node;
}

function append(node, children) {
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
}

function clear(node) {
  node.replaceChildren();
}

function pill(text, cls = "") {
  return el("span", { class: "pill " + cls }, text);
}

function statusPill(status) {
  return pill(String(status).replaceAll("_", " "), "status-" + status);
}

function tag(text) {
  return el("span", { class: "tag" }, text);
}

function initials(name) {
  return String(name || "?")
    .replace(/\(.*?\)/g, "")
    .trim()
    .split(/\s+/)
    .slice(0, 2)
    .map((part) => part[0] || "")
    .join("")
    .toUpperCase();
}

function avatar(name, cls = "") {
  return el("span", { class: "avatar " + cls }, initials(name));
}

function roleLabel(role) {
  return { MANAGER: "Manager", STORE: "Stores", TECH: "Technician" }[role] || role;
}

/* ------------------------------------------------------------------ format */

function fmtDateTime(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("en-IN", {
    timeZone: "Asia/Kolkata",
    day: "2-digit",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}

function fmtDate(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleDateString("en-IN", {
    timeZone: "Asia/Kolkata",
    day: "2-digit",
    month: "short",
    year: "numeric",
  });
}

function fmtClock(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("en-IN", {
    timeZone: "Asia/Kolkata",
    day: "2-digit",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}

function fmtDur(hours) {
  if (hours === null || hours === undefined || Number.isNaN(Number(hours))) return "—";
  let total = Math.round(Number(hours) * 3600);
  const sign = total < 0 ? "-" : "";
  total = Math.abs(total);
  const hh = Math.floor(total / 3600);
  const mm = Math.floor((total % 3600) / 60);
  const ss = total % 60;
  if (hh) return `${sign}${hh}h ${String(mm).padStart(2, "0")}m`;
  if (mm) return `${sign}${mm}m ${String(ss).padStart(2, "0")}s`;
  return `${sign}${ss}s`;
}

function fmtMoney(paise) {
  return "₹" + (Number(paise || 0) / 100).toLocaleString("en-IN", { maximumFractionDigits: 0 });
}

function optionLabel(value) {
  return String(value).replaceAll("_", " ").toLowerCase().replace(/\b\w/g, (c) => c.toUpperCase());
}

/* ------------------------------------------------------------------ api */

async function api(path, opts = {}) {
  const init = { credentials: "same-origin", ...opts };
  init.headers = { "X-Requested-With": "fetch", ...(opts.headers || {}) };
  if (opts.body !== undefined && typeof opts.body !== "string") {
    init.body = JSON.stringify(opts.body);
    init.headers["Content-Type"] = "application/json";
  }
  const response = await fetch(path, init);
  let data = null;
  try {
    data = await response.json();
  } catch (_) {
    data = null;
  }
  if (!response.ok) {
    const error = new Error(data?.error?.message || `HTTP ${response.status}`);
    error.status = response.status;
    error.code = data?.error?.code || "HTTP_" + response.status;
    error.details = data?.error?.details || {};
    if (response.status === 401 && path !== "/api/login") showLogin();
    throw error;
  }
  return data;
}

/* ------------------------------------------------------------------ toast / modal */

function toast(message, kind = "") {
  const node = $("#toast");
  node.textContent = message;
  node.className = "toast " + kind;
  clearTimeout(state.toastTimer);
  state.toastTimer = setTimeout(() => node.classList.add("hidden"), 4200);
}

function openModal(content) {
  const body = $("#modal-body");
  clear(body);
  body.append(content);
  $("#modal").classList.remove("hidden");
  document.body.style.overflow = "hidden";
}

function closeModal() {
  $("#modal").classList.add("hidden");
  clear($("#modal-body"));
  document.body.style.overflow = "";
  state.currentWo = null;
  state.pendingProposal = null;
}

/* ------------------------------------------------------------------ login */

async function loadDirectory() {
  if (state.directoryLoading) return;
  state.directoryLoading = true;
  const box = $("#login-users");
  clear(box);
  try {
    const data = await api("/api/directory");
    for (const user of data.users) {
      const button = el(
        "button",
        { type: "button", class: "login-user" },
        avatar(user.display_name),
        el("span", {}, el("strong", {}, user.display_name), el("small", {}, roleLabel(user.role))),
        el("span", { class: "role-tag" }, roleLabel(user.role)),
      );
      button.addEventListener("click", () => {
        state.loginUser = user;
        $$(".login-user").forEach((node) => node.classList.remove("selected"));
        button.classList.add("selected");
        $("#login-error").textContent = "";
        $("#pin").focus();
      });
      if (user.username === "priya") {
        state.loginUser = user;
        button.classList.add("selected");
      }
      box.append(button);
    }
    state.directoryLoaded = true;
  } catch (error) {
    $("#login-error").textContent = error.message;
  } finally {
    state.directoryLoading = false;
  }
}

function showLogin() {
  state.me = null;
  $("#app").classList.add("hidden");
  $("#login").classList.remove("hidden");
  $("#pin").value = "";
  $("#login-error").textContent = "";
  if (!state.directoryLoaded) loadDirectory();
}

async function onLogin(event) {
  event.preventDefault();
  const pin = $("#pin").value.trim();
  if (!state.loginUser) {
    $("#login-error").textContent = "Choose a user first.";
    return;
  }
  if (!pin) {
    $("#login-error").textContent = "Enter the PIN.";
    return;
  }
  const submit = $("#login-form button[type=submit]");
  submit.disabled = true;
  $("#login-error").textContent = "";
  try {
    const data = await api("/api/login", {
      method: "POST",
      body: { username: state.loginUser.username, pin },
    });
    state.me = data.user;
    state.clock = data.clock;
    $("#login").classList.add("hidden");
    $("#app").classList.remove("hidden");
    state.view = "desk";
    await refresh();
  } catch (error) {
    $("#login-error").textContent = error.message;
  } finally {
    submit.disabled = false;
  }
}

async function logout() {
  try {
    await api("/api/logout", { method: "POST" });
  } catch (_) {
    /* session may already be gone */
  }
  showLogin();
}

/* ------------------------------------------------------------------ shell */

function updateTopbar() {
  $("#clock").textContent = fmtClock(state.clock);
  const chip = $("#user-chip");
  clear(chip);
  if (state.me) {
    chip.append(
      avatar(state.me.display_name),
      el("span", {}, el("strong", {}, state.me.display_name), el("small", {}, roleLabel(state.me.role))),
    );
  }
  const manager = state.me?.role === "MANAGER";
  $("#advance-1h").classList.toggle("hidden", !manager);
  $("#advance-8h").classList.toggle("hidden", !manager);
}

function renderNav() {
  const nav = $("#nav");
  clear(nav);
  const unread = state.notifications.filter((item) => !item.read_at).length;
  for (const item of VIEWS) {
    const button = el(
      "button",
      {
        class: state.view === item.id ? "active" : "",
        onclick: () => setView(item.id),
      },
      item.label,
    );
    if (item.id === "alerts" && unread) {
      button.append(el("span", { class: "count" }, unread));
    }
    nav.append(button);
  }
}

function setView(view) {
  state.view = view;
  state.pendingProposal = null;
  renderNav();
  render();
  window.scrollTo({ top: 0, behavior: "smooth" });
}

async function refresh() {
  if (!state.me) return;
  const [dashboard, notifications] = await Promise.all([
    api("/api/dashboard"),
    api("/api/notifications"),
  ]);
  state.dashboard = dashboard;
  state.clock = dashboard.clock;
  state.notifications = notifications.notifications;
  updateTopbar();
  renderNav();
  render();
}

function render() {
  if (!state.dashboard) return;
  updateTopbar();
  const view = $("#view");
  clear(view);
  if (state.view === "desk") renderDesk(view);
  else if (state.view === "stock") renderStock(view);
  else if (state.view === "work") renderWorkOrders(view);
  else if (state.view === "replenishment") renderReplenishment(view);
  else if (state.view === "metrics") renderMetrics(view);
  else if (state.view === "alerts") renderAlerts(view);
}

/* ------------------------------------------------------------------ primitives */

function pageHead(title, subtitle, actions = []) {
  return el(
    "div",
    { class: "page-head" },
    el("div", {}, el("h2", {}, title), el("p", {}, subtitle)),
    el("div", { class: "page-actions" }, actions),
  );
}

function sectionHead(title, subtitle, actions = []) {
  return el(
    "div",
    { class: "section-head" },
    el("div", {}, el("h3", {}, title), subtitle ? el("p", {}, subtitle) : null),
    el("div", { class: "row" }, actions),
  );
}

function stat(label, value, sub, cls = "") {
  return el(
    "div",
    { class: "stat " + cls },
    el("label", {}, label),
    el("strong", {}, value),
    el("small", {}, sub || ""),
  );
}

function panel(...children) {
  return el("div", { class: "panel" }, ...children);
}

function empty(message) {
  return el("div", { class: "empty" }, message);
}

function dataTable(headers, rows) {
  const table = el("table", { class: "data" });
  const thead = el("thead");
  const headRow = el("tr");
  for (const header of headers) {
    const label = typeof header === "string" ? header : header.label;
    const cls = typeof header === "object" && header.cls ? header.cls : "";
    headRow.append(el("th", { class: cls }, label));
  }
  thead.append(headRow);
  const tbody = el("tbody");
  for (const row of rows) {
    const spec = Array.isArray(row) ? { cells: row } : row;
    const tr = el("tr", { class: spec.class || "" });
    if (spec.onclick) {
      tr.classList.add("clickable");
      tr.addEventListener("click", spec.onclick);
    }
    for (const cell of spec.cells) {
      tr.append(el("td", {}, cell));
    }
    tbody.append(tr);
  }
  table.append(thead, tbody);
  return el("div", { class: "table-wrap" }, table);
}

function selectEl(options, value, onChange) {
  const select = el("select", { onchange: (event) => onChange(event.target.value) });
  for (const option of options) {
    const node = el("option", { value: option.value }, option.label);
    if (String(option.value) === String(value)) node.selected = true;
    select.append(node);
  }
  return select;
}

function field(label, control) {
  return el("div", { class: "field" }, el("label", {}, label), control);
}

function openWos() {
  return (state.dashboard?.work_orders || []).filter(
    (wo) => wo.type === "BREAKDOWN" && OPEN_STATUSES.includes(wo.status),
  );
}

function woById(id) {
  return (state.dashboard?.work_orders || []).find((wo) => wo.id === id) || null;
}

function spareById(id) {
  return (state.dashboard?.spares || []).find((spare) => spare.id === id) || null;
}

/* ------------------------------------------------------------------ desk */

function renderDesk(root) {
  const dash = state.dashboard;
  const open = openWos();
  const belowNoPr = dash.replenishment.below_rop_without_pr;
  const actions = [];
  if (state.me.role === "TECH" || state.me.role === "MANAGER") {
    actions.push(el("button", { class: "primary", onclick: reportBreakdown }, "Report breakdown"));
  }
  if (state.me.role === "STORE" || state.me.role === "MANAGER") {
    actions.push(el("button", { class: "secondary", onclick: runReplenishment }, "Run replenishment check"));
  }
  root.append(
    pageHead(
      "Shift desk",
      `${fmtDateTime(state.clock)} IST · ${state.me.display_name}`,
      actions,
    ),
  );

  root.append(
    el(
      "div",
      { class: "summary" },
      stat("Open breakdowns", String(open.length), open.map((wo) => wo.code).join(" · ") || "none", open.length ? "bad" : "good"),
      stat("PMs at risk", String(dash.at_risk.length), dash.at_risk.map((wo) => wo.code).join(" · ") || "none", dash.at_risk.length ? "warn" : "good"),
      stat("PMs overdue", String(dash.overdue_pms.length), dash.overdue_pms.map((wo) => wo.code).join(" · ") || "none", dash.overdue_pms.length ? "warn" : "good"),
      stat("Below ROP, no PR", String(belowNoPr.length), belowNoPr.join(" · ") || "none", belowNoPr.length ? "warn" : "good"),
    ),
  );

  const assetsSection = el("div", { class: "section" });
  assetsSection.append(
    sectionHead("Plant status", "Tier-1 first. A red edge means the asset is down."),
    el("div", { class: "grid-assets" }, dash.assets.map(assetCard)),
  );
  root.append(assetsSection);

  const left = panel(
    sectionHead("Open work orders", "Click a row for the event history and actions."),
    open.length
      ? dataTable(
          ["WO", "Asset", "Status", "Age", "Description"],
          open.map((wo) => ({
            cells: [
              el("span", { class: "code" }, wo.code),
              wo.asset_id,
              statusPill(wo.status),
              fmtDur(wo.age_hours),
              el("span", { class: "sub" }, wo.description || ""),
            ],
            onclick: () => openWo(wo.code),
          })),
        )
      : empty("No open breakdowns."),
  );

  const needs = [];
  for (const wo of dash.at_risk) {
    needs.push(
      el(
        "div",
        { class: "callout bad" },
        el("div", { class: "row" }, pill("AT RISK", "risk"), el("span", { class: "code" }, wo.code), el("span", { class: "sub" }, wo.asset_id)),
        el("div", { style: "margin-top:4px" }, wo.at_risk_reason),
        el("div", { class: "sub" }, "Decide by " + fmtDateTime(wo.decide_by)),
        el("button", { class: "secondary small", style: "margin-top:8px", onclick: () => openWo(wo.code) }, "Open PM"),
      ),
    );
  }
  for (const wo of dash.overdue_pms) {
    needs.push(
      el(
        "div",
        { class: "callout warn" },
        el("div", { class: "row" }, pill("OVERDUE", "warn"), el("span", { class: "code" }, wo.code), el("span", { class: "sub" }, wo.asset_id)),
        el("div", { style: "margin-top:4px" }, `PM due ${fmtDateTime(wo.pm_due)}`),
        el(
          "button",
          { class: "secondary small", style: "margin-top:8px", onclick: () => openWo(wo.code) },
          "Open PM",
        ),
      ),
    );
  }
  if (!needs.length) needs.push(el("div", { class: "callout info" }, "No PM is at risk or overdue."));
  if (belowNoPr.length) {
    needs.push(
      el(
        "div",
        { class: "callout warn" },
        el("strong", {}, "Replenishment gap"),
        el("div", { class: "sub", style: "margin-top:3px" }, `${belowNoPr.length} spares are at/below ROP with no active PR.`),
        el(
          "button",
          { class: "secondary small", style: "margin-top:8px", onclick: () => setView("replenishment") },
          "Review stock",
        ),
      ),
    );
  }
  const right = panel(sectionHead("Needs a decision", "AT_RISK flags carry a deadline."), el("div", { class: "stack", style: "padding:12px" }, needs));

  root.append(
    el("div", { class: "grid-2 section" }, left, right),
  );

  const stock = panel(
    sectionHead(
      "Stock at a glance",
      "Available is on_hand minus reservations. Holders are the point.",
      [el("button", { class: "ghost small", onclick: () => setView("stock") }, "Open stock")],
    ),
    dataTable(
      ["Spare", "On hand", "Reserved", "Available", "ROP", "Holders", "State"],
      dash.spares.map((spare) => ({
        cells: [
          el("div", {}, el("span", { class: "code" }, spare.id), el("div", { class: "sub" }, spare.description)),
          spare.on_hand,
          spare.reserved,
          el("strong", {}, spare.available),
          spare.reorder_point,
          spare.holders.length
            ? spare.holders.map((holder) => `${holder.wo_code} ×${holder.qty}`).join(", ")
            : "—",
          spare.active_pr
            ? pill("PR " + spare.active_pr.code, "warn")
            : spare.below_rop
              ? pill("Below ROP", "below")
              : pill("OK", "ok"),
        ],
        onclick: () => setView("stock"),
      })),
    ),
  );
  root.append(el("div", { class: "section" }, stock));

  const activity = panel(
    sectionHead("Recent activity", "Every status change is an append-only event."),
    dataTable(
      ["When", "WO", "Event", "Actor", "Reason"],
      dash.activity.slice(0, 12).map((event) => [
        fmtDateTime(event.at),
        el("span", { class: "code" }, event.code),
        `${event.from_status || "created"} → ${event.to_status}`,
        event.actor || "—",
        el("span", { class: "sub" }, event.reason || ""),
      ]),
    ),
  );
  root.append(activity);
}

function assetCard(asset) {
  const down = asset.status === "BREAKDOWN";
  const card = el("button", {
    class: "asset-card" + (down ? " is-down" : ""),
    type: "button",
    onclick: () => {
      if (asset.open_breakdown) openWo(asset.open_breakdown.code);
      else {
        state.woAsset = asset.id;
        setView("work");
      }
    },
  });
  card.append(
    el(
      "div",
      { class: "asset-top" },
      el("div", {}, el("div", { class: "asset-id" }, asset.id), el("div", { class: "asset-name" }, `${asset.name} · ${asset.cell || ""}`)),
      statusPill(down ? "BREAKDOWN" : "RUNNING"),
    ),
    el(
      "div",
      { class: "asset-meta" },
      el("div", {}, el("span", {}, "Criticality "), el("strong", {}, "Tier-" + asset.tier)),
      el("div", {}, el("span", {}, "Next PM "), el("strong", {}, fmtDateTime(asset.pm_due))),
      el(
        "div",
        {},
        el("span", {}, "Kit "),
        el("strong", {}, asset.pm_kit.map((item) => `${item.spare_id} ×${item.qty}`).join(", ") || "—"),
      ),
    ),
  );
  const foot = el("div", { class: "asset-foot" });
  if (asset.pm_overdue) foot.append(pill("PM overdue", "warn"));
  if (asset.open_breakdown) foot.append(pill(asset.open_breakdown.code, "risk"));
  if (!foot.childNodes.length) foot.append(pill("Running", "ok"));
  card.append(foot);
  return card;
}

/* ------------------------------------------------------------------ stock */

function renderStock(root) {
  const dash = state.dashboard;
  const below = dash.spares.filter((spare) => spare.below_rop);
  const activePrs = dash.spares.filter((spare) => spare.active_pr);
  const actions = [];
  if (state.me.role === "STORE" || state.me.role === "MANAGER") {
    actions.push(el("button", { class: "secondary", onclick: runReplenishment }, "Run replenishment check"));
  }
  root.append(pageHead("Stock", "A reservation is a promise. The ledger records every movement.", actions));
  root.append(
    el(
      "div",
      { class: "summary" },
      stat("Spares tracked", String(dash.spares.length), "one crib", ""),
      stat("At/below ROP", String(below.length), below.map((s) => s.id).join(" · ") || "none", below.length ? "warn" : "good"),
      stat("Active PRs", String(activePrs.length), activePrs.map((s) => s.active_pr.code).join(" · ") || "none", activePrs.length ? "" : "good"),
      stat("Free units", String(dash.spares.reduce((sum, s) => sum + Number(s.available), 0)), "across all spares", ""),
    ),
  );

  root.append(
    panel(
      sectionHead("Spares", "Click Ledger for the append-only movement history."),
      dataTable(
        ["Spare", "On hand", "Reserved", "Available", "ROP", "Unit cost", "Holders", "Requisition", ""],
        dash.spares.map((spare) => [
          el("div", {}, el("span", { class: "code" }, spare.id), el("div", { class: "sub" }, spare.description)),
          spare.on_hand,
          spare.reserved,
          el("strong", {}, spare.available),
          spare.reorder_point,
          fmtMoney(spare.unit_price_paise),
          spare.holders.length
            ? spare.holders.map((holder) => `${holder.wo_code} ×${holder.qty}${holder.at_risk ? " (AT RISK)" : ""}`).join(", ")
            : "—",
          spare.active_pr
            ? el("div", {}, pill(spare.active_pr.code, "warn"), el("div", { class: "sub" }, `${spare.active_pr.received_qty}/${spare.active_pr.qty} received`))
            : "—",
          el("button", { class: "secondary small", onclick: () => openMovements(spare.id) }, "Ledger"),
        ]),
      ),
    ),
  );
}

async function openMovements(spareId) {
  const wrapper = el("div", {}, el("h3", {}, "Movement ledger"), el("p", { class: "muted" }, spareId), empty("Loading…"));
  openModal(wrapper);
  try {
    const data = await api(`/api/spares/${encodeURIComponent(spareId)}/movements`);
    clear(wrapper);
    wrapper.append(
      el("h3", {}, "Movement ledger"),
      el("p", { class: "muted" }, `${spareId} · ${data.movements.length} movements`),
      data.movements.length
        ? dataTable(
            ["When", "Kind", "Qty", "On hand", "Reserved", "WO", "PR", "Actor", "Note"],
            data.movements.map((move) => [
              fmtDateTime(move.at),
              el("span", { class: "code" }, move.kind),
              move.qty,
              move.on_hand_after,
              move.reserved_after,
              move.wo_code || "—",
              move.pr_code || "—",
              move.actor || "—",
              el("span", { class: "sub" }, move.note || ""),
            ]),
          )
        : empty("No movements recorded."),
    );
  } catch (error) {
    clear(wrapper);
    wrapper.append(el("h3", {}, "Movement ledger"), el("p", { class: "error" }, error.message));
  }
}

/* ------------------------------------------------------------------ work orders */

function renderWorkOrders(root) {
  const dash = state.dashboard;
  let rows = dash.work_orders;
  if (state.woStatus === "OPEN") rows = rows.filter((wo) => OPEN_STATUSES.includes(wo.status));
  else if (state.woStatus !== "ALL") rows = rows.filter((wo) => wo.status === state.woStatus);
  if (state.woType !== "ALL") rows = rows.filter((wo) => wo.type === state.woType);
  if (state.woAsset !== "ALL") rows = rows.filter((wo) => wo.asset_id === state.woAsset);

  const actions = [];
  if (state.me.role === "TECH" || state.me.role === "MANAGER") {
    actions.push(el("button", { class: "primary", onclick: reportBreakdown }, "Report breakdown"));
  }
  root.append(pageHead("Work orders", "Status is a projection of the last append-only event.", actions));

  const filters = el(
    "div",
    { class: "panel pad row", style: "margin-bottom:12px" },
    field(
      "Status",
      selectEl(
        [
          { value: "OPEN", label: "Open (all)" },
          { value: "ALL", label: "All" },
          ...["OPEN", "IN_PROGRESS", "WAITING_FOR_PARTS", "RESOLVED", "CLOSED", "CANCELLED"].map((s) => ({ value: s, label: optionLabel(s) })),
        ],
        state.woStatus,
        (value) => { state.woStatus = value; render(); },
      ),
    ),
    field(
      "Type",
      selectEl(
        [{ value: "ALL", label: "All" }, { value: "BREAKDOWN", label: "Breakdown" }, { value: "PM", label: "PM" }],
        state.woType,
        (value) => { state.woType = value; render(); },
      ),
    ),
    field(
      "Asset",
      selectEl(
        [{ value: "ALL", label: "All" }, ...dash.assets.map((asset) => ({ value: asset.id, label: asset.id }))],
        state.woAsset,
        (value) => { state.woAsset = value; render(); },
      ),
    ),
  );
  root.append(filters);

  root.append(
    panel(
      rows.length
        ? dataTable(
            ["WO", "Asset", "Type", "Status", "Reported / due", "Age", "Risk", "Description"],
            rows.map((wo) => ({
              cells: [
                el("span", { class: "code" }, wo.code),
                wo.asset_id,
                tag(wo.type),
                statusPill(wo.status),
                wo.type === "PM" && wo.pm_due ? fmtDateTime(wo.pm_due) : fmtDateTime(wo.reported_at),
                fmtDur(wo.age_hours),
                wo.at_risk_reason ? pill("AT RISK", "risk") : wo.pm_overdue ? pill("OVERDUE", "warn") : "—",
                el("span", { class: "sub" }, wo.description || ""),
              ],
              onclick: () => openWo(wo.code),
            })),
          )
        : empty("No work orders match these filters."),
    ),
  );
}

async function openWo(code) {
  try {
    const data = await api(`/api/work-orders/${encodeURIComponent(code)}`);
    state.currentWo = code;
    openModal(renderWoDetail(data));
  } catch (error) {
    toast(error.message, "bad");
  }
}

async function reloadWo(code) {
  if (state.currentWo !== code) return;
  const data = await api(`/api/work-orders/${encodeURIComponent(code)}`);
  const body = $("#modal-body");
  clear(body);
  body.append(renderWoDetail(data));
}

function renderWoDetail(data) {
  const wo = data.wo;
  const wrapper = el("div");
  wrapper.append(
    el(
      "div",
      { class: "row", style: "justify-content:space-between" },
      el("div", {}, el("h3", {}, `${wo.code} · ${wo.asset_id}`), el("p", { class: "muted" }, `${wo.asset_name} · ${optionLabel(wo.type)}`)),
      statusPill(wo.status),
    ),
  );
  if (wo.description) wrapper.append(el("p", { class: "callout", style: "margin-top:10px" }, wo.description));

  const meta = el(
    "div",
    { class: "meta" },
    metaItem("Reported", fmtDateTime(wo.reported_at)),
    metaItem("Started", fmtDateTime(wo.started_at)),
    metaItem("Resolved", fmtDateTime(wo.resolved_at)),
    metaItem("Closed", fmtDateTime(wo.closed_at)),
    metaItem(wo.type === "PM" ? "PM due" : "Open age", wo.type === "PM" ? fmtDateTime(wo.pm_due) : fmtDur(wo.age_hours)),
    metaItem("Decision deadline", fmtDateTime(wo.decide_by)),
  );
  wrapper.append(meta);

  if (wo.at_risk_reason) {
    wrapper.append(
      el(
        "div",
        { class: "callout bad" },
        el("strong", {}, "PM AT_RISK"),
        el("div", {}, wo.at_risk_reason),
        el("div", { class: "sub" }, `Decide by ${fmtDateTime(wo.decide_by)}`),
      ),
    );
  }
  if (wo.data_gap_reason) {
    wrapper.append(
      el(
        "div",
        { class: "callout warn", style: "margin-top:8px" },
        el("strong", {}, "Data gap"),
        el("div", {}, `${wo.data_gap_reason}. The WAITING_FOR_PARTS start time is unknown, so wait duration is censored, not zero.`),
      ),
    );
  }

  const actions = el("div", { class: "row", style: "margin:14px 0" });
  const status = wo.status;
  if (status === "OPEN") actions.append(actionButton(wo.code, "start", "Start work", "primary"));
  if (status === "IN_PROGRESS") {
    actions.append(actionButton(wo.code, "wait", "Waiting for parts", "secondary"));
    actions.append(actionButton(wo.code, "resolve", "Resolve", "primary"));
  }
  if (status === "WAITING_FOR_PARTS") {
    actions.append(actionButton(wo.code, "resume", "Resume work", "secondary"));
    actions.append(actionButton(wo.code, "resolve", "Resolve", "primary"));
  }
  if (status === "RESOLVED") actions.append(actionButton(wo.code, "close", "Close WO", "secondary"));
  if (wo.type === "PM" && !["RESOLVED", "CLOSED", "CANCELLED"].includes(status) && state.me.role === "MANAGER") {
    actions.append(el("button", { class: "secondary", onclick: () => reschedulePm(wo) }, "Reschedule PM"));
  }
  if (actions.childNodes.length) wrapper.append(actions);

  if (["OPEN", "IN_PROGRESS", "WAITING_FOR_PARTS"].includes(status)) {
    wrapper.append(issueForm(wo));
  }
  if (state.pendingProposal && state.pendingProposal.code === wo.code) {
    wrapper.append(renderProposal(state.pendingProposal));
  }

  wrapper.append(el("h4", {}, "Event history"));
  if (data.events.length) {
    const timeline = el("div", { class: "timeline" });
    for (const event of data.events) {
      timeline.append(
        el(
          "div",
          { class: "timeline-item" },
          el("div", { class: "when" }, event.at ? fmtDateTime(event.at) : "time unknown"),
          el(
            "div",
            {},
            `${event.from_status || "created"} → `,
            el("strong", {}, event.to_status),
            event.data_gap_reason ? " " : null,
            event.data_gap_reason ? tag("censored") : null,
          ),
          el("div", { class: "sub" }, `${event.actor || "system"}${event.reason ? " · " + event.reason : ""}`),
        ),
      );
    }
    wrapper.append(timeline);
  } else {
    wrapper.append(empty("No events."));
  }

  wrapper.append(el("h4", {}, "Reservations"));
  wrapper.append(
    data.reservations.length
      ? dataTable(
          ["Spare", "Qty", "Priority", "Status", "Created", "Closed"],
          data.reservations.map((res) => [
            el("span", { class: "code" }, res.spare_id),
            res.qty,
            tag(res.priority),
            pill(res.status, res.status === "ACTIVE" ? "ok" : ""),
            fmtDateTime(res.created_at),
            fmtDateTime(res.closed_at),
          ]),
        )
      : empty("No reservations for this work order."),
  );

  if (data.preemptions.length) {
    wrapper.append(el("h4", {}, "Preemptions"));
    wrapper.append(
      dataTable(
        ["Spare", "Qty", "Donor", "Requester", "At", "Reason"],
        data.preemptions.map((item) => [
          el("span", { class: "code" }, item.spare_id),
          item.qty,
          item.donor_wo_code,
          item.requester_wo_code,
          fmtDateTime(item.at),
          el("span", { class: "sub" }, item.reason),
        ]),
      ),
    );
  }

  if (data.requisitions.length) {
    wrapper.append(el("h4", {}, "Requisitions"));
    wrapper.append(
      dataTable(
        ["PR", "Spare", "Qty", "Received", "Status", "Expedite", "Allocated first to"],
        data.requisitions.map((pr) => [
          el("span", { class: "code" }, pr.code),
          pr.spare_id,
          pr.qty,
          pr.received_qty,
          pill(pr.status, pr.status === "ACTIVE" ? "warn" : ""),
          pr.expedite ? "Yes" : "No",
          pr.donor_wo_code || "—",
        ]),
      ),
    );
  }
  return wrapper;
}

function metaItem(label, value) {
  return el("div", {}, el("span", {}, label), value);
}

function actionButton(code, action, label, cls) {
  return el(
    "button",
    { class: cls, onclick: () => transitionWo(code, action) },
    label,
  );
}

async function transitionWo(code, action) {
  try {
    await api(`/api/work-orders/${encodeURIComponent(code)}/${action}`, { method: "POST", body: {} });
    toast(`${code}: ${action} recorded`, "good");
    await refresh();
    await reloadWo(code);
  } catch (error) {
    toast(error.message, "bad");
  }
}

function issueForm(wo) {
  const select = selectEl(
    state.dashboard.spares.map((spare) => ({
      value: spare.id,
      label: `${spare.id} — free ${spare.available}, reserved ${spare.reserved}`,
    })),
    wo.type === "BREAKDOWN" ? "SP-BRG-6205" : null,
    () => {},
  );
  const qty = el("input", { type: "number", min: "1", value: "1", style: "width:80px" });
  const form = el(
    "form",
    { class: "form-row", style: "margin-top:14px" },
    field("Spare", select),
    field("Qty", qty),
    el("button", { class: "primary", type: "submit" }, wo.type === "PM" ? "Issue kit" : "Issue part"),
  );
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const quantity = Number(qty.value);
    if (!Number.isInteger(quantity) || quantity < 1) {
      toast("Quantity must be a positive integer", "bad");
      return;
    }
    issuePart(wo.code, select.value, quantity, false);
  });
  return form;
}

function renderProposal(pending) {
  const proposal = pending.proposal;
  const donor = proposal.donor;
  const box = el("div", { class: "proposal" });
  box.append(el("h4", {}, "Emergency preemption required"));
  box.append(
    el(
      "p",
      {},
      `Free stock cannot cover this issue. ${pending.remaining} unit(s) must be transferred from a PM reservation.`,
    ),
  );
  if (!donor) {
    box.append(
      el(
        "div",
        { class: "callout bad" },
        "No eligible PM donor. Options: wait for a requisition, or manager-approved reschedule of a PM.",
      ),
    );
    const candidates = proposal.candidates || [];
    if (candidates.length) {
      box.append(
        dataTable(
          ["PM", "Asset", "Due", "Slack", "Reason"],
          candidates.map((candidate) => [
            candidate.wo_code,
            candidate.asset_id,
            fmtDateTime(candidate.pm_due),
            fmtDur(candidate.slack_hours),
            candidate.requires_approval ? "Cross-tier: needs manager" : "Eligible",
          ]),
        ),
      );
    }
    return box;
  }
  box.append(
    el(
      "div",
      { class: "donor" },
      el("div", { class: "row" }, pill("PROPOSED DONOR", "risk"), el("span", { class: "code" }, donor.wo_code), el("span", { class: "sub" }, `${donor.asset_name} · Tier-${donor.asset_tier}`)),
      el("div", { class: "sub", style: "margin-top:5px" }, `PM due ${fmtDateTime(donor.pm_due)} · runway ${fmtDur(donor.slack_hours)}`),
      el("div", { class: "reason", style: "margin-top:6px" }, donor.reason || ""),
    ),
  );
  box.append(
    dataTable(
      ["Candidate", "Asset", "PM due", "Runway", "Kit after", "Eligible"],
      (proposal.candidates || []).map((candidate) => [
        el("span", { class: "code" }, candidate.wo_code),
        candidate.asset_id,
        fmtDateTime(candidate.pm_due),
        fmtDur(candidate.slack_hours),
        candidate.keeps_kit ? "complete" : "short",
        candidate.requires_approval ? "manager only" : "yes",
      ]),
    ),
  );
  const controlled = donor.requires_approval && state.me.role !== "MANAGER";
  const confirm = el(
    "button",
    {
      class: "danger",
      disabled: controlled,
      onclick: () => issuePart(pending.code, pending.spareId, pending.qty, true),
    },
    `Preempt ${donor.wo_code} and issue`,
  );
  const cancel = el(
    "button",
    {
      class: "secondary",
      onclick: () => {
        state.pendingProposal = null;
        reloadWo(pending.code);
      },
    },
    "Cancel",
  );
  box.append(el("div", { class: "row", style: "margin-top:10px" }, confirm, cancel));
  if (controlled) {
    box.append(el("p", { class: "sub" }, "Cross-tier preemption requires a manager."));
  }
  return box;
}

async function issuePart(code, spareId, qty, acceptPreempt) {
  try {
    const result = await api(`/api/work-orders/${encodeURIComponent(code)}/issue`, {
      method: "POST",
      body: { spare_id: spareId, qty, accept_preempt: acceptPreempt },
    });
    state.pendingProposal = null;
    if (result.preemption) {
      toast(
        `Preempted ${result.preemption.donor_wo_code}; ${result.pr ? "expedite " + result.pr.code : "replacement queued"}`,
        "good",
      );
    } else {
      toast(`Issued ${qty} × ${spareId} to ${code}`, "good");
    }
    await refresh();
    await reloadWo(code);
  } catch (error) {
    if (error.code === "PREEMPTION_REQUIRED") {
      state.pendingProposal = {
        code,
        spareId,
        qty,
        remaining: error.details.remaining,
        free_qty: error.details.free_qty,
        proposal: error.details.proposal,
      };
      await reloadWo(code);
      toast("Choose a donor before the issue can proceed", "bad");
    } else {
      toast(error.message, "bad");
    }
  }
}

/* ------------------------------------------------------------------ report / reschedule */

function reportBreakdown() {
  const assets = state.dashboard.assets;
  const select = selectEl(
    assets.map((asset) => ({
      value: asset.id,
      label: `${asset.id} — ${asset.name}${asset.open_breakdown ? " (already down)" : ""}`,
    })),
    assets.find((asset) => !asset.open_breakdown)?.id,
    () => {},
  );
  const description = el("textarea", { placeholder: "What failed? Keep it short." });
  const error = el("p", { class: "form-error" });
  const form = el(
    "form",
    { class: "stack" },
    el("h3", {}, "Report a breakdown"),
    field("Asset", select),
    field("Description", description),
    error,
    el("div", { class: "row" }, el("button", { class: "primary", type: "submit" }, "Create breakdown WO")),
  );
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    error.textContent = "";
    const submit = form.querySelector("button[type=submit]");
    submit.disabled = true;
    try {
      const data = await api("/api/work-orders", {
        method: "POST",
        body: { asset_id: select.value, description: description.value.trim() },
      });
      toast(`${data.work_order.code} created`, "good");
      await refresh();
      closeModal();
      await openWo(data.work_order.code);
    } catch (failure) {
      error.textContent = failure.message;
    } finally {
      submit.disabled = false;
    }
  });
  openModal(form);
}

function toLocalInput(iso) {
  const date = new Date(iso);
  const pad = (value) => String(value).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

function reschedulePm(wo) {
  const input = el("input", { type: "datetime-local", value: toLocalInput(wo.pm_due) });
  const error = el("p", { class: "form-error" });
  const form = el(
    "form",
    { class: "stack" },
    el("h3", {}, `Reschedule ${wo.code}`),
    el("p", { class: "muted" }, "A reschedule is the legal exit from AT_RISK. It is recorded in the event log."),
    field("New PM due (local time)", input),
    error,
    el("div", { class: "row" }, el("button", { class: "primary", type: "submit" }, "Reschedule")),
  );
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    error.textContent = "";
    const date = new Date(input.value);
    if (Number.isNaN(date.getTime())) {
      error.textContent = "Choose a valid date.";
      return;
    }
    try {
      await api(`/api/work-orders/${encodeURIComponent(wo.code)}/reschedule`, {
        method: "POST",
        body: { due_at: date.toISOString() },
      });
      toast(`${wo.code} rescheduled`, "good");
      await refresh();
      closeModal();
      await openWo(wo.code);
    } catch (failure) {
      error.textContent = failure.message;
    }
  });
  openModal(form);
}

/* ------------------------------------------------------------------ replenishment */

async function runReplenishment() {
  try {
    const result = await api("/api/replenishment/check", { method: "POST", body: {} });
    const created = result.created || [];
    toast(
      created.length
        ? `Created ${created.map((pr) => pr.code).join(", ")}`
        : "No new requisitions — active PRs or cooldown held the line",
      created.length ? "good" : "",
    );
    await refresh();
  } catch (error) {
    toast(error.message, "bad");
  }
}

async function renderReplenishment(root) {
  const dash = state.dashboard;
  const actions = [];
  if (state.me.role === "STORE" || state.me.role === "MANAGER") {
    actions.push(el("button", { class: "primary", onclick: runReplenishment }, "Run replenishment check"));
  }
  root.append(pageHead("Replenishment", "One ACTIVE PR per spare, enforced by a partial unique index.", actions));
  const below = dash.replenishment.below_rop_without_pr;
  root.append(
    el(
      "div",
      { class: "summary" },
      stat("Below ROP, no PR", String(below.length), below.join(" · ") || "none", below.length ? "warn" : "good"),
      stat("Active PRs", String(dash.spares.filter((s) => s.active_pr).length), "one per spare maximum", ""),
      stat("Trigger basis", "Free stock", "available ≤ reorder point", ""),
      stat("Order quantity", "ROP − free + 1", "lands strictly above ROP", ""),
    ),
  );
  if (below.length) {
    root.append(
      el(
        "div",
        { class: "callout warn", style: "margin-bottom:12px" },
        el("strong", {}, "The trigger has work to do"),
        el("div", {}, `${below.join(", ")} are at/below ROP on free stock with no ACTIVE requisition.`),
      ),
    );
  }

  const holder = el("div", {}, empty("Loading requisitions…"));
  root.append(holder);
  try {
    const data = await api("/api/requisitions");
    clear(holder);
    if (!data.requisitions.length) {
      holder.append(
        panel(empty("No requisitions yet. Run the check to create one for each low-stock spare.")),
      );
      return;
    }
    holder.append(
      panel(
        sectionHead("Requisitions", "Active PRs stay open through partial receipts; full receipt closes and re-arms the index."),
        dataTable(
          ["PR", "Spare", "Ordered", "Received", "Remaining", "Status", "Expedite", "Allocated first to", "Created", "Receive"],
          data.requisitions.map((pr) => [
            el("span", { class: "code" }, pr.code),
            el("div", {}, el("span", { class: "code" }, pr.spare_id), el("div", { class: "sub" }, pr.spare_description)),
            pr.qty,
            pr.received_qty,
            pr.remaining_qty,
            pill(pr.status, pr.status === "ACTIVE" ? "warn" : ""),
            pr.expedite ? pill("EXPEDITE", "risk") : "—",
            pr.donor_wo_code || "—",
            fmtDateTime(pr.created_at),
            pr.status === "ACTIVE" && (state.me.role === "STORE" || state.me.role === "MANAGER")
              ? receiveControl(pr)
              : "—",
          ]),
        ),
      ),
    );
  } catch (error) {
    clear(holder);
    holder.append(panel(el("p", { class: "error", style: "padding:14px" }, error.message)));
  }
}

function receiveControl(pr) {
  const input = el("input", { type: "number", min: "1", max: String(pr.remaining_qty), value: String(pr.remaining_qty), style: "width:70px" });
  const button = el("button", { class: "secondary small" }, "Receive");
  button.addEventListener("click", async () => {
    const qty = Number(input.value);
    if (!Number.isInteger(qty) || qty < 1 || qty > pr.remaining_qty) {
      toast(`Receipt must be between 1 and ${pr.remaining_qty}`, "bad");
      return;
    }
    button.disabled = true;
    try {
      const result = await api(`/api/requisitions/${encodeURIComponent(pr.code)}/receive`, {
        method: "POST",
        body: { qty },
      });
      const extra = result.restored_to_donor
        ? `; ${result.restored_to_donor} restored to ${result.donor_wo}`
        : "";
      toast(`${pr.code}: received ${qty}${extra}`, "good");
      await refresh();
    } catch (error) {
      toast(error.message, "bad");
    } finally {
      button.disabled = false;
    }
  });
  return el("div", { class: "inline" }, input, button);
}

/* ------------------------------------------------------------------ metrics */

async function renderMetrics(root) {
  root.append(
    pageHead(
      "Reliability",
      "The definition travels with the number. Missing time is censored, never zero.",
    ),
  );
  const holder = el("div", {}, empty("Computing metrics…"));
  root.append(holder);
  let data;
  try {
    data = await api("/api/metrics");
  } catch (error) {
    clear(holder);
    holder.append(panel(el("p", { class: "error", style: "padding:14px" }, error.message)));
    return;
  }
  clear(holder);
  const provisional = (metric) =>
    metric.provisional ? el("span", { class: "provisional" }, " · provisional (n<5)") : null;
  holder.append(
    el(
      "div",
      { class: "metric-grid" },
      metricCard("MTTR", data.mttr.display, data.mttr, "Breakdowns with resolved_at. Ends at RESOLVED."),
      metricCard("Wrench time", data.wrench.display, data.wrench, "IN_PROGRESS intervals from events."),
      metricCard("Parts wait", data.parts_wait.display, data.parts_wait, "WAITING_FOR_PARTS intervals."),
      metricCard("Response", data.response.display, data.response, "Reported to first IN_PROGRESS."),
    ),
  );

  holder.append(
    el(
      "div",
      { class: "callout info", style: "margin-top:12px" },
      el("strong", {}, "Population"),
      el(
        "div",
        {},
        `Site MTTR uses ${data.mttr.wo_ids.join(" and ")}; n=${data.mttr.n}. `,
        data.mttr.provisional ? "Provisional because n<5. " : "",
        "WO-399 is a planned PM and is excluded. WO-401 is still open and is reported separately as open age.",
      ),
    ),
  );

  holder.append(
    el("div", { class: "section" }, sectionHead("MTBF by asset", "Previous resolved_at → next reported_at. PMs are never in this population.")),
  );
  holder.append(
    panel(
      dataTable(
        ["Asset", "MTBF", "n intervals", "Intervals", "Note"],
        Object.entries(data.mtbf).map(([asset, value]) => [
          el("span", { class: "code" }, asset),
          value.n ? el("strong", {}, value.display) : el("span", { class: "muted" }, "insufficient"),
          value.n,
          value.intervals.length ? value.intervals.map((interval) => `${interval.from}→${interval.to}: ${fmtDur(interval.hours)}`).join(" · ") : "—",
          value.n ? (value.provisional ? "provisional (n<5)" : "") : "needs two breakdowns",
        ]),
      ),
    ),
  );

  holder.append(
    el("div", { class: "section" }, sectionHead("Open / censored", "An unfinished repair is not a fast repair.")),
  );
  holder.append(
    panel(
      data.open.length
        ? dataTable(
            ["WO", "Asset", "Reported", "Open age", "Data gap"],
            data.open.map((item) => [
              el("span", { class: "code" }, item.wo),
              item.asset,
              fmtDateTime(item.reported_at),
              item.display,
              item.censored ? pill("CENSORED", "warn") : "—",
            ]),
          )
        : empty("No open breakdowns."),
    ),
  );

  holder.append(
    el("div", { class: "section" }, sectionHead("Per-work-order detail", "The arithmetic behind the averages.")),
  );
  holder.append(
    panel(
      dataTable(
        ["WO", "Asset", "Status", "MTTR", "Wrench", "Parts wait", "Response", "Open age"],
        data.per_wo.map((item) => [
          el("span", { class: "code" }, item.wo),
          item.asset,
          statusPill(item.status),
          fmtDur(item.mttr_hours),
          fmtDur(item.wrench_hours),
          fmtDur(item.parts_wait_hours),
          fmtDur(item.response_hours),
          fmtDur(item.open_age_hours),
        ]),
      ),
    ),
  );

  holder.append(
    el("div", { class: "section" }, sectionHead("Definitions and wrong answers", "These are the traps the sample invites.")),
    el(
      "div",
      { class: "definitions" },
      el("div", { class: "callout" }, el("strong", {}, "MTTR"), el("div", {}, "resolved_at − reported_at, breakdowns only. RESOLVED means operational; CLOSED is administrative.")),
      el("div", { class: "callout" }, el("strong", {}, "MTBF"), el("div", {}, "previous resolved_at → next reported_at, same asset. One interval is not a trend.")),
      el("div", { class: "callout warn" }, el("strong", {}, "If you include WO-399 (PM)"), el("div", {}, `MTTR becomes ${fmtDur(data.wrong_answers.include_pm_mttr_hours)}. Priya explicitly excluded Planned PMs.`)),
      el("div", { class: "callout warn" }, el("strong", {}, "If you count WO-401 as zero"), el("div", {}, `MTTR becomes ${fmtDur(data.wrong_answers.open_as_zero_mttr_hours)}. The repair is unfinished, not instant.`)),
    ),
  );
}

function metricCard(label, value, metric, note) {
  return el(
    "div",
    { class: "metric" },
    el("label", {}, label),
    el("strong", {}, value),
    el("div", { class: "n" }, `n=${metric.n}` + (metric.provisional ? " · provisional (n<5)" : "")),
    el("div", { class: "note" }, note),
  );
}

/* ------------------------------------------------------------------ alerts */

function renderAlerts(root) {
  const actions = [];
  if (state.notifications.some((item) => !item.read_at)) {
    actions.push(el("button", { class: "secondary", onclick: markAllRead }, "Mark all read"));
  }
  root.append(pageHead("Alerts", "In-app feed backed by the transactional outbox.", actions));
  if (!state.notifications.length) {
    root.append(panel(empty("No alerts.")));
    return;
  }
  const list = el("div", { class: "alert-list" });
  for (const note of state.notifications) {
    const wo = note.wo_id ? woById(note.wo_id) : null;
    const item = el(
      "div",
      { class: "alert-item" + (note.read_at ? "" : " unread") },
      pill(note.severity, "severity-" + note.severity),
      el(
        "div",
        { class: "alert-body" },
        el("strong", {}, note.title),
        el("p", {}, note.body),
        el(
          "div",
          { class: "row", style: "margin-top:6px" },
          wo ? el("button", { class: "ghost small", onclick: () => openWo(wo.code) }, "Open work order") : null,
          !note.read_at
            ? el("button", { class: "ghost small", onclick: () => markRead(note.id) }, "Mark read")
            : tag("read"),
        ),
      ),
      el("div", { class: "alert-time" }, fmtDateTime(note.created_at)),
    );
    list.append(item);
  }
  root.append(list);
}

async function markRead(id) {
  try {
    await api(`/api/notifications/${id}/read`, { method: "POST", body: {} });
    await refresh();
  } catch (error) {
    toast(error.message, "bad");
  }
}

async function markAllRead() {
  try {
    const result = await api("/api/notifications/read-all", { method: "POST", body: {} });
    toast(`Marked ${result.marked} alert(s) read`, "good");
    await refresh();
  } catch (error) {
    toast(error.message, "bad");
  }
}

/* ------------------------------------------------------------------ chrome */

async function advanceClock(minutes) {
  try {
    await api("/api/clock/advance", { method: "POST", body: { minutes } });
    toast(`Scenario clock +${minutes} minutes`, "good");
    await refresh();
  } catch (error) {
    toast(error.message, "bad");
  }
}

function bindChrome() {
  $("#login-form").addEventListener("submit", onLogin);
  $("#logout").addEventListener("click", logout);
  $("#modal-close").addEventListener("click", closeModal);
  $("#modal").addEventListener("click", (event) => {
    if (event.target === $("#modal")) closeModal();
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !$("#modal").classList.contains("hidden")) closeModal();
  });
  $("#advance-1h").addEventListener("click", () => advanceClock(60));
  $("#advance-8h").addEventListener("click", () => advanceClock(480));
}

async function init() {
  bindChrome();
  try {
    const data = await api("/api/me");
    state.me = data.user;
    state.clock = data.clock;
    $("#login").classList.add("hidden");
    $("#app").classList.remove("hidden");
    await refresh();
  } catch (_) {
    showLogin();
  }
}

document.addEventListener("DOMContentLoaded", init);
