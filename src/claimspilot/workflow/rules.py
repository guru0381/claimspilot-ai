"""Deterministic checks that run before any model is called.

Some coverage questions are not language questions. Whether the loss date falls inside
the policy period, whether the coverage was purchased, whether the driver is excluded,
whether an estimate exceeds the adjuster's authority: these are comparisons on
structured fields from the system of record. They are answered here with code, so they
are exact, free, auditable, and identical on every run. The model is reserved for the
part that needs reading comprehension.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..domain.models import Citation, Claim, CoverageFinding, Exposure, Flag, Indicator
from ..rag.corpus import Clause
from ..rag.retriever import HybridRetriever
from ..rag.text import split_sentences

AUTHORITY_LIMITS = {"Adjuster I": 7_500, "Adjuster II": 25_000, "Claims Supervisor": 100_000}
NEXT_LEVEL = {"Adjuster I": "Adjuster II", "Adjuster II": "Claims Supervisor",
              "Claims Supervisor": "Claims Director"}
LATE_NOTICE_DAYS = 30
SIU_WINDOW_DAYS = 30
TOTAL_LOSS_RATIO = 0.75
SIU_THRESHOLD = 2

THEFT = re.compile(r"\b(theft|stolen|stole|burglar\w*|break-in|broke into|disappeared|was taken from|were taken from)\b", re.I)
HIT_AND_RUN = re.compile(r"hit[- ]and[- ]run|left the scene|fled the scene|vehicle that hit it was gone", re.I)

PERIOD_CLAUSE = {"PA-100": "PA-100:F.1", "HO-300": "HO-300:III.8"}


@dataclass
class RuleStop:
    """A structured-data fact that settles coverage for an exposure without a model."""

    code: str
    detail: str
    clause_ids: list[str]


@dataclass
class PrecheckResult:
    stops: dict[str, RuleStop] = field(default_factory=dict)   # exposure id -> stop
    flags: list[Flag] = field(default_factory=list)
    indicators: list[Indicator] = field(default_factory=list)


def first_sentence(clause: Clause) -> str:
    return split_sentences(clause.text)[0]


def grant_clause_for(retriever: HybridRetriever, form: str, coverage_code: str) -> Clause | None:
    return next((c for c in retriever.clauses
                 if c.form == form and c.type == "insuring_agreement" and coverage_code in c.coverage), None)


def run_prechecks(claim: Claim, retriever: HybridRetriever) -> PrecheckResult:
    result = PrecheckResult()
    policy = claim.policy

    # --- facts that settle coverage for every exposure
    blanket: RuleStop | None = None
    if not (policy.effective_date <= claim.loss_date < policy.expiration_date):
        clause_ids = [PERIOD_CLAUSE.get(policy.form, "")]
        if policy.status == "cancelled" and policy.form == "PA-100":
            clause_ids.append("PA-100:F.5")
        blanket = RuleStop(
            code="policy_period_issue",
            detail=(f"Loss date {claim.loss_date} is outside the policy period "
                    f"{policy.effective_date} to {policy.expiration_date} (policy status: {policy.status})."),
            clause_ids=[c for c in clause_ids if c])
    elif (driver := claim.facts.get("driver")) and driver in policy.excluded_drivers:
        blanket = RuleStop(code="excluded_driver",
                           detail=f"{driver} was driving and is listed in the Declarations as an excluded driver.",
                           clause_ids=["PA-100:F.7"])
    if blanket:
        result.flags.append(Flag(code=blanket.code, severity="critical", detail=blanket.detail))

    for exposure in claim.exposures:
        if blanket:
            result.stops[exposure.id] = blanket
        elif policy.coverage(exposure.coverage_code) is None:
            grant = grant_clause_for(retriever, policy.form, exposure.coverage_code)
            stop = RuleStop(code="coverage_not_purchased",
                            detail=(f"Coverage {exposure.coverage_code} is not shown in the Declarations for policy "
                                    f"{policy.policy_number}."),
                            clause_ids=[grant.id] if grant else [])
            result.stops[exposure.id] = stop
            result.flags.append(Flag(code=stop.code, severity="critical", detail=stop.detail))

    # --- handling flags
    days_to_report = (claim.reported_date - claim.loss_date).days
    if days_to_report > LATE_NOTICE_DAYS:
        result.flags.append(Flag(code="late_notice",
                                 detail=f"Reported {days_to_report} days after the date of loss."))

    limit = AUTHORITY_LIMITS.get(claim.adjuster.level)
    over = [e for e in claim.exposures if limit is not None and (e.estimate or 0) > limit]
    if over:
        worst = max(over, key=lambda e: e.estimate or 0)
        result.flags.append(Flag(
            code="authority_exceeded",
            detail=(f"Estimate ${worst.estimate:,.0f} on {worst.id} exceeds {claim.adjuster.level} authority of "
                    f"${limit:,.0f}; needs {NEXT_LEVEL.get(claim.adjuster.level, 'next-level')} approval.")))

    acv, estimate = claim.facts.get("vehicle_acv"), claim.facts.get("repair_estimate")
    if acv and estimate and estimate / acv >= TOTAL_LOSS_RATIO:
        result.flags.append(Flag(code="total_loss_candidate",
                                 detail=f"Repair estimate is {estimate / acv:.0%} of actual cash value (${acv:,.0f})."))

    if any(e.type == "bodily_injury" for e in claim.exposures):
        result.flags.append(Flag(code="injury_exposure", detail="A bodily injury exposure is open on this claim."))

    no_report = not claim.facts.get("police_report")
    is_theft = bool(THEFT.search(claim.loss_description))
    if no_report and (is_theft or HIT_AND_RUN.search(claim.loss_description)):
        result.flags.append(Flag(code="missing_police_report",
                                 detail="Theft or hit-and-run loss with no police report number on file."))

    # --- SIU indicators that can be read from structured data (guideline G.5)
    anchors = [d for d in (policy.inception_date, policy.last_coverage_change_date) if d]
    recent = [d for d in anchors if 0 <= (claim.loss_date - d).days <= SIU_WINDOW_DAYS]
    if recent:
        kind = "an increase in coverage" if policy.last_coverage_change_date in recent else "policy inception"
        result.indicators.append(Indicator(
            code="loss_soon_after_inception_or_increase",
            evidence=f"Loss occurred {(claim.loss_date - max(recent)).days} days after {kind}."))
    if days_to_report > LATE_NOTICE_DAYS:
        result.indicators.append(Indicator(code="late_report",
                                           evidence=f"Reported {days_to_report} days after the loss."))
    if is_theft and no_report:
        result.indicators.append(Indicator(code="theft_not_reported_to_police",
                                           evidence="No police report number is recorded for this theft."))
    similar = [p for p in claim.prior_claims
               if (claim.loss_date - p.date).days <= 36 * 30 and (not is_theft or p.type == "theft")]
    if len(similar) >= 2:
        result.indicators.append(Indicator(code="prior_similar_claims",
                                           evidence=f"{len(similar)} prior similar claims in the last 36 months."))
    return result


def finding_from_stop(exposure: Exposure, stop: RuleStop, retriever: HybridRetriever) -> CoverageFinding:
    citations = []
    for clause_id in stop.clause_ids:
        clause = retriever.get(clause_id)
        if clause:
            role = "excludes" if clause.type == "exclusion" else "condition"
            citations.append(Citation(clause_id=clause.id, quote=first_sentence(clause), role=role))
    return CoverageFinding(exposure_id=exposure.id, coverage_code=exposure.coverage_code,
                           determination="not_covered", confidence=0.97, rationale=stop.detail,
                           citations=citations, decided_by="rule")
