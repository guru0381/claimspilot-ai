"""Task-level model routing, structured output, and usage accounting."""
from __future__ import annotations

import time
import tomllib
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from ..observability.tracing import current_tracer
from .base import LLMError, LLMProvider, LLMResponse, Message, ToolSpec

T = TypeVar("T", bound=BaseModel)


class ModelRouter:
    """Sends each named task to the model configured for it and records what it cost."""

    def __init__(self, provider: LLMProvider, routing_file: Path, max_tokens: int = 1500) -> None:
        self.provider = provider
        self.max_tokens = max_tokens
        config = tomllib.loads(routing_file.read_text()) if routing_file.exists() else {}
        section = config.get(provider.name, {})
        self.tasks: dict[str, str] = section.get("tasks", {})
        self.prices: dict[str, dict[str, float]] = section.get("prices", {})

    def model_for(self, task: str) -> str:
        if task not in self.tasks:
            raise LLMError(f"no model configured for task '{task}' on provider '{self.provider.name}'")
        return self.tasks[task]

    def cost(self, model: str, input_tokens: int, output_tokens: int) -> float | None:
        price = self.prices.get(model)
        if not price:
            return None
        return (input_tokens * price["input"] + output_tokens * price["output"]) / 1_000_000

    def chat(self, task: str, *, system: str, messages: list[Message], tools: list[ToolSpec] | None = None,
             force_tool: str | None = None, max_tokens: int | None = None) -> LLMResponse:
        model = self.model_for(task)
        tracer = current_tracer()
        with tracer.span(f"llm:{task}", kind="llm", model=model, provider=self.provider.name) as span:
            started = time.perf_counter()
            resp = self.provider.chat(model=model, system=system, messages=messages, tools=tools,
                                      force_tool=force_tool, max_tokens=max_tokens or self.max_tokens)
            span.update(input_tokens=resp.input_tokens, output_tokens=resp.output_tokens,
                        cost_usd=self.cost(model, resp.input_tokens, resp.output_tokens),
                        stop_reason=resp.stop_reason,
                        latency_ms=round((time.perf_counter() - started) * 1000, 1))
        return resp

    def structured(self, task: str, schema: type[T], *, system: str, user: str, retries: int = 1) -> T:
        """Get an instance of `schema` from the model.

        The schema is offered as a tool and the model is asked to answer by calling it.
        OpenAI and older Claude models accept a forced tool choice; Claude Opus 5.5 and
        Sonnet 5.5 reject it with a 400, so the Anthropic adapter uses `auto` plus an
        instruction. Either way the arguments are validated with pydantic, and on failure
        (or if no tool call came back) the model gets one chance to repair its output.
        """
        tool = ToolSpec(name="submit", description=f"Submit the {schema.__name__} result.",
                        input_schema=schema.model_json_schema())
        messages = [Message(role="user", content=user)]
        last_error = ""
        for _ in range(retries + 1):
            resp = self.chat(task, system=system, messages=messages, tools=[tool], force_tool="submit")
            if not resp.tool_calls:
                last_error = "model did not call the submit tool"
            else:
                call = resp.tool_calls[0]
                try:
                    return schema.model_validate(call.arguments)
                except ValidationError as exc:
                    last_error = str(exc)
                    messages.append(Message(role="assistant", tool_calls=[call]))
                    messages.append(Message(role="tool", tool_call_id=call.id,
                                            content=f"Rejected. Fix these validation errors and resubmit:\n{exc}"))
                    continue
            messages.append(Message(role="user", content="Call the submit tool with a valid result."))
        raise LLMError(f"{task}: no valid {schema.__name__} after {retries + 1} attempts: {last_error}")
