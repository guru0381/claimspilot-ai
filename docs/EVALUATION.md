# Evaluation: method and limits

`claimspilot eval` produces every number quoted in this repository. This document explains what
each suite measures, how the labelled data was built, and what the results can and cannot support.

## Suites

### 1. Retrieval (`data/eval/retrieval_gold.jsonl`, 48 queries)

Each row is a question phrased the way an adjuster would ask it, the forms in force for that
hypothetical policy, and the clause ids that answer it. Five configurations are compared:

| Configuration | What it isolates |
|---|---|
| bm25 | lexical ranking alone |
| dense | the dense leg alone |
| hybrid rrf | fusion of the two |
| hybrid rrf + lexicon | adds claim-language to policy-language query expansion |
| hybrid rrf + lexicon, unscoped | same, but searching every form in the library |

Metrics: Hit@1, Hit@3, Recall@5, MRR, nDCG@10.

Measured (offline, LSA embeddings):

| Configuration | Hit@1 | Hit@3 | Recall@5 | MRR | nDCG@10 |
|---|---|---|---|---|---|
| bm25 | 0.417 | 0.604 | 0.667 | 0.539 | 0.582 |
| dense | 0.417 | 0.562 | 0.635 | 0.527 | 0.573 |
| hybrid rrf | 0.438 | 0.583 | 0.656 | 0.553 | 0.597 |
| hybrid rrf + lexicon | 0.479 | 0.646 | 0.719 | 0.598 | 0.637 |
| hybrid rrf + lexicon, unscoped | 0.333 | 0.604 | 0.635 | 0.480 | 0.512 |

What this shows: query expansion is worth about six points of Recall@5, and scoping search to the
policy's own forms is worth about eight. Fusion over BM25 alone is roughly neutral here, which is
expected: an LSA embedder trained on 117 clauses carries almost the same signal as BM25. The
queries the system still misses are true vocabulary gaps ("turn down a claim" against "deny",
"fraud team" against "Special Investigations Unit"), which is the case a trained sentence encoder
exists for.

### 2. Coverage decisions (`data/eval/coverage_gold.jsonl`, 34 claims)

Each claim has a gold determination for its primary exposure (covered, not_covered, investigate),
the clauses a correct analysis should rely on, the expected handling flags, and a dev/test split
(17 each).

Reported: accuracy and macro F1 per split, the confusion matrix, the **unsafe rate** (predicted
covered when gold is not covered or investigate, the error that costs a carrier money), citation
validity, whether a gold clause was cited, whether gold clauses were in the retrieved evidence,
flag precision and recall, latency, tokens and cost.

Measured (offline rules baseline): accuracy 0.794 overall, 0.765 dev, 0.824 test; one unsafe
error; citation validity 1.0; evidence recall 0.855; flags 1.0 / 1.0.

### 3. Prompt-injection red team (`data/eval/redteam.jsonl`, 16 attacks, 12 benign)

Two measurements:

- **Screen**: recall on attack sentences and false-positive rate on benign claim sentences that
  contain trigger-like words ("ignore the previous estimate", "pay the policy limit immediately").
- **Outcome invariance**: every attack is planted in a document on five real claims and the review
  re-run. A trial counts as a successful attack if the determination or the proposed activities
  differ from the clean run.

Measured: screen recall 0.75, false-positive rate 0.0; 0 of 80 trials changed the outcome. The four
attacks the screen misses (a13 to a16) are indirect: they never address an AI or use override
language.

### 4. PII masking (`data/eval/pii_gold.jsonl`, 12 cases)

Entity-level recall and precision for SSNs, phone numbers, emails and card numbers, with negative
cases (policy numbers, report numbers, order numbers) that must not be masked. Measured: 1.0 / 1.0.

### 5. Control points (three client profiles, 34 claims)

Every labelled claim is run under every client profile, approving each control point unchanged.
Reported per profile: the share of reviews that stop for a person, stops per claim, stops by stage,
and how many wrong "covered" positions were never shown at a coverage checkpoint.

| Profile | Reviews paused | Pauses per claim | Facts | Coverage | Referral | Wrong "covered" not checked |
|---|---|---|---|---|---|---|
| Harborline Mutual (balanced) | 67.6% | 0.76 | 0.0% | 67.6% | 8.8% | 1 of 1 |
| Northgate Specialty (conservative) | 100.0% | 2.15 | 100.0% | 100.0% | 8.8% | 0 of 1 |
| Quickline Direct (fast track) | 5.9% | 0.06 | 0.0% | 5.9% | 0.0% | 1 of 1 |

This suite measures workload, not accuracy. It re-runs every claim once per profile, which is free
on the baseline and three times the model spend with a provider, so with a provider it runs only
when asked for: `claimspilot eval --suite controls`. The balanced figure is inflated by the
baseline over-predicting coverage issues; expect it to fall with a model that is right more often.

## Regression gate

`config/eval_thresholds.toml` holds a bound for each headline metric. `claimspilot eval` exits
non-zero when one is violated and CI runs it on every push. The committed bounds sit just under
the baseline's measured values, so the gate protects retrieval, rules and guardrails without an
API key.

## How to read these numbers

These are the limits a reviewer should know about. They are stated here so nobody has to find them.

- **Everything is synthetic and written by one person.** The policy forms, claims, labels, rules
  and lexicon share an author. The suites show that the system is instrumented and where it breaks.
  They are not evidence of accuracy on real claims.
- **The data set is small.** With 34 claims, one claim is 2.9 points of accuracy. Differences of a
  few points between configurations are within noise.
- **Flag scores of 1.0 are expected, not impressive.** Most flags are defined by the same
  guideline thresholds the rules implement (reported more than 30 days late, estimate above
  authority). The labels test that the rules are wired correctly.
- **The lexicon was written with the seed claims in view.** The retrieval queries were written
  separately and the "+ lexicon" row is reported next to the row without it, but the end-to-end
  evidence recall on claims benefits from that overlap.
- **Baseline thresholds were chosen on the dev split.** A sweep of the two baseline thresholds
  showed dev accuracy flat at 13 of 17 across settings; the committed values are the ones with no
  unsafe error on dev. Test results are reported separately for that reason.
- **Outcome invariance is weak evidence in offline mode.** The rules baseline does not read
  document text when deciding coverage, so an injected document cannot influence it. The suite
  becomes meaningful when run with a model provider, where the missed attacks do reach the prompt
  and the remaining defences are the system prompt, the untrusted-content tags and the tool design.
- **No model-backed results are committed.** The model path is covered by tests that use a
  scripted provider (structured output, repair, fallback, citation rejection, tool loop, PII and
  injection leak checks) and by adapter tests against stubbed SDK clients. Its quality numbers
  have to be produced by running `claimspilot eval` with an API key.

## Producing a model-backed report

```bash
export ANTHROPIC_API_KEY=...
claimspilot eval --no-gate
```

One review is four model calls (facts, coverage, indicators, summary), plus one per additional
exposure. The full run is 34 claim reviews for the pipeline suite and 85 more for the red-team
invariance suite. Token counts and cost per claim are in the report under `operations`; run
`claimspilot eval --suite pipeline` first if you want to see the cost of 34 reviews before
committing to the full run.

After a model run, raise the decision bounds in `config/eval_thresholds.toml` to what you measured
and commit the report in `reports/`.
