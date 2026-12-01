"""OpenAI Chat Completions adapter (also works with OpenAI-compatible gateways)."""
from __future__ import annotations

import json

from .base import LLMError, LLMResponse, Message, ToolCall, ToolSpec


class OpenAIProvider:
    name = "openai"

    def __init__(self, client=None, timeout: float = 60.0) -> None:
        if client is None:
            try:
                import openai
            except ImportError as exc:  # pragma: no cover - depends on optional extra
                raise LLMError("pip install 'claimspilot[openai]' to use the OpenAI provider") from exc
            client = openai.OpenAI(timeout=timeout, max_retries=2)
        self.client = client

    @staticmethod
    def _to_wire(system: str, messages: list[Message]) -> list[dict]:
        wire: list[dict] = [{"role": "system", "content": system}]
        for m in messages:
            if m.role == "tool":
                wire.append({"role": "tool", "tool_call_id": m.tool_call_id, "content": m.content})
            elif m.role == "assistant":
                item: dict = {"role": "assistant", "content": m.content or None}
                if m.tool_calls:
                    item["tool_calls"] = [
                        {"id": c.id, "type": "function",
                         "function": {"name": c.name, "arguments": json.dumps(c.arguments)}}
                        for c in m.tool_calls]
                wire.append(item)
            else:
                wire.append({"role": "user", "content": m.content})
        return wire

    def chat(self, *, model: str, system: str, messages: list[Message], tools: list[ToolSpec] | None = None,
             force_tool: str | None = None, max_tokens: int = 1500, temperature: float = 0.0) -> LLMResponse:
        kwargs: dict = {"model": model, "messages": self._to_wire(system, messages),
                        "max_completion_tokens": max_tokens}
        if tools:
            kwargs["tools"] = [{"type": "function", "function": {
                "name": t.name, "description": t.description, "parameters": t.input_schema}} for t in tools]
        if force_tool:
            kwargs["tool_choice"] = {"type": "function", "function": {"name": force_tool}}
        try:
            resp = self.client.chat.completions.create(**kwargs)
        except Exception as exc:
            raise LLMError(f"openai call failed: {exc}") from exc

        choice = resp.choices[0]
        calls: list[ToolCall] = []
        for c in choice.message.tool_calls or []:
            try:
                args = json.loads(c.function.arguments or "{}")
            except json.JSONDecodeError as exc:
                raise LLMError(f"openai returned unparseable tool arguments: {exc}") from exc
            calls.append(ToolCall(id=c.id, name=c.function.name, arguments=args))
        usage = resp.usage
        return LLMResponse(text=choice.message.content or "", tool_calls=calls, model=resp.model,
                           input_tokens=getattr(usage, "prompt_tokens", 0) or 0,
                           output_tokens=getattr(usage, "completion_tokens", 0) or 0,
                           stop_reason=choice.finish_reason or "")
