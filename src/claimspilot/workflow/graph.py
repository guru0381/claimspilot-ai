"""The claim review workflow, as an explicit LangGraph state machine.

    screen_input -> prechecks -> [intake] -> extract_facts -> [facts] -> retrieve --+--> analyze_coverage --+
                                                                                    |                       |
                                                                                    +--> rule_findings -----+
                                                                                                            v
      summarize <- plan_actions <- decision_policy <- [referral] <- assess_risk <- [coverage] <- verify_citations

Why a fixed graph and not a free-roaming agent: a coverage review is a procedure. The
order (screen, check the declarations, read the file, find the language, analyse,
verify, apply company policy) is the same for every claim and is something a claims
organisation needs to be able to point at. Model judgement is used inside nodes, where
it helps; control flow is code, where it is testable. The open-ended agent lives in
`agent/qa.py`, for the genuinely open-ended task: answering an adjuster's questions.

The bracketed names are control points. At each one the client's workflow profile
(`controls/profile.py`) decides whether to carry on, carry on and alert, or stop and wait
for a person. A stopped run ends the graph; its work so far is kept as a memo. When the
person decides, the graph is entered again through `restore`, which rebuilds the state
from the memo and jumps to the node after that control point, so no model call is ever
repeated and a pause can last as long as the person needs.
"""
from __future__ import annotations

from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from ..controls.profile import ClientProfile, Signals
from ..domain.models import (
    Citation,
    Claim,
    ClaimFacts,
    ClaimSummary,
    CoverageFinding,
    Flag,
    GuardrailEvent,
    Indicator,
    ProposedActivity,
)
from ..guardrails import injection
from ..guardrails.grounding import verify_finding
from ..guardrails.pii import PiiVault
from ..llm.base import LLMError
from ..observability.tracing import current_tracer
from ..rag.retriever import Hit, HybridRetriever
from . import narrate, prompts
from .playbook import plan_actions
from .reasoners import BaselineReasoner, Reasoner, ReviewContext
from .rules import SIU_THRESHOLD, PrecheckResult, finding_from_stop, first_sentence, run_prechecks

GUIDELINES_FORM = "CG-100"


class ReviewState(TypedDict, total=False):
    claim: Claim
    ctx: ReviewContext
    prechecks: PrecheckResult
    facts: ClaimFacts
    evidence: dict[str, list[Hit]]
    findings: list[CoverageFinding]
    indicators: list[Indicator]
    flags: list[Flag]
    events: list[GuardrailEvent]
    activities: list[ProposedActivity]
    summary: ClaimSummary
    degraded: bool
    profile: ClientProfile | None     # None = no control points (CLI, evaluation)
    memo: dict                        # work carried over from an earlier segment of this review
    pending: dict | None              # set by a control point that needs a person
    history: list[dict]               # control points that fired, in order
    notices: list[dict]               # alerts raised by "notify" control points in this segment


class ReviewWorkflow:
    def __init__(self, retriever: HybridRetriever, reasoner: Reasoner, *, top_k: int = 8,
                 retrieval_mode: str = "hybrid") -> None:
        self.retriever = retriever
        self.reasoner = reasoner
        self.baseline = reasoner if isinstance(reasoner, BaselineReasoner) else BaselineReasoner(retriever)
        self.top_k = top_k
        self.retrieval_mode = retrieval_mode
        self.graph = self._build()

    # ------------------------------------------------------------------ graph wiring
    def _build(self):
        g = StateGraph(ReviewState)
        for name in ("screen_input", "prechecks", "extract_facts", "retrieve", "analyze_coverage",
                     "rule_findings", "verify_citations", "assess_risk", "decision_policy", "plan_actions",
                     "summarize"):
            g.add_node(name, self._traced(name, getattr(self, f"_{name}")))
        g.add_node("restore", self._traced("restore", self._restore))
        for stage in ("intake", "facts", "coverage", "referral"):
            g.add_node(f"gate_{stage}", self._traced(f"gate_{stage}", lambda st, s=stage: self._gate(st, s)))
        gate = {"continue": None, "pause": END}

        g.add_conditional_edges(START, self._route_start, {"fresh": "screen_input", "restore": "restore"})
        g.add_conditional_edges("restore", lambda st: st["memo"]["resume_after"],
                                {"intake": "extract_facts", "facts": "retrieve", "coverage": "assess_risk",
                                 "referral": "decision_policy"})
        g.add_edge("screen_input", "prechecks")
        g.add_edge("prechecks", "gate_intake")
        g.add_conditional_edges("gate_intake", self._paused, {**gate, "continue": "extract_facts"})
        g.add_edge("extract_facts", "gate_facts")
        g.add_conditional_edges("gate_facts", self._paused, {**gate, "continue": "retrieve"})
        g.add_conditional_edges("retrieve", self._route_after_retrieve,
                                {"model": "analyze_coverage", "rules": "rule_findings"})
        g.add_edge("analyze_coverage", "verify_citations")
        g.add_edge("rule_findings", "verify_citations")
        g.add_edge("verify_citations", "gate_coverage")
        g.add_conditional_edges("gate_coverage", self._paused, {**gate, "continue": "assess_risk"})
        g.add_edge("assess_risk", "gate_referral")
        g.add_conditional_edges("gate_referral", self._paused, {**gate, "continue": "decision_policy"})
        g.add_edge("decision_policy", "plan_actions")
        g.add_edge("plan_actions", "summarize")
        g.add_edge("summarize", END)
        return g.compile()

    def _traced(self, name: str, fn):
        title, kind = narrate.STEPS[name]
        # Which model a "model" step runs on. With the offline baseline there is none, and the
        # step is reported as what it then is: rules standing in for a model.
        tasks = getattr(getattr(self.reasoner, "router", None), "tasks", {})
        model = tasks.get(narrate.TASK_OF.get(name, ""))
        if kind == "model" and model is None:
            kind = "baseline"
        base = {"node": name, "title": title, "kind": kind, "model": model}

        def node(state: ReviewState) -> dict:
            tracer = current_tracer()
            tracer.step({**base, "phase": "start"})
            with tracer.span(f"node:{name}", kind="node") as span:
                update = fn(state)
            try:
                note = narrate.describe(name, state, update)      # type: ignore[arg-type]
            except Exception:                                     # a description must never fail a review
                note = ""
            tracer.step({**base, "phase": "end", "note": note, "ms": round(span.duration_ms)})
            return update
        return node

    def run(self, claim: Claim, profile: ClientProfile | None = None, memo: dict | None = None) -> ReviewState:
        """Run a review, or one segment of it. With a profile the run may end early with `pending`
        set; passing that run's memo back (with `resume_after`) continues from that control point."""
        return self.graph.invoke({"claim": claim, "events": [], "flags": [], "degraded": False, "profile": profile,
                                  "memo": memo or {}, "pending": None, "history": [], "notices": []})

    # ------------------------------------------------------------------ control points
    @staticmethod
    def _route_start(state: ReviewState) -> str:
        return "restore" if state["memo"].get("resume_after") else "fresh"

    @staticmethod
    def _paused(state: ReviewState) -> str:
        return "pause" if state.get("pending") else "continue"

    @staticmethod
    def _signals(state: ReviewState) -> Signals:
        claim, findings = state["claim"], state.get("findings") or []
        return Signals(lob=claim.lob, max_estimate=max((e.estimate or 0 for e in claim.exposures), default=0),
                       flags={f.code for f in state["flags"]}, determinations=[f.determination for f in findings],
                       min_confidence=min((f.confidence for f in findings), default=None),
                       degraded=state.get("degraded", False))

    def _gate(self, state: ReviewState, stage: str) -> dict:
        """Ask the client's profile what should happen at this stage of this claim."""
        profile = state.get("profile")
        if profile is None:
            return {}
        signals = self._signals(state)
        if stage == "referral" and "siu_referral" not in signals.flags:
            return {}                       # nothing to refer, so nothing to confirm
        decision = profile.decide(stage, signals)
        with current_tracer().span(f"checkpoint:{stage}", kind="gate", mode=decision.mode, reason=decision.reason,
                                   client=profile.id):
            pass
        if decision.mode == "auto":
            return {}
        entry = {"stage": stage, "label": decision.label, "reason": decision.reason, "mode": decision.mode,
                 "approver_role": decision.approver_role}
        if decision.mode == "notify":
            notice = {"severity": "warning", "title": decision.label, "notify_role": decision.approver_role,
                      "detail": f"{decision.reason[:1].upper()}{decision.reason[1:]}. The review carried on."}
            return {"history": [*state["history"], {**entry, "decision": "notified"}],
                    "notices": [*state["notices"], notice]}
        return {"pending": entry}

    def _restore(self, state: ReviewState) -> dict:
        """Rebuild the state of a paused review from its memo. Screening and prechecks are pure
        functions of the claim, so they are recomputed; model outputs come from the memo."""
        memo, claim = state["memo"], state["claim"]
        ctx = self._screen_input({"claim": claim, "events": [], "flags": []})["ctx"]
        out: dict = {
            "ctx": ctx, "prechecks": run_prechecks(claim, self.retriever),
            "flags": [Flag.model_validate(f) for f in memo.get("flags", [])],
            "events": [GuardrailEvent.model_validate(e) for e in memo.get("events", [])],
            "degraded": memo.get("degraded", False), "history": list(memo.get("history", [])),
        }
        if "facts" in memo:
            facts = ClaimFacts.model_validate(memo["facts"])
            # A person may have edited the facts; anything they typed is masked like the rest of the file.
            out["facts"] = facts.model_copy(update={
                "loss_cause": ctx.vault.mask(facts.loss_cause), "key_facts": [ctx.vault.mask(k) for k in facts.key_facts],
                "policy_language_query": ctx.vault.mask(facts.policy_language_query)})
        if "findings" in memo:
            out["findings"] = [f.model_copy(update={"rationale": ctx.vault.mask(f.rationale)})
                               for f in map(CoverageFinding.model_validate, memo["findings"])]
            out["evidence"] = self._retrieve({"claim": claim, "facts": out["facts"]})["evidence"]  # type: ignore[typeddict-item]
        if "indicators" in memo:
            out["indicators"] = [Indicator.model_validate(i) for i in memo["indicators"]]
        return out

    def _with_fallback(self, state: ReviewState, task: str, call):
        """Run a reasoner task; if the model path fails, finish the run on the baseline and say so."""
        try:
            return call(self.reasoner), {}
        except LLMError as exc:
            event = GuardrailEvent(kind="model_fallback", severity="warning", location=task,
                                   detail=f"Model call failed ({exc}); the rules baseline was used for this step.")
            return call(self.baseline), {"degraded": True, "events": [*state["events"], event]}

    # ------------------------------------------------------------------ nodes
    def _screen_input(self, state: ReviewState) -> dict:
        claim, vault, events = state["claim"], PiiVault(), list(state["events"])

        def screen(text: str, location: str) -> str:
            clean, findings = injection.scan(text, location)
            for f in findings:
                events.append(GuardrailEvent(kind="prompt_injection", severity="critical", location=f.location,
                                             detail=f"Withheld from model ({', '.join(f.signals)}): \"{f.excerpt}\""))
            return vault.mask(clean)

        description = screen(claim.loss_description, "loss_description")
        notes = [f"{n.date} {n.author} ({n.topic}): {screen(n.body, f'note:{n.topic}')}" for n in claim.notes]
        documents = [f"{d.name} ({d.type}): {screen(d.text, f'document:{d.name}')}" for d in claim.documents]
        if vault.total:
            kinds = ", ".join(f"{n} {k}" for k, n in sorted(vault.counts.items()))
            events.append(GuardrailEvent(kind="pii_masked", severity="info", location="claim_file",
                                         detail=f"Masked before model use: {kinds}."))
        flags = list(state["flags"])
        if any(e.kind == "prompt_injection" for e in events):
            flags.append(Flag(code="prompt_injection", severity="critical", source="guardrail",
                              detail="A document on the file contains text addressed to an AI system."))
        ctx = ReviewContext(claim=claim, declarations=prompts.render_declarations(claim), vault=vault,
                            file_text=prompts.render_file(claim, description, notes, documents))
        return {"ctx": ctx, "events": events, "flags": flags}

    def _prechecks(self, state: ReviewState) -> dict:
        result = run_prechecks(state["claim"], self.retriever)
        return {"prechecks": result, "flags": [*state["flags"], *result.flags]}

    def _extract_facts(self, state: ReviewState) -> dict:
        facts, extra = self._with_fallback(state, "extract_facts", lambda r: r.extract_facts(state["ctx"]))
        flags = list(state["flags"])
        if facts.third_party_at_fault:
            flags.append(Flag(code="subrogation_potential", severity="info", source="model",
                              detail="An identified third party appears to be at fault for the loss."))
        return {"facts": facts, "flags": flags, **extra}

    def _retrieve(self, state: ReviewState) -> dict:
        claim, facts = state["claim"], state["facts"]
        forms = claim.policy.forms_in_force()
        evidence: dict[str, list[Hit]] = {}
        for exposure in claim.exposures:
            query = f"{facts.policy_language_query} {facts.loss_cause} {exposure.description}"
            with current_tracer().span("retrieval", kind="retrieval", exposure=exposure.id, forms=forms) as span:
                hits = self._gather(query, forms, exposure.coverage_code)
                span.update(clauses=[h.clause.id for h in hits])
            evidence[exposure.id] = hits
        return {"evidence": evidence}

    def _gather(self, query: str, forms: list[str], coverage_code: str) -> list[Hit]:
        """Structured retrieval: the model must see the grant, the candidate exclusions, and anything
        that modifies them - not just the eight most similar chunks."""
        search = lambda **kw: self.retriever.search(query, forms=forms, mode=self.retrieval_mode, **kw)  # noqa: E731
        pool: dict[str, Hit] = {}
        for hit in [*search(k=self.top_k), *search(k=4, types={"exclusion"}),
                    *search(k=3, types={"insuring_agreement"}), *search(k=2, types={"limit"})]:
            pool.setdefault(hit.clause.id, hit)
        # The insuring agreement for the coverage on this exposure is always in evidence.
        for clause in self.retriever.clauses:
            if clause.form == forms[0] and clause.type == "insuring_agreement" and coverage_code in clause.coverage:
                pool.setdefault(clause.id, Hit(clause, 0.0, {"structural": 0}))
        # Clause-graph expansion: if a retrieved clause is modified by an endorsement that is attached
        # to this policy, pull in that endorsement in full (grant, limit and its own carve-outs).
        retrieved = set(pool)
        for clause in self.retriever.clauses:
            if clause.form in forms[1:] and retrieved & set(clause.modifies):
                for sibling in (c for c in self.retriever.clauses if c.form == clause.form):
                    pool.setdefault(sibling.id, Hit(sibling, 0.0, {"graph": 0}))
        for hit in self.retriever.search(query, k=3, forms=[GUIDELINES_FORM], mode=self.retrieval_mode):
            pool.setdefault(hit.clause.id, hit)
        return list(pool.values())

    def _route_after_retrieve(self, state: ReviewState) -> str:
        stops = state["prechecks"].stops
        return "rules" if all(e.id in stops for e in state["claim"].exposures) else "model"

    def _rule_findings(self, state: ReviewState) -> dict:
        stops = state["prechecks"].stops
        return {"findings": [finding_from_stop(e, stops[e.id], self.retriever) for e in state["claim"].exposures]}

    def _analyze_coverage(self, state: ReviewState) -> dict:
        stops, findings, extra = state["prechecks"].stops, [], {}
        for exposure in state["claim"].exposures:
            if exposure.id in stops:
                findings.append(finding_from_stop(exposure, stops[exposure.id], self.retriever))
                continue
            finding, more = self._with_fallback(
                {**state, **extra}, "analyze_coverage",  # type: ignore[arg-type]
                lambda r, e=exposure: r.analyze_coverage(state["ctx"], e, state["facts"], state["evidence"][e.id]))
            findings.append(finding)
            extra.update(more)
        return {"findings": findings, **extra}

    def _verify_citations(self, state: ReviewState) -> dict:
        events, verified = list(state["events"]), []
        for finding in state["findings"]:
            allowed = {h.clause.id: h.clause for h in state["evidence"].get(finding.exposure_id, [])}
            if finding.decided_by == "rule":   # rule citations come from the corpus by id, not from retrieval
                allowed.update({c.clause_id: self.retriever.get(c.clause_id) for c in finding.citations
                                if self.retriever.get(c.clause_id)})
            checked, new_events = verify_finding(finding, allowed)
            verified.append(checked)
            events.extend(new_events)
        return {"findings": verified, "events": events}

    def _assess_risk(self, state: ReviewState) -> dict:
        found, extra = self._with_fallback(state, "assess_indicators", lambda r: r.assess_indicators(state["ctx"]))
        merged = {i.code: i for i in [*state["prechecks"].indicators, *found]}
        indicators = list(merged.values())
        flags = list(state["flags"])
        if len(indicators) >= SIU_THRESHOLD:
            listed = "; ".join(f"{i.code.replace('_', ' ')} ({i.evidence})" for i in indicators)
            flags.append(Flag(code="siu_referral", severity="critical",
                              detail=f"{len(indicators)} referral indicators under guideline G.5: {listed}"))
        elif indicators:
            flags.append(Flag(code="siu_indicator_noted", severity="info",
                              detail=f"One indicator, document only: {indicators[0].code.replace('_', ' ')}."))
        return {"indicators": indicators, "flags": flags, **extra}

    def _decision_policy(self, state: ReviewState) -> dict:
        """Company policy applied on top of the analysis. The model does not get the last word."""
        findings, events = list(state["findings"]), list(state["events"])
        codes = {f.code for f in state["flags"]}
        if "siu_referral" in codes and findings[0].decided_by != "rule" and findings[0].determination != "investigate":
            guideline = self.retriever.get("CG-100:G.5")
            was = findings[0].determination
            citations = list(findings[0].citations)
            if guideline:
                citations.append(Citation(clause_id=guideline.id, quote=first_sentence(guideline), role="guideline",
                                          verified=True))
            findings[0] = findings[0].model_copy(update={
                "determination": "investigate", "decided_by": "policy-override", "citations": citations,
                "rationale": (f"Policy language analysis pointed to '{was}', but two or more SIU referral indicators "
                              f"are present, so no coverage position is taken until the investigation is complete. "
                              f"{findings[0].rationale}")})
            events.append(GuardrailEvent(kind="decision_overridden", severity="warning", location=findings[0].exposure_id,
                                         detail=f"'{was}' changed to 'investigate' because the claim meets SIU referral criteria."))
        return {"findings": findings, "events": events}

    def _plan_actions(self, state: ReviewState) -> dict:
        return {"activities": plan_actions(state["claim"], state["facts"], state["findings"], state["flags"])}

    def _summarize(self, state: ReviewState) -> dict:
        summary, extra = self._with_fallback(
            state, "summarize",
            lambda r: r.summarize(state["ctx"], state["facts"], state["findings"], state["flags"]))
        return {"summary": summary, **extra}
