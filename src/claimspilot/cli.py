"""Command line entry point.

    claimspilot serve                 start the API and UI on http://localhost:8000
    claimspilot review CLM-2002       run one review and print it
    claimspilot ask CLM-2002 "..."    ask a question about a claim
    claimspilot eval                  run all evaluation suites and the regression gate
"""
from __future__ import annotations

import argparse
import json
import sys


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="claimspilot", description="ClaimsPilot AI")
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="start the API and UI")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)

    review = sub.add_parser("review", help="review one claim")
    review.add_argument("claim_number")
    review.add_argument("--json", action="store_true")

    ask = sub.add_parser("ask", help="ask a question about a claim")
    ask.add_argument("claim_number")
    ask.add_argument("question")

    ev = sub.add_parser("eval", help="run evaluation suites")
    ev.add_argument("--suite", action="append", choices=["retrieval", "pipeline", "redteam", "pii", "controls"])
    ev.add_argument("--no-gate", action="store_true", help="do not fail on threshold violations")

    args = parser.parse_args(argv)

    if args.command == "serve":
        import uvicorn
        uvicorn.run("claimspilot.api.main:app", host=args.host, port=args.port)
        return 0

    from .service import CopilotService
    service = CopilotService()

    if args.command == "review":
        try:
            result = service.review(args.claim_number)
        except KeyError:
            print(f"no such claim: {args.claim_number}", file=sys.stderr)
            return 2
        if args.json:
            print(result.model_dump_json(indent=2))
            return 0
        print(f"\n{result.summary.headline}")
        for bullet in result.summary.bullets:
            print(f"  - {bullet}")
        for f in result.findings:
            print(f"\n{f.exposure_id} [{f.coverage_code}] -> {f.determination.upper()} "
                  f"(confidence {f.confidence:.2f}, decided by {f.decided_by})")
            for c in f.citations:
                print(f"    {c.clause_id} ({c.role}): \"{c.quote}\"")
        if result.flags:
            print("\nFlags: " + ", ".join(f.code for f in result.flags))
        print("\nProposed activities (pending approval):")
        for a in result.activities:
            print(f"  [{a.priority}] {a.subject}  <- {', '.join(a.basis)}")
        for e in result.guardrail_events:
            print(f"\nGuardrail [{e.kind}] {e.detail}")
        print(f"\nrun {result.run_id} | reasoner {result.reasoner} | {json.dumps(result.usage)}")
        return 0

    if args.command == "ask":
        try:
            answer, run_id = service.ask(args.claim_number, args.question)
        except KeyError:
            print(f"no such claim: {args.claim_number}", file=sys.stderr)
            return 2
        print(answer.answer)
        for c in answer.citations:
            print(f"  {c.clause_id}: \"{c.quote}\"")
        print(f"\nrun {run_id} | steps: {[s['tool'] for s in answer.steps]}")
        return 0

    if args.command == "eval":
        from .evals.runner import run_and_write, to_markdown
        results, checks = run_and_write(service, tuple(args.suite) if args.suite else None)
        print(to_markdown(results, checks))
        failed = [c for c in checks if not c["passed"]]
        if failed and not args.no_gate:
            print(f"regression gate failed: {', '.join(c['check'] for c in failed)}", file=sys.stderr)
            return 1
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
