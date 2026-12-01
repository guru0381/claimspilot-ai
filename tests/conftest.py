"""Shared fixtures. Tests never touch the network: the offline baseline or a scripted
fake provider stands in for a model."""
from __future__ import annotations

import os
import tempfile
from collections.abc import Callable
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="claimspilot-tests-"))
os.environ["CLAIMSPILOT_DB_PATH"] = str(_TMP / "api.db")
os.environ["CLAIMSPILOT_REPORTS_DIR"] = str(_TMP / "reports")
os.environ["CLAIMSPILOT_PROVIDER"] = "offline"

import pytest  # noqa: E402

from claimspilot.config import Settings  # noqa: E402
from claimspilot.llm.base import LLMError, LLMResponse, Message, ToolCall, ToolSpec  # noqa: E402
from claimspilot.rag.corpus import load_corpus  # noqa: E402
from claimspilot.rag.retriever import HybridRetriever  # noqa: E402
from claimspilot.service import CopilotService  # noqa: E402
from claimspilot.store.db import Store  # noqa: E402


@pytest.fixture(scope="session")
def settings() -> Settings:
    return Settings(provider="offline", db_path=_TMP / "unit.db", reports_dir=_TMP / "reports")


@pytest.fixture(scope="session")
def retriever(settings: Settings) -> HybridRetriever:
    return HybridRetriever(load_corpus(settings.data_dir))


@pytest.fixture()
def service(settings: Settings, retriever: HybridRetriever, tmp_path: Path) -> CopilotService:
    return CopilotService(settings, store=Store(tmp_path / "t.db"), retriever=retriever)


class FakeProvider:
    """A scripted model. `script(schema_or_mode, system, messages, tools)` returns either a dict
    (arguments for the forced tool), a list of ToolCall, a str (plain text), or raises."""

    name = "anthropic"   # reuse the anthropic routing table

    def __init__(self, script: Callable) -> None:
        self.script = script
        self.calls: list[dict] = []

    def chat(self, *, model: str, system: str, messages: list[Message], tools: list[ToolSpec] | None = None,
             force_tool: str | None = None, max_tokens: int = 1500, temperature: float = 0.0) -> LLMResponse:
        self.calls.append({"model": model, "system": system, "messages": list(messages), "force_tool": force_tool})
        key = "agent"
        if force_tool == "submit" and tools:
            key = tools[0].description.removeprefix("Submit the ").removesuffix(" result.")
        out = self.script(key, system, messages, tools)
        if isinstance(out, Exception):
            raise out
        if isinstance(out, str):
            return LLMResponse(text=out, tool_calls=[], model=model, input_tokens=100, output_tokens=20)
        if isinstance(out, dict):
            out = [ToolCall(id=f"call_{len(self.calls)}", name=force_tool or "submit", arguments=out)]
        return LLMResponse(text="", tool_calls=out, model=model, input_tokens=1200, output_tokens=150,
                           stop_reason="tool_use")

    def prompt_text(self) -> str:
        """Everything that was sent to the 'model', for leak assertions."""
        return "\n".join(c["system"] + "\n" + "\n".join(m.content for m in c["messages"]) for c in self.calls)


@pytest.fixture()
def make_llm_service(settings: Settings, retriever: HybridRetriever, tmp_path: Path):
    def build(script: Callable) -> tuple[CopilotService, FakeProvider]:
        provider = FakeProvider(script)
        svc = CopilotService(settings, store=Store(tmp_path / "llm.db"), retriever=retriever, provider=provider)
        return svc, provider
    return build


__all__ = ["FakeProvider", "LLMError", "ToolCall"]
