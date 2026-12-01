"""The two interchangeable "brains" behind the review workflow.

`Reasoner` is the contract: four typed tasks. Two implementations exist.

* `LLMReasoner` does each task with a model call routed per task, with structured,
  validated output.
* `BaselineReasoner` does the same tasks with retrieval scores and rules, no model.

The baseline is not a mock. It serves three purposes: the project runs end to end
with no API key, CI is deterministic, and the evaluation has a floor to beat, so
"the model adds X points over a rules baseline" is a measured statement instead of
an assumption. It is also the fallback when a model call fails mid-run.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Protocol

from pydantic import BaseModel, Field

from ..domain.models import (
    Citation,
    Claim,
    ClaimFacts,
    ClaimSummary,
    CoverageFinding,
    Determination,
    Exposure,
    Flag,
    Indicator,
    IndicatorList,
)
from ..guardrails.pii import PiiVault
from ..llm.router import ModelRouter
from ..rag.corpus import Clause
from ..rag.retriever import Hit, HybridRetriever
from ..rag.text import expand_query, split_sentences, tokenize
from . import prompts


@dataclass
class ReviewContext:
    claim: Claim
    declarations: str
    file_text: str          # masked + screened narrative shown to models
    vault: PiiVault


class Reasoner(Protocol):
    name: str

    def extract_facts(self, ctx: ReviewContext) -> ClaimFacts: ...
    def analyze_coverage(self, ctx: ReviewContext, exposure: Exposure, facts: ClaimFacts,
                         evidence: list[Hit]) -> CoverageFinding: ...
    def assess_indicators(self, ctx: ReviewContext) -> list[Indicator]: ...
    def summarize(self, ctx: ReviewContext, facts: ClaimFacts, findings: list[CoverageFinding],
                  flags: list[Flag]) -> ClaimSummary: ...


# =============================================================================== LLM


class CoverageOutput(BaseModel):
    determination: Determination
    confidence: float = Field(ge=0, le=1)
    rationale: str
    citations: list[Citation]
    limits_note: str | None = None


class LLMReasoner:
    def __init__(self, router: ModelRouter) -> None:
        self.router = router
        self.name = f"llm:{router.provider.name}"

    def extract_facts(self, ctx: ReviewContext) -> ClaimFacts:
        return self.router.structured("extract_facts", ClaimFacts, system=prompts.SYSTEM,
                                      user=prompts.EXTRACT_FACTS.format(declarations=ctx.declarations,
                                                                        file_text=ctx.file_text))

    def analyze_coverage(self, ctx: ReviewContext, exposure: Exposure, facts: ClaimFacts,
                         evidence: list[Hit]) -> CoverageFinding:
        user = prompts.ANALYZE_COVERAGE.format(
            declarations=ctx.declarations, file_text=ctx.file_text, loss_cause=facts.loss_cause,
            key_facts="\n".join(f"- {f}" for f in facts.key_facts), evidence=prompts.render_evidence(evidence),
            **prompts.render_exposure_fields(exposure))
        out = self.router.structured("analyze_coverage", CoverageOutput, system=prompts.SYSTEM, user=user)
        return CoverageFinding(exposure_id=exposure.id, coverage_code=exposure.coverage_code,
                               decided_by="model", **out.model_dump())

    def assess_indicators(self, ctx: ReviewContext) -> list[Indicator]:
        out = self.router.structured("assess_indicators", IndicatorList, system=prompts.SYSTEM,
                                     user=prompts.ASSESS_INDICATORS.format(file_text=ctx.file_text))
        allowed = {"no_proof_of_ownership", "inconsistent_statements", "financial_distress",
                   "recovered_without_ignition_damage"}
        return [i for i in out.indicators if i.code in allowed]

    def summarize(self, ctx: ReviewContext, facts: ClaimFacts, findings: list[CoverageFinding],
                  flags: list[Flag]) -> ClaimSummary:
        user = prompts.SUMMARIZE.format(
            claim_number=ctx.claim.claim_number, lob=ctx.claim.lob, loss_cause=facts.loss_cause,
            key_facts="\n".join(f"- {f}" for f in facts.key_facts),
            findings="\n".join(f"- {f.exposure_id} ({f.coverage_code}): {f.determination}. {f.rationale} "
                               f"[{', '.join(c.clause_id for c in f.citations)}]" for f in findings),
            flags="\n".join(f"- {f.code}: {f.detail}" for f in flags) or "- none")
        return self.router.structured("summarize", ClaimSummary, system=prompts.SYSTEM, user=user)


# =============================================================================== baseline

THIRD_PARTY = re.compile(r"\b(other driver|another driver|another car|another vehicle)\b", re.I)
UNIDENTIFIED = re.compile(r"left the scene|fled|was gone|unidentified|hit[- ]and[- ]run", re.I)
INSURED_AT_FAULT = re.compile(r"\binsured (rear-ended|struck|hit|backed into|slid|lost)\b", re.I)

TEXT_INDICATORS = {
    "no_proof_of_ownership": re.compile(r"cannot produce receipts|no receipts|bought with cash", re.I),
    "inconsistent_statements": re.compile(r"first said.{0,80}(then|later) said", re.I),
    "financial_distress": re.compile(r"payments? behind|in arrears|foreclosure", re.I),
    "recovered_without_ignition_damage": re.compile(r"recovered.{0,60}(no|without) ignition damage", re.I),
}

LABELS = {"covered": "coverage appears to apply", "not_covered": "a potential coverage issue was found",
          "investigate": "more investigation is needed before a coverage position"}


class BaselineReasoner:
    """Rules + retrieval scores. See module docstring for why this exists."""

    name = "baseline"
    EXCLUSION_RATIO = 0.80    # an exclusion must score at least this fraction of the best grant
    EXCLUSION_FLOOR = 6.0     # ...and clear an absolute lexical-match floor
    # Clauses whose applicability is a structured-data fact are decided in workflow/rules.py,
    # so they are not candidates for lexical matching here.
    RULE_OWNED = frozenset({"PA-100:F.7"})

    def __init__(self, retriever: HybridRetriever) -> None:
        self.retriever = retriever

    # -- helpers
    def _narrative(self, ctx: ReviewContext) -> str:
        notes = " ".join(n.body for n in ctx.claim.notes)
        return f"{ctx.claim.loss_description} {notes}"

    def _best_sentence(self, clause: Clause, query_tokens: set[str]) -> str:
        sentences = split_sentences(clause.text)
        return max(sentences, key=lambda s: len(query_tokens & set(tokenize(s))) / (len(tokenize(s)) ** 0.5 + 1))

    # -- tasks
    def extract_facts(self, ctx: ReviewContext) -> ClaimFacts:
        claim = ctx.claim
        sentences = split_sentences(claim.loss_description)
        narrative = self._narrative(ctx)
        third_party = bool(THIRD_PARTY.search(narrative)) and not UNIDENTIFIED.search(narrative) \
            and not INSURED_AT_FAULT.search(narrative)
        open_questions = []
        if not claim.facts.get("police_report") and claim.lob == "personal_auto":
            open_questions.append("whether a police report exists")
        return ClaimFacts(loss_cause=sentences[0].rstrip("."), key_facts=sentences[:4],
                          policy_language_query=expand_query(claim.loss_description),
                          third_party_at_fault=third_party, open_questions=open_questions)

    def analyze_coverage(self, ctx: ReviewContext, exposure: Exposure, facts: ClaimFacts,
                         evidence: list[Hit]) -> CoverageFinding:
        query = self._narrative(ctx)
        q_tokens = set(tokenize(expand_query(query)))
        code = exposure.coverage_code

        def applies(c: Clause) -> bool:
            return not c.coverage or code in c.coverage

        def score(c: Clause) -> float:
            return self.retriever.lexical_overlap(query, c)

        clauses = [h.clause for h in evidence if applies(h.clause) and h.clause.id not in self.RULE_OWNED]
        exclusions = sorted((c for c in clauses if c.type == "exclusion"), key=score, reverse=True)
        grants = sorted((c for c in clauses if c.type == "insuring_agreement"), key=score, reverse=True)
        limits = [c for c in clauses if c.type == "limit"]

        def cite(c: Clause, role: str) -> Citation:
            return Citation(clause_id=c.id, quote=self._best_sentence(c, q_tokens), role=role)  # type: ignore[arg-type]

        def finding(det: Determination, conf: float, why: str, cites: list[Citation], note: str | None = None):
            return CoverageFinding(exposure_id=exposure.id, coverage_code=code, determination=det, confidence=conf,
                                   rationale=why, citations=cites, limits_note=note, decided_by="baseline")

        top_ex = exclusions[0] if exclusions else None
        top_gr = grants[0] if grants else None
        ex_score = score(top_ex) if top_ex else 0.0
        gr_score = score(top_gr) if top_gr else 0.0

        if top_ex and ex_score >= max(self.EXCLUSION_FLOOR, self.EXCLUSION_RATIO * gr_score):
            buyback = next((g for g in grants if top_ex.id in g.modifies), None)
            if buyback:
                carve_outs = [e for e in exclusions if e.form == buyback.form]
                if carve_outs and score(carve_outs[0]) > score(buyback):
                    return finding("not_covered", 0.55,
                                   f"{top_ex.title} appears to apply. Endorsement {buyback.form} is attached but its "
                                   f"own exclusion ({carve_outs[0].title}) matches the facts more closely.",
                                   [cite(top_ex, "excludes"), cite(carve_outs[0], "excludes")])
                return finding("covered", 0.6,
                               f"{top_ex.title} would apply, but endorsement {buyback.form} on this policy modifies it.",
                               [cite(buyback, "grants"), cite(top_ex, "excludes")],
                               next((self._best_sentence(c, q_tokens) for c in limits if c.form == buyback.form), None))
            margin = ex_score / (gr_score + 1e-6)
            return finding("not_covered", min(0.85, 0.45 + 0.15 * margin),
                           f"The loss description matches {top_ex.form} {top_ex.number} ({top_ex.title}).",
                           [cite(top_ex, "excludes")])
        if top_gr:
            cites = [cite(top_gr, "grants")]
            note = None
            if limits:
                best_limit = max(limits, key=score)
                cites.append(cite(best_limit, "limits"))
                note = self._best_sentence(best_limit, q_tokens)
            return finding("covered", 0.6, f"Loss falls within {top_gr.form} {top_gr.number} ({top_gr.title}) "
                                           "and no exclusion matched the facts strongly.", cites, note)
        return finding("investigate", 0.3, "No insuring agreement in the retrieved policy language clearly applies.", [])

    def assess_indicators(self, ctx: ReviewContext) -> list[Indicator]:
        out = []
        for note in ctx.claim.notes:
            for sentence in split_sentences(note.body):
                for code, pattern in TEXT_INDICATORS.items():
                    if pattern.search(sentence) and code not in {i.code for i in out}:
                        out.append(Indicator(code=code, evidence=sentence))
        return out

    def summarize(self, ctx: ReviewContext, facts: ClaimFacts, findings: list[CoverageFinding],
                  flags: list[Flag]) -> ClaimSummary:
        primary = findings[0]
        cited = ", ".join(c.clause_id for c in primary.citations) or "no clause"
        bullets = [f"What happened: {facts.loss_cause}.",
                   f"Coverage ({primary.coverage_code}): {LABELS[primary.determination]}; relies on {cited}.",
                   primary.rationale]
        if flags:
            bullets.append("Needs attention: " + "; ".join(f.code.replace("_", " ") for f in flags) + ".")
        if facts.open_questions:
            bullets.append("Not yet established: " + "; ".join(facts.open_questions) + ".")
        cause = facts.loss_cause if len(facts.loss_cause) <= 120 else facts.loss_cause[:120].rsplit(" ", 1)[0] + "..."
        return ClaimSummary(headline=f"{cause}: {LABELS[primary.determination]}.", bullets=bullets)
