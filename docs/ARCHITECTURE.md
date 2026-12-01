# Architecture

## Request path for a review

1. `POST /api/claims/{n}/review` reaches `CopilotService.review`, which opens a `Tracer` and runs
   the compiled LangGraph workflow (`workflow/graph.py`).
2. **screen_input** renders the claim file for a model. Each note and document passes through the
   injection screen and then the PII vault. Policy declarations are rendered separately because
   they come from the system of record and are trusted; everything else is wrapped as untrusted.
3. **prechecks** (`workflow/rules.py`) compares structured fields: loss date against the policy
   period, exposure coverage codes against purchased coverages, driver against excluded drivers,
   estimates against the adjuster's authority, repair estimate against actual cash value, and the
   SIU indicators that are computable from dates and prior claims.
4. **extract_facts** is the first reasoner task. It returns the cause of loss, key facts, open
   questions, and the loss restated in policy vocabulary, which becomes the retrieval query.
5. **retrieve** runs per exposure (`_gather`): a general top-k search, then separate searches for
   exclusions, insuring agreements and limits, so that the evidence always contains the grant and
   the candidate exclusions and not just the eight most similar chunks. The insuring agreement for
   the exposure's coverage is always added. Then the clause graph is expanded: if a retrieved
   clause is modified by an endorsement attached to this policy, that endorsement is added in full.
6. A conditional edge checks whether every exposure was settled by a rule. If so the graph goes to
   **rule_findings** and no coverage model call is made. Otherwise **analyze_coverage** runs the
   reasoner for each exposure that still needs it.
7. **verify_citations** (`guardrails/grounding.py`) drops any citation whose clause was not in
   evidence or whose quote is not in the clause, and downgrades a determination left with none.
8. **assess_risk** merges rule-derived and text-derived SIU indicators and raises a referral flag
   at two or more, as the guideline states.
9. **decision_policy** applies company policy over the analysis: a claim that meets referral
   criteria gets "investigate" whatever the analysis concluded.
10. **plan_actions** (`workflow/playbook.py`) maps findings and flags to proposed activities, each
    with the guideline that authorises it. **summarize** writes the headline and bullets.
11. The service unmasks PII in the output, stores the review, the proposed activities
    (`pending_approval`), the guardrail events and the trace.

## Components

### Retrieval (`rag/`)

- `corpus.py` parses forms into one chunk per clause with metadata: form, clause type
  (insuring agreement, exclusion, limit, condition, definition, guideline), the coverages it
  applies to, and the clause an endorsement modifies. 117 clauses across two base forms, seven
  endorsements and one guideline document.
- `retriever.py` holds a BM25 index and a dense matrix and fuses them with reciprocal rank fusion.
  `search()` takes a form scope and a clause-type filter. The embedder is an interface with two
  implementations: LSA in numpy (default) and sentence-transformers (optional extra).
- `text.py` has the tokeniser and a small lexicon that maps claim language to form language.
  With a model provider the same job is done by the `policy_language_query` field the model writes.

### Reasoners (`workflow/reasoners.py`)

`Reasoner` is a protocol with four typed tasks. `LLMReasoner` implements them with one routed,
schema-validated model call each. `BaselineReasoner` implements them with retrieval scores and
regular expressions. The workflow holds one of each: the configured reasoner and the baseline as
a fallback. If a model call raises, the step is completed by the baseline, the run is marked
`degraded`, and a `model_fallback` event is recorded.

### Model access (`llm/`)

- `base.py` defines provider-neutral messages, tool specs, tool calls and responses.
- `anthropic_provider.py` and `openai_provider.py` translate to and from each wire format.
- `router.py` maps a task name to a model from `config/routing.toml`, records tokens, latency and
  cost on a span, and implements `structured()`: the output schema is offered as a tool, the
  model is asked to call it, the arguments are validated with pydantic, and one repair attempt
  is made with the validation error fed back as a tool result. The Anthropic adapter asks through
  the system prompt with `tool_choice: auto`, because Claude Sonnet 5.5 and Opus 5.5 reject a
  forced tool choice; the OpenAI adapter forces it. Validation is what the rest of the system
  relies on either way.

### Q&A agent (`agent/qa.py`)

A tool loop with a step budget. Tools: `search_policy`, `search_guidelines`, `get_clause`,
`read_claim_file`, `propose_activity`, `final_answer`. Search is scoped to the claim's forms.
The final step forces `final_answer`. Citations are verified against clauses the agent read
during the run; unverifiable ones are removed and the answer says so.

### Guardrails (`guardrails/`)

| Layer | Module | Failure it addresses |
|---|---|---|
| Input screening | `injection.py` | Instructions planted in claim documents |
| PII masking | `pii.py` | Identifiers leaving the process for a provider |
| Deterministic checks | `workflow/rules.py` | A model getting a date comparison wrong |
| Citation verification | `grounding.py` | Fabricated or misattributed policy language |
| Decision policy | `workflow/graph.py` | A coverage position on a claim that should go to SIU |
| Human approval | `api/main.py`, `store/db.py` | Any action taken without a person |

### Observability (`observability/tracing.py`)

A `Tracer` is bound to a context variable for the duration of a run. Nodes, retrievals, model
calls and tool calls open spans. The trace is stored with the run id that appears on the review,
so a determination can be followed back to the evidence that was retrieved and the calls made.

A tracer can also be given an `on_step` listener. Each workflow node then reports when it starts
and, when it ends, one sentence on what it did (`workflow/narrate.py`). The streaming endpoints
forward these as server-sent events, which is how the guided demo shows a review as it runs. The
listener is display only: an exception in it never reaches the review.

### Persistence (`store/db.py`)

JSON columns over a small relational schema: claims, reviews, activities, traces, guardrail
events, questions, client profiles, checkpoints, alerts. A new review supersedes that claim's
undecided proposals; decided activities are never changed.

Two engines sit behind one `Store` class. SQLite is the default. Postgres is used when a database
URL is configured, which a serverless host needs: there is no disk that outlives a request, and a
paused review is resumed by a later request that may land on another instance. The SQL is the
subset both accept (`ON CONFLICT` upserts, `RETURNING`); the differences (placeholder style,
auto-increment keys, a tie-breaking order column, reconnecting after an idle disconnect) are in
two small driver classes. The storage tests run against both.

Every row the copilot produces carries a `visitor`. `Store.scoped(visitor)` returns a view of the
same database limited to that visitor, and every read, including a look-up by id, is filtered by
it. `CopilotService.for_visitor()` wraps the service around such a view; indexes, model clients
and the connection are shared.

### Public demo (`controls/budget.py`, `api/main.py`)

When demo mode is on, the API gives each browser a random cookie and binds every request to that
visitor. Endpoints that can call a model first check the budget: a number of runs per visitor per
day and a total spend per day across visitors. Over either, the same workflow runs on the offline
baseline and the response says so. Nothing is refused.

### Control points (`controls/profile.py`, `workflow/graph.py`, `service.py`)

Four gate nodes sit in the graph: after prechecks (intake), after fact extraction (facts), after
citation verification (coverage) and after risk assessment (referral). Each asks the client's
`ClientProfile` what to do given the signals known at that point: line of business, largest
estimate, flags, coverage positions, lowest confidence, and whether a model call fell back.

- `auto`: the edge to the next node is taken.
- `notify`: an alert is stored and the edge to the next node is taken.
- `approve`: the gate sets `pending` and the graph ends. The service stores a `Checkpoint` with a
  snapshot for the reviewer and a memo of the work so far.

`CopilotService.decide_checkpoint` checks the approver's role, applies any change the person made
(edited facts, an overruled coverage position, a declined referral), appends the decision to the
review's history and runs the graph again. The entry router sends a resumed run to `restore`, which
recomputes the deterministic state, loads model outputs from the memo and jumps to the node after
the gate. `CopilotService.review` runs with no profile and therefore no gates; the CLI and the
evaluation suites use it.

## Data model

```
Claim ─┬─ Policy ── Coverage[]            ReviewResult ─┬─ ClaimFacts
       ├─ Exposure[]                                    ├─ ClaimSummary
       ├─ Note[]                                        ├─ CoverageFinding[] ── Citation[]
       ├─ Document[]                                    ├─ Flag[]
       ├─ PriorClaim[]                                  ├─ ProposedActivity[]
       └─ Adjuster                                      └─ GuardrailEvent[]
```

## Extending it

- **Another model vendor**: implement `LLMProvider.chat` in one file and add a section to
  `routing.toml`.
- **Another line of business**: add a form under `data/policies/` using the same heading and
  metadata conventions, add coverage codes, and add any line-specific prechecks.
- **A real claims system**: replace `Store.get_claim` / `list_claims` with calls to that system's
  API and write approved activities back in `decide_activity`.
