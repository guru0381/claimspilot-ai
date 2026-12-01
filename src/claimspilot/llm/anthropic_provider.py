"""Anthropic Messages API adapter."""
from __future__ import annotations

from .base import LLMError, LLMResponse, Message, ToolCall, ToolSpec


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, client=None, timeout: float = 60.0) -> None:
        if client is None:
            try:
                import anthropic
            except ImportError as exc:  # pragma: no cover - depends on optional extra
                raise LLMError("pip install 'claimspilot[anthropic]' to use the Anthropic provider") from exc
            client = anthropic.Anthropic(timeout=timeout, max_retries=2)
        self.client = client

    @staticmethod
    def _to_wire(messages: list[Message]) -> list[dict]:
        wire: list[dict] = []
        for m in messages:
            if m.role == "tool":
                block = {"type": "tool_result", "tool_use_id": m.tool_call_id, "content": m.content}
                # Results of parallel tool calls must share one user turn.
                if wire and wire[-1]["role"] == "user" and isinstance(wire[-1]["content"], list) \
                        and wire[-1]["content"] and wire[-1]["content"][0].get("type") == "tool_result":
                    wire[-1]["content"].append(block)
                else:
                    wire.append({"role": "user", "content": [block]})
            elif m.role == "assistant":
                blocks: list[dict] = []
                if m.content:
                    blocks.append({"type": "text", "text": m.content})
                blocks += [{"type": "tool_use", "id": c.id, "name": c.name, "input": c.arguments}
                           for c in m.tool_calls]
                wire.append({"role": "assistant", "content": blocks})
            else:
                wire.append({"role": "user", "content": m.content})
        return wire

    def chat(self, *, model: str, system: str, messages: list[Message], tools: list[ToolSpec] | None = None,
             force_tool: str | None = None, max_tokens: int = 1500, temperature: float = 0.0) -> LLMResponse:
        kwargs: dict = {"model": model, "system": system, "messages": self._to_wire(messages),
                        "max_tokens": max_tokens}
        if tools:
            kwargs["tools"] = [{"name": t.name, "description": t.description, "input_schema": t.input_schema}
                               for t in tools]
        if force_tool:
            # Claude Opus 5.5 and Sonnet 5.5 reject forced tool choice with a 400 (see the tool-use
            # docs), so ask for the tool in the prompt instead. The router validates what comes back.
            kwargs["tool_choice"] = {"type": "auto"}
            kwargs["system"] = (
                f"{system}\n\nRespond only by calling the `{force_tool}` tool. "
                "Do not answer in plain text."
            )
        try:
            resp = self.client.messages.create(**kwargs)
        except Exception as exc:
            raise LLMError(f"anthropic call failed: {exc}") from exc

        text = "".join(b.text for b in resp.content if b.type == "text")
        calls = [ToolCall(id=b.id, name=b.name, arguments=dict(b.input))
                 for b in resp.content if b.type == "tool_use"]
        return LLMResponse(text=text, tool_calls=calls, model=resp.model,
                           input_tokens=resp.usage.input_tokens, output_tokens=resp.usage.output_tokens,
                           stop_reason=resp.stop_reason or "")
