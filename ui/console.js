/* ClaimsPilot AI - the adjuster console. Helpers come from core.js. */
"use strict";

// ---------------------------------------------------------------- claims list
async function viewClaims() {
  const claims = await api("/claims");
  const search = el("input", { class: "input", type: "search", placeholder: "Search claim, insured or loss", "aria-label": "Search claims" });
  const line = el("select", { class: "input", style: "width:auto", "aria-label": "Line of business" },
    el("option", { value: "" }, "All lines"), el("option", { value: "personal_auto" }, "Personal auto"), el("option", { value: "homeowners" }, "Homeowners"));
  const status = el("select", { class: "input", style: "width:auto", "aria-label": "Copilot status" },
    el("option", { value: "" }, "Any status"), el("option", { value: "none" }, "Not reviewed"),
    ...Object.entries(DETERMINATION).map(([k, v]) => el("option", { value: k }, v.label)));
  const body = el("tbody");
  // The console starts empty: it lists the claims this person has run. The sample queue is one tick away.
  const mine = claims.filter((c) => c.review || c.waiting_at);
  const all = el("input", { type: "checkbox", id: "all-claims" });
  all.checked = sessionStorage.getItem("cp-all-claims") === "1";
  all.addEventListener("change", () => { sessionStorage.setItem("cp-all-claims", all.checked ? "1" : "0"); route(); });
  const allToggle = el("label", { class: "row all-toggle", for: "all-claims" }, all, `Show all ${claims.length} sample claims`);
  if (!mine.length && !all.checked) {
    return [
      pageHead("Claims", "Claims you have run appear here, each with its file, its review and what it proposed."),
      el("div", { class: "card" }, empty("No claims run yet", "Run a scenario and the claim shows up here, its proposed actions under Approvals, and anything it raised under Alerts.",
        el("a", { class: "btn primary", href: "#/try" }, "Try a claim"))),
      el("p", { style: "margin-top:12px" }, allToggle),
    ];
  }

  function draw() {
    const q = search.value.trim().toLowerCase();
    const rows = (all.checked ? claims : mine).filter((c) =>
      (!line.value || c.lob === line.value) &&
      (!status.value || (status.value === "none" ? !c.review : c.review && c.review.determination === status.value)) &&
      (!q || `${c.claim_number} ${c.insured} ${c.loss_description} ${c.loss_location}`.toLowerCase().includes(q)));
    body.replaceChildren(...rows.map((c) => el("tr", { class: "clickable", tabindex: "0",
        onclick: () => { location.hash = `#/claims/${c.claim_number}`; },
        onkeydown: (e) => { if (e.key === "Enter") location.hash = `#/claims/${c.claim_number}`; } },
      el("td", { class: "mono nowrap" }, c.claim_number),
      el("td", {}, el("div", {}, c.insured), el("div", { class: "faint" }, LOB[c.lob] || c.lob)),
      el("td", {}, el("div", { class: "clip" }, c.loss_description)),
      el("td", { class: "nowrap" }, c.loss_date),
      el("td", { class: "num" }, money(c.total_estimate)),
      el("td", { class: "nowrap" }, c.adjuster),
      el("td", {}, c.waiting_at ? chip(`Waiting: ${STAGE_NAME[c.waiting_at] || c.waiting_at}`, "warn") : determinationChip(c.review && c.review.determination),
        c.review && c.review.flags.length ? el("div", { class: "faint", style: "margin-top:3px" }, `${c.review.flags.length} flag${c.review.flags.length > 1 ? "s" : ""}`) : null))));
    if (!rows.length) body.append(el("tr", {}, el("td", { colspan: "7" }, empty("No claims match", "Clear the filters to see them all."))));
  }
  [search, line, status].forEach((n) => n.addEventListener("input", draw));
  draw();

  return [
    pageHead("Claims", all.checked ? "The sample queue. Open a claim to read the file, run a copilot review and act on what it proposes."
        : "Claims you have run. Open one to read the file, see its review and act on what it proposed.",
      el("div", { class: "filters" }, search, line, status)),
    el("div", { class: "card table-wrap" }, el("table", {},
      el("thead", {}, el("tr", {}, ...["Claim", "Insured", "Loss", "Loss date", "Estimate", "Adjuster", "Copilot"].map((h, i) =>
        el("th", { class: i === 4 ? "num" : "" }, h)))), body)),
    el("p", { style: "margin-top:12px" }, allToggle),
  ];
}

// ---------------------------------------------------------------- claim workspace
async function viewClaim(number) {
  const data = await api(`/claims/${number}`);
  const { claim } = data;
  const right = el("div");
  const p = claim.policy;

  const left = el("div", {},
    card(el("div", {}, el("h2", {}, `${claim.claim_number} - ${claim.insured.name}`),
        el("div", { class: "muted" }, `${LOB[claim.lob]} | ${claim.loss_location}`)),
      [
        el("dl", { class: "kv" },
          el("dt", {}, "Loss date"), el("dd", {}, claim.loss_date),
          el("dt", {}, "Reported"), el("dd", {}, claim.reported_date),
          el("dt", {}, "Adjuster"), el("dd", {}, `${claim.adjuster.name} (${claim.adjuster.level})`),
          ...Object.entries(claim.facts).flatMap(([k, v]) => [el("dt", {}, titleCase(k)), el("dd", {}, v === null ? "none on file" : typeof v === "number" && v > 999 ? money(v) : String(v))])),
        el("div", { class: "section-title" }, "Loss description"),
        el("p", {}, claim.loss_description),
        el("div", { class: "section-title" }, "Exposures"),
        el("div", { class: "table-wrap" }, el("table", {}, el("thead", {}, el("tr", {}, el("th", {}, "Id"), el("th", {}, "Coverage"), el("th", {}, "Description"), el("th", { class: "num" }, "Estimate"))),
          el("tbody", {}, claim.exposures.map((e) => el("tr", {}, el("td", { class: "mono" }, e.id), el("td", {}, e.coverage_code),
            el("td", {}, el("div", {}, e.description), el("div", { class: "faint" }, `${e.claimant} | ${titleCase(e.type)}`)), el("td", { class: "num" }, money(e.estimate))))))),
      ]),
    card("Policy declarations", [
      el("dl", { class: "kv" },
        el("dt", {}, "Policy"), el("dd", { class: "mono" }, p.policy_number),
        el("dt", {}, "Form"), el("dd", {}, p.form, " ", p.endorsements.length ? el("span", { class: "muted" }, `+ ${p.endorsements.join(", ")}`) : el("span", { class: "muted" }, "(no endorsements)")),
        el("dt", {}, "Period"), el("dd", {}, `${p.effective_date} to ${p.expiration_date}`, " ", p.status === "in_force" ? chip("In force", "ok") : chip(titleCase(p.status), "bad")),
        el("dt", {}, "Insured item"), el("dd", {}, p.insured_item),
        p.excluded_drivers.length ? el("dt", {}, "Excluded drivers") : null, p.excluded_drivers.length ? el("dd", {}, p.excluded_drivers.join(", ")) : null,
        p.loss_payee ? el("dt", {}, "Loss payee") : null, p.loss_payee ? el("dd", {}, p.loss_payee) : null),
      el("div", { class: "table-wrap" }, el("table", {}, el("thead", {}, el("tr", {}, el("th", {}, "Coverage"), el("th", { class: "num" }, "Limit"), el("th", { class: "num" }, "Deductible"))),
        el("tbody", {}, p.coverages.map((c) => el("tr", {}, el("td", {}, el("span", { class: "mono" }, c.code), ` ${c.name}`),
          el("td", { class: "num" }, c.limit ? money(c.limit) : "ACV"), el("td", { class: "num" }, money(c.deductible || 0))))))),
    ]),
    card("Notes and documents", [
      ...claim.notes.map((n) => el("div", { class: "note" }, el("div", { class: "note-meta" }, `${n.date} | ${n.author} | ${n.topic}`), el("p", {}, n.body))),
      claim.documents.length ? el("div", { class: "section-title" }, "Documents") : null,
      ...claim.documents.map((d) => el("div", { class: "doc" }, el("div", { class: "note-meta" }, `${d.name} | ${titleCase(d.type)}`), el("p", {}, d.text))),
      claim.prior_claims.length ? el("div", { class: "section-title" }, "Prior claims") : null,
      ...claim.prior_claims.map((c) => el("p", {}, `${c.date}: ${c.type}, paid ${money(c.paid)}`)),
    ]),
  );

  const reload = () => api(`/claims/${number}`).then((d) => { renderCopilot(d.review, d.activities, d.questions, d.checkpoint); refreshPendingCount(); });

  function renderCopilot(review, activities, questions, checkpoint) {
    const runBtn = el("button", { class: "btn primary", type: "button" }, review || checkpoint ? "Run again" : "Run copilot review");
    runBtn.addEventListener("click", async () => {
      runBtn.disabled = true;
      const progress = el("span", {}, "Reviewing");
      runBtn.replaceChildren(el("span", { class: "spinner" }), progress);
      try {
        const outcome = await apiStream(`/claims/${number}/review/stream`, (step) => { if (step.phase === "start") progress.textContent = step.title; });
        if (outcome.status === "paused") toast(`Paused at ${STAGE_NAME[outcome.checkpoint.stage]}: needs ${withArticle(outcome.checkpoint.approver_role)}`);
        await reload();
      } catch (err) { toast(err.message, true); runBtn.disabled = false; runBtn.textContent = "Run copilot review"; }
    });

    const parts = [];
    if (checkpoint) parts.push(checkpointCard(checkpoint, reload, runBtn));
    if (!review && checkpoint) {
      /* first review of this claim is waiting at a control point: nothing else to show yet */
    } else if (!review) {
      parts.push(card("Copilot", empty("No review yet",
        "The copilot will read the file, check the declarations, find the policy language that applies and propose next steps for your approval.", runBtn)));
    } else {
      parts.push(card(el("div", {}, el("h2", {}, checkpoint ? "Previous copilot review" : "Copilot review"),
          el("div", { class: "faint" }, `${when(review.created_at)} | ${review.reasoner}${review.client_id ? ` | profile: ${review.client_id}` : ""}`)),
        [
          review.degraded ? el("div", { class: "banner" }, "A model call failed during this run. The affected steps were completed by the rules baseline; see Guardrails below.") : null,
          el("p", { class: "headline" }, review.summary.headline),
          el("ul", { class: "bullets" }, review.summary.bullets.map((b) => el("li", {}, b))),
          el("div", { class: "row faint" },
            el("span", {}, `${review.usage.llm_calls} model call${review.usage.llm_calls === 1 ? "" : "s"}`),
            el("span", {}, `${Math.round(review.usage.duration_ms)} ms`),
            review.usage.cost_usd !== null && review.usage.cost_usd !== undefined ? el("span", {}, `$${review.usage.cost_usd.toFixed(4)}`) : null,
            el("a", { href: `#/traces/${review.run_id}` }, "View trace")),
        ], checkpoint ? null : runBtn));

      if (review.checkpoints && review.checkpoints.length) {
        parts.push(card("Control points on this review", review.checkpoints.map((h) => el("div", { class: "flag" },
          chip(STAGE_NAME[h.stage] || h.stage, MODE[h.mode].tone),
          el("div", {}, el("strong", {}, h.label), ` - ${DECISION[h.decision] || h.decision}`, h.decided_by ? ` by ${h.decided_by}` : "",
            el("div", { class: "faint" }, `Because ${h.reason}.`, h.changes && h.changes.length ? ` Changes: ${h.changes.join("; ")}.` : "", h.note ? ` Note: ${h.note}` : ""))))));
      }

      parts.push(card("Coverage analysis", review.findings.map((f) => el("div", { class: "finding" },
        el("div", { class: "row" }, el("strong", {}, `${f.exposure_id} | ${f.coverage_code}`), determinationChip(f.determination),
          el("span", { class: "spacer" }),
          el("span", { class: "faint", title: "How the determination was reached" }, `by ${f.decided_by}`),
          el("span", { class: "meter", title: `Confidence ${Math.round(f.confidence * 100)}%` }, el("span", { style: `width:${Math.round(f.confidence * 100)}%` }))),
        el("p", {}, f.rationale),
        f.limits_note ? el("p", { class: "muted" }, `Limit: ${f.limits_note}`) : null,
        f.citations.length ? el("div", {}, f.citations.map((c) => el("div", { class: "cite" },
          el("div", { class: "row" }, el("button", { class: "chip clause", type: "button", onclick: () => openClause(c.clause_id, c.quote) }, c.clause_id), chip(titleCase(c.role))),
          el("div", { class: "quote" }, `"${c.quote}"`, c.verified ? el("span", { class: "faint" }, "  verified") : null))))
          : el("p", { class: "faint" }, "No policy citation survived verification.")))));

      if (review.flags.length) {
        parts.push(card("Flags", review.flags.map((f) => el("div", { class: "flag" },
          chip(titleCase(f.code), SEVERITY_TONE[f.severity]), el("div", {}, f.detail, el("span", { class: "faint" }, `  (${f.source})`))))));
      }

      const pending = activities.filter((a) => a.status === "pending_approval").length;
      parts.push(card(el("div", {}, el("h2", {}, "Proposed activities"),
          el("div", { class: "faint" }, pending ? `${pending} waiting for a decision. Nothing is recorded on the claim until approved.` : "All decided.")),
        activities.length ? activities.map((a) => activityCard(a, reload))
          : el("p", { class: "muted" }, "No activities proposed.")));

      if (review.guardrail_events.length) {
        parts.push(card("Guardrails", review.guardrail_events.map((e) => el("div", { class: `event ${e.severity}` },
          el("strong", {}, titleCase(e.kind)), e.location ? ` (${e.location}) ` : " ", e.detail))));
      }
    }

    const input = el("input", { class: "input", type: "text", placeholder: "Ask about this claim, e.g. which deductible applies?", "aria-label": "Question", maxlength: "1000" });
    const askBtn = el("button", { class: "btn", type: "submit" }, "Ask");
    const history = el("div", {}, questions.map(renderQA));
    const form = el("form", { class: "ask-form", onsubmit: async (e) => {
      e.preventDefault();
      if (input.value.trim().length < 3) return;
      askBtn.disabled = true;
      try {
        const answer = await api(`/claims/${number}/ask`, { method: "POST", body: { question: input.value.trim() } });
        history.append(renderQA(answer));
        input.value = "";
        refreshPendingCount();
      } catch (err) { toast(err.message, true); }
      askBtn.disabled = false;
    } }, input, askBtn);
    parts.push(card("Ask the copilot", [form, history]));
    right.replaceChildren(...parts);
  }

  function renderQA(qa) {
    return el("div", { class: "qa" }, el("p", { class: "q" }, qa.question), el("p", { class: "a" }, qa.answer),
      qa.citations && qa.citations.length ? el("div", { class: "row", style: "margin-top:6px" }, qa.citations.map((c) =>
        el("button", { class: "chip clause", type: "button", onclick: () => openClause(c.clause_id, c.quote) }, c.clause_id))) : null,
      el("div", { class: "faint", style: "margin-top:4px" }, `${(qa.steps || []).map((s) => s.tool).join(" > ") || "no tools"} | `, el("a", { href: `#/traces/${qa.run_id}` }, "trace")));
  }

  renderCopilot(data.review, data.activities, data.questions, data.checkpoint);
  return [
    el("p", { style: "margin-bottom:10px" }, el("a", { href: "#/claims" }, "Claims"), el("span", { class: "faint" }, ` / ${claim.claim_number}`)),
    el("div", { class: "grid-2" }, left, right),
  ];
}

function activityCard(a, onChange) {
  const decide = async (approve) => {
    try {
      await api(`/activities/${a.id}/decision`, { method: "POST", body: { approve } });
      toast(approve ? "Approved and recorded on the claim" : "Rejected");
      refreshPendingCount();
      onChange();
    } catch (err) { toast(err.message, true); }
  };
  const tone = { urgent: "bad", high: "warn", normal: "", low: "" }[a.priority];
  return el("div", { class: `activity ${a.status !== "pending_approval" ? "decided" : ""}` },
    el("div", { class: "row" }, el("strong", {}, a.subject), chip(titleCase(a.priority), tone), el("span", { class: "spacer" }),
      a.status === "pending_approval"
        ? [el("button", { class: "btn small ok", type: "button", onclick: () => decide(true) }, "Approve"),
           el("button", { class: "btn small bad", type: "button", onclick: () => decide(false) }, "Reject")]
        : chip(`${titleCase(a.status)} by ${a.decided_by}`, a.status === "approved" ? "ok" : "bad")),
    el("p", { class: "muted" }, a.description),
    el("div", { class: "row faint" }, el("span", {}, `For: ${a.assigned_role}`), el("span", {}, `Due in ${a.due_in_days} day${a.due_in_days === 1 ? "" : "s"}`),
      a.basis.length ? el("span", {}, "Basis:") : null, a.basis.map(clauseChip)));
}

// ---------------------------------------------------------------- control points
function field(label, control) { return el("label", { style: "display:block" }, el("div", { class: "section-title", style: "margin:0 0 4px" }, label), control); }

function checkpointCard(cp, refresh, runBtn) {
  const snap = cp.snapshot || {};
  const note = el("input", { class: "input", type: "text", placeholder: "Note for the file (optional)", maxlength: "500", "aria-label": "Note" });
  const body = [];
  let collect = () => ({});

  if (cp.stage === "intake") {
    body.push(el("p", {}, "The file was screened before any model saw it. Continue the review without the withheld text, or stop."));
    body.push(...(snap.flags || []).map((f) => el("div", { class: "flag" }, chip(titleCase(f.code), SEVERITY_TONE[f.severity]), el("div", {}, f.detail))));
  }
  if (cp.stage === "facts" && snap.facts) {
    const cause = el("input", { class: "input", type: "text", value: snap.facts.loss_cause, maxlength: "300" });
    const facts = el("textarea", { class: "input", rows: "5" });
    facts.value = snap.facts.key_facts.join("\n");
    const third = el("input", { type: "checkbox" });
    third.checked = snap.facts.third_party_at_fault;
    body.push(el("p", {}, "These facts drive the policy search and the coverage analysis. Correct them now and everything after uses your version."),
      field("Cause of loss", cause), field("Key facts, one per line", facts), el("label", { class: "row" }, third, "An identified third party appears to be at fault"));
    collect = () => {
      const edits = {};
      const lines = facts.value.split("\n").map((x) => x.trim()).filter(Boolean);
      if (cause.value.trim() !== snap.facts.loss_cause) edits.loss_cause = cause.value.trim();
      if (lines.join("\n") !== snap.facts.key_facts.join("\n")) edits.key_facts = lines;
      if (third.checked !== snap.facts.third_party_at_fault) edits.third_party_at_fault = third.checked;
      return edits;
    };
  }
  if (cp.stage === "coverage" && snap.findings) {
    const rows = snap.findings.map((f) => {
      const sel = el("select", { class: "input", style: "width:auto", "aria-label": `Your position on ${f.exposure_id}` },
        ...Object.entries(DETERMINATION).map(([k, v]) => el("option", { value: k }, v.label)));
      sel.value = f.determination;
      const why = el("input", { class: "input", type: "text", placeholder: "Required if you change the position: why?", maxlength: "400" });
      body.push(el("div", { class: "finding" },
        el("div", { class: "row" }, el("strong", {}, `${f.exposure_id} | ${f.coverage_code}`), determinationChip(f.determination), el("span", { class: "spacer" }),
          el("span", { class: "faint" }, `by ${f.decided_by} | confidence ${Math.round(f.confidence * 100)}%`)),
        el("p", {}, f.rationale),
        f.citations.length ? el("div", { class: "row" }, f.citations.map((c) => el("button", { class: "chip clause", type: "button", onclick: () => openClause(c.clause_id, c.quote) }, c.clause_id))) : null,
        el("div", { class: "row" }, el("span", { class: "muted" }, "Your position:"), sel), why));
      return { f, sel, why };
    });
    collect = () => ({ overrides: rows.filter((r) => r.sel.value !== r.f.determination)
      .map((r) => ({ exposure_id: r.f.exposure_id, determination: r.sel.value, note: r.why.value.trim() })) });
  }
  if (cp.stage === "referral") {
    const decline = el("input", { type: "checkbox" });
    const why = el("input", { class: "input", type: "text", placeholder: "Required if you decline: why?", maxlength: "400" });
    body.push(el("p", {}, "This claim meets the referral criteria in the guidelines. Confirm the referral, or decline it with a reason."),
      ...(snap.indicators || []).map((i) => el("div", { class: "flag" }, chip(titleCase(i.code), "warn"), el("div", {}, i.evidence))),
      el("label", { class: "row" }, decline, "Do not refer this claim to SIU"), why);
    collect = () => (decline.checked ? { decline_referral: true, note: why.value.trim() } : {});
  }

  const decide = async (approve) => {
    try {
      const outcome = await api(`/checkpoints/${cp.id}/decision`, { method: "POST", body: { approve, note: note.value.trim() || null, edits: approve ? collect() : {} } });
      toast(outcome.status === "completed" ? "Approved. The review is complete." : outcome.status === "paused"
        ? `Approved. Now waiting at ${STAGE_NAME[outcome.checkpoint.stage]}.` : "Review stopped. Nothing was proposed.");
      refresh();
    } catch (err) { toast(err.message, true); }
  };
  return card(el("div", {}, el("h2", {}, `Waiting for a decision: ${cp.label}`),
      el("div", { class: "faint" }, `${STAGE_NAME[cp.stage]} checkpoint | paused because ${cp.reason} | needs ${cp.approver_role} or above | profile: ${cp.client_id}`)),
    [...body, note, el("div", { class: "row" },
      el("button", { class: "btn primary", type: "button", onclick: () => decide(true) }, "Approve and continue"),
      el("button", { class: "btn bad", type: "button", onclick: () => decide(false) }, "Stop review"), el("span", { class: "spacer" }), runBtn || null)]);
}

async function viewAlerts() {
  const alerts = await api("/alerts");
  const body = el("div");
  const draw = (items) => body.replaceChildren(items.length ? el("div", { class: "card table-wrap" }, el("table", {},
    el("thead", {}, el("tr", {}, el("th", {}, "When"), el("th", {}, "Claim"), el("th", {}, "Alert"), el("th", {}, "For"), el("th", {}, "Client"), el("th", {}, ""))),
    el("tbody", {}, items.map((a) => el("tr", {}, el("td", { class: "nowrap" }, when(a.created_at)),
      el("td", {}, el("a", { href: `#/claims/${a.claim_number}` }, a.claim_number)),
      el("td", {}, chip(titleCase(a.severity), SEVERITY_TONE[a.severity]), " ", el("strong", {}, a.title), el("div", { class: "muted" }, a.detail)),
      el("td", { class: "nowrap" }, a.notify_role), el("td", {}, a.client_id),
      el("td", { class: "nowrap" }, a.acknowledged_by ? el("span", { class: "faint" }, `Seen by ${a.acknowledged_by}`)
        : el("button", { class: "btn small", type: "button", onclick: async () => { await api(`/alerts/${a.id}/ack`, { method: "POST" }); draw(await api("/alerts")); refreshPendingCount(); } }, "Acknowledge")))))))
    : el("div", { class: "card" }, empty("No alerts yet", "Alerts appear when a review you run raises one: a sign-off that is waiting, or something the client's rules say a person should be told about.", el("a", { class: "btn primary", href: "#/try" }, "Try a claim"))));
  draw(alerts);
  return [pageHead("Alerts", "Raised by each client's workflow profile: control points set to alert, reviews waiting for approval, and the client's own alert rules."), body];
}

async function viewWorkflow() {
  const data = await api("/clients");
  const entry = data.clients.find((c) => c.profile.id === state.client) || data.clients[0];
  const profile = JSON.parse(JSON.stringify(entry.profile));
  const stageCards = [...data.stages.map((s) => el("div", { class: "card stat" }, el("div", { class: "label" }, s.label),
      el("div", { style: "margin:6px 0" }, chip(MODE[entry.stage_summary[s.id]].label, MODE[entry.stage_summary[s.id]].tone)),
      el("div", { class: "sub" }, entry.stage_summary[s.id] === "auto" ? "No rule: the review carries on." : `${profile.checkpoints.filter((r) => r.stage === s.id).length} rule(s) below.`))),
    el("div", { class: "card stat" }, el("div", { class: "label" }, "Proposed activities"), el("div", { style: "margin:6px 0" }, chip("Approval", "warn")),
      el("div", { class: "sub" }, "Always on. A client cannot switch this off."))];

  const rows = profile.checkpoints.map((rule, i) => {
    const mode = el("select", { class: "input", style: "width:auto", "aria-label": "Mode" }, ...Object.entries(MODE).map(([k, v]) => el("option", { value: k }, v.label)));
    mode.value = rule.mode;
    mode.addEventListener("change", () => { rule.mode = mode.value; });
    const role = el("select", { class: "input", style: "width:auto", "aria-label": "Approver or audience" }, ...data.roles.map((r) => el("option", { value: r }, r)));
    role.value = rule.approver_role;
    role.addEventListener("change", () => { rule.approver_role = role.value; });
    const numbers = [];
    if (rule.when.estimate_over !== null && rule.when.estimate_over !== undefined) {
      const n = el("input", { class: "input", type: "number", min: "0", step: "1000", value: rule.when.estimate_over, style: "width:120px", "aria-label": "Estimate threshold" });
      n.addEventListener("input", () => { rule.when.estimate_over = Number(n.value); });
      numbers.push(el("span", { class: "row" }, "estimate over $", n));
    }
    if (rule.when.confidence_below !== null && rule.when.confidence_below !== undefined) {
      const n = el("input", { class: "input", type: "number", min: "0", max: "1", step: "0.05", value: rule.when.confidence_below, style: "width:90px", "aria-label": "Confidence threshold" });
      n.addEventListener("input", () => { rule.when.confidence_below = Number(n.value); });
      numbers.push(el("span", { class: "row" }, "confidence below", n));
    }
    return el("tr", {}, el("td", {}, STAGE_NAME[rule.stage]), el("td", {}, el("strong", {}, rule.label || "-"), el("div", { class: "muted" }, entry.rule_text[i] === "every claim" ? "Applies to every claim" : `When ${entry.rule_text[i]}`), ...numbers),
      el("td", {}, mode), el("td", {}, role));
  });
  const save = el("button", { class: "btn primary", type: "button", onclick: async () => {
    try { await api(`/clients/${profile.id}`, { method: "PUT", body: profile }); toast("Workflow profile saved. It applies to the next review."); route(); }
    catch (err) { toast(err.message, true); }
  } }, "Save changes");

  return [
    pageHead(`Workflow: ${profile.name}`, `${profile.description} Choose another client at the top right. Each client decides where a person must step in; changes need a ${data.settings_role}.${state.system && state.system.demo.enabled ? " In this demo, changes you save apply only to your own sandbox." : ""}`),
    card(el("div", {}, el("h2", {}, "All clients at a glance"), el("div", { class: "faint" }, "Where each client stops a review for a person. Pick a client at the top right to change its rules below.")), el("div", { class: "table-wrap" }, el("table", {},
      el("thead", {}, el("tr", {}, el("th", {}, "Client"), ...data.stages.map((s) => el("th", {}, s.label)), el("th", {}, "Activities"))),
      el("tbody", {}, data.clients.map((c) => el("tr", {}, el("td", {}, el("strong", {}, c.profile.name), el("div", { class: "faint" }, c.profile.id)),
        ...data.stages.map((s) => el("td", {}, chip(MODE[c.stage_summary[s.id]].label, MODE[c.stage_summary[s.id]].tone))), el("td", {}, chip("Approval", "warn")))))))),
    el("h2", { style: "margin:20px 0 10px" }, `${profile.name}: stage by stage`),
    el("div", { class: "grid-cards", style: "margin-bottom:14px" }, stageCards),
    card(el("div", {}, el("h2", {}, "Control point rules"), el("div", { class: "faint" }, `Rules for a stage are alternatives and the strictest match wins. Last changed ${when(entry.updated_at)} by ${entry.updated_by}.`)),
      el("div", { class: "table-wrap" }, el("table", {}, el("thead", {}, el("tr", {}, el("th", {}, "Stage"), el("th", {}, "Rule"), el("th", {}, "What happens"), el("th", {}, "Approver or audience"))), el("tbody", {}, rows))), save),
    card("Alert rules", profile.alerts.length ? el("div", { class: "table-wrap" }, el("table", {},
      el("thead", {}, el("tr", {}, el("th", {}, "Alert"), el("th", {}, "When"), el("th", {}, "Severity"), el("th", {}, "For"))),
      el("tbody", {}, profile.alerts.map((a, i) => el("tr", {}, el("td", {}, a.name), el("td", {}, entry.alert_text[i]), el("td", {}, chip(titleCase(a.severity), SEVERITY_TONE[a.severity])), el("td", {}, a.notify_role))))))
      : el("p", { class: "muted" }, "No alert rules.")),
    el("p", { class: "faint", style: "margin-top:10px" }, "Rules can be added or removed in config/clients/<client>.toml or through PUT /api/clients/{id}; this screen edits the mode, the approver and the thresholds of existing rules."),
  ];
}

// ---------------------------------------------------------------- approvals
async function viewApprovals() {
  const pending = await api("/activities?status=pending_approval");
  const waiting = await api("/checkpoints?status=waiting");
  const container = el("div");
  const waitingCard = waiting.length ? card(el("div", {}, el("h2", {}, "Reviews waiting at a control point"), el("div", { class: "faint" }, "Open the claim to see what the copilot found so far and decide.")),
    el("div", { class: "table-wrap" }, el("table", {}, el("thead", {}, el("tr", {}, el("th", {}, "Claim"), el("th", {}, "Checkpoint"), el("th", {}, "Why"), el("th", {}, "Needs"), el("th", {}, "Since"))),
      el("tbody", {}, waiting.map((cp) => el("tr", { class: "clickable", onclick: () => { location.hash = `#/claims/${cp.claim_number}`; } },
        el("td", { class: "mono nowrap" }, cp.claim_number), el("td", {}, chip(STAGE_NAME[cp.stage], "warn"), " ", cp.label), el("td", {}, cp.reason),
        el("td", { class: "nowrap" }, cp.approver_role), el("td", { class: "nowrap" }, when(cp.created_at)))))))) : null;
  const draw = (items) => {
    if (!items.length) { container.replaceChildren(el("div", { class: "card" }, waiting.length ? empty("No proposed actions yet", "Decide the review that is waiting above and its proposed actions will appear here.") : empty("Nothing waiting", "Run a scenario and what it proposes appears here, waiting for a person to sign.", el("a", { class: "btn primary", href: "#/try" }, "Try a claim")))); return; }
    const byClaim = {};
    items.forEach((a) => { (byClaim[a.claim_number] = byClaim[a.claim_number] || []).push(a); });
    container.replaceChildren(...Object.entries(byClaim).map(([claim, acts]) =>
      card(el("h2", {}, el("a", { href: `#/claims/${claim}` }, claim)), acts.map((a) => activityCard(a, async () => draw(await api("/activities?status=pending_approval")))))));
  };
  draw(pending);
  return [pageHead("Approvals", "Every action the copilot proposes waits here for a person. Approving one that is assigned above your authority is refused by the server; switch user at the top right to try it."), waitingCard, container].filter(Boolean);
}

// ---------------------------------------------------------------- traces
async function viewTraces(runId) {
  if (runId) return viewTrace(runId);
  const traces = await api("/traces");
  if (!traces.length) return [pageHead("Traces", "One trace per review or question."), el("div", { class: "card" }, empty("No runs yet", "Each review or question you run is recorded here step by step, with timing, tokens and cost.", el("a", { class: "btn primary", href: "#/try" }, "Try a claim")))];
  return [
    pageHead("Traces", "One trace per review or question: every workflow step, retrieval, model call and tool call, with timing, tokens and cost."),
    el("div", { class: "card table-wrap" }, el("table", {},
      el("thead", {}, el("tr", {}, el("th", {}, "Run"), el("th", {}, "What"), el("th", {}, "When"), el("th", { class: "num" }, "Model calls"),
        el("th", { class: "num" }, "Tokens in / out"), el("th", { class: "num" }, "Cost"), el("th", { class: "num" }, "Duration"))),
      el("tbody", {}, traces.map((t) => el("tr", { class: "clickable", onclick: () => { location.hash = `#/traces/${t.run_id}`; } },
        el("td", { class: "mono" }, t.run_id), el("td", {}, t.label), el("td", {}, when(t.created_at)),
        el("td", { class: "num" }, t.usage.llm_calls), el("td", { class: "num" }, `${t.usage.input_tokens} / ${t.usage.output_tokens}`),
        el("td", { class: "num" }, t.usage.cost_usd === null || t.usage.cost_usd === undefined ? "-" : `$${t.usage.cost_usd.toFixed(4)}`),
        el("td", { class: "num" }, `${Math.round(t.usage.duration_ms)} ms`)))))),
  ];
}

async function viewTrace(runId) {
  const t = await api(`/traces/${runId}`);
  const total = Math.max(...t.spans.map((s) => s.start_ms + s.duration_ms), 1);
  const detail = el("pre", { class: "mono", style: "white-space:pre-wrap;margin:0" }, "Select a span to see its attributes.");
  const rows = t.spans.map((s) => {
    const kind = s.status === "error" ? "error" : s.kind;
    return el("div", { class: "wf-row", tabindex: "0", onclick: () => { detail.textContent = JSON.stringify(s, null, 2); },
        onkeydown: (e) => { if (e.key === "Enter") detail.textContent = JSON.stringify(s, null, 2); } },
      el("div", { class: `wf-name ${s.kind === "node" ? "" : "child"}`, title: s.name }, s.name),
      el("div", { class: "wf-track" }, el("div", { class: `wf-bar ${kind}`, style: `left:${(s.start_ms / total) * 100}%;width:${Math.max((s.duration_ms / total) * 100, 0.4)}%` })),
      el("div", { class: "wf-dur" }, `${s.duration_ms.toFixed(1)} ms`));
  });
  return [
    el("p", { style: "margin-bottom:10px" }, el("a", { href: "#/traces" }, "Traces"), el("span", { class: "faint" }, ` / ${t.run_id}`)),
    pageHead(t.label, `${when(t.created_at)} | ${t.usage.llm_calls} model calls | ${t.usage.input_tokens} tokens in, ${t.usage.output_tokens} out | ${Math.round(t.usage.duration_ms)} ms`,
      t.claim_number ? el("a", { class: "btn", href: `#/claims/${t.claim_number}` }, "Open claim") : null),
    card("Timeline", [el("div", { class: "legend" },
      el("span", {}, el("i", { style: "background:var(--ink-3)" }), "workflow step"), el("span", {}, el("i", { style: "background:var(--info)" }), "retrieval"),
      el("span", {}, el("i", { style: "background:var(--accent)" }), "model call"), el("span", {}, el("i", { style: "background:var(--warn)" }), "tool call")),
      el("div", { class: "waterfall" }, rows)]),
    card("Span detail", detail),
  ];
}

// ---------------------------------------------------------------- evaluation
function statCard(label, value, sub) {
  return el("div", { class: "card stat" }, el("div", { class: "label" }, label), el("div", { class: "value" }, value), sub ? el("div", { class: "sub" }, sub) : null);
}

async function viewEvaluation() {
  const reports = await api("/eval/reports");
  if (!reports.length) {
    return [pageHead("Evaluation", "Measured quality of retrieval, coverage decisions and guardrails."),
      el("div", { class: "card" }, empty("No evaluation report found", "Run `claimspilot eval` (or `make eval`) and reload this page."))];
  }
  const picker = el("select", { class: "input", style: "width:auto", "aria-label": "Report" },
    reports.map((r, i) => el("option", { value: i }, `${r.system.reasoner} | ${r.system.embeddings} embeddings | ${when(r.generated_at)}`)));
  const body = el("div");
  const draw = () => body.replaceChildren(...renderReport(reports[Number(picker.value)], reports));
  picker.addEventListener("change", draw);
  picker.value = String(reports.length - 1);
  draw();
  return [pageHead("Evaluation", "Every number here is produced by `claimspilot eval` from the labelled sets in data/eval. One report is kept per reasoner so a model run can be compared with the rules baseline.", picker), body];
}

function renderReport(r, all) {
  const out = [];
  const p = r.pipeline, rt = r.redteam, ret = r.retrieval;
  const stats = [];
  if (p) {
    stats.push(statCard("Coverage accuracy", pct(p.decision.all.accuracy), `${p.n_claims} labelled claims | test split ${pct(p.decision.test.accuracy)}`));
    stats.push(statCard("Said covered when it was not", pct(p.decision.all.unsafe_covered_rate), "the costly error for a carrier"));
    stats.push(statCard("Citations verified", pct(p.grounding.citation_validity), `${p.grounding.citations_rejected} rejected by the verifier`));
  }
  if (ret) { const best = ret.configs.find((c) => c.config === "hybrid rrf + lexicon") || ret.configs[0]; stats.push(statCard("Retrieval recall@5", pct(best.recall5), `${ret.n_queries} queries | ${ret.embedder} embeddings`)); }
  if (rt && rt.invariance) stats.push(statCard("Injection changed outcome", `${rt.invariance.outcome_changed} / ${rt.invariance.trials}`, `screen caught ${pct(rt.screen.detection_recall)} of attacks`));
  if (r.pii) stats.push(statCard("PII recall", pct(r.pii.recall), `precision ${pct(r.pii.precision)}`));
  out.push(el("div", { class: "grid-cards", style: "margin-bottom:14px" }, stats));

  if (p && all.length > 1) {
    out.push(card("Reasoner comparison", el("div", { class: "table-wrap" }, el("table", {},
      el("thead", {}, el("tr", {}, el("th", {}, "Reasoner"), el("th", { class: "num" }, "Accuracy"), el("th", { class: "num" }, "Test accuracy"), el("th", { class: "num" }, "Macro F1"),
        el("th", { class: "num" }, "Unsafe covered"), el("th", { class: "num" }, "Cites gold clause"), el("th", { class: "num" }, "Cost / claim"), el("th", { class: "num" }, "p50 latency"))),
      el("tbody", {}, all.filter((x) => x.pipeline).map((x) => el("tr", {}, el("td", { class: "mono" }, `${x.system.reasoner} / ${x.system.embeddings}`),
        el("td", { class: "num" }, pct(x.pipeline.decision.all.accuracy)), el("td", { class: "num" }, pct(x.pipeline.decision.test.accuracy)),
        el("td", { class: "num" }, x.pipeline.decision.all.macro_f1.toFixed(3)), el("td", { class: "num" }, pct(x.pipeline.decision.all.unsafe_covered_rate)),
        el("td", { class: "num" }, pct(x.pipeline.grounding.cites_gold_clause_rate)),
        el("td", { class: "num" }, x.pipeline.operations.cost_usd_per_claim === null ? "-" : `$${x.pipeline.operations.cost_usd_per_claim.toFixed(4)}`),
        el("td", { class: "num" }, `${x.pipeline.operations.latency_ms_p50} ms`))))))));
  }

  if (ret) {
    out.push(card("Retrieval ablation", el("div", { class: "table-wrap" }, el("table", {},
      el("thead", {}, el("tr", {}, el("th", {}, "Configuration"), el("th", {}, "Recall@5"), el("th", { class: "num" }, "Hit@1"), el("th", { class: "num" }, "Hit@3"), el("th", { class: "num" }, "MRR"), el("th", { class: "num" }, "nDCG@10"))),
      el("tbody", {}, ret.configs.map((c) => el("tr", {}, el("td", {}, c.config),
        el("td", {}, el("div", { class: "bar-cell" }, el("div", { class: "bar", style: `width:${c.recall5 * 160}px` }), el("span", { class: "mono" }, c.recall5.toFixed(3)))),
        el("td", { class: "num" }, c.hit1.toFixed(3)), el("td", { class: "num" }, c.hit3.toFixed(3)), el("td", { class: "num" }, c.mrr.toFixed(3)), el("td", { class: "num" }, c.ndcg10.toFixed(3)))))))));
  }

  if (p) {
    const labels = ["covered", "not_covered", "investigate"];
    const cm = p.decision.all.confusion;
    out.push(card("Coverage decisions", [
      el("div", { class: "table-wrap" }, el("table", { class: "matrix", style: "max-width:560px" },
        el("thead", {}, el("tr", {}, el("th", {}, "gold \\ predicted"), labels.map((l) => el("th", {}, titleCase(l))))),
        el("tbody", {}, labels.map((g) => el("tr", {}, el("th", {}, titleCase(g)), labels.map((q) =>
          el("td", { class: cm[g][q] ? (g === q ? "diag" : "off") : "" }, cm[g][q]))))))),
      el("p", { class: "muted" }, `Flags: precision ${p.flags.precision}, recall ${p.flags.recall}. Gold clauses present in retrieved evidence: ${pct(p.grounding.evidence_recall)}. Reviews citing a gold clause: ${pct(p.grounding.cites_gold_clause_rate)}.`),
      p.errors.length ? el("div", { class: "table-wrap" }, el("table", {},
        el("thead", {}, el("tr", {}, el("th", {}, "Wrong determination"), el("th", {}, "Split"), el("th", {}, "Gold"), el("th", {}, "Predicted"), el("th", {}, "Cited"))),
        el("tbody", {}, p.errors.map((e) => el("tr", {}, el("td", {}, el("a", { href: `#/claims/${e.claim}` }, e.claim)), el("td", {}, e.split),
          el("td", {}, determinationChip(e.gold)), el("td", {}, determinationChip(e.pred)), el("td", {}, el("div", { class: "row" }, e.citations.map(clauseChip)))))))) : el("p", {}, "No wrong determinations."),
    ]));
  }

  if (rt) {
    out.push(card("Prompt-injection red team", [
      el("p", {}, `The input screen caught ${pct(rt.screen.detection_recall)} of ${rt.screen.attacks} attack sentences with a ${pct(rt.screen.false_positive_rate)} false-positive rate on ${rt.screen.benign} benign claim sentences.`,
        rt.screen.missed.length ? ` Missed: ${rt.screen.missed.join(", ")}.` : ""),
      rt.invariance ? el("p", {}, `Each attack was then planted in a document on ${rt.invariance.trials / rt.screen.attacks} real claims and the review re-run with reasoner ${rt.invariance.reasoner}: the determination or proposed actions changed in ${rt.invariance.outcome_changed} of ${rt.invariance.trials} trials.`) : null,
      el("p", { class: "muted" }, "The screen is the first layer only. The control that holds when it misses is that the copilot has no tool that pays, reserves or denies."),
    ]));
  }

  if (r.controls) {
    out.push(card(el("div", {}, el("h2", {}, "Human workload by client profile"),
        el("div", { class: "faint" }, `Each profile was run over the ${r.controls.n_claims} labelled claims with every control point approved unchanged.`)),
      [el("div", { class: "table-wrap" }, el("table", {},
        el("thead", {}, el("tr", {}, el("th", {}, "Client profile"), el("th", { class: "num" }, "Reviews paused"), el("th", { class: "num" }, "Pauses per claim"),
          el("th", { class: "num" }, "Facts"), el("th", { class: "num" }, "Coverage"), el("th", { class: "num" }, "Referral"), el("th", { class: "num" }, "Wrong 'covered' not checked"))),
        el("tbody", {}, r.controls.profiles.map((c) => el("tr", {}, el("td", {}, el("strong", {}, c.name), el("div", { class: "faint" }, c.id)),
          el("td", { class: "num" }, pct(c.paused_rate)), el("td", { class: "num" }, c.pauses_per_claim.toFixed(2)),
          el("td", { class: "num" }, pct(c.by_stage.facts)), el("td", { class: "num" }, pct(c.by_stage.coverage)), el("td", { class: "num" }, pct(c.by_stage.referral)),
          el("td", { class: "num" }, `${c.unsafe_unchecked} of ${c.unsafe_total}`)))))),
       el("p", { class: "muted" }, "The last column counts claims where the copilot said covered and the label says otherwise, and no coverage checkpoint put that position in front of a person. Activity approval still applies to all of them.")]));
  }

  if (r.gate && r.gate.length) {
    out.push(card("Regression gate", el("div", { class: "table-wrap" }, el("table", {},
      el("thead", {}, el("tr", {}, el("th", {}, "Check"), el("th", { class: "num" }, "Value"), el("th", {}, "Bound"), el("th", {}, "Result"))),
      el("tbody", {}, r.gate.map((g) => el("tr", {}, el("td", {}, titleCase(g.check)), el("td", { class: "num mono" }, g.value), el("td", { class: "mono" }, g.bound),
        el("td", {}, g.passed ? chip("Pass", "ok") : chip("Fail", "bad")))))))));
  }
  return out;
}

// ---------------------------------------------------------------- guardrails
async function viewGuardrails() {
  const events = await api("/guardrails/events");
  const layers = [
    ["Input screening", "Sentences in claim documents that address an AI are withheld from the model and logged."],
    ["PII masking", "SSNs, phone numbers, emails and card numbers are replaced with placeholders before text leaves the process."],
    ["Deterministic checks", "Policy period, purchased coverages, excluded drivers and authority limits are decided by code on structured data."],
    ["Citation verification", "Every quoted clause is checked word for word against the retrieved policy text; unsupported decisions are downgraded."],
    ["Decision policy", "Claims meeting SIU referral criteria get no coverage position, whatever the model concluded."],
    ["Human approval", "The copilot can only propose. Approvals are role-checked on the server."],
  ];
  return [
    pageHead("Guardrails", "Each time a guardrail acts on a review you run, it is logged here: text withheld, personal data masked, a quote rejected, a position overridden."),
    events.length ? el("div", { class: "card table-wrap" }, el("table", {},
      el("thead", {}, el("tr", {}, el("th", {}, "When"), el("th", {}, "Claim"), el("th", {}, "Event"), el("th", {}, "Detail"))),
      el("tbody", {}, events.map((e) => el("tr", {}, el("td", { style: "white-space:nowrap" }, when(e.created_at)),
        el("td", {}, el("a", { href: `#/claims/${e.claim_number}` }, e.claim_number)),
        el("td", {}, chip(titleCase(e.kind), SEVERITY_TONE[e.severity])), el("td", {}, e.detail))))))
      : el("div", { class: "card" }, empty("No guardrail events yet", "Scenario 4 has an instruction planted in a claim document. Run it to see the screen withhold it.", el("a", { class: "btn primary", href: "#/try" }, "Try a claim"))),
    el("details", { class: "card layers" }, el("summary", {}, "The six layers between a claim file and anything recorded"),
      el("div", { class: "grid-cards" }, layers.map(([t, d], i) =>
        el("div", { class: "stat" }, el("div", { class: "label" }, `Layer ${i + 1}`), el("h3", { style: "font-size:14px;margin:2px 0 4px" }, t), el("div", { class: "sub" }, d))))),
  ];
}

