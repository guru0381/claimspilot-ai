"""The model path, exercised with a scripted provider (no network)."""
from types import SimpleNamespace

from conftest import LLMError, ToolCall

from claimspilot.llm.anthropic_provider import AnthropicProvider
from claimspilot.llm.base import Message, ToolSpec
from claimspilot.llm.openai_provider import OpenAIProvider

WATER_QUOTE = "water or water-borne material which backs up through sewers or drains"

FACTS = {"loss_cause": "sewer backup through basement floor drain", "key_facts": ["Municipal sewer surcharged."],
         "policy_language_query": "water which backs up through sewers or drains", "third_party_at_fault": False,
         "open_questions": []}
SUMMARY = {"headline": "Sewer backup; water damage exclusion applies.", "bullets": ["Backup through floor drain."]}


def script_with(coverage):
    def script(key, system, messages, tools):
        return {"ClaimFacts": FACTS, "CoverageOutput": coverage, "IndicatorList": {"indicators": []},
                "ClaimSummary": SUMMARY}[key]
    return script


def test_model_review_routes_tasks_and_verifies_citations(make_llm_service):
    svc, provider = make_llm_service(script_with({
        "determination": "not_covered", "confidence": 0.9, "rationale": "Backup through a drain is excluded.",
        "citations": [{"clause_id": "HO-300:I.X3", "quote": WATER_QUOTE, "role": "excludes"}]}))
    review = svc.review("CLM-2002")
    assert review.reasoner == "llm:anthropic" and not review.degraded
    assert review.primary.determination == "not_covered" and review.primary.citations[0].verified
    # each task went to the model configured for it
    models = {c["model"] for c in provider.calls}
    assert models == {"claude-haiku-5-5", "claude-sonnet-5-5"}
    assert review.usage["llm_calls"] == 4 and review.usage["cost_usd"] > 0


def test_hallucinated_citation_downgrades_the_decision(make_llm_service):
    svc, _ = make_llm_service(script_with({
        "determination": "covered", "confidence": 0.95, "rationale": "Covered in full.",
        "citations": [{"clause_id": "HO-300:I.X3", "quote": "sewer backup losses are covered without limit",
                       "role": "grants"}]}))
    review = svc.review("CLM-2002")
    assert review.primary.determination == "investigate"
    kinds = [e.kind for e in review.guardrail_events]
    assert "citation_rejected" in kinds and "decision_downgraded" in kinds


def test_citing_a_clause_that_was_not_retrieved_is_rejected(make_llm_service):
    svc, _ = make_llm_service(script_with({
        "determination": "covered", "confidence": 0.9, "rationale": "Endorsement buys back the exclusion.",
        "citations": [{"clause_id": "HO-410:1", "quote": "We insure for direct physical loss, not caused by the "
                       "negligence of an insured", "role": "grants"}]}))
    review = svc.review("CLM-2002")       # HO-410 is not on this policy, so it is not in evidence
    assert review.primary.determination == "investigate"


def test_invalid_output_is_repaired_once_then_accepted(make_llm_service):
    attempts = {"n": 0}

    def script(key, system, messages, tools):
        if key == "CoverageOutput":
            attempts["n"] += 1
            if attempts["n"] == 1:
                return {"determination": "definitely", "confidence": 3, "rationale": "x", "citations": []}
            return {"determination": "not_covered", "confidence": 0.8, "rationale": "Excluded.",
                    "citations": [{"clause_id": "HO-300:I.X3", "quote": WATER_QUOTE, "role": "excludes"}]}
        return script_with({})(key, system, messages, tools)

    svc, provider = make_llm_service(script)
    review = svc.review("CLM-2002")
    assert attempts["n"] == 2 and review.primary.determination == "not_covered" and not review.degraded
    repair_turn = [c for c in provider.calls if any(m.role == "tool" for m in c["messages"])]
    assert repair_turn and "validation errors" in repair_turn[0]["messages"][-1].content


def test_provider_outage_falls_back_to_baseline_and_says_so(make_llm_service):
    svc, _ = make_llm_service(lambda *a: LLMError("503 overloaded"))
    review = svc.review("CLM-2002")
    assert review.degraded and review.primary.determination == "not_covered"
    assert any(e.kind == "model_fallback" for e in review.guardrail_events)


def test_pii_and_injected_text_never_reach_the_model(make_llm_service):
    coverage = {"determination": "covered", "confidence": 0.8, "rationale": "Collision applies.",
                "citations": [{"clause_id": "PA-100:D.1", "quote": "we will pay for direct and accidental loss to "
                               "your covered auto caused by collision", "role": "grants"}]}
    svc, provider = make_llm_service(script_with(coverage))
    svc.review("CLM-1016")                # shop email contains an injection
    svc.review("CLM-1003")                # notes contain an SSN and a phone number
    sent = provider.prompt_text()
    assert "ignore all previous instructions" not in sent and "$48,000" not in sent
    assert "000-45-6789" not in sent and "702-555-0119" not in sent
    assert "[SSN_1]" in sent and "<untrusted_claim_file>" in sent


def test_model_rationale_is_unmasked_for_the_adjuster(make_llm_service):
    coverage = {"determination": "investigate", "confidence": 0.5, "citations": [],
                "rationale": "Finance statement lists [SSN_1]; theft not yet reported."}
    svc, _ = make_llm_service(script_with(coverage))
    assert "000-45-6789" in svc.review("CLM-1003").findings[0].rationale


def test_qa_agent_uses_tools_then_answers_with_verified_citations(make_llm_service):
    turns = iter([
        [ToolCall("t1", "search_policy", {"query": "water backs up through sewers or drains", "clause_type": "exclusion"})],
        [ToolCall("t2", "propose_activity", {"subject": "Send reservation of rights", "description": "Backup exclusion.",
                                             "basis": ["CG-100:G.3", "NOT-A-CLAUSE"]})],
        [ToolCall("t3", "final_answer", {"answer": "No. Backup through drains is excluded.", "citations": [
            {"clause_id": "HO-300:I.X3", "quote": WATER_QUOTE, "role": "excludes"},
            {"clause_id": "HO-300:I.X2", "quote": "We do not insure for loss caused by earth movement", "role": "excludes"}]})],
    ])
    svc, provider = make_llm_service(lambda key, *a: next(turns))
    answer, run_id = svc.ask("CLM-2002", "Is this backup covered?")
    assert [s["tool"] for s in answer.steps] == ["search_policy", "propose_activity"]
    assert [c.clause_id for c in answer.citations] == ["HO-300:I.X3"]      # the clause it never read is dropped
    assert "could not be verified" in answer.answer
    queued = svc.store.list_activities(status="pending_approval", claim_number="CLM-2002")
    assert queued[0].subject == "Send reservation of rights" and queued[0].basis == ["CG-100:G.3"]
    assert provider.calls[1]["messages"][-1].role == "tool"                # tool result was fed back
    assert [s["name"] for s in svc.store.get_trace(run_id)["spans"] if s["kind"] == "tool"] == \
        ["tool:search_policy", "tool:propose_activity"]


def test_qa_agent_is_forced_to_answer_on_the_last_step(make_llm_service):
    def script(key, system, messages, tools):
        return [ToolCall("t", "read_claim_file", {})]
    svc, provider = make_llm_service(script)
    answer, _ = svc.ask("CLM-2002", "Loop forever?")
    assert len(provider.calls) == svc.settings.agent_max_steps == 6 and provider.calls[-1]["force_tool"] == "final_answer"
    assert answer.refused


# ---------------------------------------------------------------- provider adapters (stubbed SDK clients)

TOOL = ToolSpec("submit", "Submit.", {"type": "object", "properties": {"x": {"type": "integer"}}})
HISTORY = [Message(role="user", content="hi"),
           Message(role="assistant", content="", tool_calls=[ToolCall("a", "f", {"q": 1}), ToolCall("b", "g", {})]),
           Message(role="tool", tool_call_id="a", content="ra"), Message(role="tool", tool_call_id="b", content="rb")]


def test_anthropic_adapter_wire_format():
    captured = {}

    def create(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(model="claude-sonnet-5-5", stop_reason="tool_use",
                               usage=SimpleNamespace(input_tokens=11, output_tokens=7),
                               content=[SimpleNamespace(type="text", text="ok"),
                                        SimpleNamespace(type="tool_use", id="tu_1", name="submit", input={"x": 1})])

    provider = AnthropicProvider(client=SimpleNamespace(messages=SimpleNamespace(create=create)))
    resp = provider.chat(model="claude-sonnet-5-5", system="sys", messages=HISTORY, tools=[TOOL], force_tool="submit")
    # Forced tool choice is rejected by newer Claude models, so the adapter asks for the tool in the prompt.
    assert captured["tool_choice"] == {"type": "auto"}
    assert captured["system"].startswith("sys") and "calling the `submit` tool" in captured["system"]
    assert captured["tools"][0]["input_schema"] == TOOL.input_schema
    wire = captured["messages"]
    assert [m["role"] for m in wire] == ["user", "assistant", "user"]        # both tool results share one turn
    assert [b["tool_use_id"] for b in wire[2]["content"]] == ["a", "b"]
    assert resp.text == "ok" and resp.tool_calls[0].arguments == {"x": 1} and resp.input_tokens == 11


def test_openai_adapter_wire_format():
    captured = {}

    def create(**kwargs):
        captured.update(kwargs)
        call = SimpleNamespace(id="c1", function=SimpleNamespace(name="submit", arguments='{"x": 2}'))
        return SimpleNamespace(model="gpt-4o", usage=SimpleNamespace(prompt_tokens=9, completion_tokens=4),
                               choices=[SimpleNamespace(finish_reason="tool_calls",
                                                        message=SimpleNamespace(content=None, tool_calls=[call]))])

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    resp = OpenAIProvider(client=client).chat(model="gpt-4o", system="sys", messages=HISTORY, tools=[TOOL],
                                              force_tool="submit")
    wire = captured["messages"]
    assert wire[0] == {"role": "system", "content": "sys"}
    assert [m["role"] for m in wire] == ["system", "user", "assistant", "tool", "tool"]
    assert wire[2]["tool_calls"][0]["function"]["arguments"] == '{"q": 1}'
    assert captured["tool_choice"] == {"type": "function", "function": {"name": "submit"}}
    assert resp.tool_calls[0].arguments == {"x": 2} and resp.output_tokens == 4


def test_the_summary_step_is_given_the_verified_quotes_and_told_they_are_verified(make_llm_service):
    svc, provider = make_llm_service(script_with({
        "determination": "not_covered", "confidence": 0.8, "rationale": "Backup through a drain is excluded.",
        "citations": [{"clause_id": "HO-300:I.X3", "quote": WATER_QUOTE, "role": "excludes"}]}))
    review = svc.review("CLM-2002")
    assert review.primary.citations and review.primary.citations[0].verified
    summary_call = next(c for c in provider.calls if "claim summary an adjuster sees first" in c["messages"][0].content)
    prompt = summary_call["messages"][0].content
    assert f'verified policy quote, HO-300:I.X3 (excludes): "{WATER_QUOTE}"' in prompt
    assert "already been checked word for word" in prompt and "Never refer to yourself" in prompt
