"""Provider-neutral chat interface.

The rest of the system speaks only these types. A provider adapter translates them to
and from one vendor's wire format, so adding a vendor is one file and switching vendor
is one environment variable.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol


@dataclass
class ToolSpec:
    name: str
    description: str
    input_schema: dict


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict


@dataclass
class Message:
    role: str                       # "user" | "assistant" | "tool"
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)   # assistant turns
    tool_call_id: str | None = None                            # tool turns


@dataclass
class LLMResponse:
    text: str
    tool_calls: list[ToolCall]
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    stop_reason: str = ""


class LLMProvider(Protocol):
    name: str

    def chat(self, *, model: str, system: str, messages: list[Message], tools: list[ToolSpec] | None = None,
             force_tool: str | None = None, max_tokens: int = 1500, temperature: float = 0.0) -> LLMResponse:
        """One model turn. `force_tool` makes the model answer by calling that tool,
        which is how structured output is obtained on every provider."""
        ...


class LLMError(RuntimeError):
    """Raised when a provider call fails or returns output that cannot be used."""
