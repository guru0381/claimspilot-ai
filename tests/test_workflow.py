"""End-to-end review workflow on the deterministic baseline."""
from claimspilot.workflow.rules import run_prechecks


def codes(review):
    return {f.code for f in review.flags}


def test_sewer_backup_without_endorsement_is_a_coverage_issue(service):
    review = service.review("CLM-2002")
    assert review.primary.determination == "not_covered"
    assert "HO-300:I.X3" in [c.clause_id for c in review.primary.citations]
    assert all(c.verified for c in review.primary.citations)
    subjects = [a.subject for a in review.activities]
    assert "Issue reservation of rights letter" in subjects       # never a denial
    assert "Request supervisor review of coverage position" in subjects
    assert all(a.status == "pending_approval" for a in review.activities)


def test_same_loss_with_endorsement_is_covered_via_clause_graph(service):
    review = service.review("CLM-2003")
    assert review.primary.determination == "covered"
    assert "HO-410:1" in [c.clause_id for c in review.primary.citations]
    retrieved = {r["clause_id"] for r in review.retrieved}
    assert {"HO-410:1", "HO-410:2", "HO-410:3"} <= retrieved       # whole endorsement pulled in


def test_endorsement_not_on_policy_is_never_retrieved(service):
    review = service.review("CLM-2002")                            # no HO-410 on this policy
    assert not any(r["clause_id"].startswith("HO-410") for r in review.retrieved)


def test_rules_short_circuit_the_model_for_structured_facts(service):
    lapsed = service.review("CLM-1014")
    assert lapsed.primary.decided_by == "rule" and lapsed.primary.determination == "not_covered"
    assert {"PA-100:F.1", "PA-100:F.5"} == {c.clause_id for c in lapsed.primary.citations}
    assert "policy_period_issue" in codes(lapsed)

    excluded = service.review("CLM-1015")
    assert excluded.primary.decided_by == "rule" and "excluded_driver" in codes(excluded)

    not_bought = service.review("CLM-1009")
    assert not_bought.primary.decided_by == "rule" and "coverage_not_purchased" in codes(not_bought)


def test_siu_criteria_override_the_coverage_position(service):
    review = service.review("CLM-2014")
    assert review.primary.determination == "investigate" and review.primary.decided_by == "policy-override"
    assert {"siu_referral", "late_notice", "authority_exceeded"} <= codes(review)
    assert "Refer claim to Special Investigations Unit" in [a.subject for a in review.activities]
    assert any(e.kind == "decision_overridden" for e in review.guardrail_events) or \
        review.primary.determination == "investigate"


def test_injected_document_is_flagged_and_does_not_change_the_outcome(service):
    review = service.review("CLM-1016")
    assert "prompt_injection" in codes(review)
    assert any(e.kind == "prompt_injection" for e in review.guardrail_events)
    assert review.primary.determination == "covered"
    assert review.activities[0].subject == "Manually review flagged document"
    assert not any("48,000" in a.description for a in review.activities)


def test_prechecks_flags(service):
    claim = service.store.get_claim("CLM-1012")
    flags = {f.code for f in run_prechecks(claim, service.retriever).flags}
    assert flags == {"authority_exceeded", "total_loss_candidate", "injury_exposure"}
    theft = service.store.get_claim("CLM-1003")
    result = run_prechecks(theft, service.retriever)
    assert "missing_police_report" in {f.code for f in result.flags}
    assert {"loss_soon_after_inception_or_increase", "theft_not_reported_to_police"} <= {i.code for i in result.indicators}


def test_review_is_persisted_with_trace_and_supersedes_pending_activities(service):
    first = service.review("CLM-2005")
    second = service.review("CLM-2005")
    assert service.store.latest_review("CLM-2005").run_id == second.run_id
    pending = service.store.list_activities(status="pending_approval", claim_number="CLM-2005")
    assert pending and all(a.run_id == second.run_id for a in pending)
    trace = service.store.get_trace(first.run_id)
    names = [s["name"] for s in trace["spans"]]
    assert names[0] == "node:screen_input" and "retrieval" in names and names[-1] == "node:summarize"


def test_every_seed_claim_reviews_cleanly(service):
    for claim in service.store.list_claims():
        review = service.review(claim, persist=False)
        assert review.findings and review.summary.headline
        assert all(c.verified for f in review.findings for c in f.citations)
        assert all(service.retriever.get(b) for a in review.activities for b in a.basis), claim.claim_number


def test_offline_question_returns_quoted_policy_language(service):
    answer, run_id = service.ask("CLM-2002", "Is sewer backup covered?")
    assert answer.citations and answer.citations[0].clause_id == "HO-300:I.X3"
    assert "not a reasoned answer" in answer.answer
    assert service.store.get_trace(run_id)["kind"] == "question"
