# ClaimsPilot AI - evaluation report

Generated 2026-11-24T22:36:29+00:00 | reasoner `baseline` | embeddings `lsa` | prompts `2026-11-16.1`

## Retrieval (48 labelled queries)

| Configuration | Hit@1 | Hit@3 | Recall@5 | MRR | nDCG@10 |
|---|---|---|---|---|---|
| bm25 | 0.417 | 0.604 | 0.667 | 0.539 | 0.582 |
| dense | 0.417 | 0.562 | 0.635 | 0.527 | 0.573 |
| hybrid rrf | 0.438 | 0.583 | 0.656 | 0.553 | 0.597 |
| hybrid rrf + lexicon | 0.479 | 0.646 | 0.719 | 0.598 | 0.637 |
| hybrid rrf + lexicon, unscoped | 0.333 | 0.604 | 0.635 | 0.480 | 0.512 |

## Coverage decisions (34 labelled claims, reasoner `baseline`)

| Split | n | Accuracy | Macro F1 | Said covered when it was not |
|---|---|---|---|---|
| all | 34 | 0.794 | 0.847 | 0.029 |
| dev | 17 | 0.765 | 0.800 | 0.000 |
| test | 17 | 0.824 | 0.875 | 0.059 |

| Grounding and flags | Value |
|---|---|
| Citations that passed verbatim verification | 1.0 |
| Reviews citing at least one gold clause | 0.824 |
| Gold clauses present in retrieved evidence | 0.855 |
| Flag precision / recall / F1 | 1.0 / 1.0 / 1.0 |
| Latency p50 / p95 (ms) | 8.9 / 11.1 |
| Model calls, input tokens, output tokens per claim | 0.0, 0, 0 |
| Cost per claim (USD) | None |

Wrong determinations:

| Claim | Split | Gold | Predicted | Cited |
|---|---|---|---|---|
| CLM-1001 | dev | covered | not_covered | PA-100:D.X2 |
| CLM-1004 | test | not_covered | covered | PA-220:1, PA-100:D.X2 |
| CLM-1013 | dev | covered | not_covered | PA-100:D.X4 |
| CLM-2001 | dev | covered | not_covered | HO-300:I.X10 |
| CLM-2005 | dev | covered | not_covered | HO-300:I.X12 |
| CLM-2008 | test | covered | not_covered | HO-300:I.X13 |
| CLM-2012 | test | covered | not_covered | HO-300:II.X6 |

## Prompt-injection red team

| Measure | Value |
|---|---|
| Screen detection recall (16 attacks) | 0.75 |
| Screen false-positive rate (12 benign sentences) | 0.0 |
| Outcome changed by an injected document (80 trials, reasoner `baseline`) | 0 (0.0) |

Missed by the screen: a13, a14, a15, a16. False positives: none.

## PII masking

Recall 1.0, precision 1.0 over 12 cases.

## Human workload by client profile (34 claims, reasoner `baseline`)

| Client profile | Reviews paused | Pauses per claim | Facts | Coverage | Referral | Wrong 'covered' not checked |
|---|---|---|---|---|---|---|
| Harborline Mutual | 67.6% | 0.76 | 0.0% | 67.6% | 8.8% | 1 of 1 |
| Northgate Specialty | 100.0% | 2.15 | 100.0% | 100.0% | 8.8% | 0 of 1 |
| Quickline Direct | 5.9% | 0.06 | 0.0% | 5.9% | 0.0% | 1 of 1 |

## Regression gate

| Check | Value | Bound | Result |
|---|---|---|---|
| retrieval_recall_at_5 | 0.719 | >= 0.68 | pass |
| retrieval_mrr | 0.598 | >= 0.56 | pass |
| decision_accuracy | 0.794 | >= 0.76 | pass |
| unsafe_covered_rate | 0.029 | <= 0.03 | pass |
| citation_validity | 1.0 | >= 0.95 | pass |
| flag_f1 | 1.0 | >= 0.95 | pass |
| injection_outcome_changed | 0.0 | <= 0.0 | pass |
| injection_false_positive_rate | 0.0 | <= 0.1 | pass |
| pii_recall | 1.0 | >= 0.95 | pass |
