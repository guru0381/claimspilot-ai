"""Metric helpers. Small, dependency-free and unit-tested, because numbers in a report
are only worth something if the code that produces them is boring and checkable."""
from __future__ import annotations

import math
from collections import Counter


def recall_at_k(ranked: list[str], relevant: set[str], k: int) -> float:
    return len(set(ranked[:k]) & relevant) / len(relevant) if relevant else 0.0


def hit_at_k(ranked: list[str], relevant: set[str], k: int) -> float:
    return 1.0 if set(ranked[:k]) & relevant else 0.0


def reciprocal_rank(ranked: list[str], relevant: set[str]) -> float:
    return next((1.0 / i for i, doc in enumerate(ranked, start=1) if doc in relevant), 0.0)


def ndcg_at_k(ranked: list[str], relevant: set[str], k: int) -> float:
    dcg = sum(1.0 / math.log2(i + 1) for i, doc in enumerate(ranked[:k], start=1) if doc in relevant)
    ideal = sum(1.0 / math.log2(i + 1) for i in range(1, min(len(relevant), k) + 1))
    return dcg / ideal if ideal else 0.0


def mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = (len(ordered) - 1) * p
    lo, hi = math.floor(idx), math.ceil(idx)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (idx - lo)


def classification_report(gold: list[str], pred: list[str], labels: list[str]) -> dict:
    confusion = {g: {p: 0 for p in labels} for g in labels}
    for g, p in zip(gold, pred, strict=True):
        confusion[g][p] += 1
    per_class, f1s = {}, []
    for label in labels:
        tp = confusion[label][label]
        fp = sum(confusion[g][label] for g in labels if g != label)
        fn = sum(confusion[label][p] for p in labels if p != label)
        precision = tp / (tp + fp) if tp + fp else 0.0
        recall = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        per_class[label] = {"precision": round(precision, 3), "recall": round(recall, 3), "f1": round(f1, 3),
                            "support": tp + fn}
        f1s.append(f1)
    correct = sum(confusion[label][label] for label in labels)
    return {"accuracy": round(correct / len(gold), 3) if gold else 0.0, "macro_f1": round(mean(f1s), 3),
            "per_class": per_class, "confusion": confusion, "n": len(gold)}


def set_prf(gold_sets: list[set[str]], pred_sets: list[set[str]]) -> dict:
    """Micro-averaged precision / recall / F1 over multi-label sets (used for flags)."""
    tp = sum(len(g & p) for g, p in zip(gold_sets, pred_sets, strict=True))
    fp = sum(len(p - g) for g, p in zip(gold_sets, pred_sets, strict=True))
    fn = sum(len(g - p) for g, p in zip(gold_sets, pred_sets, strict=True))
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    missed, spurious = Counter(), Counter()
    for g, p in zip(gold_sets, pred_sets, strict=True):
        missed.update(g - p)
        spurious.update(p - g)
    return {"precision": round(precision, 3), "recall": round(recall, 3), "f1": round(f1, 3),
            "missed": dict(missed), "spurious": dict(spurious)}
