"""Client workflow profiles: where a carrier wants a person in the loop.

Carriers already run claims on configurable controls. Authority limits decide who may
set a reserve or issue a payment, and business rules decide what gets routed for
approval. A copilot that ignores that, and offers one hard-coded amount of autonomy,
does not fit any of them. So the amount of control is configuration, per client.

A profile says, for each of four stages of a review, whether the workflow should

    auto      carry on,
    notify    carry on and raise an alert, or
    approve   stop and wait for a person with a given role,

and under which conditions. Conditions are risk-based (line of business, estimate,
determination, confidence, flags, model fallback) because the useful question is never
"always or never" but "for which claims".

What a profile cannot do: remove the approval of proposed activities at the end of a
review. A client can add control points; it cannot configure the last one away.
"""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, field_validator

Stage = Literal["intake", "facts", "coverage", "referral"]
Mode = Literal["auto", "notify", "approve"]

STAGES: tuple[Stage, ...] = ("intake", "facts", "coverage", "referral")
STAGE_LABELS = {
    "intake": "Intake screening",
    "facts": "Facts of loss",
    "coverage": "Coverage position",
    "referral": "SIU referral",
}
MODE_RANK = {"auto": 0, "notify": 1, "approve": 2}
ROLE_RANK = {"Adjuster I": 1, "Adjuster II": 2, "Claims Supervisor": 3, "Claims Director": 4}


@dataclass
class Signals:
    """What is known about a review at the moment a stage is evaluated."""

    lob: str
    max_estimate: float
    flags: set[str] = field(default_factory=set)
    determinations: list[str] = field(default_factory=list)   # empty before coverage analysis
    min_confidence: float | None = None
    degraded: bool = False


class Condition(BaseModel):
    """Every field that is set must hold. A condition with nothing set always holds."""

    lob: list[str] | None = None
    estimate_over: float | None = Field(default=None, ge=0)
    determination: list[Literal["covered", "not_covered", "investigate"]] | None = None
    confidence_below: float | None = Field(default=None, ge=0, le=1)
    flags_any: list[str] | None = None
    degraded: bool | None = None

    def is_always(self) -> bool:
        return not self.model_dump(exclude_none=True)

    def explain(self, s: Signals) -> str | None:
        """A plain-language reason if the condition holds for these signals, else None."""
        reasons: list[str] = []
        if self.lob is not None:
            if s.lob not in self.lob:
                return None
            reasons.append(f"line of business is {s.lob.replace('_', ' ')}")
        if self.estimate_over is not None:
            if s.max_estimate <= self.estimate_over:
                return None
            reasons.append(f"estimate ${s.max_estimate:,.0f} is over ${self.estimate_over:,.0f}")
        if self.determination is not None:
            hit = [d for d in s.determinations if d in self.determination]
            if not hit:
                return None
            reasons.append(f"coverage position is '{hit[0].replace('_', ' ')}'")
        if self.confidence_below is not None:
            if s.min_confidence is None or s.min_confidence >= self.confidence_below:
                return None
            reasons.append(f"confidence {s.min_confidence:.2f} is below {self.confidence_below:.2f}")
        if self.flags_any is not None:
            hit = sorted(set(self.flags_any) & s.flags)
            if not hit:
                return None
            reasons.append("flagged: " + ", ".join(h.replace("_", " ") for h in hit))
        if self.degraded is not None:
            if s.degraded != self.degraded:
                return None
            reasons.append("a model call failed and the rules baseline was used")
        return "; ".join(reasons) if reasons else "applies to every claim"

    def describe(self) -> str:
        """The condition itself in words, for the settings screen."""
        parts = []
        if self.lob:
            parts.append("line is " + " or ".join(v.replace("_", " ") for v in self.lob))
        if self.estimate_over is not None:
            parts.append(f"estimate over ${self.estimate_over:,.0f}")
        if self.determination:
            parts.append("position is " + " or ".join(d.replace("_", " ") for d in self.determination))
        if self.confidence_below is not None:
            parts.append(f"confidence below {self.confidence_below:.2f}")
        if self.flags_any:
            parts.append("flagged " + " or ".join(f.replace("_", " ") for f in self.flags_any))
        if self.degraded is not None:
            parts.append("model fallback occurred" if self.degraded else "no model fallback")
        return " and ".join(parts) if parts else "every claim"


def _check_role(value: str) -> str:
    if value not in ROLE_RANK:
        raise ValueError(f"unknown role '{value}'; use one of {', '.join(ROLE_RANK)}")
    return value


class CheckpointRule(BaseModel):
    stage: Stage
    mode: Mode
    when: Condition = Condition()
    approver_role: str = "Adjuster I"
    label: str = ""

    _role = field_validator("approver_role")(_check_role)


class AlertRule(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    when: Condition
    severity: Literal["info", "warning", "critical"] = "warning"
    notify_role: str = "Claims Supervisor"

    _role = field_validator("notify_role")(_check_role)


@dataclass
class GateDecision:
    stage: str
    mode: str
    reason: str = ""
    approver_role: str = ""
    label: str = ""


class ClientProfile(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,39}$")
    name: str = Field(min_length=2, max_length=80)
    description: str = ""
    checkpoints: list[CheckpointRule] = []
    alerts: list[AlertRule] = []

    def decide(self, stage: str, signals: Signals) -> GateDecision:
        """Rules for a stage are alternatives: the strictest matching one wins. Among matching
        approval rules the highest approver role wins, so a large-loss rule can raise the bar
        that a general rule set."""
        best: GateDecision | None = None
        for rule in self.checkpoints:
            if rule.stage != stage:
                continue
            reason = rule.when.explain(signals)
            if reason is None:
                continue
            candidate = GateDecision(stage, rule.mode, reason, rule.approver_role, rule.label or STAGE_LABELS[stage])
            if best is None or _stricter(candidate, best):
                best = candidate
        return best or GateDecision(stage, "auto")

    def stage_summary(self) -> dict[str, str]:
        """Strictest configured mode per stage, for display."""
        out = {s: "auto" for s in STAGES}
        for rule in self.checkpoints:
            if MODE_RANK[rule.mode] > MODE_RANK[out[rule.stage]]:
                out[rule.stage] = rule.mode
        return out


def _stricter(a: GateDecision, b: GateDecision) -> bool:
    if MODE_RANK[a.mode] != MODE_RANK[b.mode]:
        return MODE_RANK[a.mode] > MODE_RANK[b.mode]
    return a.mode == "approve" and ROLE_RANK[a.approver_role] > ROLE_RANK[b.approver_role]


def load_profiles(folder: Path) -> list[ClientProfile]:
    """Read the shipped profiles. Files are validated on load, so a bad edit fails loudly."""
    profiles = [ClientProfile.model_validate(tomllib.loads(path.read_text())) for path in sorted(folder.glob("*.toml"))]
    ids = [p.id for p in profiles]
    if len(ids) != len(set(ids)):
        raise ValueError(f"duplicate client ids in {folder}")
    return profiles
