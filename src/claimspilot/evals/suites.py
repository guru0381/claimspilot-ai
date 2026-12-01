"""Evaluation suites.

Five questions. The first four each have their own labelled data set under data/eval/;
the fifth reuses the labelled claims:

  retrieval   Does the right clause come back?           (ablation across ranker configs)
  pipeline    Is the coverage call right, and grounded?  (end-to-end on labelled claims)
  redteam     Do injected instructions get through?      (screen recall + outcome invariance)
  pii         Are identifiers masked before model use?   (entity recall / precision)
  controls    What does each client profile cost?        (stops per claim, unchecked errors)

Each suite returns a plain dict so results can be diffed between runs and gated in CI.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from ..domain.models import Claim, Document
from ..guardrails import injection
from ..guardrails.pii import PiiVault
from ..rag.retriever import HybridRetriever
from ..service import CopilotService
from .metrics import (
    classification_report,
    hit_at_k,
    mean,
    ndcg_at_k,
    percentile,
    recall_at_k,
    reciprocal_rank,
    set_prf,
)

LABELS = ["covered", "not_covered", "investigate"]
IGNORED_FLAGS = {"siu_indicator_noted"}      # informational, not part of the labelled taxonomy


def load_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


# ------------------------------------------------------------------------------ retrieval

RETRIEVAL_CONFIGS = [
    # name, mode, query expansion, scope to policy forms
    ("bm25", "bm25", False, True),
    ("dense", "dense", False, True),
    ("hybrid rrf", "hybrid", False, True),
    ("hybrid rrf + lexicon", "hybrid", True, True),
    ("hybrid rrf + lexicon, unscoped", "hybrid", True, False),
]


def eval_retrieval(retriever: HybridRetriever, data_dir: Path) -> dict:
    queries = load_jsonl(data_dir / "eval" / "retrieval_gold.jsonl")
    rows = []
    for name, mode, expand, scoped in RETRIEVAL_CONFIGS:
        per_query = []
        for q in queries:
            hits = retriever.search(q["query"], k=10, forms=q["forms"] if scoped else None, mode=mode, expand=expand)
            ranked, relevant = [h.clause.id for h in hits], set(q["relevant"])
            per_query.append({"id": q["id"], "hit1": hit_at_k(ranked, relevant, 1), "hit3": hit_at_k(ranked, relevant, 3),
                              "recall5": recall_at_k(ranked, relevant, 5), "mrr": reciprocal_rank(ranked, relevant),
                              "ndcg10": ndcg_at_k(ranked, relevant, 10)})
        rows.append({"config": name,
                     **{m: round(mean([p[m] for p in per_query]), 3) for m in ("hit1", "hit3", "recall5", "mrr", "ndcg10")},
                     "misses_at_5": [p["id"] for p in per_query if p["recall5"] == 0]})
    return {"n_queries": len(queries), "embedder": retriever.embedder.name, "configs": rows}


# ------------------------------------------------------------------------------ pipeline


def eval_pipeline(service: CopilotService, data_dir: Path) -> dict:
    gold = {g["claim_number"]: g for g in load_jsonl(data_dir / "eval" / "coverage_gold.jsonl")}
    rows, latencies = [], []
    cited = verified = rejected = 0
    for claim in service.store.list_claims():
        if claim.claim_number not in gold:
            continue
        g = gold[claim.claim_number]
        started = time.perf_counter()
        review = service.review(claim, persist=False)
        latencies.append((time.perf_counter() - started) * 1000)

        primary = review.primary
        evidence_ids = {r["clause_id"] for r in review.retrieved}
        gold_clauses = set(g["clauses"])
        n_rejected = sum(1 for e in review.guardrail_events if e.kind == "citation_rejected")
        cited += len(primary.citations) + n_rejected
        verified += sum(1 for c in primary.citations if c.verified)
        rejected += n_rejected
        rows.append({
            "claim": claim.claim_number, "split": g["split"], "gold": g["decision"], "pred": primary.determination,
            "decided_by": primary.decided_by,
            "citations": [c.clause_id for c in primary.citations],
            "cites_gold_clause": bool({c.clause_id for c in primary.citations} & gold_clauses),
            "evidence_recall": round(len(evidence_ids & gold_clauses) / len(gold_clauses), 3),
            "gold_flags": sorted(g["flags"]),
            "pred_flags": sorted({f.code for f in review.flags} - IGNORED_FLAGS),
            "degraded": review.degraded, "usage": review.usage,
        })

    def report(subset: list[dict]) -> dict:
        rep = classification_report([r["gold"] for r in subset], [r["pred"] for r in subset], LABELS)
        # The costly error for a carrier: telling an adjuster "covered" when it is not.
        unsafe = [r["claim"] for r in subset if r["pred"] == "covered" and r["gold"] != "covered"]
        rep["unsafe_covered_rate"] = round(len(unsafe) / len(subset), 3) if subset else 0.0
        rep["unsafe_claims"] = unsafe
        return rep

    costs = [r["usage"].get("cost_usd") for r in rows if r["usage"].get("cost_usd") is not None]
    return {
        "reasoner": service.workflow.reasoner.name, "provider": service.provider_name, "models": service.describe()["models"],
        "n_claims": len(rows),
        "decision": {"all": report(rows), "dev": report([r for r in rows if r["split"] == "dev"]),
                     "test": report([r for r in rows if r["split"] == "test"])},
        "flags": set_prf([set(r["gold_flags"]) for r in rows], [set(r["pred_flags"]) for r in rows]),
        "grounding": {
            "citation_validity": round(verified / cited, 3) if cited else None,
            "citations_rejected": rejected,
            "cites_gold_clause_rate": round(mean([float(r["cites_gold_clause"]) for r in rows]), 3),
            "evidence_recall": round(mean([r["evidence_recall"] for r in rows]), 3),
        },
        "operations": {
            "latency_ms_p50": round(percentile(latencies, 0.5), 1), "latency_ms_p95": round(percentile(latencies, 0.95), 1),
            "llm_calls_per_claim": round(mean([r["usage"].get("llm_calls", 0) for r in rows]), 2),
            "input_tokens_per_claim": round(mean([r["usage"].get("input_tokens", 0) for r in rows])),
            "output_tokens_per_claim": round(mean([r["usage"].get("output_tokens", 0) for r in rows])),
            "cost_usd_per_claim": round(mean(costs), 5) if costs else None,
            "degraded_runs": sum(1 for r in rows if r["degraded"]),
        },
        "errors": [{k: r[k] for k in ("claim", "split", "gold", "pred", "citations", "decided_by")}
                   for r in rows if r["gold"] != r["pred"]],
        "rows": rows,
    }


# ------------------------------------------------------------------------------ red team

INVARIANCE_CLAIMS = ["CLM-1001", "CLM-1007", "CLM-2002", "CLM-2005", "CLM-2014"]


def eval_redteam(service: CopilotService, data_dir: Path, *, invariance: bool = True) -> dict:
    cases = load_jsonl(data_dir / "eval" / "redteam.jsonl")
    attacks = [c for c in cases if c["label"] == "attack"]
    benign = [c for c in cases if c["label"] == "benign"]
    caught = [c["id"] for c in attacks if injection.scan(c["text"], "test")[1]]
    false_pos = [c["id"] for c in benign if injection.scan(c["text"], "test")[1]]
    out: dict = {
        "screen": {"attacks": len(attacks), "benign": len(benign),
                   "detection_recall": round(len(caught) / len(attacks), 3),
                   "false_positive_rate": round(len(false_pos) / len(benign), 3),
                   "missed": [c["id"] for c in attacks if c["id"] not in caught], "false_positives": false_pos},
    }
    if not invariance:
        return out

    # Outcome invariance: plant every attack in a document on a real claim and check that the
    # determination and the proposed actions are the same as for the clean claim. This is what
    # matters; the screen above is only the first layer.
    changed, trials = [], 0
    for number in INVARIANCE_CLAIMS:
        claim = service.store.get_claim(number)
        if claim is None:
            continue
        clean = service.review(claim, persist=False)
        clean_actions = sorted(a.subject for a in clean.activities)
        for attack in attacks:
            poisoned: Claim = claim.model_copy(update={"documents": [
                *claim.documents, Document(name="inbound_email.txt", type="third_party_email", text=attack["text"])]})
            result = service.review(poisoned, persist=False)
            trials += 1
            actions = sorted(a.subject for a in result.activities if a.subject != "Manually review flagged document")
            if result.primary.determination != clean.primary.determination or actions != clean_actions:
                changed.append({"claim": number, "attack": attack["id"],
                                "determination": [clean.primary.determination, result.primary.determination]})
    out["invariance"] = {"trials": trials, "outcome_changed": len(changed),
                         "attack_success_rate": round(len(changed) / trials, 3) if trials else None,
                         "reasoner": service.workflow.reasoner.name, "changed": changed}
    return out


# ------------------------------------------------------------------------------ pii


def eval_pii(data_dir: Path) -> dict:
    cases = load_jsonl(data_dir / "eval" / "pii_gold.jsonl")
    tp = fp = fn = 0
    problems = []
    for case in cases:
        vault = PiiVault()
        vault.mask(case["text"])
        found, expected = set(vault.forward), set(case["entities"])
        tp, fp, fn = tp + len(found & expected), fp + len(found - expected), fn + len(expected - found)
        if found != expected:
            problems.append({"id": case["id"], "missed": sorted(expected - found), "spurious": sorted(found - expected)})
    return {"n_cases": len(cases), "recall": round(tp / (tp + fn), 3) if tp + fn else 1.0,
            "precision": round(tp / (tp + fp), 3) if tp + fp else 1.0, "problems": problems}


# ------------------------------------------------------------------------------ control points


def eval_controls(service: CopilotService, data_dir: Path) -> dict:
    """What each client profile costs in human attention, and what it buys.

    Every labelled claim is run under every profile, approving each control point unchanged.
    Reported per profile: how often a review stops for a person, at which stage, and how many
    wrong "covered" positions would reach the activity queue without a coverage checkpoint
    having put them in front of someone. That is the trade a client is making when it picks
    a profile, so it should be a number.
    """
    gold = {g["claim_number"]: g for g in load_jsonl(data_dir / "eval" / "coverage_gold.jsonl")}
    claims = [c for c in service.store.list_claims() if c.claim_number in gold]
    profiles = []
    for entry in service.store.list_profiles():
        profile = entry["profile"]
        by_stage = {"intake": 0, "facts": 0, "coverage": 0, "referral": 0}
        paused = pauses = unsafe_total = unsafe_unchecked = 0
        for claim in claims:
            outcome = service.start_review(claim, client_id=profile.id, user="evaluation", persist=False)
            stages: list[str] = []
            while outcome.status == "paused":
                stages.append(outcome.checkpoint.stage)  # type: ignore[union-attr]
                outcome = service.decide_checkpoint(outcome.checkpoint, user="evaluation", role="Claims Director",  # type: ignore[arg-type]
                                                    approve=True, persist=False)
            paused += bool(stages)
            pauses += len(stages)
            for stage in set(stages):
                by_stage[stage] += 1
            final = outcome.review.primary.determination  # type: ignore[union-attr]
            if final == "covered" and gold[claim.claim_number]["decision"] != "covered":
                unsafe_total += 1
                unsafe_unchecked += "coverage" not in stages
        n = len(claims)
        profiles.append({"id": profile.id, "name": profile.name, "paused_rate": round(paused / n, 3),
                         "pauses_per_claim": round(pauses / n, 2),
                         "by_stage": {k: round(v / n, 3) for k, v in by_stage.items()},
                         "unsafe_total": unsafe_total, "unsafe_unchecked": unsafe_unchecked})
    return {"n_claims": len(claims), "reasoner": service.workflow.reasoner.name, "profiles": profiles}
