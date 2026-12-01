"""Plain-language account of a review as it runs.

Each workflow node gets a title, the kind of work it is, and one sentence saying what it
just did on this claim. The UI shows these live, so someone watching a review can see
which steps are code, which are a model call and where a person is asked to decide,
without reading a trace. Nothing here affects the review; it only describes it.
"""
from __future__ import annotations

# kind: guardrail | rules | model | search | human
STEPS: dict[str, tuple[str, str]] = {
    "screen_input": ("Screen the file", "guardrail"),
    "prechecks": ("Check the policy declarations", "rules"),
    "gate_intake": ("Control point: intake", "human"),
    "extract_facts": ("Read the file for the facts of loss", "model"),
    "gate_facts": ("Control point: facts", "human"),
    "retrieve": ("Find the policy language", "search"),
    "analyze_coverage": ("Take a coverage position", "model"),
    "rule_findings": ("Apply the declarations rule", "rules"),
    "verify_citations": ("Verify every quote", "guardrail"),
    "gate_coverage": ("Control point: coverage position", "human"),
    "assess_risk": ("Look for fraud indicators", "model"),
    "gate_referral": ("Control point: SIU referral", "human"),
    "decision_policy": ("Apply company policy", "rules"),
    "plan_actions": ("Propose next actions", "rules"),
    "summarize": ("Write the summary", "model"),
    "restore": ("Pick up where the review paused", "rules"),
}
TASK_OF = {"extract_facts": "extract_facts", "analyze_coverage": "analyze_coverage",
           "assess_risk": "assess_indicators", "summarize": "summarize"}
STAGE_PHRASE = {"intake": "at intake", "facts": "on the facts of loss", "coverage": "on this coverage position",
                "referral": "on this referral"}
POSITION = {"covered": "coverage appears to apply", "not_covered": "potential coverage issue",
            "investigate": "needs investigation"}


def article(noun: str) -> str:
    return f"{'an' if noun[:1].lower() in 'aeiou' else 'a'} {noun}"


def _n(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def describe(node: str, state: dict, update: dict) -> str:
    """One sentence on what `node` just did, from the state before it and what it returned."""
    after = {**state, **update}
    if node == "screen_input":
        withheld = sum(e.kind == "prompt_injection" for e in after["events"])
        masked = after["ctx"].vault.total
        parts = [f"{_n(masked, 'personal detail')} masked before any model sees the file" if masked
                 else "No personal details needed masking"]
        parts.append(f"{_n(withheld, 'sentence')} addressed to an AI withheld" if withheld
                     else "no text addressed to an AI found")
        return "; ".join(parts) + "."
    if node == "prechecks":
        result = after["prechecks"]
        if result.stops:
            return f"A declarations rule settles {_n(len(result.stops), 'exposure')} without a model call."
        if result.flags:
            return f"Policy in force and coverage purchased; {_n(len(result.flags), 'flag')} raised by rule."
        return "Policy in force, coverage purchased, no excluded driver. Nothing stops the review."
    if node == "extract_facts":
        facts = after["facts"]
        cause = after["ctx"].vault.unmask(facts.loss_cause).rstrip(".")
        cause = f"{cause}." if len(cause) <= 90 else cause[:87].rsplit(" ", 1)[0] + "..."
        return (f"Cause of loss: {cause} "
                f"{_n(len(facts.key_facts), 'key fact')}, {_n(len(facts.open_questions), 'open question')}.")
    if node == "retrieve":
        clauses = {h.clause.id for hits in after["evidence"].values() for h in hits}
        forms = ", ".join(after["claim"].policy.forms_in_force())
        return f"{_n(len(clauses), 'clause')} pulled from the forms on this policy ({forms}) and the guidelines."
    if node in ("analyze_coverage", "rule_findings"):
        f = after["findings"][0]
        how = "decided by rule" if f.decided_by == "rule" else f"confidence {round(f.confidence * 100)}%"
        return f"Position: {POSITION.get(f.determination, f.determination)} ({how}), citing {_n(len(f.citations), 'clause')}."
    if node == "verify_citations":
        cites = [c for f in after["findings"] for c in f.citations]
        rejected = sum(e.kind == "citation_rejected" for e in after["events"])
        if rejected:
            return f"{_n(rejected, 'quote')} not found in the policy text and removed; {len(cites)} kept."
        return f"{_n(len(cites), 'quote')} checked word for word against the policy text. All verified."
    if node == "assess_risk":
        count = len(after["indicators"])
        if "siu_referral" in {f.code for f in after["flags"]}:
            return f"{_n(count, 'indicator')} found, which meets the referral criteria in the guidelines."
        return f"{_n(count, 'indicator')} found. Below the referral threshold." if count else "No indicators found."
    if node == "decision_policy":
        if any(e.kind == "decision_overridden" for e in update.get("events", [])[len(state.get("events", [])):]):
            return "Referral criteria are met, so the position is changed to 'needs investigation'."
        return "No company rule overrides the analysis."
    if node == "plan_actions":
        return f"{_n(len(after['activities']), 'action')} proposed from the playbook. Each waits for a person."
    if node == "summarize":
        return "Summary written for the adjuster."
    if node == "restore":
        return "Earlier work loaded from the saved checkpoint. No model call is repeated."
    if node.startswith("gate_"):
        stage = node.removeprefix("gate_")
        if after.get("pending"):
            p = after["pending"]
            return f"Stopped for {article(p['approver_role'])} to sign: {p['reason']}."
        fired = [h for h in after.get("history", [])[len(state.get("history", [])):] if h.get("stage") == stage]
        if fired:
            return f"Alert raised ({fired[0]['reason']}). The review carries on."
        if after.get("profile") is None:
            return "No client profile: the review carries on."
        if stage == "referral" and "siu_referral" not in {f.code for f in after["flags"]}:
            return "The referral criteria are not met, so there is nothing to sign."
        return f"This client's rules do not ask for a signature {STAGE_PHRASE[stage]}. The review carries on."
    return ""
