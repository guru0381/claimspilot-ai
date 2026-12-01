# Design decisions

Short records of the choices that shaped the system, with the alternative that was not taken.

## 1. A fixed workflow for reviews, an agent only for questions

**Decision.** Claim review is an explicit state machine. The tool-using agent is limited to Q&A.

**Why.** A coverage review is a procedure with a required order, and a claims organisation needs
to be able to state what that order is. Putting control flow in code makes each step testable and
makes cost and latency predictable (four model calls per single-exposure claim). An agent that
plans its own review could skip the citation check or the SIU assessment on any given run.

**Trade-off.** Less flexible on unusual claims. The Q&A agent covers the open-ended need.

## 2. Structured data is decided by rules, before the model

**Decision.** Policy period, purchased coverage, excluded driver and authority limits are checked
in `rules.py` and can end the coverage analysis for an exposure without a model call.

**Why.** These are exact comparisons. A model adds cost, latency and a non-zero error rate to a
question that has none. It also keeps the highest-stakes binary facts auditable in one file.

**Trade-off.** Rules must be maintained as products change. That is the right place for that cost.

## 3. Clause-level chunks with typed metadata

**Decision.** One chunk per policy clause, carrying its type, the coverages it applies to and what
it modifies.

**Why.** A fixed-size window can cut an exclusion in half or merge it with the next one, and the
analysis needs to know whether a passage grants or excludes. Clause boundaries are also what a
citation must point to.

**Trade-off.** Requires forms in a structured format. Real forms would need a parsing step per
form family; the metadata could be produced once by a model and reviewed.

## 4. Scope retrieval to forms in force, and follow modification links

**Decision.** Search only the base form and endorsements on the claim's policy. When a retrieved
clause is modified by an attached endorsement, add that endorsement's clauses.

**Why.** The most dangerous retrieval error in this domain is a clause that is relevant but not
part of the contract. Scoping removes it by construction and measurably improves ranking
(Recall@5 0.719 scoped against 0.635 unscoped). Following links guarantees that a buy-back
endorsement is seen together with the exclusion it changes.

## 5. Citations are verified mechanically, not by a second model

**Decision.** Quotes are checked by normalised string matching with a near-exact fallback.

**Why.** It is deterministic, free, and cannot itself hallucinate. It catches the two failures that
matter: a quote that is not in the clause, and a clause that was not in evidence.

**Trade-off.** It checks that the words exist, not that they support the conclusion. That needs a
judge model or human review, and is listed as future work.

## 6. A rules baseline behind the same interface as the model

**Decision.** `BaselineReasoner` implements every reasoner task without a model.

**Why.** It gives an offline demo, deterministic CI, a fallback during provider outages, and a
floor for evaluation. Without a baseline, an accuracy figure for the model has nothing to be
compared with.

**Trade-off.** More code to maintain, and the baseline is intentionally limited: it cannot read
negation or weigh facts, as its error list shows.

## 7. Actions come from a playbook

**Decision.** The model does not write next actions. `playbook.py` maps findings and flags to
activities with their authorising guideline.

**Why.** Consistency across adjusters, a single file for claims leadership to review, and a
bounded action space under prompt injection.

**Trade-off.** No novel suggestions from the review workflow. The Q&A agent's `propose_activity`
tool allows them, into the same approval queue.

## 8. "Not covered" is never a denial

**Decision.** A not-covered finding produces a reservation-of-rights proposal and a supervisor
review, and the UI calls it a "potential coverage issue".

**Why.** The synthetic guideline G.3, like real claims practice, does not let an adjuster deny
alone. Decision support should use the vocabulary of what the user is permitted to do.

## 9. Mask PII reversibly, and leave names alone

**Decision.** Pattern-based masking of structured identifiers with an in-memory vault; output is
unmasked locally.

**Why.** The provider never receives the raw values, and the adjuster still sees a complete
answer. Names are left in because the analysis depends on who did what (an excluded driver, a
resident relative).

**Trade-off.** Names and addresses reach the provider. A deployment with stricter requirements
would add an entity recogniser and consistent pseudonyms for people.

## 10. Per-task model routing in configuration

**Decision.** Each task names its model in `routing.toml`.

**Why.** Fact extraction and summarisation do not need the model that coverage analysis needs.
Routing in configuration makes the cost and quality trade-off a one-line change that the
evaluation harness can measure.

## 11. SQLite by default, Postgres when hosted, and a static UI

**Decision.** One file database locally, Postgres when a database URL is set, and a UI with no
build step.

**Why.** The project should run with one command for someone evaluating it, and it should also
run on a serverless host, where a file does not survive between requests. Neither choice leaks
into the core: the store is one class and the UI only speaks to the JSON API.

**Why hand-written SQL for two engines and not an ORM.** The schema is a dozen small tables of JSON
documents with a handful of queries. The portable subset of SQL covers all of them, and the
engine differences fit in two small driver classes. An ORM would add a
dependency and a second way to describe data that pydantic already describes.

**Trade-off.** Two engines mean two sets of behaviour to test. The storage tests are
parametrised over both and CI runs a Postgres service.

## 12. Control points are client configuration, and pausing is replay

**Decision.** Where a review alerts someone or waits for approval is set per client in a workflow
profile, with risk-based conditions. A paused review stores its work as a memo; on a decision the
graph is re-entered through a `restore` node that rebuilds state from the memo and jumps past the
control point.

**Why configuration.** Carriers already configure authority limits and approval routing in their
claims system and do it differently from one another. A fixed amount of autonomy fits none of them.
See [PRODUCT.md](PRODUCT.md).

**Why replay and not LangGraph interrupts with a checkpointer.** An approval can take hours and
must survive a restart, so the paused state has to be durable. The state holds retrieval hits, a PII
vault and other objects that are cheap to recompute and awkward to serialise. Screening, prechecks
and retrieval are pure functions of the claim and the facts, so they are recomputed on resume; only
model outputs and human decisions are stored, as JSON in the same SQLite store. A test asserts that
no model call is repeated across a pause.

**Trade-off.** The restore node must know which nodes are deterministic. A checkpointer would not
need that knowledge, at the cost of a second persistence mechanism and serialisable state.

**Fixed on purpose.** No profile can switch off approval of proposed activities, and the model has
no say in whether a claim stops: gates are rules over structured signals.

## 13. One sandbox per visitor, by scoping the store

**Decision.** In the public demo every browser gets a random cookie, every row the copilot
produces carries that visitor, and the service is handed a store that can only see that
visitor's rows.

**Why.** A link shared with several people would otherwise be one workspace: one person's
approval would change what the next person sees, and the demo would be different every time.
Scoping at the store means no endpoint can forget the filter. A look-up by id from another
visitor returns nothing, the same as an id that does not exist.

**Why not a database per visitor or in-memory sessions.** A serverless instance has no memory
between requests, and provisioning databases per visitor is a lot of machinery for a demo.

**Limit.** The cookie separates strangers. It is not authentication, and the page says so.

## 14. Over budget means the baseline, not an error

**Decision.** The public demo caps model use per visitor and per day. Past a cap, reviews and
questions run on the offline rules baseline and the page says which one it is.

**Why.** The alternative is a page that stops working late in the day, for the visitor who
happens to arrive then. The baseline already exists behind the same interface (decision 6), so
the workflow, the control points and the approvals all still run. What is lost is the model's
reasoning, and that is stated on every result.

**What actually bounds cost.** The daily budget, and the spend limit on the provider workspace
the key belongs to. The per-visitor count is a courtesy limit.

## 15. Live steps come from the tracer, not from a second execution path

**Decision.** The review endpoints have streaming variants that send one event per workflow node.
The events are emitted by the same wrapper that opens the node's trace span.

**Why.** A review takes ten to twenty seconds with a model. Someone watching should see which
step is running and what each one concluded. Emitting from the tracing wrapper means the live
view and the stored trace cannot disagree, and the workflow code has no knowledge of streaming.

**Why not token streaming.** Each model step returns a structured object that is validated
before anything is shown. Streaming partial JSON would show text that might then be rejected.

