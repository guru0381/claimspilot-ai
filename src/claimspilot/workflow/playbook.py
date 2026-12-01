"""Next-action playbook.

The model analyses; it does not get to invent what the company does next. Actions come
from this table, keyed on the findings and flags of the review, and each one names the
guideline that authorises it. That keeps recommendations consistent across adjusters,
makes them reviewable by claims leadership in one file, and means a manipulated model
cannot propose an action that is not already on the menu.

Everything produced here is a *proposal* with status `pending_approval`.
"""
from __future__ import annotations

from ..domain.models import Claim, ClaimFacts, CoverageFinding, Flag, ProposedActivity
from .rules import NEXT_LEVEL

WATER_WORDS = ("water", "pipe", "sump", "leak", "supply line", "drain")


def plan_actions(claim: Claim, facts: ClaimFacts, findings: list[CoverageFinding], flags: list[Flag]
                 ) -> list[ProposedActivity]:
    codes = {f.code for f in flags}
    primary = findings[0]
    acts: list[ProposedActivity] = []

    def add(subject: str, description: str, basis: list[str], *, priority: str = "normal", due: int = 3,
            role: str = "Adjuster") -> None:
        acts.append(ProposedActivity(subject=subject, description=description, basis=basis, priority=priority,
                                     due_in_days=due, assigned_role=role))

    exclusion_ids = [c.clause_id for f in findings for c in f.citations if c.role in ("excludes", "condition")]

    if "prompt_injection" in codes:
        add("Manually review flagged document",
            "A document on this file contained text addressed to an AI system. It was withheld from the "
            "analysis. Read the original and decide whether the sender should be referred to SIU.",
            ["CG-100:G.15", "CG-100:G.5"], priority="high", due=1)

    if primary.determination == "not_covered":
        add("Issue reservation of rights letter",
            f"Facts indicate a potential coverage issue: {primary.rationale} Send a reservation of rights "
            "letter quoting the policy language and continue the investigation.",
            ["CG-100:G.3", *exclusion_ids][:5], priority="high", due=2)
        add("Request supervisor review of coverage position",
            "An adjuster may not deny a claim alone. Route the coverage analysis and cited clauses to a "
            "supervisor for written approval before any decision is communicated.",
            ["CG-100:G.3"], priority="high", due=3, role="Claims Supervisor")

    if "siu_referral" in codes:
        add("Refer claim to Special Investigations Unit",
            "Two or more referral indicators are present. Complete the SIU referral form and attach the "
            "file notes that document each indicator.", ["CG-100:G.5"], priority="urgent", due=1, role="SIU")
        add("Take recorded statement from insured",
            "Obtain a recorded statement covering the timeline of loss and the points where the file is "
            "inconsistent or incomplete.", ["CG-100:G.9"], priority="high", due=3)

    if "missing_police_report" in codes:
        basis = ["CG-100:G.13"] + (["PA-100:E.2"] if claim.policy.form == "PA-100" else ["HO-300:III.1"])
        add("Obtain police report", "No police report number is on file for this theft or hit-and-run loss. "
            "Request the report number and a copy from the insured.", basis, priority="high", due=2)

    if "late_notice" in codes:
        add("Document reason for late notice",
            "Ask the insured why the loss was reported late and record the answer. Assess whether the delay "
            "prejudiced the investigation.", ["CG-100:G.3", "CG-100:G.5"], due=3)

    if "authority_exceeded" in codes:
        level = NEXT_LEVEL.get(claim.adjuster.level, "next authority level")
        add(f"Route reserve for {level} approval",
            next(f.detail for f in flags if f.code == "authority_exceeded"),
            ["CG-100:G.4"], priority="high", due=2, role=level)

    if "total_loss_candidate" in codes and primary.determination != "not_covered":
        add("Order total loss valuation",
            "Repair estimate is at or above 75% of actual cash value. Order a market valuation report and "
            "explain the salvage and title process to the insured.", ["CG-100:G.6", "PA-100:D.L3"], due=2)
        if claim.policy.loss_payee:
            add("Confirm lienholder payoff", f"Loss payee on the Declarations is {claim.policy.loss_payee}. "
                "Confirm the payoff amount before any total loss settlement.",
                ["CG-100:G.14", "PA-100:F.6"], due=3)

    if "subrogation_potential" in codes and primary.determination == "covered":
        add("Send notice to Subrogation Unit",
            "A third party appears to be at fault. Put the other party or their carrier on notice and "
            "preserve the police report and photographs.", ["CG-100:G.7"], due=5, role="Subrogation")

    if "injury_exposure" in codes:
        add("Confirm bodily injury exposure handling level",
            "Check whether the injured party is a minor, hospitalised or represented by an attorney; if so the "
            "exposure must be handled by an Adjuster II or above.", ["CG-100:G.8"], priority="high", due=2)

    if primary.determination == "covered":
        if claim.lob == "personal_auto" and claim.policy.coverage("RENTAL"):
            add("Authorise rental vehicle",
                "Policy includes rental reimbursement and the physical damage loss appears payable. Record "
                "the daily rate, start date and expected end date.", ["CG-100:G.11", "PA-210:1"], due=1)
        if claim.lob == "homeowners" and any(w in facts.loss_cause.lower() for w in WATER_WORDS):
            add("Confirm water mitigation and source documentation",
                "Verify that a mitigation vendor attended within 24 hours and that the file records the source "
                "of the water and how long it was present.", ["CG-100:G.10"], priority="high", due=1)
        add("Send written acknowledgment and review estimate",
            "Coverage appears to apply. Send the written acknowledgment, apply the deductible shown in the "
            "Declarations and review the estimate.", ["CG-100:G.1", "CG-100:G.12"], due=3)

    if primary.determination == "investigate" and "siu_referral" not in codes:
        questions = "; ".join(facts.open_questions[:3]) or "the facts needed to apply the policy language"
        add("Obtain information needed for coverage decision",
            f"The file does not yet establish: {questions}.", ["CG-100:G.2", "CG-100:G.9"], due=3)

    for i, act in enumerate(acts, start=1):
        act.claim_number = claim.claim_number
        act.id = f"{claim.claim_number}-A{i}"
    return acts
