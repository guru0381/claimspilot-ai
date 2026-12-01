/* ClaimsPilot AI - routing and start-up. */
"use strict";

// Three sections: the overview, the guided demo, and the console with its own tabs.
const CONSOLE = { claims: (arg) => (arg ? viewClaim(arg) : viewClaims()), approvals: viewApprovals, alerts: viewAlerts, workflow: viewWorkflow, traces: viewTraces, evaluation: viewEvaluation, guardrails: viewGuardrails };

async function route() {
  const [, name = "", arg] = location.hash.split("/");
  const section = name === "" ? "home" : name === "try" ? "try" : CONSOLE[name] ? "console" : "home";
  document.querySelectorAll("#nav a").forEach((a) => a.classList.toggle("active", a.dataset.section === section));
  document.querySelectorAll("#tabs .tab").forEach((t) => t.classList.toggle("active", t.dataset.view === name));
  $("#subbar").hidden = section !== "console";
  document.body.dataset.section = section;
  const root = $("#view");
  try {
    const view = section === "home" ? viewHome() : section === "try" ? viewTry(arg) : CONSOLE[name](arg);
    root.replaceChildren(...(await view).filter(Boolean));
  } catch (err) {
    root.replaceChildren(el("div", { class: "card" }, empty("Could not load this page", err.message, el("a", { class: "btn", href: "#/" }, "Back to the overview"))));
  }
  window.scrollTo(0, 0);
}

async function refreshPendingCount() {
  try {
    const [acts, cps, alerts] = await Promise.all([api("/activities?status=pending_approval"), api("/checkpoints?status=waiting"), api("/alerts?open_only=true")]);
    const n = acts.length + cps.length;
    const badge = $("#pending-count");
    badge.textContent = n;
    badge.hidden = n === 0;
    $("#alert-count").textContent = alerts.length;
    $("#alert-count").hidden = alerts.length === 0;
    $("#console-count").textContent = n + alerts.length;      // what is waiting for a person in the console
    $("#console-count").hidden = n + alerts.length === 0;
  } catch (_) { /* badge is cosmetic */ }
}

function setClient(id) {
  state.client = id;
  localStorage.setItem("cp-client", id);
  $("#client-select").value = id;
}

/* The header says something only when a run would not reach a model, so nobody mistakes the
 * rules baseline for the model. */
function drawMode() {
  const { demo, provider, models } = state.system;
  const chipNode = $("#mode-chip");
  chipNode.className = "mode offline";
  chipNode.textContent = demo.live ? "" : "Offline baseline";
  chipNode.title = demo.live ? "" : (demo.reason || "No model is being called.");
  $("#system-chip").textContent = demo.live ? `${provider}, ${[...new Set(Object.values(models))].length} models routed by task` : "offline rules baseline";
}

async function refreshSystem() {
  try { state.system = await api("/system"); drawMode(); } catch (_) { /* keep the last known status */ }
}

function drawFooter() {
  const { links, demo, storage_durable: durable } = state.system;
  const parts = [];
  if (links.author_name) parts.push(el("span", {}, "Built by ", links.author_url ? el("a", { href: links.author_url, target: "_blank", rel: "noopener" }, links.author_name) : links.author_name));
  if (links.repo_url) parts.push(el("a", { href: links.repo_url, target: "_blank", rel: "noopener" }, "Source code"));
  parts.push(el("span", {}, "All claims, people and policies here are synthetic."));
  if (demo.enabled) {
    parts.push(el("span", {}, "What you run is visible only to you and is deleted after a week."),
      el("button", { class: "link", type: "button", onclick: async () => {
        try { await api("/demo/reset", { method: "POST" }); toast("Your sandbox is empty again"); refreshPendingCount(); route(); } catch (err) { toast(err.message, true); }
      } }, "Reset my sandbox"));
    if (!durable) parts.push(el("span", { class: "warn-text" }, "No database is connected, so a paused review may not resume."));
  }
  $("#footer-links").replaceChildren(...parts);
}

async function init() {
  $("#tabs").addEventListener("click", (e) => { const t = e.target.closest(".tab"); if (t) location.hash = `#/${t.dataset.view}`; });
  try {
    state.system = await api("/system");
    drawMode();
    drawFooter();
    const select = $("#user-select");
    select.replaceChildren(...state.system.users.map((u) => el("option", { value: u.name }, `${u.name} (${u.role})`)));
    if (!state.system.users.some((u) => u.name === state.user)) state.user = state.system.users[0].name;
    select.value = state.user;
    select.addEventListener("change", () => { state.user = select.value; localStorage.setItem("cp-user", state.user); toast(`Signed in as ${state.user}`); });
    const clients = $("#client-select");
    clients.replaceChildren(...state.system.clients.map((c) => el("option", { value: c.id }, `Client: ${c.name}`)));
    if (!state.system.clients.some((c) => c.id === state.client)) state.client = state.system.default_client;
    clients.value = state.client;
    clients.addEventListener("change", () => { setClient(clients.value); toast(`Reviews now run under ${clients.selectedOptions[0].textContent.replace("Client: ", "")}'s workflow profile`); route(); });
  } catch (err) { toast(err.message, true); }
  window.addEventListener("hashchange", route);
  refreshPendingCount();
  route();
}
init();
