"""Application service: builds the components once and exposes the two use cases
(review a claim, answer a question) to the API, the CLI and the evaluation harness."""
from __future__ import annotations

import copy
from collections.abc import Callable

from .agent.qa import QAAgent
from .config import Settings, get_settings
from .controls.profile import ROLE_RANK, ClientProfile, load_profiles
from .domain.models import (
    Alert,
    Answer,
    Checkpoint,
    Claim,
    ClaimFacts,
    Flag,
    GuardrailEvent,
    ProposedActivity,
    ReviewOutcome,
    ReviewResult,
)
from .llm.base import LLMProvider
from .llm.router import ModelRouter
from .observability.tracing import Tracer, use_tracer
from .rag.corpus import load_corpus
from .rag.retriever import HybridRetriever, build_embedder
from .store.db import Store, now
from .workflow import prompts
from .workflow.graph import ReviewState, ReviewWorkflow
from .workflow.reasoners import BaselineReasoner, LLMReasoner, Reasoner

DEFAULT_CLIENT = "harborline"
DETERMINATIONS = ("covered", "not_covered", "investigate")


class CheckpointError(Exception):
    """A decision on a control point that cannot be accepted. `status` maps to an HTTP status."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def _merge_usage(previous: dict | None, current: dict) -> dict:
    """Usage of a review is the sum over its segments (a review may pause and resume)."""
    if not previous:
        return current
    merged = {k: previous.get(k, 0) + current.get(k, 0) for k in ("llm_calls", "input_tokens", "output_tokens", "duration_ms")}
    costs = [c for c in (previous.get("cost_usd"), current.get("cost_usd")) if c is not None]
    merged["cost_usd"] = round(sum(costs), 6) if costs else None
    merged["duration_ms"] = round(merged["duration_ms"], 1)
    return merged


def build_provider(name: str, timeout: float) -> LLMProvider | None:
    if name == "anthropic":
        from .llm.anthropic_provider import AnthropicProvider
        return AnthropicProvider(timeout=timeout)
    if name == "openai":
        from .llm.openai_provider import OpenAIProvider
        return OpenAIProvider(timeout=timeout)
    if name == "offline":
        return None
    raise ValueError(f"unknown provider '{name}' (use anthropic, openai, offline or auto)")


class CopilotService:
    def __init__(self, settings: Settings | None = None, *, store: Store | None = None,
                 provider: LLMProvider | None = None, retriever: HybridRetriever | None = None) -> None:
        self.settings = settings or get_settings()
        self.store = store or Store(self.settings.storage)
        self.store.seed_claims(self.settings.data_dir / "seed" / "claims.json")
        self.store.seed_profiles(load_profiles(self.settings.routing_file.parent / "clients"))
        self.retriever = retriever or HybridRetriever(
            load_corpus(self.settings.data_dir), build_embedder(self.settings.embeddings, self.settings.st_model))

        self.provider_name = provider.name if provider else self.settings.resolved_provider()
        provider = provider or build_provider(self.provider_name, self.settings.llm_timeout_s)
        self.router = ModelRouter(provider, self.settings.routing_file, self.settings.llm_max_tokens) if provider else None
        reasoner: Reasoner = LLMReasoner(self.router) if self.router else BaselineReasoner(self.retriever)
        self.workflow = ReviewWorkflow(self.retriever, reasoner, top_k=self.settings.top_k,
                                       retrieval_mode=self.settings.retrieval_mode)
        # The same workflow on the rules baseline, for when the public demo is over its model budget.
        self._offline_workflow = self.workflow if self.router is None else ReviewWorkflow(
            self.retriever, BaselineReasoner(self.retriever), top_k=self.settings.top_k,
            retrieval_mode=self.settings.retrieval_mode)

    def for_visitor(self, visitor: str, *, live: bool = True) -> CopilotService:
        """This service bound to one visitor's data. The indexes, the model clients and the database
        connection are shared; only the rows it reads and writes differ. With `live=False` it runs
        on the offline baseline whatever provider is configured."""
        view = copy.copy(self)
        view.store = self.store.scoped(visitor)
        if not live:
            view.workflow, view.router, view.provider_name = self._offline_workflow, None, "offline"
        return view

    # ------------------------------------------------------------------ info
    def describe(self) -> dict:
        return {
            "provider": self.provider_name,
            "reasoner": self.workflow.reasoner.name,
            "models": dict(self.router.tasks) if self.router else {},
            "embeddings": self.retriever.embedder.name,
            "retrieval_mode": self.settings.retrieval_mode,
            "corpus_clauses": len(self.retriever.clauses),
            "prompt_version": prompts.PROMPT_VERSION,
        }

    # ------------------------------------------------------------------ use case: review
    def review(self, claim: Claim | str, *, persist: bool = True) -> ReviewResult:
        """Run a review straight through with no control points. Used by the CLI and by the
        evaluation suites, which measure the analysis itself. The API uses `start_review`."""
        claim = self._claim(claim)
        tracer = Tracer(label=f"review {claim.claim_number}")
        with use_tracer(tracer):
            state: ReviewState = self.workflow.run(claim)
        result = self._to_result(claim, state, tracer)
        if persist:
            self.store.save_review(result)
            self.store.save_trace(tracer.run_id, "review", claim.claim_number, tracer.label, result.usage,
                                  [s.to_dict() for s in tracer.spans])
        return result

    def _to_result(self, claim: Claim, state: ReviewState, tracer: Tracer) -> ReviewResult:
        unmask = state["ctx"].vault.unmask
        findings = [f.model_copy(update={"rationale": unmask(f.rationale)}) for f in state["findings"]]
        summary = state["summary"].model_copy(update={"headline": unmask(state["summary"].headline),
                                                      "bullets": [unmask(b) for b in state["summary"].bullets]})
        activities = [a.model_copy(update={"id": f"{tracer.run_id}-A{i}", "run_id": tracer.run_id,
                                           "description": unmask(a.description)})
                      for i, a in enumerate(state["activities"], start=1)]
        retrieved = [{"exposure_id": eid, **h.to_dict()} for eid, hits in state["evidence"].items() for h in hits]
        return ReviewResult(
            run_id=tracer.run_id, claim_number=claim.claim_number, created_at=now(),
            reasoner=self.workflow.reasoner.name, provider=self.provider_name,
            models=dict(self.router.tasks) if self.router else {}, degraded=state.get("degraded", False),
            facts=state["facts"], summary=summary, findings=findings, flags=state["flags"],
            activities=activities, guardrail_events=state["events"], retrieved=retrieved, usage=tracer.usage())

    # ------------------------------------------------------------------ use case: governed review
    def profile(self, client_id: str) -> ClientProfile:
        found = self.store.get_profile(client_id)
        if found is None:
            raise KeyError(client_id)
        return found

    def start_review(self, claim: Claim | str, *, client_id: str = DEFAULT_CLIENT, user: str = "system",
                     persist: bool = True, on_step: Callable[[dict], None] | None = None) -> ReviewOutcome:
        """Run a review under a client's workflow profile. It either completes or stops at the
        first control point that needs a person. `on_step` is told about each step as it runs."""
        claim, profile = self._claim(claim), self.profile(client_id)
        if persist:
            self.store.supersede_checkpoints(claim.claim_number)
            self._reserve()
        return self._segment(claim, profile, {}, None, user, persist, on_step)

    def decide_checkpoint(self, checkpoint: Checkpoint | str, *, user: str, role: str, approve: bool,
                          note: str | None = None, edits: dict | None = None, persist: bool = True,
                          on_step: Callable[[dict], None] | None = None) -> ReviewOutcome:
        """Record a person's decision at a control point and, if they approved, carry the review on."""
        cp = checkpoint if isinstance(checkpoint, Checkpoint) else self.store.get_checkpoint(checkpoint)
        if cp is None:
            raise KeyError(checkpoint)
        if cp.status != "waiting":
            raise CheckpointError(409, f"This checkpoint is already {cp.status}" + (f" by {cp.decided_by}." if cp.decided_by else "."))
        if ROLE_RANK.get(role, 0) < ROLE_RANK[cp.approver_role]:
            raise CheckpointError(403, f"This checkpoint needs a {cp.approver_role} or above; you are signed in as {role}.")
        who, edits, memo = f"{user} ({role})", edits or {}, copy.deepcopy(cp.memo)
        decided = {"decided_by": who, "decided_at": now(), "note": note, "edits": edits}

        if not approve:
            stopped = cp.model_copy(update={"status": "stopped", **decided})
            if persist:
                self.store.save_checkpoint(stopped)
            return ReviewOutcome(status="stopped", checkpoint=stopped)

        changes = self._apply_edits(cp.stage, memo, edits, who)
        memo["history"] = [*memo.get("history", []), {
            "stage": cp.stage, "label": cp.label, "reason": cp.reason, "mode": "approve",
            "approver_role": cp.approver_role, "decision": "approved_with_changes" if changes else "approved",
            "decided_by": who, "note": note, "changes": changes, "at": decided["decided_at"]}]
        memo["resume_after"] = cp.stage
        if persist:
            self.store.save_checkpoint(cp.model_copy(update={"status": "approved", **decided}))
        return self._segment(self._claim(cp.claim_number), self.profile(cp.client_id), memo, cp.review_id, user,
                             persist, on_step)

    def _segment(self, claim: Claim, profile: ClientProfile, memo: dict, review_id: str | None, user: str,
                 persist: bool, on_step: Callable[[dict], None] | None = None) -> ReviewOutcome:
        """Run the workflow from the start, or from the control point named in the memo, until it
        completes or reaches the next control point that needs a person."""
        resumed = memo.get("resume_after")
        tracer = Tracer(label=f"review {claim.claim_number}" + (f" (resumed after {resumed} checkpoint)" if resumed else ""),
                        on_step=on_step)
        review_id = review_id or tracer.run_id
        with use_tracer(tracer):
            state: ReviewState = self.workflow.run(claim, profile, memo)
        usage = _merge_usage(memo.get("usage"), tracer.usage())

        def alert(severity: str, title: str, detail: str, role: str) -> Alert:
            return Alert(client_id=profile.id, claim_number=claim.claim_number, review_id=review_id, severity=severity,  # type: ignore[arg-type]
                         title=title, detail=detail, notify_role=role, created_at=now())

        alerts = [alert(n["severity"], n["title"], n["detail"], n["notify_role"]) for n in state["notices"]]
        pending = state.get("pending")
        if pending:
            cp = Checkpoint(id=tracer.run_id, review_id=review_id, claim_number=claim.claim_number, client_id=profile.id,
                            stage=pending["stage"], label=pending["label"], reason=pending["reason"],
                            approver_role=pending["approver_role"], requested_by=user, created_at=now(),
                            snapshot=self._snapshot(state), memo=self._memo(state, usage))
            alerts.append(alert("warning", f"Waiting for approval: {cp.label}",
                                f"{claim.claim_number} is paused at the {cp.stage} checkpoint because {cp.reason}.",
                                cp.approver_role))
            tracer.label += f" (paused at {cp.stage} checkpoint)"
            outcome = ReviewOutcome(status="paused", checkpoint=cp)
        else:
            result = self._to_result(claim, state, tracer).model_copy(update={
                "client_id": profile.id, "checkpoints": state["history"], "usage": usage})
            signals = self.workflow._signals(state)
            for rule in profile.alerts:
                if (reason := rule.when.explain(signals)) is not None:
                    alerts.append(alert(rule.severity, rule.name, f"{claim.claim_number}: {reason}.", rule.notify_role))
            outcome = ReviewOutcome(status="completed", review=result)

        if persist:
            self._meter(tracer, reserved=not resumed)
            if outcome.checkpoint:
                self.store.save_checkpoint(outcome.checkpoint)
            if outcome.review:
                self.store.save_review(outcome.review)
            for a in alerts:
                self.store.add_alert(a)
            self.store.save_trace(tracer.run_id, "review", claim.claim_number, tracer.label, tracer.usage(),
                                  [s.to_dict() for s in tracer.spans])
        return outcome

    @staticmethod
    def _memo(state: ReviewState, usage: dict) -> dict:
        """Everything already worked out, in storable form. Resuming replays none of it."""
        memo: dict = {"flags": [f.model_dump() for f in state["flags"]],
                      "events": [e.model_dump() for e in state["events"]],
                      "degraded": state.get("degraded", False), "history": list(state["history"]), "usage": usage}
        if "facts" in state:
            memo["facts"] = state["facts"].model_dump()
        if "findings" in state:
            memo["findings"] = [f.model_dump() for f in state["findings"]]
        if "indicators" in state:
            memo["indicators"] = [i.model_dump() for i in state["indicators"]]
        return memo

    @staticmethod
    def _snapshot(state: ReviewState) -> dict:
        """What the reviewer is shown at a control point, with personal data restored."""
        unmask = state["ctx"].vault.unmask
        snap: dict = {"flags": [f.model_dump() for f in state["flags"]]}
        if "facts" in state:
            facts = state["facts"]
            snap["facts"] = {**facts.model_dump(), "loss_cause": unmask(facts.loss_cause),
                             "key_facts": [unmask(k) for k in facts.key_facts]}
        if "findings" in state:
            snap["findings"] = [{**f.model_dump(), "rationale": unmask(f.rationale)} for f in state["findings"]]
        if "indicators" in state:
            snap["indicators"] = [{**i.model_dump(), "evidence": unmask(i.evidence)} for i in state["indicators"]]
        return snap

    @staticmethod
    def _apply_edits(stage: str, memo: dict, edits: dict, who: str) -> list[str]:
        """Apply what the reviewer changed at a control point. Returns a plain-language list of
        the changes, which is stored with the decision."""
        changes: list[str] = []

        def event(detail: str) -> None:
            memo["events"].append(GuardrailEvent(kind="human_override", severity="info", location=stage,
                                                 detail=detail).model_dump())

        if stage == "facts" and edits:
            allowed = {k: v for k, v in edits.items() if k in ("loss_cause", "key_facts", "third_party_at_fault")}
            before = memo["facts"]
            try:
                after = ClaimFacts.model_validate({**before, **allowed})
            except Exception as exc:
                raise CheckpointError(422, f"Those facts are not valid: {exc}") from exc
            if not after.loss_cause.strip() or not after.key_facts:
                raise CheckpointError(422, "The cause of loss and at least one key fact are required.")
            for key in allowed:
                if getattr(after, key) != before[key]:
                    changes.append(f"{key.replace('_', ' ')} edited")
            if after.third_party_at_fault != before["third_party_at_fault"]:
                memo["flags"] = [f for f in memo["flags"] if f["code"] != "subrogation_potential"]
                if after.third_party_at_fault:
                    memo["flags"].append(Flag(code="subrogation_potential", severity="info", source="adjuster",
                                              detail=f"Third-party fault confirmed by {who}.").model_dump())
            memo["facts"] = after.model_dump()
            if changes:
                event(f"Facts changed by {who}: {', '.join(changes)}.")

        if stage == "coverage":
            by_id = {f["exposure_id"]: f for f in memo["findings"]}
            for item in edits.get("overrides", []):
                finding = by_id.get(item.get("exposure_id"))
                new, why = item.get("determination"), (item.get("note") or "").strip()
                if finding is None or new not in DETERMINATIONS:
                    raise CheckpointError(422, "An override needs a known exposure and a valid coverage position.")
                if new == finding["determination"]:
                    continue
                if len(why) < 5:
                    raise CheckpointError(422, "Changing a coverage position needs a note saying why.")
                was = finding["determination"]
                finding.update(determination=new, decided_by="adjuster", confidence=1.0,
                               rationale=f"Decided by {who}: {why} (The copilot's analysis was '{was.replace('_', ' ')}': "
                                         f"{finding['rationale']})")
                changes.append(f"{finding['exposure_id']} changed from {was.replace('_', ' ')} to {new.replace('_', ' ')}")
                event(f"{who} changed {finding['exposure_id']} from '{was}' to '{new}': {why}")

        if stage == "referral" and edits.get("decline_referral"):
            why = (edits.get("note") or "").strip()
            if len(why) < 5:
                raise CheckpointError(422, "Declining a referral needs a note saying why.")
            memo["flags"] = [f for f in memo["flags"] if f["code"] != "siu_referral"]
            memo["flags"].append(Flag(code="siu_referral_declined", severity="info", source="adjuster",
                                      detail=f"Referral criteria were met; referral declined by {who}: {why}").model_dump())
            changes.append("SIU referral declined")
            event(f"{who} declined the SIU referral: {why}")
        return changes

    # ------------------------------------------------------------------ use case: ask
    def ask(self, claim: Claim | str, question: str, *, persist: bool = True) -> tuple[Answer, str]:
        claim = self._claim(claim)
        tracer = Tracer(label=f"question {claim.claim_number}")
        proposed: list[ProposedActivity] = []
        agent = QAAgent(self.retriever, self.router, max_steps=self.settings.agent_max_steps,
                        on_propose=proposed.append)
        if persist:
            self._reserve()
        with use_tracer(tracer):
            ctx = self.workflow._screen_input({"claim": claim, "events": [], "flags": []})["ctx"]
            with tracer.span("agent:qa", kind="node"):
                answer = agent.ask(ctx, question)
        if persist:
            self._meter(tracer, reserved=True)
            for i, act in enumerate(proposed, start=1):
                self.store.add_activity(act.model_copy(update={"id": f"{tracer.run_id}-Q{i}", "run_id": tracer.run_id}))
            self.store.save_question(tracer.run_id, claim.claim_number, question, answer.model_dump())
            self.store.save_trace(tracer.run_id, "question", claim.claim_number, tracer.label, tracer.usage(),
                                  [s.to_dict() for s in tracer.spans])
        return answer, tracer.run_id

    def _reserve(self) -> None:
        """In the public demo, count a model-backed run before it starts and hold an estimate of
        its cost. Counting only afterwards would let a burst of parallel requests all pass the
        budget check before any of them had been recorded."""
        if self.settings.demo_mode and self.router is not None:
            self.store.record_usage(1, self.settings.demo_run_reserve_usd)

    def _meter(self, tracer: Tracer, *, reserved: bool) -> None:
        """Replace the held estimate with what the run actually cost. A resumed segment was not
        reserved (it is the same run), so its cost is simply added."""
        if self.settings.demo_mode and self.router is not None:
            cost = tracer.usage()["cost_usd"] or 0.0
            self.store.record_usage(0, cost - (self.settings.demo_run_reserve_usd if reserved else 0.0))

    def _claim(self, claim: Claim | str) -> Claim:
        if isinstance(claim, Claim):
            return claim
        found = self.store.get_claim(claim)
        if found is None:
            raise KeyError(claim)
        return found
