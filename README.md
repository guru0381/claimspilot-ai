# ClaimsPilot AI

An AI agent for property and casualty claims review. It checks a claim against the policy forms,
recommends a coverage position with verified citations, flags SIU indicators, and routes each
decision to an adjuster or supervisor for approval.

![Overview: the steps a claim goes through and where a person signs](docs/screenshots/overview.png)

## What it does

- **Reviews a claim end to end.** Screens the file, checks the declarations, extracts the facts,
  finds the policy language, takes a coverage position and proposes next activities.
- **Cites what it relies on.** Every quote is checked word for word against the policy text. A
  position with no verified quote is downgraded to "needs investigation".
- **Keeps a human in the loop.** Each carrier sets where a review alerts someone or stops for an
  adjuster or supervisor. Approval of proposed activities is always on.
- **Uses rules where rules are enough.** Policy period, purchased coverages, excluded drivers and
  authority limits are decided by code, before any model call.
- **Answers questions about a claim.** A tool-using agent searches the policy and the file and
  answers with citations.
- **Protects the input.** Personal data is masked and instructions planted in claim documents are
  withheld before a model reads the file.
- **Shows its work.** Every run has a trace of each step, model call, token count and cost, and
  the system is measured by an evaluation suite that gates every change.

## How it works

![How a review runs, and where people step in](docs/diagrams/architecture.png)

A review is one LangGraph workflow of five agent steps. Between them sit four control points:
intake, facts, coverage and referral. At each one the carrier's workflow profile decides whether
the review carries on, raises an alert, or pauses for a named role. A paused review is saved as a
checkpoint; when the person decides, it resumes from that point and no model call is repeated.
Nothing reaches the claim record until a person approves the proposed activity.

The steps share four components. Guardrails mask personal data, screen for planted instructions
and verify citations. The retriever runs hybrid search (BM25 and dense) scoped to the forms on the
claim's own policy. The reasoner routes each task to a model: Claude Haiku 5.5 for extracting
facts, fraud indicators and the summary, and Claude Sonnet 5.5 for coverage analysis and the Q&A
agent. The store keeps reviews, checkpoints, approvals and traces.

## Try it

![A guided review: each step as it runs, a sign-off, and the result with a verified quote](docs/screenshots/guided.png)

"Try a claim" runs one of four scenarios, each testing one thing: a clean claim that runs
straight through, a sign-off before an adverse coverage position, fraud indicators that need a
supervisor, and a claim document that tries to instruct the AI. You can switch the carrier whose
rules apply and run the same claim again. Everything a run produces then appears in the console:
claims, approvals, alerts, traces and guardrail events.

## Run it locally

Requires Python 3.11 or newer.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[all]"
cp .env.example .env       # add ANTHROPIC_API_KEY
claimspilot serve          # http://localhost:8000
```

Without an API key the app still runs end to end on a deterministic rules baseline.

```bash
claimspilot review CLM-1006      # one review in the terminal
claimspilot eval                 # evaluation suites and regression gate
pytest                           # 77 tests, no network
```

## Deploy

The app runs on Vercel with a Postgres database. In that mode each visitor gets a private sandbox
and model spend is capped per visitor and per day. Steps are in [docs/DEPLOY.md](docs/DEPLOY.md).

## Stack

Python, FastAPI, LangGraph, Claude (Haiku 5.5 and Sonnet 5.5), NumPy for retrieval, SQLite or
Postgres, and a static UI with no build step.

## More detail

- [Architecture](docs/ARCHITECTURE.md): components and data model
- [Design decisions](docs/DECISIONS.md): what was chosen and why
- [Product brief](docs/PRODUCT.md): why control points are configurable per carrier
- [Evaluation](docs/EVALUATION.md): how the system is measured and what the numbers show

## Disclaimer

Harborline Mutual, its policy forms, guidelines, claims and people are fictional and were written
for this project. All data is synthetic, and sign-in uses demo identities. Nothing here is
insurance or legal advice. This is an independent portfolio project and is not affiliated with or
endorsed by Guidewire Software or any insurer.

MIT licensed.
