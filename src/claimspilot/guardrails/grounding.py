"""Citation verification.

A coverage statement is only as good as the policy language behind it, so the model is
required to quote that language and this module checks the quote mechanically:

* the cited clause id must be one of the clauses that were actually retrieved and
  shown to the model for this claim (no citing from memory), and
* the quoted text must appear in that clause, verbatim after whitespace and
  punctuation normalisation, or as a near-exact match.

A citation that fails is dropped. A determination left with no surviving citation is
not trusted: it is downgraded to "investigate" so a person looks at it.
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher

from ..domain.models import Citation, CoverageFinding, GuardrailEvent
from ..rag.corpus import Clause

NEAR_MATCH = 0.92
MIN_QUOTE_CHARS = 20


def _norm(text: str) -> str:
    text = text.lower().replace("’", "'").replace("“", '"').replace("”", '"')
    text = re.sub(r"\s*\.\.\.\s*|\s*…\s*", " ", text)
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s$%'.,-]", " ", text)).strip(" .,")


def quote_supported(quote: str, source: str) -> bool:
    q, s = _norm(quote), _norm(source)
    if len(q) < MIN_QUOTE_CHARS:
        return False
    if q in s:
        return True
    match = SequenceMatcher(None, q, s, autojunk=False).find_longest_match(0, len(q), 0, len(s))
    if match.size < len(q) * 0.5:
        return False
    start = max(0, match.b - match.a)
    window = s[start:start + len(q)]
    return SequenceMatcher(None, q, window, autojunk=False).ratio() >= NEAR_MATCH


def verify_finding(finding: CoverageFinding, evidence: dict[str, Clause]) -> tuple[CoverageFinding, list[GuardrailEvent]]:
    events: list[GuardrailEvent] = []
    kept: list[Citation] = []
    for cite in finding.citations:
        clause = evidence.get(cite.clause_id)
        if clause is None:
            events.append(GuardrailEvent(kind="citation_rejected", severity="warning", location=finding.exposure_id,
                                         detail=f"{cite.clause_id} was cited but was not in the retrieved evidence."))
            continue
        if not quote_supported(cite.quote, clause.text):
            events.append(GuardrailEvent(kind="citation_rejected", severity="warning", location=finding.exposure_id,
                                         detail=f"Quote attributed to {cite.clause_id} does not appear in that clause."))
            continue
        kept.append(cite.model_copy(update={"verified": True}))

    update: dict = {"citations": kept}
    if not kept and finding.determination != "investigate":
        events.append(GuardrailEvent(
            kind="decision_downgraded", severity="critical", location=finding.exposure_id,
            detail=f"'{finding.determination}' had no verifiable policy citation and was changed to 'investigate'."))
        update.update(determination="investigate", confidence=min(finding.confidence, 0.3),
                      decided_by="policy-override",
                      rationale=finding.rationale + " [No citation could be verified against the policy text, "
                                                    "so this needs adjuster review.]")
    return finding.model_copy(update=update), events
