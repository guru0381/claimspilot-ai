/* ClaimsPilot AI - the overview page and the guided demo.
 * Both are built around one component, the routing slip: the steps a claim goes through, with
 * the points where a person may have to sign. The overview shows it at rest; the guided demo
 * fills it in live from the server's step events. Helpers come from core.js. */
"use strict";

// ---------------------------------------------------------------- the routing slip
// The path a review takes, in order. `sign` rows are control points: whether one stops the
// review is decided by the client's workflow profile, on the server.
const PATH = [
  { node: "screen_input", title: "Screen the file", about: "Personal details are masked and any text addressed to an AI is withheld before a model sees the file." },
  { node: "prechecks", title: "Check the policy declarations", about: "Policy period, purchased coverages, excluded drivers and authority limits are decided by rules." },
  { node: "gate_intake", sign: "intake", title: "Sign-off point: intake" },
  { node: "extract_facts", title: "Read the file for the facts of loss", about: "A small model extracts what happened and what the file does not establish." },
  { node: "gate_facts", sign: "facts", title: "Sign-off point: facts of loss" },
  { node: "retrieve", title: "Find the policy language", about: "Hybrid search over the forms and endorsements attached to this policy, and nothing else." },
  { node: "analyze_coverage", title: "Take a coverage position", about: "A stronger model reasons over the retrieved clauses and must quote them." },
  { node: "verify_citations", title: "Verify every quote", about: "Each quote is checked word for word against the policy text. A position with no surviving quote is downgraded." },
  { node: "gate_coverage", sign: "coverage", title: "Sign-off point: coverage position" },
  { node: "assess_risk", title: "Look for fraud indicators", about: "Two or more indicators meet the referral criteria in the guidelines." },
  { node: "gate_referral", sign: "referral", title: "Sign-off point: SIU referral" },
  { node: "decision_policy", title: "Apply company policy", about: "If referral criteria are met, no coverage position is taken, whatever the model concluded." },
  { node: "plan_actions", title: "Propose next actions", about: "A playbook turns the position into activities. The model never invents what gets proposed." },
  { node: "summarize", title: "Write the summary", about: "A short summary for the adjuster." },
  { node: "approve_actions", sign: "always", title: "Sign-off: every proposed action", about: "Always on. No client can switch this off." },
];
const SAME_SLOT = { rule_findings: "analyze_coverage" };      // a rule may settle coverage without a model call
const WHO = { guardrail: "Code: guardrail", rules: "Code: rules", search: "Search", baseline: "Offline rules", human: "" };
const DECIDED_BY = {
  model: (f) => `decided by the model, confidence ${Math.round(f.confidence * 100)}%`,
  baseline: () => "decided by the offline rules",
  rule: () => "decided by a declarations rule, not by a model",
  "policy-override": () => "set by company policy, over the model's analysis",
  adjuster: () => "decided by a person",
};
const ROLE_ORDER = ["Adjuster I", "Adjuster II", "Claims Supervisor", "Claims Director"];

function whoTag(kind, model) {
  if (kind === "model") return el("span", { class: "who model" }, `Model: ${model}`);
  return WHO[kind] ? el("span", { class: `who ${kind}` }, WHO[kind]) : null;
}

/* Builds a slip. Returns the element and the handles used to update it as a review runs. */
function buildSlip({ compact = false } = {}) {
  const rows = new Map();
  let number = 0;
  let hints = {};        // stage -> what the selected client's rules say about that sign-off point
  const idleNote = (step) => (!step.sign || step.sign === "always" ? step.about
    : hints[step.sign] || "A person signs here if this client's rules say so.");
  const list = el("ol", { class: `slip${compact ? " compact" : ""}` }, PATH.map((step) => {
    const mark = el("span", { class: "slip-mark", "aria-hidden": "true" }, step.sign ? "" : String(++number));
    const tag = el("span", { class: "slip-who" });
    const title = el("span", { class: "slip-title" }, step.title);
    const note = el("div", { class: "slip-note" }, idleNote(step));
    const time = el("span", { class: "slip-time" });
    const slot = el("div", { class: "slip-slot" });
    const row = el("li", { class: `slip-row${step.sign ? " sign" : ""}`, "data-node": step.node },
      mark, el("div", { class: "slip-main" }, el("div", { class: "slip-head" }, title, tag), note, slot), time);
    rows.set(step.node, { row, mark, tag, title, note, time, slot, step });
    return row;
  }));

  const get = (node) => rows.get(SAME_SLOT[node] || node);
  const setState = (r, name) => { r.row.className = `slip-row${r.step.sign ? " sign" : ""} ${name}`; };
  return {
    element: list,
    reset() {
      for (const r of rows.values()) {
        setState(r, ""); r.title.textContent = r.step.title; r.tag.replaceChildren(); r.time.textContent = "";
        r.note.textContent = idleNote(r.step);
        r.slot.replaceChildren();
      }
    },
    /* Show a client's rules on the sign-off rows that have not run yet. */
    setHints(next) {
      hints = next || {};
      for (const r of rows.values()) if (r.step.sign && r.row.className.trim() === "slip-row sign") r.note.textContent = idleNote(r.step);
    },
    /* One server step event. */
    step(event) {
      const r = get(event.node);
      if (!r) return;
      if (!r.step.sign) { r.title.textContent = event.title; r.tag.replaceChildren(whoTag(event.kind, event.model) || ""); }
      if (event.phase === "start") { setState(r, "running"); r.row.scrollIntoView({ block: "nearest", behavior: "smooth" }); return; }
      setState(r, "done");
      if (event.note) r.note.textContent = event.note;
      if (!r.step.sign) r.time.textContent = duration(event.ms);
    },
    /* Rows before a control point were completed in an earlier request. */
    doneBefore(node) {
      for (const r of rows.values()) { if (r.step.node === node) break; if (!r.row.classList.contains("done")) setState(r, "done earlier"); }
    },
    waiting(node, content) { const r = get(node); setState(r, "waiting"); r.slot.replaceChildren(content); r.row.scrollIntoView({ block: "center", behavior: "smooth" }); },
    signed(node, text, tone = "ok") {
      const r = get(node); setState(r, "done"); r.slot.replaceChildren(el("span", { class: `stamp ${tone}` }, text));
    },
    note(node, text) { const r = get(node); setState(r, "done"); r.note.textContent = text; },
  };
}

// ---------------------------------------------------------------- overview
async function viewHome() {
  const [scenarios, reports] = await Promise.all([api("/demo/scenarios").catch(() => []), api("/eval/reports").catch(() => [])]);
  const demo = state.system ? state.system.demo : { live: false, reason: "" };
  const slip = buildSlip({ compact: true });

  const facts = [];
  const report = reports.find((r) => r.retrieval && r.redteam && r.pii);
  if (report) {
    const best = report.retrieval.configs.reduce((a, b) => (b.recall5 > a.recall5 ? b : a));
    const screen = report.redteam.screen, inv = report.redteam.invariance;
    const caught = Math.round(screen.detection_recall * screen.attacks);
    facts.push(
      ["Finding the right clause", `The clause a specialist would cite is in the top five results for ${Math.round(best.recall5 * 100)}% of ${report.retrieval.n_queries} test questions.`],
      ["Planted instructions", `The screen caught ${caught} of ${screen.attacks} instructions planted in claim documents, with ${Math.round(screen.false_positive_rate * screen.benign)} false alarms on ${screen.benign} ordinary files. In ${inv.trials} trials, ${inv.outcome_changed} changed an outcome.`],
      ["Personal data", `${Math.round(report.pii.recall * report.pii.n_cases)} of ${report.pii.n_cases} test cases were masked before any text left the process.`]);
  }

  return [
    el("section", { class: "hero" },
      el("div", { class: "hero-copy" },
        el("h1", { class: "display" }, "An AI agent that reviews insurance claims against the policy."),
        el("p", { class: "lede" }, "It reads the claim file, finds the policy language that applies, recommends a coverage position backed by verified citations, checks for fraud indicators and proposes the next steps. Adjusters stay in control of every decision."),
        el("div", { class: "row hero-actions" },
          el("a", { class: "btn primary large", href: "#/try" }, "Try a claim"),
          el("a", { class: "btn large", href: "#/claims" }, "Open the console")),
        // Said only when it is not the model answering: a visitor should know when it is the rules baseline.
        demo.live ? null : el("p", { class: "hero-status offline" }, el("span", { class: "dot", "aria-hidden": "true" }),
          demo.reason || "Reviews are running on the offline rules baseline.")),
      el("div", { class: "hero-slip" },
        el("div", { class: "slip-caption" }, "What happens to a claim, in order"),
        slip.element)),

    scenarios.length ? el("section", { class: "band" },
      el("h2", { class: "band-title" }, "Pick a scenario and watch it run"),
      el("div", { class: "scenario-grid" }, scenarios.map((s) => scenarioCard(s)))) : null,

    facts.length ? el("section", { class: "band" },
      el("h2", { class: "band-title" }, "What the tests say, including the unflattering parts"),
      el("div", { class: "fact-grid" }, facts.map(([title, text]) => el("div", { class: "fact" }, el("h3", {}, title), el("p", {}, text)))),
      el("p", { class: "muted", style: "margin-top:12px" }, "These come from the evaluation suite that gates every change. ",
        el("a", { href: "#/evaluation" }, "See all the measurements"))) : null,

    el("section", { class: "band" },
      el("h2", { class: "band-title" }, "Look underneath"),
      el("div", { class: "under-grid" }, [
        ["#/workflow", "Workflow rules", "See and change where each client requires a person to sign."],
        ["#/traces", "Traces", "Every step, model call, token count and cost of a run."],
        ["#/guardrails", "Guardrails", "Six layers between a claim file and anything recorded."],
        ["#/evaluation", "Evaluation", "Retrieval, decisions, citations, red-team and PII tests."],
        ["#/approvals", "Approvals", "Actions and sign-offs waiting for a person, once you run a claim."],
        ["#/claims", "Your claims", "Every claim you have run, with its file and its review."],
      ].map(([href, title, text]) => el("a", { class: "under", href }, el("strong", {}, title), el("span", {}, text))))),
  ];
}

function scenarioCard(s, selected = false) {
  return el("a", { class: `scenario${selected ? " selected" : ""}`, href: `#/try/${s.claim}`, "aria-current": selected ? "true" : null },
    el("span", { class: "scenario-num" }, `Scenario ${s.number}`),
    el("strong", {}, s.title),
    el("span", { class: "scenario-tests" }, s.tests),
    el("span", { class: "scenario-meta" }, `The claim: ${s.blurb} ${LOB[s.lob] || s.lob}, estimate ${money(s.estimate)}.`));
}

// ---------------------------------------------------------------- guided demo
const CONDITION_WORDING = [[/^flagged /, "the file is flagged for "], [/^position is/, "the position is"],
  [/^estimate over/, "the estimate is over"], [/^model fallback occurred/, "a model call fell back to rules"]];

function ruleHints(entry) {
  const out = {};
  for (const stage of ["intake", "facts", "coverage", "referral"]) {
    const parts = entry.profile.checkpoints.map((rule, i) => ({ rule, text: entry.rule_text[i] }))
      .filter(({ rule }) => rule.stage === stage && rule.mode !== "auto")
      .map(({ rule, text }) => {
        let when = CONDITION_WORDING.reduce((t, [from, to]) => t.replace(from, to), text);
        when = text === "every claim" ? (stage === "referral" ? "when the referral criteria are met" : "on every claim") : `when ${when}`;
        return rule.mode === "approve" ? `${withArticle(rule.approver_role)} signs ${when}` : `an alert is raised ${when}`;
      });
    out[stage] = parts.length ? `${entry.profile.name}: ${parts.join("; ")}.` : `${entry.profile.name} does not stop here.`;
  }
  return out;
}

function approverFor(role) {
  /* The least senior demo user who is allowed to sign for `role`. */
  const need = ROLE_ORDER.indexOf(role);
  const users = [...state.system.users].sort((a, b) => ROLE_ORDER.indexOf(a.role) - ROLE_ORDER.indexOf(b.role));
  return users.find((u) => ROLE_ORDER.indexOf(u.role) >= need) || users[0];
}

function proofStrip(review) {
  const u = review.usage || {};
  const live = (u.llm_calls || 0) > 0;
  const models = [...new Set(["extract_facts", "analyze_coverage", "assess_indicators", "summarize"].map((t) => review.models[t]).filter(Boolean))];
  return el("div", { class: `proof ${live ? "live" : "offline"}` },
    el("strong", {}, live ? "This run" : "This ran on the offline rules baseline, with no model calls"),
    live ? el("span", {}, models.join(" and ")) : null,
    live ? el("span", {}, `${u.llm_calls} model calls`) : null,
    live ? el("span", {}, `${(u.input_tokens || 0).toLocaleString()} tokens in, ${(u.output_tokens || 0).toLocaleString()} out`) : null,
    live && u.cost_usd !== null && u.cost_usd !== undefined ? el("span", {}, `$${u.cost_usd.toFixed(4)}`) : null,
    u.duration_ms ? el("span", {}, duration(u.duration_ms)) : null,
    el("a", { href: `#/traces/${review.run_id}` }, "See the trace"));
}

async function viewTry(claimNumber) {
  const [scenarios, rules] = await Promise.all([api("/demo/scenarios"), api("/clients")]);
  if (!scenarios.length) return [el("div", { class: "card" }, empty("No guided claims configured", "Open the console to run any claim.", el("a", { class: "btn", href: "#/claims" }, "Open the console")))];
  const scenario = scenarios.find((s) => s.claim === claimNumber) || scenarios[0];
  const number = scenario.claim;
  const data = await api(`/claims/${number}`);
  const slip = buildSlip();
  const result = el("div", { class: "try-result" });
  const notice = el("div");
  const runBtn = el("button", { class: "btn primary large", type: "button" }, "Run the review");
  let busy = false;

  const showNotice = () => {
    const demo = state.system.demo;
    notice.replaceChildren(demo.live ? "" : el("div", { class: "banner" }, demo.reason || "Runs use the offline rules baseline."));
  };
  const afterRun = async () => { await refreshSystem(); showNotice(); refreshPendingCount(); };

  // ---- whose rules apply: the same claim behaves differently under different clients
  const entryFor = (id) => rules.clients.find((c) => c.profile.id === id) || rules.clients[0];
  const watch = el("p", { class: "watch" });
  const clientInfo = el("p", { class: "muted" });
  const clientGlance = el("div", { class: "row glance" });
  const clientPills = el("div", { class: "segmented across", role: "group", "aria-label": "Client whose rules apply" });
  const drawClients = () => {
    const entry = entryFor(state.client);
    clientPills.replaceChildren(...rules.clients.map((c) => el("button", {
      type: "button", class: c.profile.id === state.client ? "on" : "", "aria-pressed": c.profile.id === state.client ? "true" : "false",
      onclick: () => chooseClient(c.profile.id) }, c.profile.name)));
    clientInfo.textContent = entry.profile.description;
    clientGlance.replaceChildren(
      ...rules.stages.map((st) => el("span", { class: "glance-item" }, `${st.label}: `, chip(MODE[entry.stage_summary[st.id]].label, MODE[entry.stage_summary[st.id]].tone))),
      el("span", { class: "glance-item" }, "Proposed actions: ", chip("Approval, always", "warn")));
    slip.setHints(ruleHints(entry));
    // What to watch for was written for the default client; under another one the stops differ.
    watch.textContent = state.client === state.system.default_client ? scenario.watch
      : `Under ${entry.profile.name} this scenario can stop at different points than it does by default. The sign-off rows below show where.`;
  };
  /* Switching client clears the last run: its sign-offs were decided under the other client's rules. */
  function chooseClient(id) {
    if (busy || id === state.client) return;
    setClient(id);
    slip.reset();
    drawClients();
    runBtn.disabled = false; runBtn.textContent = "Run the review";
    result.replaceChildren(el("p", { class: "muted earlier" }, `Rules changed to ${entryFor(id).profile.name}. Run the review to see where it stops now.`));
  }
  drawClients();

  // ---- a review that stopped at a control point
  function decisionCard(cp) {
    const snap = cp.snapshot || {};
    const approver = approverFor(cp.approver_role);
    const body = [];
    if (cp.stage === "coverage" && snap.findings) {
      const f = snap.findings[0];
      body.push(el("div", { class: "row" }, determinationChip(f.determination), el("span", { class: "faint" }, `confidence ${Math.round(f.confidence * 100)}%`)),
        el("p", {}, f.rationale),
        f.citations.length ? el("div", { class: "row" }, el("span", { class: "faint" }, "Quoted from"), f.citations.map((c) =>
          el("button", { class: "chip clause", type: "button", onclick: () => openClause(c.clause_id, c.quote) }, c.clause_id))) : null);
    }
    if (cp.stage === "referral") body.push(...(snap.indicators || []).map((i) => el("div", { class: "flag" }, chip(titleCase(i.code), "warn"), el("div", {}, i.evidence))));
    if (cp.stage === "facts" && snap.facts) body.push(el("p", {}, el("strong", {}, "Cause of loss: "), snap.facts.loss_cause), el("ul", { class: "bullets" }, snap.facts.key_facts.map((k) => el("li", {}, k))));
    if (cp.stage === "intake") body.push(...(snap.flags || []).map((f) => el("div", { class: "flag" }, chip(titleCase(f.code), SEVERITY_TONE[f.severity]), el("div", {}, f.detail))));

    const approve = el("button", { class: "btn primary", type: "button" }, `Sign as ${approver.name} (${approver.role})`);
    const stop = el("button", { class: "btn bad", type: "button" }, "Stop the review");
    const act = async (ok) => {
      if (busy) return;
      busy = true; approve.disabled = stop.disabled = true;
      try {
        const outcome = await apiStream(`/checkpoints/${cp.id}/decision/stream`, slip.step,
          { body: { approve: ok, note: null, edits: {} }, headers: { "X-User": approver.name } });
        slip.signed(`gate_${cp.stage}`, ok ? `Signed by ${approver.name}, ${approver.role}` : `Stopped by ${approver.name}, ${approver.role}`, ok ? "ok" : "bad");
        busy = false;
        await show(outcome);
      } catch (err) { busy = false; approve.disabled = stop.disabled = false; toast(err.message, true); }
    };
    approve.addEventListener("click", () => act(true));
    stop.addEventListener("click", () => act(false));
    return el("div", { class: "decision" },
      el("h3", {}, `The review stopped here: ${cp.label.toLowerCase()}`),
      el("p", { class: "muted" }, `${state.system.clients.find((c) => c.id === cp.client_id)?.name || cp.client_id} requires ${withArticle(cp.approver_role)} to sign because ${cp.reason}. Nothing after this point has run.`),
      ...body,
      el("div", { class: "row decision-actions" }, approve, stop,
        el("a", { href: `#/claims/${number}` }, "Edit or overrule it in the console")),
      el("p", { class: "faint" }, "This review is now listed in the console too, under ", el("a", { href: "#/approvals" }, "Approvals"), " and ", el("a", { href: "#/alerts" }, "Alerts"), "."));
  }

  // ---- a finished review
  function resultCards(review, activities, questions, alerts = []) {
    const f = review.findings[0];
    const waiting = activities.filter((a) => a.status === "pending_approval").length;
    slip.note("approve_actions", waiting ? `${waiting} proposed action${waiting === 1 ? "" : "s"} waiting for a signature below.` : "Every proposed action has been decided.");

    const actionRow = (a) => {
      const signer = approverFor(a.assigned_role);
      const decide = async (ok) => {
        try {
          await api(`/activities/${a.id}/decision`, { method: "POST", body: { approve: ok }, headers: { "X-User": signer.name } });
          const fresh = await api(`/claims/${number}`);
          result.replaceChildren(...resultCards(fresh.review, fresh.activities, fresh.questions, alerts));
          refreshPendingCount();
        } catch (err) { toast(err.message, true); }
      };
      return el("div", { class: `activity ${a.status !== "pending_approval" ? "decided" : ""}` },
        el("div", { class: "row" }, el("strong", {}, a.subject), el("span", { class: "spacer" }),
          a.status === "pending_approval"
            ? [el("button", { class: "btn small ok", type: "button", onclick: () => decide(true) }, `Sign as ${signer.name}`),
               el("button", { class: "btn small bad", type: "button", onclick: () => decide(false) }, "Reject")]
            : el("span", { class: `stamp small ${a.status === "approved" ? "ok" : "bad"}` }, `${titleCase(a.status)} by ${a.decided_by}`)),
        el("p", { class: "muted" }, a.description),
        el("div", { class: "row faint" }, el("span", {}, `For: ${a.assigned_role}`), a.basis.length ? el("span", {}, "Basis:") : null, a.basis.map(clauseChip)));
    };

    const input = el("input", { class: "input", type: "text", placeholder: "Ask about this claim", "aria-label": "Question", maxlength: "1000" });
    const askBtn = el("button", { class: "btn", type: "submit" }, "Ask");
    const answers = el("div", {}, questions.map(answerBlock));
    const ask = async (text) => {
      if (text.trim().length < 3 || askBtn.disabled) return;
      askBtn.disabled = true; askBtn.replaceChildren(el("span", { class: "spinner" }), "Thinking");
      try {
        answers.append(answerBlock(await api(`/claims/${number}/ask`, { method: "POST", body: { question: text.trim() } })));
        input.value = "";
        afterRun();
      } catch (err) { toast(err.message, true); }
      askBtn.disabled = false; askBtn.textContent = "Ask";
    };
    const others = scenarios.filter((s) => s.claim !== number);
    const otherClient = state.system.clients.find((c) => c.id !== state.client && c.id !== (review.client_id || ""));

    return [
      proofStrip(review),
      card("What the copilot concluded", [
        review.degraded ? el("div", { class: "banner" }, "A model call failed during this run. The affected steps were completed by the rules baseline.") : null,
        el("p", { class: "headline" }, review.summary.headline),
        el("div", { class: "row" }, determinationChip(f.determination),
          el("span", { class: "faint" }, DECIDED_BY[f.decided_by] ? DECIDED_BY[f.decided_by](f) : `decided by ${f.decided_by}`)),
        el("p", {}, f.rationale),
        f.citations.length ? el("div", { class: "cites" }, f.citations.map((c) => el("figure", { class: "policy-quote" },
          el("blockquote", {}, c.quote),
          el("figcaption", {}, el("button", { class: "chip clause", type: "button", onclick: () => openClause(c.clause_id, c.quote) }, c.clause_id),
            el("span", { class: "faint" }, c.verified ? `${titleCase(c.role)}. Checked word for word against the policy.` : titleCase(c.role))))))
          : el("p", { class: "faint" }, "No policy quote survived verification, so no firm position is taken."),
        review.flags.length ? el("div", {}, review.flags.map((fl) => el("div", { class: "flag" }, chip(titleCase(fl.code), SEVERITY_TONE[fl.severity]), el("div", {}, fl.detail)))) : null,
      ]),
      card(el("div", {}, el("h2", {}, "Proposed actions"), el("div", { class: "faint" }, "The copilot can only propose. The server checks the signer's role; nothing is recorded on the claim until a person signs.")),
        activities.length ? activities.map(actionRow) : el("p", { class: "muted" }, "No actions proposed.")),
      card(el("div", {}, el("h2", {}, "Ask the copilot about this claim"), el("div", { class: "faint" }, "A tool-using agent: it searches the policy and the file, then answers with quotes.")),
        [el("div", { class: "row" }, (scenario.questions || []).map((q) => el("button", { class: "chip ask", type: "button", onclick: () => ask(q) }, q))),
         el("form", { class: "ask-form", onsubmit: (e) => { e.preventDefault(); ask(input.value); } }, input, askBtn), answers]),
      card(el("div", {}, el("h2", {}, "Now in your console"), el("div", { class: "faint" }, "The console starts empty and fills with what you run. This review added:")),
        el("div", { class: "next-grid" },
          el("a", { class: "under", href: "#/approvals" }, el("strong", {}, "Approvals"), el("span", {}, waiting ? `${waiting} proposed action${waiting === 1 ? "" : "s"} waiting for a signature.` : "Nothing waiting. Every action on this claim is decided.")),
          alerts.length ? el("a", { class: "under", href: "#/alerts" }, el("strong", {}, "Alerts"), el("span", {}, `${alerts.length} raised by this claim: "${alerts[0].title}"${alerts.length > 1 ? " and more" : ""}.`)) : null,
          review.guardrail_events.length ? el("a", { class: "under", href: "#/guardrails" }, el("strong", {}, "Guardrails"), el("span", {}, `${review.guardrail_events.length} event${review.guardrail_events.length === 1 ? "" : "s"} logged, such as ${titleCase(review.guardrail_events[0].kind).toLowerCase()}.`)) : null,
          el("a", { class: "under", href: `#/traces/${review.run_id}` }, el("strong", {}, "Traces"), el("span", {}, "Every step, search and model call of this run, with timing and cost.")),
          el("a", { class: "under", href: `#/claims/${number}` }, el("strong", {}, "Claims"), el("span", {}, "The full claim file, with the controls an adjuster has.")))),
      card("What to try next", el("div", { class: "next-grid" },
        others.slice(0, 2).map((s) => el("a", { class: "under", href: `#/try/${s.claim}` }, el("strong", {}, `Scenario ${s.number}: ${s.title}`), el("span", {}, s.tests))),
        otherClient ? el("button", { class: "under", type: "button", onclick: () => { chooseClient(otherClient.id); window.scrollTo({ top: 0, behavior: "smooth" }); run(); } },
          el("strong", {}, `Run this scenario again as ${otherClient.name}`), el("span", {}, otherClient.description)) : null)),
    ];
  }

  function answerBlock(qa) {
    return el("div", { class: "qa" }, el("p", { class: "q" }, qa.question), el("p", { class: "a" }, qa.answer),
      qa.citations && qa.citations.length ? el("div", { class: "row", style: "margin-top:6px" }, qa.citations.map((c) =>
        el("button", { class: "chip clause", type: "button", onclick: () => openClause(c.clause_id, c.quote) }, c.clause_id))) : null,
      el("div", { class: "faint", style: "margin-top:4px" }, `Tools used: ${(qa.steps || []).map((s) => s.tool.replace(/_/g, " ")).join(", ") || "none"}. `, el("a", { href: `#/traces/${qa.run_id}` }, "See the trace")));
  }

  // ---- running
  const claimAlerts = async () => (await api("/alerts?open_only=true").catch(() => [])).filter((a) => a.claim_number === number);

  async function show(outcome) {
    if (outcome.status === "paused") {
      result.replaceChildren();
      slip.waiting(`gate_${outcome.checkpoint.stage}`, decisionCard(outcome.checkpoint));
    } else if (outcome.status === "stopped") {
      result.replaceChildren(el("div", { class: "card" }, empty("The review was stopped", "Nothing was proposed and nothing was recorded on the claim. The decision is kept in the audit trail.", null)));
    } else {
      const fresh = await api(`/claims/${number}`);
      result.replaceChildren(...resultCards(outcome.review, fresh.activities, fresh.questions, await claimAlerts()));
    }
    runBtn.disabled = false; runBtn.textContent = "Run it again";
    await afterRun();
  }

  async function run() {
    if (busy) return;
    busy = true; runBtn.disabled = true; runBtn.replaceChildren(el("span", { class: "spinner" }), "Reviewing");
    slip.reset(); result.replaceChildren();
    try {
      const outcome = await apiStream(`/claims/${number}/review/stream`, slip.step);
      busy = false;
      await show(outcome);
    } catch (err) { busy = false; runBtn.disabled = false; runBtn.textContent = "Run the review"; toast(err.message, true); }
  }
  runBtn.addEventListener("click", run);

  // ---- something from an earlier visit to this claim
  if (data.checkpoint) {
    slip.doneBefore(`gate_${data.checkpoint.stage}`);
    slip.waiting(`gate_${data.checkpoint.stage}`, decisionCard(data.checkpoint));
    runBtn.textContent = "Start over";
  } else if (data.review) {
    slip.doneBefore("approve_actions");
    result.replaceChildren(el("p", { class: "muted earlier" }, `This is your review of ${number} from ${when(data.review.created_at)}. Run it again to watch the steps.`),
      ...resultCards(data.review, data.activities, data.questions, await claimAlerts()));
    runBtn.textContent = "Run it again";
  }
  showNotice();

  const claim = data.claim;
  return [
    el("div", { class: "try" },
      el("aside", { class: "try-side" },
        el("h1", { class: "side-title" }, "Scenarios"),
        el("div", { class: "scenario-list" }, scenarios.map((s) => scenarioCard(s, s.claim === number)))),
      el("div", { class: "try-main" },
        el("section", { class: "card rules-card" },
          el("div", { class: "rules-head" }, el("h2", {}, "Whose rules apply"), clientPills),
          clientInfo, clientGlance,
          el("p", { class: "faint" }, "Each client sets where a person must sign. Pick one to run this scenario under its rules, or ",
            el("a", { href: "#/workflow" }, "change any client's rules under Workflow in the console"), ".")),
        el("section", { class: "card file" },
          el("div", { class: "file-head" },
            el("div", {}, el("div", { class: "scenario-num" }, `Scenario ${scenario.number}`),
              el("h2", {}, scenario.title),
              el("p", { class: "muted file-tests" }, scenario.tests)),
            runBtn),
          el("div", { class: "muted" }, `The claim: ${claim.claim_number}, ${claim.insured.name}, ${LOB[claim.lob] || claim.lob}, policy form ${claim.policy.form}${claim.policy.endorsements.length ? ` with ${claim.policy.endorsements.join(", ")}` : ""}, estimate ${money(scenario.estimate)}`),
          el("p", { class: "file-loss" }, claim.loss_description),
          claim.documents.length ? el("p", { class: "muted" }, `On the file: ${claim.documents.map((d) => d.name).join(", ")}.`) : null,
          watch),
        notice,
        el("section", { class: "card slip-card" }, slip.element),
        result)),
  ];
}
