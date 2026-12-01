"""Question-answering agent for a single claim.

This is the open-ended part of the product, so it is a real tool-using agent: the
model decides which tools to call and in what order, within a step budget. What keeps
it safe is the shape of the toolbox, not the prompt:

* every tool is read-only except `propose_activity`, which only adds a suggestion to
  the human approval queue;
* policy search is scoped to the forms attached to this claim's policy;
* the answer must come back through `final_answer` with quoted citations, and each
  quote is verified against the clauses the agent actually read during the run.
"""
from __future__ import annotations

from collections.abc import Callable

from ..domain.models import Answer, Citation, ProposedActivity
from ..guardrails.grounding import quote_supported
from ..llm.base import LLMError, Message, ToolSpec
from ..llm.router import ModelRouter
from ..observability.tracing import current_tracer
from ..rag.corpus import Clause
from ..rag.retriever import HybridRetriever
from ..rag.text import split_sentences, tokenize
from ..workflow import prompts
from ..workflow.reasoners import ReviewContext

TOOLS = [
    ToolSpec("search_policy", "Search the policy forms and endorsements attached to this claim's policy. "
             "Returns the most relevant clauses with their ids and full text.",
             {"type": "object", "properties": {
                 "query": {"type": "string", "description": "What to look for, ideally in policy-form wording."},
                 "clause_type": {"type": "string", "enum": ["any", "insuring_agreement", "exclusion", "limit",
                                                            "condition", "definition"]}},
              "required": ["query"]}),
    ToolSpec("search_guidelines", "Search the company's claims handling guidelines (timelines, authority levels, "
             "SIU referral, reservation of rights, total loss, subrogation).",
             {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}),
    ToolSpec("get_clause", "Fetch one clause by its exact id, e.g. 'HO-300:I.X3'.",
             {"type": "object", "properties": {"clause_id": {"type": "string"}}, "required": ["clause_id"]}),
    ToolSpec("read_claim_file", "Read the claim file: declarations, loss description, exposures, notes, documents.",
             {"type": "object", "properties": {}}),
    ToolSpec("propose_activity", "Suggest a follow-up activity. It is placed in the adjuster's approval queue; "
             "nothing happens until a person approves it.",
             {"type": "object", "properties": {
                 "subject": {"type": "string"}, "description": {"type": "string"},
                 "basis": {"type": "array", "items": {"type": "string"},
                           "description": "Clause or guideline ids that justify the activity."}},
              "required": ["subject", "description"]}),
    ToolSpec("final_answer", "Give the final answer to the adjuster. Call this exactly once, last.",
             {"type": "object", "properties": {
                 "answer": {"type": "string"},
                 "citations": {"type": "array", "items": {"type": "object", "properties": {
                     "clause_id": {"type": "string"}, "quote": {"type": "string"},
                     "role": {"type": "string", "enum": ["grants", "excludes", "limits", "condition", "guideline"]}},
                     "required": ["clause_id", "quote", "role"]}}},
              "required": ["answer", "citations"]}),
]


class QAAgent:
    def __init__(self, retriever: HybridRetriever, router: ModelRouter | None, *, max_steps: int = 6,
                 on_propose: Callable[[ProposedActivity], None] | None = None) -> None:
        self.retriever, self.router, self.max_steps, self.on_propose = retriever, router, max_steps, on_propose

    # ---------------------------------------------------------------- tools
    def _run_tool(self, name: str, args: dict, ctx: ReviewContext, seen: dict[str, Clause]) -> str:
        forms = ctx.claim.policy.forms_in_force()
        if name in ("search_policy", "search_guidelines"):
            scope = ["CG-100"] if name == "search_guidelines" else forms
            kind = args.get("clause_type") or "any"
            hits = self.retriever.search(str(args.get("query", "")), k=5, forms=scope,
                                         types=None if kind == "any" else {kind})
            seen.update({h.clause.id: h.clause for h in hits})
            return prompts.render_evidence(hits) or "No matching clauses."
        if name == "get_clause":
            clause = self.retriever.get(str(args.get("clause_id", "")))
            if clause is None or clause.form not in [*forms, "CG-100"]:
                return "No such clause on the forms attached to this policy."
            seen[clause.id] = clause
            return f"[{clause.id} - {clause.title}] {clause.text}"
        if name == "read_claim_file":
            return f"<policy_declarations>\n{ctx.declarations}\n</policy_declarations>\n" \
                   f"<untrusted_claim_file>\n{ctx.file_text}\n</untrusted_claim_file>"
        if name == "propose_activity":
            act = ProposedActivity(subject=str(args.get("subject", ""))[:120], description=str(args.get("description", "")),
                                   basis=[b for b in args.get("basis", []) if self.retriever.get(b)],
                                   claim_number=ctx.claim.claim_number)
            if self.on_propose:
                self.on_propose(act)
            return "Recorded as a pending suggestion. An adjuster must approve it before anything happens."
        return f"Unknown tool: {name}"

    # ---------------------------------------------------------------- agent loop
    def ask(self, ctx: ReviewContext, question: str) -> Answer:
        if self.router is None:
            return self._extractive(ctx, question)
        seen: dict[str, Clause] = {}
        steps: list[dict] = []
        messages = [Message(role="user", content=(
            f"Claim {ctx.claim.claim_number}. Adjuster's question:\n{ctx.vault.mask(question)}"))]
        try:
            for step in range(self.max_steps):
                last = step == self.max_steps - 1
                resp = self.router.chat("qa_agent", system=prompts.QA_SYSTEM, messages=messages, tools=TOOLS,
                                        force_tool="final_answer" if last else None)
                if not resp.tool_calls:
                    return Answer(answer=ctx.vault.unmask(resp.text), steps=steps)
                messages.append(Message(role="assistant", content=resp.text, tool_calls=resp.tool_calls))
                for call in resp.tool_calls:
                    if call.name == "final_answer":
                        return self._finish(call.arguments, ctx, seen, steps)
                    with current_tracer().span(f"tool:{call.name}", kind="tool", arguments=call.arguments):
                        result = self._run_tool(call.name, call.arguments, ctx, seen)
                    steps.append({"tool": call.name, "arguments": call.arguments})
                    messages.append(Message(role="tool", tool_call_id=call.id, content=result))
        except LLMError as exc:
            fallback = self._extractive(ctx, question)
            fallback.steps = [*steps, {"tool": "fallback", "arguments": {"reason": str(exc)[:200]}}]
            return fallback
        return Answer(answer="I could not reach an answer within the step budget.", steps=steps, refused=True)

    def _finish(self, args: dict, ctx: ReviewContext, seen: dict[str, Clause], steps: list[dict]) -> Answer:
        citations, dropped = [], 0
        for raw in args.get("citations", []):
            try:
                cite = Citation.model_validate(raw)
            except Exception:
                dropped += 1
                continue
            clause = seen.get(cite.clause_id)
            if clause and quote_supported(cite.quote, clause.text):
                citations.append(cite.model_copy(update={"verified": True}))
            else:
                dropped += 1
        answer = ctx.vault.unmask(str(args.get("answer", "")))
        if dropped:
            answer += f"\n\n({dropped} citation{'s' if dropped > 1 else ''} could not be verified against the policy text and {'were' if dropped > 1 else 'was'} removed.)"
        return Answer(answer=answer, citations=citations, steps=steps)

    # ---------------------------------------------------------------- offline path
    def _extractive(self, ctx: ReviewContext, question: str) -> Answer:
        """No model available: return the most relevant policy language, quoted, and say that is what it is."""
        forms = [*ctx.claim.policy.forms_in_force(), "CG-100"]
        with current_tracer().span("retrieval", kind="retrieval", forms=forms) as span:
            hits = self.retriever.search(f"{question} {ctx.claim.loss_description}", k=3, forms=forms)
            span.update(clauses=[h.clause.id for h in hits])
        if not hits:
            return Answer(answer="Nothing in the forms attached to this policy matches that question.", refused=True)
        q = set(tokenize(question))
        citations = []
        for h in hits:
            best = max(split_sentences(h.clause.text), key=lambda s: len(q & set(tokenize(s))))
            role = {"exclusion": "excludes", "insuring_agreement": "grants", "limit": "limits",
                    "guideline": "guideline"}.get(h.clause.type, "condition")
            citations.append(Citation(clause_id=h.clause.id, quote=best, role=role, verified=True))  # type: ignore[arg-type]
        lines = [f"{c.clause_id} ({self.retriever.get(c.clause_id).title}): \"{c.quote}\"" for c in citations]
        return Answer(
            answer="Running without a model provider, so this is a search result and not a reasoned answer. "
                   "The most relevant language on this policy:\n- " + "\n- ".join(lines),
            citations=citations, steps=[{"tool": "search_policy", "arguments": {"query": question}}])

