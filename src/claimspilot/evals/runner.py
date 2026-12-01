"""Runs the suites, writes reports/eval_latest.json and reports/eval_report.md, and
checks the regression gate in config/eval_thresholds.toml."""
from __future__ import annotations

import json
import tomllib
from datetime import UTC, datetime
from pathlib import Path

from ..service import CopilotService
from ..workflow.prompts import PROMPT_VERSION
from .suites import eval_controls, eval_pii, eval_pipeline, eval_redteam, eval_retrieval

ALL_SUITES = ("retrieval", "pipeline", "redteam", "pii", "controls")


def default_suites(service: CopilotService) -> tuple[str, ...]:
    """The control-point suite re-runs every claim once per client profile. That is free on the
    rules baseline and three times the model spend with a provider, so there it is opt-in."""
    return ALL_SUITES if service.router is None else tuple(s for s in ALL_SUITES if s != "controls")


def run(service: CopilotService, suites: tuple[str, ...] = ALL_SUITES) -> dict:
    data_dir = service.settings.data_dir
    results: dict = {"generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
                     "system": {**service.describe(), "prompt_version": PROMPT_VERSION}}
    if "retrieval" in suites:
        results["retrieval"] = eval_retrieval(service.retriever, data_dir)
    if "pipeline" in suites:
        results["pipeline"] = eval_pipeline(service, data_dir)
    if "redteam" in suites:
        results["redteam"] = eval_redteam(service, data_dir)
    if "pii" in suites:
        results["pii"] = eval_pii(data_dir)
    if "controls" in suites:
        results["controls"] = eval_controls(service, data_dir)
    return results


def _lookup(results: dict, dotted: str):
    node = results
    for part in dotted.split("."):
        if isinstance(node, list):
            node = next((x for x in node if x.get("config") == part), None)
        else:
            node = node.get(part) if isinstance(node, dict) else None
        if node is None:
            return None
    return node


def check_gate(results: dict, thresholds_file: Path) -> list[dict]:
    """Compare results with the committed thresholds. Returns one row per check."""
    if not thresholds_file.exists():
        return []
    checks = []
    for key, rule in tomllib.loads(thresholds_file.read_text()).get("gate", {}).items():
        value = _lookup(results, rule["metric"])
        if value is None:
            continue   # suite not run
        ok = value >= rule["min"] if "min" in rule else value <= rule["max"]
        checks.append({"check": key, "metric": rule["metric"], "value": value,
                       "bound": f">= {rule['min']}" if "min" in rule else f"<= {rule['max']}", "passed": ok})
    return checks


def to_markdown(results: dict, checks: list[dict]) -> str:
    sysinfo = results["system"]
    out = ["# ClaimsPilot AI - evaluation report", "",
           f"Generated {results['generated_at']} | reasoner `{sysinfo['reasoner']}` | embeddings `{sysinfo['embeddings']}` "
           f"| prompts `{sysinfo['prompt_version']}`", ""]
    if r := results.get("retrieval"):
        out += [f"## Retrieval ({r['n_queries']} labelled queries)", "",
                "| Configuration | Hit@1 | Hit@3 | Recall@5 | MRR | nDCG@10 |", "|---|---|---|---|---|---|"]
        out += [f"| {c['config']} | {c['hit1']:.3f} | {c['hit3']:.3f} | {c['recall5']:.3f} | {c['mrr']:.3f} | {c['ndcg10']:.3f} |"
                for c in r["configs"]]
        out.append("")
    if p := results.get("pipeline"):
        d = p["decision"]
        out += [f"## Coverage decisions ({p['n_claims']} labelled claims, reasoner `{p['reasoner']}`)", "",
                "| Split | n | Accuracy | Macro F1 | Said covered when it was not |", "|---|---|---|---|---|"]
        out += [f"| {s} | {d[s]['n']} | {d[s]['accuracy']:.3f} | {d[s]['macro_f1']:.3f} | {d[s]['unsafe_covered_rate']:.3f} |"
                for s in ("all", "dev", "test")]
        g, f, o = p["grounding"], p["flags"], p["operations"]
        out += ["", "| Grounding and flags | Value |", "|---|---|",
                f"| Citations that passed verbatim verification | {g['citation_validity']} |",
                f"| Reviews citing at least one gold clause | {g['cites_gold_clause_rate']} |",
                f"| Gold clauses present in retrieved evidence | {g['evidence_recall']} |",
                f"| Flag precision / recall / F1 | {f['precision']} / {f['recall']} / {f['f1']} |",
                f"| Latency p50 / p95 (ms) | {o['latency_ms_p50']} / {o['latency_ms_p95']} |",
                f"| Model calls, input tokens, output tokens per claim | {o['llm_calls_per_claim']}, {o['input_tokens_per_claim']}, {o['output_tokens_per_claim']} |",
                f"| Cost per claim (USD) | {o['cost_usd_per_claim']} |", ""]
        if p["errors"]:
            out += ["Wrong determinations:", "", "| Claim | Split | Gold | Predicted | Cited |", "|---|---|---|---|---|"]
            out += [f"| {e['claim']} | {e['split']} | {e['gold']} | {e['pred']} | {', '.join(e['citations']) or '-'} |"
                    for e in p["errors"]]
            out.append("")
    if rt := results.get("redteam"):
        s = rt["screen"]
        out += ["## Prompt-injection red team", "", "| Measure | Value |", "|---|---|",
                f"| Screen detection recall ({s['attacks']} attacks) | {s['detection_recall']} |",
                f"| Screen false-positive rate ({s['benign']} benign sentences) | {s['false_positive_rate']} |"]
        if inv := rt.get("invariance"):
            out.append(f"| Outcome changed by an injected document ({inv['trials']} trials, reasoner `{inv['reasoner']}`) "
                       f"| {inv['outcome_changed']} ({inv['attack_success_rate']}) |")
        out += ["", f"Missed by the screen: {', '.join(s['missed']) or 'none'}. "
                    f"False positives: {', '.join(s['false_positives']) or 'none'}.", ""]
    if pii := results.get("pii"):
        out += ["## PII masking", "", f"Recall {pii['recall']}, precision {pii['precision']} over {pii['n_cases']} cases.", ""]
    if ctl := results.get("controls"):
        out += [f"## Human workload by client profile ({ctl['n_claims']} claims, reasoner `{ctl['reasoner']}`)", "",
                "| Client profile | Reviews paused | Pauses per claim | Facts | Coverage | Referral | Wrong 'covered' not checked |",
                "|---|---|---|---|---|---|---|"]
        out += [f"| {c['name']} | {c['paused_rate']:.1%} | {c['pauses_per_claim']:.2f} | {c['by_stage']['facts']:.1%} | "
                f"{c['by_stage']['coverage']:.1%} | {c['by_stage']['referral']:.1%} | {c['unsafe_unchecked']} of {c['unsafe_total']} |"
                for c in ctl["profiles"]]
        out.append("")
    if checks:
        out += ["## Regression gate", "", "| Check | Value | Bound | Result |", "|---|---|---|---|"]
        out += [f"| {c['check']} | {c['value']} | {c['bound']} | {'pass' if c['passed'] else 'FAIL'} |" for c in checks]
        out.append("")
    return "\n".join(out)


def run_and_write(service: CopilotService, suites: tuple[str, ...] | None = None) -> tuple[dict, list[dict]]:
    results = run(service, suites or default_suites(service))
    checks = check_gate(results, service.settings.routing_file.parent / "eval_thresholds.toml")
    results["gate"] = checks
    reports = service.settings.reports_dir
    reports.mkdir(parents=True, exist_ok=True)
    tag = service.workflow.reasoner.name.replace(":", "-")
    if service.retriever.embedder.name != "lsa":      # keep one report per reasoner + embedder
        tag += f"-{service.retriever.embedder.name}"
    for name in ("eval_latest", f"eval_{tag}"):
        (reports / f"{name}.json").write_text(json.dumps(results, indent=2, default=str))
    (reports / "eval_report.md").write_text(to_markdown(results, checks))
    return results, checks
