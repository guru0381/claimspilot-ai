"""Client-configurable control points: profile logic, pause and resume, human edits."""
import pytest

from claimspilot.controls.profile import (
    CheckpointRule,
    ClientProfile,
    Condition,
    Signals,
    load_profiles,
)
from claimspilot.service import CheckpointError

SUPERVISOR = {"user": "Elena Sokolova", "role": "Claims Supervisor"}
ADJUSTER = {"user": "Priya Nair", "role": "Adjuster I"}


def run_through(service, claim, client_id, **decision):
    """Start a governed review and approve every control point; return (outcome, stages paused at)."""
    outcome, stages = service.start_review(claim, client_id=client_id, user="Priya Nair"), []
    while outcome.status == "paused":
        stages.append(outcome.checkpoint.stage)
        outcome = service.decide_checkpoint(outcome.checkpoint.id, approve=True, **{**SUPERVISOR, **decision})
    return outcome, stages


# ------------------------------------------------------------------ profile logic


def test_condition_fields_are_anded_and_explained():
    cond = Condition(determination=["not_covered"], estimate_over=10_000)
    small = Signals("homeowners", 5_000, determinations=["not_covered"])
    large = Signals("homeowners", 14_800, determinations=["not_covered"])
    assert cond.explain(small) is None
    assert "over $10,000" in cond.explain(large) and "not covered" in cond.explain(large)
    assert Condition().explain(small) == "applies to every claim" and Condition().is_always()
    assert Condition(confidence_below=0.7).explain(Signals("homeowners", 0)) is None     # unknown is not "low"


def test_strictest_matching_rule_wins_and_higher_approver_wins_ties():
    profile = ClientProfile(id="demo", name="Demo", checkpoints=[
        CheckpointRule(stage="coverage", mode="notify"),
        CheckpointRule(stage="coverage", mode="approve", approver_role="Adjuster I", when=Condition(determination=["not_covered"])),
        CheckpointRule(stage="coverage", mode="approve", approver_role="Claims Supervisor", when=Condition(estimate_over=25_000)),
    ])
    assert profile.decide("coverage", Signals("homeowners", 1_000, determinations=["covered"])).mode == "notify"
    assert profile.decide("coverage", Signals("homeowners", 1_000, determinations=["not_covered"])).approver_role == "Adjuster I"
    assert profile.decide("coverage", Signals("homeowners", 40_000, determinations=["not_covered"])).approver_role == "Claims Supervisor"
    assert profile.decide("facts", Signals("homeowners", 40_000)).mode == "auto"


def test_shipped_profiles_load_and_bad_profiles_are_rejected(settings):
    profiles = {p.id: p for p in load_profiles(settings.routing_file.parent / "clients")}
    assert profiles["northgate"].stage_summary() == {"intake": "approve", "facts": "approve", "coverage": "approve", "referral": "approve"}
    assert profiles["quickline"].stage_summary()["facts"] == "auto"
    with pytest.raises(ValueError):
        CheckpointRule(stage="coverage", mode="approve", approver_role="Intern")
    with pytest.raises(ValueError):
        ClientProfile(id="Bad Id!", name="x")


# ------------------------------------------------------------------ pause, decide, resume


def test_balanced_profile_pauses_on_an_adverse_position_then_completes(service):
    paused = service.start_review("CLM-2002", client_id="harborline", user="Priya Nair")
    assert paused.status == "paused" and paused.checkpoint.stage == "coverage"
    assert "not covered" in paused.checkpoint.reason and paused.checkpoint.approver_role == "Adjuster I"
    assert service.store.latest_review("CLM-2002") is None                      # nothing proposed yet
    assert not service.store.list_activities(claim_number="CLM-2002")

    done = service.decide_checkpoint(paused.checkpoint.id, approve=True, note="Agree with the analysis.", **ADJUSTER)
    assert done.status == "completed" and done.review.client_id == "harborline"
    record = done.review.checkpoints[-1]
    assert record["decision"] == "approved" and record["decided_by"] == "Priya Nair (Adjuster I)"
    assert service.store.list_activities(status="pending_approval", claim_number="CLM-2002")
    assert service.store.get_checkpoint(paused.checkpoint.id).status == "approved"


def test_straight_through_profile_does_not_pause_but_alerts(service):
    outcome = service.start_review("CLM-2002", client_id="quickline", user="Priya Nair")
    assert outcome.status == "completed" and outcome.review.checkpoints[0]["decision"] == "notified"
    assert any(a.title == "Potential coverage issue" for a in service.store.list_alerts())
    assert not service.store.list_checkpoints(status="waiting")


def test_conservative_profile_stops_at_facts_and_coverage(service):
    outcome, stages = run_through(service, "CLM-2005", "northgate")
    assert stages == ["facts", "coverage"] and outcome.status == "completed"
    assert [h["stage"] for h in outcome.review.checkpoints] == ["facts", "coverage"]


def test_governed_and_ungated_reviews_agree_when_nothing_is_changed(service):
    for claim in ("CLM-1001", "CLM-2003", "CLM-2014", "CLM-1014"):
        plain = service.review(claim, persist=False)
        governed, _ = run_through(service, claim, "northgate")
        assert governed.review.primary.determination == plain.primary.determination, claim
        assert [a.subject for a in governed.review.activities] == [a.subject for a in plain.activities], claim
        assert {f.code for f in governed.review.flags} == {f.code for f in plain.flags}, claim


def test_approver_role_is_enforced_and_decisions_are_final(service):
    paused = service.start_review("CLM-2004", client_id="northgate", user="Priya Nair")     # facts: Adjuster I
    paused = service.decide_checkpoint(paused.checkpoint.id, approve=True, **ADJUSTER)
    paused = service.decide_checkpoint(paused.checkpoint.id, approve=True, **ADJUSTER) \
        if paused.checkpoint.approver_role == "Adjuster I" else paused
    big = service.start_review("CLM-2011", client_id="harborline", user="Priya Nair")       # $52,000: supervisor
    assert big.checkpoint.approver_role == "Claims Supervisor"
    with pytest.raises(CheckpointError) as refused:
        service.decide_checkpoint(big.checkpoint.id, approve=True, **ADJUSTER)
    assert refused.value.status == 403
    service.decide_checkpoint(big.checkpoint.id, approve=True, **SUPERVISOR)
    with pytest.raises(CheckpointError) as twice:
        service.decide_checkpoint(big.checkpoint.id, approve=True, **SUPERVISOR)
    assert twice.value.status == 409


def test_stopping_a_review_proposes_nothing(service):
    paused = service.start_review("CLM-2002", client_id="harborline", user="Priya Nair")
    stopped = service.decide_checkpoint(paused.checkpoint.id, approve=False, note="Wrong claim opened.", **ADJUSTER)
    assert stopped.status == "stopped" and stopped.review is None
    assert service.store.latest_review("CLM-2002") is None and not service.store.list_activities(claim_number="CLM-2002")


def test_a_new_review_supersedes_a_waiting_checkpoint(service):
    first = service.start_review("CLM-2002", client_id="harborline", user="Priya Nair")
    second = service.start_review("CLM-2002", client_id="harborline", user="Priya Nair")
    assert service.store.get_checkpoint(first.checkpoint.id).status == "superseded"
    assert [c.id for c in service.store.list_checkpoints(status="waiting")] == [second.checkpoint.id]


# ------------------------------------------------------------------ human changes


def test_adjuster_can_overrule_the_coverage_position_with_a_reason(service):
    paused = service.start_review("CLM-2005", client_id="harborline", user="Priya Nair")    # baseline wrongly says not covered
    assert paused.checkpoint.snapshot["findings"][0]["determination"] == "not_covered"
    with pytest.raises(CheckpointError) as no_reason:
        service.decide_checkpoint(paused.checkpoint.id, approve=True, **ADJUSTER,
                                  edits={"overrides": [{"exposure_id": "EXP-1", "determination": "covered", "note": ""}]})
    assert no_reason.value.status == 422

    done = service.decide_checkpoint(paused.checkpoint.id, approve=True, **ADJUSTER, edits={"overrides": [
        {"exposure_id": "EXP-1", "determination": "covered", "note": "Sudden supply line failure; home was occupied."}]})
    finding = done.review.primary
    assert finding.determination == "covered" and finding.decided_by == "adjuster"
    assert "Sudden supply line failure" in finding.rationale and "copilot's analysis was 'not covered'" in finding.rationale
    subjects = [a.subject for a in done.review.activities]
    assert "Issue reservation of rights letter" not in subjects and "Send written acknowledgment and review estimate" in subjects
    assert done.review.checkpoints[-1]["decision"] == "approved_with_changes"
    assert any(e.kind == "human_override" for e in done.review.guardrail_events)


def test_edited_facts_drive_the_rest_of_the_review(service):
    paused = service.start_review("CLM-2005", client_id="northgate", user="Priya Nair")
    assert paused.checkpoint.stage == "facts"
    with pytest.raises(CheckpointError):
        service.decide_checkpoint(paused.checkpoint.id, approve=True, **ADJUSTER, edits={"key_facts": []})
    nxt = service.decide_checkpoint(paused.checkpoint.id, approve=True, **ADJUSTER, edits={
        "loss_cause": "Sewer backup through the basement floor drain", "third_party_at_fault": True})
    assert nxt.status == "paused" and nxt.checkpoint.stage == "coverage"
    assert nxt.checkpoint.snapshot["facts"]["loss_cause"] == "Sewer backup through the basement floor drain"
    assert "subrogation_potential" in {f["code"] for f in nxt.checkpoint.snapshot["flags"]}
    done = service.decide_checkpoint(nxt.checkpoint.id, approve=True, **SUPERVISOR)
    assert done.review.facts.loss_cause == "Sewer backup through the basement floor drain"
    assert "loss cause edited" in done.review.checkpoints[0]["changes"]


def test_supervisor_can_decline_an_siu_referral_with_a_reason(service):
    paused = service.start_review("CLM-2014", client_id="harborline", user="Marcus Webb")
    paused = service.decide_checkpoint(paused.checkpoint.id, approve=True, **SUPERVISOR)       # coverage (large loss)
    assert paused.checkpoint.stage == "referral" and len(paused.checkpoint.snapshot["indicators"]) >= 2
    with pytest.raises(CheckpointError):
        service.decide_checkpoint(paused.checkpoint.id, approve=True, **SUPERVISOR, edits={"decline_referral": True})
    done = service.decide_checkpoint(paused.checkpoint.id, approve=True, **SUPERVISOR, edits={
        "decline_referral": True, "note": "Insured produced receipts and travel records on 07/30."})
    codes = {f.code for f in done.review.flags}
    assert "siu_referral_declined" in codes and "siu_referral" not in codes
    assert "Refer claim to Special Investigations Unit" not in [a.subject for a in done.review.activities]
    assert done.review.primary.decided_by != "policy-override"

    confirmed, _ = run_through(service, "CLM-2014", "harborline")
    assert "Refer claim to Special Investigations Unit" in [a.subject for a in confirmed.review.activities]


# ------------------------------------------------------------------ model path


def test_resuming_never_repeats_a_model_call_and_masks_what_a_person_typed(make_llm_service):
    facts = {"loss_cause": "burst supply line", "key_facts": ["Line split suddenly."], "third_party_at_fault": False,
             "policy_language_query": "sudden and accidental discharge of water from a plumbing system", "open_questions": []}
    coverage = {"determination": "covered", "confidence": 0.9, "rationale": "Sudden discharge is an insured peril.",
                "citations": [{"clause_id": "HO-300:I.P1", "role": "grants",
                               "quote": "sudden and accidental discharge or overflow of water or steam"}]}
    script = {"ClaimFacts": facts, "CoverageOutput": coverage, "IndicatorList": {"indicators": []},
              "ClaimSummary": {"headline": "Burst supply line; covered.", "bullets": ["Sudden discharge."]}}
    svc, provider = make_llm_service(lambda key, *a: script[key])

    paused = svc.start_review("CLM-2005", client_id="northgate", user="Priya Nair")
    assert paused.checkpoint.stage == "facts" and len(provider.calls) == 1
    paused = svc.decide_checkpoint(paused.checkpoint.id, approve=True, **ADJUSTER,
                                   edits={"key_facts": ["Line split suddenly.", "Insured reachable on 617-555-0138."]})
    assert paused.checkpoint.stage == "coverage" and len(provider.calls) == 2       # facts were not re-extracted
    done = svc.decide_checkpoint(paused.checkpoint.id, approve=True, **SUPERVISOR)
    assert done.status == "completed" and len(provider.calls) == 4                  # + indicators + summary, nothing repeated
    assert done.review.usage["llm_calls"] == 4 and done.review.primary.determination == "covered"
    assert "617-555-0138" not in provider.prompt_text()                             # the typed phone number was masked
    assert "617-555-0138" in " ".join(done.review.facts.key_facts) or "[PHONE" in " ".join(done.review.facts.key_facts)
