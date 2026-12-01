"""Scripted LLM for tests and offline demos — never touches the network.

``MockLLM(script)`` returns the script items in order. An item is

* an :class:`LLMResponse` (returned as is; ``text`` is filled from ``parsed`` when empty),
* a callable ``(messages, kwargs) -> LLMResponse`` (``kwargs`` holds ``tools``,
  ``response_schema``, ``role``, ``reasoning_effort``, ``max_output_tokens``, ``temperature``),
* an exception instance (raised — e.g. ``LLMRateLimited`` to test error handling).

Every call is recorded in ``.calls`` (deep copies of messages + kwargs). When the script is
exhausted :class:`MockScriptExhausted` is raised (or the ``default`` item is reused).
Builders: :func:`text_response`, :func:`tool_call_response`, :func:`json_response`.
"""
from __future__ import annotations

import itertools
import json
from typing import Any, Callable, Union

from .base import LLMError, LLMResponse, Message, ModelRole, ToolCall, Usage

__all__ = ["MockLLM", "MockScriptExhausted", "ScriptItem", "text_response", "tool_call_response", "json_response"]

ScriptItem = Union[LLMResponse, Callable[[list[Message], dict[str, Any]], LLMResponse], BaseException]

_ids = itertools.count(1)


class MockScriptExhausted(LLMError):
    retriable = False


def text_response(text: str, *, model: str = "mock", usage: Usage | None = None) -> LLMResponse:
    return LLMResponse(text=text, model=model, usage=usage or Usage(), latency_ms=0.0, cost_usd=None)


def tool_call_response(*calls: tuple[str, dict[str, Any]] | ToolCall, text: str = "", model: str = "mock") -> LLMResponse:
    tcs = [c if isinstance(c, ToolCall) else ToolCall(id=f"call_{next(_ids)}", name=c[0], arguments=dict(c[1]))
           for c in calls]
    return LLMResponse(text=text, tool_calls=tcs, model=model, usage=Usage(), latency_ms=0.0, cost_usd=None)


def json_response(obj: dict[str, Any], *, model: str = "mock") -> LLMResponse:
    return LLMResponse(text=json.dumps(obj, ensure_ascii=False), parsed=obj, model=model, usage=Usage(),
                       latency_ms=0.0, cost_usd=None)


class MockLLM:
    provider = "mock"

    def __init__(self, script: list[ScriptItem] | None = None, *, default: ScriptItem | None = None) -> None:
        self.script: list[ScriptItem] = list(script or [])
        self.default = default
        self.calls: list[dict[str, Any]] = []

    def add(self, *items: ScriptItem) -> "MockLLM":
        self.script.extend(items)
        return self

    @property
    def remaining(self) -> int:
        return len(self.script)

    def complete(self, messages: list[Message], *, tools: list[dict[str, Any]] | None = None,
                 response_schema: dict[str, Any] | None = None, role: ModelRole = "default",
                 reasoning_effort: str | None = None, max_output_tokens: int | None = None,
                 temperature: float | None = None) -> LLMResponse:
        kwargs: dict[str, Any] = {"tools": tools, "response_schema": response_schema, "role": role,
                                  "reasoning_effort": reasoning_effort, "max_output_tokens": max_output_tokens,
                                  "temperature": temperature}
        self.calls.append({"messages": [m.model_copy(deep=True) for m in messages], **kwargs})
        if self.script:
            item = self.script.pop(0)
        elif self.default is not None:
            item = self.default
        else:
            raise MockScriptExhausted(f"MockLLM script exhausted after {len(self.calls) - 1} call(s)", provider="mock")
        if isinstance(item, BaseException):
            raise item
        resp = item(list(messages), kwargs) if callable(item) and not isinstance(item, LLMResponse) else item
        if not isinstance(resp, LLMResponse):
            raise TypeError(f"MockLLM script item returned {type(resp).__name__}, expected LLMResponse")
        resp = resp.model_copy(deep=True)
        if resp.parsed is not None and not resp.text:
            resp.text = json.dumps(resp.parsed, ensure_ascii=False)
        if response_schema is not None and resp.parsed is None and resp.text:
            try:
                val = json.loads(resp.text)
                resp.parsed = val if isinstance(val, dict) else None
            except json.JSONDecodeError:
                pass
        if not resp.model:
            resp.model = "mock"
        return resp
