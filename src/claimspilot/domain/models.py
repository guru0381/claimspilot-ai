"""Domain model.

The claim side mirrors the shape of a core claims system (Claim -> Policy, Exposures,
Notes, Documents, Activities) so the copilot's inputs and outputs map onto entities an
adjuster already works with. The review side is the copilot's typed output contract:
every model call must return one of these schemas or the call is rejected.
"""
from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

# ----------------------------------------------------------------------------- claim file


class Coverage(BaseModel):
    code: str
    name: str
    limit: float | None = None
    deductible: float | None = None


class Policy(BaseModel):
    policy_number: str
    form: str
    line: str
    endorsements: list[str] = []
    effective_date: date
    expiration_date: date
    inception_date: date
    last_coverage_change_date: date | None = None
    status: str = "in_force"
    coverages: list[Coverage] = []
    excluded_drivers: list[str] = []
    insured_item: str = ""
    loss_payee: str | None = None

    def forms_in_force(self) -> list[str]:
        return [self.form, *self.endorsements]

    def coverage(self, code: str) -> Coverage | None:
        return next((c for c in self.coverages if c.code == code), None)


class Exposure(BaseModel):
    id: str
    coverage_code: str
    type: str
    claimant: str
    description: str
    estimate: float | None = None
    reserve: float | None = None


class Note(BaseModel):
    author: str
    date: date
    topic: str
    body: str


class Document(BaseModel):
    name: str
    type: str
    text: str


class PriorClaim(BaseModel):
    date: date
    type: str
    paid: float


class Party(BaseModel):
    name: str
    phone: str | None = None
    email: str | None = None


class Adjuster(BaseModel):
    name: str
    level: str


class Claim(BaseModel):
    claim_number: str
    lob: str
    status: str = "open"
    loss_date: date
    reported_date: date
    loss_location: str
    loss_description: str
    insured: Party
    policy: Policy
    exposures: list[Exposure]
    notes: list[Note] = []
    documents: list[Document] = []
    prior_claims: list[PriorClaim] = []
    facts: dict = {}
    adjuster: Adjuster


# ----------------------------------------------------------------------------- copilot output

Determination = Literal["covered", "not_covered", "investigate"]
CitationRole = Literal["grants", "excludes", "limits", "condition", "guideline"]


class ClaimFacts(BaseModel):
    """Structured reading of the claim file. Produced before any coverage reasoning."""

    loss_cause: str = Field(description="Short plain-language cause of loss, e.g. 'sewer backup through floor drain'.")
    key_facts: list[str] = Field(description="3-6 facts from the file that matter for coverage.")
    policy_language_query: str = Field(
        description="The loss restated in the vocabulary a policy form would use, for retrieval.")
    third_party_at_fault: bool = False
    open_questions: list[str] = Field(default_factory=list, description="Facts the file does not establish.")


class Citation(BaseModel):
    clause_id: str = Field(description="Exact clause id from the evidence, e.g. 'HO-300:I.X3'.")
    quote: str = Field(description="Verbatim text copied from that clause. No paraphrase.")
    role: CitationRole
    verified: bool = False


class CoverageFinding(BaseModel):
    exposure_id: str
    coverage_code: str
    determination: Determination
    confidence: float = Field(ge=0, le=1)
    rationale: str
    citations: list[Citation] = []
    limits_note: str | None = None
    decided_by: str = "model"  # model | rule | baseline | policy-override | adjuster


class Indicator(BaseModel):
    """One Special Investigations Unit indicator found in the file (guideline G.5)."""

    code: str
    evidence: str


class IndicatorList(BaseModel):
    indicators: list[Indicator] = []


class Flag(BaseModel):
    code: str
    severity: Literal["info", "warning", "critical"] = "warning"
    detail: str
    source: Literal["rule", "model", "guardrail", "adjuster"] = "rule"


class ClaimSummary(BaseModel):
    headline: str = Field(description="One sentence an adjuster can read in five seconds.")
    bullets: list[str] = Field(description="3-5 short bullets: what happened, where coverage stands, what is missing.")


class ProposedActivity(BaseModel):
    id: str = ""
    claim_number: str = ""
    run_id: str = ""
    subject: str
    description: str
    priority: Literal["low", "normal", "high", "urgent"] = "normal"
    due_in_days: int = 3
    assigned_role: str = "Adjuster"
    basis: list[str] = []  # clause / guideline ids that justify the action
    status: Literal["pending_approval", "approved", "rejected"] = "pending_approval"
    decided_by: str | None = None
    decided_at: str | None = None
    decision_note: str | None = None


class GuardrailEvent(BaseModel):
    kind: str            # pii_masked | prompt_injection | citation_rejected | decision_downgraded | ...
    severity: Literal["info", "warning", "critical"] = "info"
    detail: str
    location: str = ""


class ReviewResult(BaseModel):
    run_id: str
    claim_number: str
    created_at: str
    reasoner: str
    provider: str
    models: dict[str, str] = {}
    degraded: bool = False
    facts: ClaimFacts
    summary: ClaimSummary
    findings: list[CoverageFinding]
    flags: list[Flag]
    activities: list[ProposedActivity]
    guardrail_events: list[GuardrailEvent]
    retrieved: list[dict] = []
    usage: dict = {}
    client_id: str | None = None          # the workflow profile that governed this review
    checkpoints: list[dict] = []          # every notify / approve control point that fired, in order

    @property
    def primary(self) -> CoverageFinding:
        return self.findings[0]


class Checkpoint(BaseModel):
    """A review that has stopped at a control point and is waiting for a person."""

    id: str
    review_id: str                        # stable across the segments of one review
    claim_number: str
    client_id: str
    stage: str
    label: str
    reason: str
    approver_role: str
    status: Literal["waiting", "approved", "stopped", "superseded"] = "waiting"
    requested_by: str = ""
    created_at: str = ""
    snapshot: dict = {}                   # what the reviewer is shown: facts, findings, flags so far
    memo: dict = {}                       # work already done, so resuming never repeats a model call
    decided_by: str | None = None
    decided_at: str | None = None
    note: str | None = None
    edits: dict = {}


class Alert(BaseModel):
    id: str = ""
    client_id: str
    claim_number: str
    review_id: str
    severity: Literal["info", "warning", "critical"] = "warning"
    title: str
    detail: str
    notify_role: str
    created_at: str = ""
    acknowledged_by: str | None = None
    acknowledged_at: str | None = None


class ReviewOutcome(BaseModel):
    """What starting or resuming a review returns: it finished, it is waiting, or it was stopped."""

    status: Literal["completed", "paused", "stopped"]
    review: ReviewResult | None = None
    checkpoint: Checkpoint | None = None


class Answer(BaseModel):
    answer: str
    citations: list[Citation] = []
    steps: list[dict] = []
    refused: bool = False
