/* ClaimsPilot AI - shared helpers.
 * No framework and no build step: the UI is a thin client over the JSON API, split into
 *   core.js     helpers, API client, clause viewer
 *   console.js  the adjuster console (claims, approvals, alerts, workflow, traces, evaluation, guardrails)
 *   guide.js    the overview page and the guided demo
 *   main.js     routing and start-up
 * All text from the API is inserted with textContent, never innerHTML, because claim
 * documents are untrusted input. */
"use strict";

// ---------------------------------------------------------------- helpers
const $ = (sel) => document.querySelector(sel);

function el(tag, attrs, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key === "style") node.style.cssText = value;
    else node.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child.nodeType ? child : document.createTextNode(String(child)));
  }
  return node;
}

const state = { system: null, user: localStorage.getItem("cp-user") || "Priya Nair", client: localStorage.getItem("cp-client") || "" };

function requestInit(options = {}) {
  return {
    ...options,
    headers: { "Content-Type": "application/json", "X-User": state.user, ...(state.client ? { "X-Client": state.client } : {}), ...(options.headers || {}) },
    body: options.body ? JSON.stringify(options.body) : undefined,
  };
}

async function failure(res) {
  let detail = res.statusText;
  try { detail = (await res.json()).detail || detail; } catch (_) { /* not json */ }
  return new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
}

async function api(path, options = {}) {
  const res = await fetch(`/api${path}`, requestInit(options));
  if (!res.ok) throw await failure(res);
  return res.json();
}

/* POST to a streaming endpoint. `onStep` is called for each workflow step as the server reports
 * it; the promise resolves with the final result. */
async function apiStream(path, onStep, options = {}) {
  const res = await fetch(`/api${path}`, requestInit({ method: "POST", ...options }));
  if (!res.ok) throw await failure(res);
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "", result = null;
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let cut;
    while ((cut = buffer.indexOf("\n\n")) >= 0) {
      const line = buffer.slice(0, cut).split("\n").find((l) => l.startsWith("data: "));
      buffer = buffer.slice(cut + 2);
      if (!line) continue;
      const event = JSON.parse(line.slice(6));
      if (event.type === "step") { try { onStep(event); } catch (_) { /* display only */ } }
      else if (event.type === "error") throw new Error(event.detail);
      else result = event;
    }
  }
  if (!result) throw new Error("The review ended without a result. Run it again.");
  return result;
}

let toastTimer;
function toast(message, isError = false) {
  const node = $("#toast");
  node.textContent = message;
  node.className = `toast${isError ? " error" : ""}`;
  node.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { node.hidden = true; }, isError ? 6000 : 2600);
}

const money = (n) => (n === null || n === undefined ? "-" : `$${Number(n).toLocaleString("en-US", { maximumFractionDigits: 0 })}`);
const pct = (n) => (n === null || n === undefined ? "-" : `${(n * 100).toFixed(1)}%`);
const titleCase = (s) => s.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase()).replace(/\b(pii|siu)\b/gi, (m) => m.toUpperCase());
const withArticle = (noun) => `${/^[aeiou]/i.test(noun) ? "an" : "a"} ${noun}`;
const duration = (ms) => (ms >= 1000 ? `${(ms / 1000).toFixed(1)} s` : `${Math.round(ms)} ms`);
const when = (iso) => (iso ? new Date(iso).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : "");

// The copilot never "denies": wording matches what an adjuster may actually do with the result.
const DETERMINATION = {
  covered: { label: "Coverage appears to apply", tone: "ok" },
  not_covered: { label: "Potential coverage issue", tone: "bad" },
  investigate: { label: "Needs investigation", tone: "warn" },
};
const SEVERITY_TONE = { critical: "bad", warning: "warn", info: "info" };
const LOB = { personal_auto: "Personal auto", homeowners: "Homeowners" };
const STAGE_NAME = { intake: "Intake screening", facts: "Facts of loss", coverage: "Coverage position", referral: "SIU referral" };
const MODE = { auto: { label: "Automatic", tone: "" }, notify: { label: "Alert", tone: "info" }, approve: { label: "Approval", tone: "warn" } };
const DECISION = { notified: "alert raised", approved: "approved", approved_with_changes: "approved with changes" };

function chip(text, tone) { return el("span", { class: `chip ${tone || ""}` }, text); }
function determinationChip(value) {
  const d = DETERMINATION[value];
  return d ? chip(d.label, d.tone) : chip("Not reviewed");
}
function clauseChip(id) {
  return el("button", { class: "chip clause", type: "button", onclick: (e) => { e.stopPropagation(); openClause(id); } }, id);
}
function card(title, body, actions) {
  return el("section", { class: "card" },
    title ? el("div", { class: "card-head" }, typeof title === "string" ? el("h2", {}, title) : title, actions) : null,
    el("div", { class: "card-body" }, body));
}
function empty(title, text, action) {
  return el("div", { class: "empty" }, el("h3", {}, title), el("p", {}, text), action ? el("p", { style: "margin-top:12px" }, action) : null);
}
function pageHead(title, text, actions) {
  return el("div", { class: "page-head" }, el("div", {}, el("h1", {}, title), text ? el("p", {}, text) : null), actions);
}

// ---------------------------------------------------------------- modal
function openModal(...content) {
  $("#modal-body").replaceChildren(...content);
  $("#modal").hidden = false;
  $("#modal-close").focus();
}
function closeModal() { $("#modal").hidden = true; }
$("#modal-close").addEventListener("click", closeModal);
$("#modal").addEventListener("click", (e) => { if (e.target.id === "modal") closeModal(); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeModal(); });

function highlight(text, quote) {
  if (!quote) return [text];
  const norm = (s) => s.toLowerCase().replace(/\s+/g, " ");
  const idx = norm(text).indexOf(norm(quote).replace(/[. ]+$/, ""));
  if (idx < 0) return [text];
  const end = Math.min(text.length, idx + quote.replace(/[. ]+$/, "").length);
  return [text.slice(0, idx), el("mark", {}, text.slice(idx, end)), text.slice(end)];
}

async function openClause(id, quote) {
  try {
    const c = await api(`/clauses/${encodeURIComponent(id)}`);
    openModal(
      el("div", { class: "row" }, el("span", { class: "chip clause" }, c.id), chip(titleCase(c.type)), el("span", { class: "muted" }, `${c.form} ${c.form_title}`)),
      el("h2", { id: "modal-title", style: "font-size:17px" }, c.title),
      el("p", { class: "clause-text" }, highlight(c.text, quote)),
      c.coverage.length ? el("p", { class: "muted" }, `Applies to coverage: ${c.coverage.join(", ")}`) : null,
      c.modifies.length ? el("p", { class: "muted" }, "Modifies: ", c.modifies.map((m) => clauseChip(m))) : null,
      quote ? el("p", { class: "faint" }, "Highlighted text is the passage the copilot quoted. It was checked word for word against this clause.") : null,
    );
  } catch (err) { toast(err.message, true); }
}

