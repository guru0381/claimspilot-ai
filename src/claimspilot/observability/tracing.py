"""Minimal span tracing.

Every review run and every question produces a tree of spans (workflow node, retrieval,
model call, guardrail) with timing, token counts and cost. Spans are stored with the
run so "why did the copilot say that?" can be answered after the fact, which is the
practical meaning of observability for an agent in a regulated workflow.
"""
from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field


@dataclass
class Span:
    name: str
    kind: str
    start_ms: float
    duration_ms: float = 0.0
    status: str = "ok"
    attrs: dict = field(default_factory=dict)

    def update(self, **attrs) -> None:
        self.attrs.update(attrs)

    def to_dict(self) -> dict:
        return {"name": self.name, "kind": self.kind, "start_ms": round(self.start_ms, 1),
                "duration_ms": round(self.duration_ms, 1), "status": self.status, "attrs": self.attrs}


class Tracer:
    def __init__(self, run_id: str | None = None, label: str = "",
                 on_step: Callable[[dict], None] | None = None) -> None:
        self.run_id = run_id or uuid.uuid4().hex[:12]
        self.label = label
        self.spans: list[Span] = []
        self._t0 = time.perf_counter()
        self._on_step = on_step

    def step(self, event: dict) -> None:
        """Tell whoever is watching this run that a workflow step started or finished. Used to
        show a review as it happens; a failing listener never affects the run."""
        if self._on_step is not None:
            try:
                self._on_step(event)
            except Exception:
                pass

    @contextmanager
    def span(self, name: str, kind: str = "step", **attrs):
        span = Span(name=name, kind=kind, start_ms=(time.perf_counter() - self._t0) * 1000, attrs=dict(attrs))
        self.spans.append(span)
        started = time.perf_counter()
        try:
            yield span
        except Exception as exc:
            span.status = "error"
            span.attrs["error"] = f"{type(exc).__name__}: {exc}"[:300]
            raise
        finally:
            span.duration_ms = (time.perf_counter() - started) * 1000

    def usage(self) -> dict:
        llm = [s for s in self.spans if s.kind == "llm"]
        costs = [s.attrs.get("cost_usd") for s in llm]
        return {
            "llm_calls": len(llm),
            "input_tokens": sum(s.attrs.get("input_tokens", 0) for s in llm),
            "output_tokens": sum(s.attrs.get("output_tokens", 0) for s in llm),
            "cost_usd": round(sum(c for c in costs if c is not None), 6) if any(c is not None for c in costs) else None,
            "duration_ms": round((time.perf_counter() - self._t0) * 1000, 1),
        }


_current: ContextVar[Tracer | None] = ContextVar("claimspilot_tracer", default=None)


def current_tracer() -> Tracer:
    tracer = _current.get()
    if tracer is None:            # code running outside a run still works; spans are discarded
        tracer = Tracer(label="untracked")
    return tracer


@contextmanager
def use_tracer(tracer: Tracer):
    token = _current.set(tracer)
    try:
        yield tracer
    finally:
        _current.reset(token)
