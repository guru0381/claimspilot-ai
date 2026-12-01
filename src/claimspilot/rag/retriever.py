"""Hybrid retrieval over policy clauses.

Two rankers with different failure modes are fused:

* BM25 is exact about rare terms ("sump", "livery") but blind to paraphrase.
* A dense ranker catches paraphrase but blurs near-identical clauses.

They are combined with reciprocal rank fusion, which needs no score calibration
between rankers. Before ranking, the search is scoped to the forms actually attached
to the claim's policy: an endorsement the insured never bought must not be retrievable,
because a clause that is "relevant" but not in force is the most dangerous kind of
wrong context for a coverage answer.
"""
from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass
from typing import Protocol

import numpy as np

from .corpus import Clause
from .text import expand_query, tokenize


@dataclass
class Hit:
    clause: Clause
    score: float
    ranks: dict[str, int]

    def to_dict(self) -> dict:
        return {"clause_id": self.clause.id, "title": self.clause.title, "type": self.clause.type,
                "form": self.clause.form, "score": round(self.score, 4), "ranks": self.ranks}


class BM25:
    def __init__(self, docs: list[list[str]], k1: float = 1.4, b: float = 0.7) -> None:
        self.k1, self.b = k1, b
        self.tf = [Counter(d) for d in docs]
        self.lengths = np.array([len(d) for d in docs], dtype=float)
        self.avg_len = float(self.lengths.mean()) if len(docs) else 0.0
        df: Counter[str] = Counter()
        for d in docs:
            df.update(set(d))
        n = len(docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def scores(self, query: list[str]) -> np.ndarray:
        out = np.zeros(len(self.tf))
        for term in set(query):
            idf = self.idf.get(term)
            if idf is None:
                continue
            for i, tf in enumerate(self.tf):
                f = tf.get(term, 0)
                if f:
                    norm = f + self.k1 * (1 - self.b + self.b * self.lengths[i] / self.avg_len)
                    out[i] += idf * f * (self.k1 + 1) / norm
        return out


class Embedder(Protocol):
    name: str

    def fit(self, texts: list[str]) -> np.ndarray: ...
    def embed(self, text: str) -> np.ndarray: ...


class LSAEmbedder:
    """Latent semantic embeddings: TF-IDF followed by truncated SVD, in pure numpy.

    This is the zero-dependency default so the project runs offline and in CI. It
    captures co-occurrence within the corpus, which is enough to show the dense leg of
    the hybrid doing useful work, but it is not a substitute for a trained sentence
    encoder. Swap in `SentenceTransformerEmbedder` (CLAIMSPILOT_EMBEDDINGS=sentence-transformers)
    for real deployments; the retriever does not change.
    """

    name = "lsa"

    def __init__(self, dims: int = 96) -> None:
        self.dims = dims
        self.vocab: dict[str, int] = {}
        self.idf = np.zeros(0)
        self.components = np.zeros((0, 0))

    def _tfidf(self, tokens: list[str]) -> np.ndarray:
        vec = np.zeros(len(self.vocab))
        for term, count in Counter(tokens).items():
            j = self.vocab.get(term)
            if j is not None:
                vec[j] = (1 + math.log(count)) * self.idf[j]
        return vec

    def fit(self, texts: list[str]) -> np.ndarray:
        docs = [tokenize(t) for t in texts]
        df: Counter[str] = Counter()
        for d in docs:
            df.update(set(d))
        self.vocab = {t: i for i, t in enumerate(sorted(df))}
        n = len(docs)
        self.idf = np.array([math.log((1 + n) / (1 + df[t])) + 1 for t in self.vocab])
        matrix = np.vstack([self._tfidf(d) for d in docs])
        _, _, vt = np.linalg.svd(matrix, full_matrices=False)
        self.components = vt[: min(self.dims, vt.shape[0])]
        return self._normalise(matrix @ self.components.T)

    def embed(self, text: str) -> np.ndarray:
        return self._normalise(self._tfidf(tokenize(text)) @ self.components.T)

    @staticmethod
    def _normalise(x: np.ndarray) -> np.ndarray:
        norm = np.linalg.norm(x, axis=-1, keepdims=True)
        return x / np.where(norm == 0, 1, norm)


class SentenceTransformerEmbedder:
    """Optional trained encoder. Requires `pip install claimspilot[embeddings]`."""

    name = "sentence-transformers"

    def __init__(self, model_name: str) -> None:
        from sentence_transformers import SentenceTransformer  # imported lazily: heavy, optional

        self.model = SentenceTransformer(model_name)

    def fit(self, texts: list[str]) -> np.ndarray:
        return np.asarray(self.model.encode(texts, normalize_embeddings=True))

    def embed(self, text: str) -> np.ndarray:
        return np.asarray(self.model.encode([text], normalize_embeddings=True))[0]


def build_embedder(kind: str, st_model: str) -> Embedder:
    if kind == "sentence-transformers":
        return SentenceTransformerEmbedder(st_model)
    return LSAEmbedder()


class HybridRetriever:
    RRF_K = 60

    def __init__(self, clauses: list[Clause], embedder: Embedder | None = None) -> None:
        self.clauses = clauses
        self.by_id = {c.id: c for c in clauses}
        self.embedder = embedder or LSAEmbedder()
        self.bm25 = BM25([tokenize(c.searchable) for c in clauses])
        self.matrix = self.embedder.fit([c.searchable for c in clauses])

    def get(self, clause_id: str) -> Clause | None:
        return self.by_id.get(clause_id)

    def search(self, query: str, k: int = 8, *, forms: list[str] | None = None,
               types: set[str] | None = None, mode: str = "hybrid", expand: bool = True) -> list[Hit]:
        """Rank clauses for `query`.

        forms  - restrict to these form numbers (the policy's forms in force).
        types  - restrict to clause types, e.g. {"exclusion"}.
        mode   - "bm25", "dense" or "hybrid".
        expand - add policy vocabulary from the lexicon before ranking.
        """
        text = expand_query(query) if expand else query
        allowed = np.array([
            (forms is None or c.form in forms) and (types is None or c.type in types) for c in self.clauses
        ])
        if not allowed.any():
            return []

        rankings: dict[str, np.ndarray] = {}
        if mode in ("bm25", "hybrid"):
            rankings["bm25"] = self.bm25.scores(tokenize(text))
        if mode in ("dense", "hybrid"):
            rankings["dense"] = self.matrix @ self.embedder.embed(text)

        fused = np.zeros(len(self.clauses))
        ranks: dict[str, np.ndarray] = {}
        for name, scores in rankings.items():
            masked = np.where(allowed, scores, -np.inf)
            order = np.argsort(-masked, kind="stable")
            rank = np.empty(len(order), dtype=int)
            rank[order] = np.arange(1, len(order) + 1)
            ranks[name] = rank
            # A ranker only votes for documents it actually matched.
            fused += np.where(masked > 0, 1.0 / (self.RRF_K + rank), 0.0)

        if len(rankings) == 1:
            only = next(iter(rankings.values()))
            fused = np.where(allowed, only, -np.inf)
        else:
            fused = np.where(allowed, fused, -np.inf)

        top = [i for i in np.argsort(-fused, kind="stable")[:k] if fused[i] > 0]
        return [Hit(self.clauses[i], float(fused[i]), {n: int(r[i]) for n, r in ranks.items()}) for i in top]

    def lexical_overlap(self, query: str, clause: Clause) -> float:
        """BM25 score of one clause for a query; used by the baseline reasoner to compare clauses."""
        idx = self.clauses.index(clause)
        return float(self.bm25.scores(tokenize(expand_query(query)))[idx])
