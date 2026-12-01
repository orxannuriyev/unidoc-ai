"""OpenAI Responses API adapter — the primary provider (RESEARCH.md §4.2).

* ``instructions`` = system messages; ``input`` = user / assistant / function_call /
  function_call_output items.
* tools: ``{"type": "function", name, description, parameters, strict}`` with schemas converted
  to strict mode (:func:`~nexus.agent.llm.base.to_strict_schema`); a schema that cannot be strict
  is sent with ``strict: false``. Arguments are parsed and the nulls strict mode forces into
  optional properties are dropped again.
* ``response_schema`` -> ``text.format = {type: json_schema, name, schema, strict}``; the parsed
  object is returned in ``LLMResponse.parsed``.
* ``store=False`` (industrial data is not stored server-side) and
  ``include=["reasoning.encrypted_content"]``: the reasoning items of a tool-calling turn are
  returned in ``provider_state`` and replayed with the assistant turn on the next request
  (also found by tool-call id in a small LRU cache when the caller rebuilt the Message).
* usage: input (incl. cached), cached, output (incl. reasoning), reasoning tokens.
"""
from __future__ import annotations

import json
from collections import OrderedDict
from typing import Any

from ._adapter import BaseAdapter, system_text, tool_schemas
from .base import (
    LLMBadResponse,
    LLMResponse,
    Message,
    ToolCall,
    Usage,
    drop_optional_nulls,
    dump,
    get_field,
    normalize_response_schema,
    parse_arguments,
    parse_json_text,
    to_strict_schema,
)
from .usage import price_for

__all__ = ["OpenAIResponsesAdapter"]

_STATE_KIND = "openai_responses"
_EFFORT_ORDER = ["none", "minimal", "low", "medium", "high", "xhigh", "max"]


class OpenAIResponsesAdapter(BaseAdapter):
    provider = "openai"
    downgradable = ("reasoning", "temperature")

    def __init__(self, settings: Any = None, *, replay_cache_size: int = 512, **kw: Any) -> None:
        super().__init__(settings, **kw)
        self._replay: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._replay_cap = replay_cache_size

    def _make_client(self) -> Any:
        import openai

        kw: dict[str, Any] = {"api_key": self._api_key, "max_retries": 0, "timeout": self.timeout_s}
        if self.base_url:
            kw["base_url"] = self.base_url
        return openai.OpenAI(**kw)

    def list_models(self) -> list[str]:
        return sorted(str(get_field(m, "id")) for m in self.client.models.list())

    # ---- request -----------------------------------------------------------------------------
    def _effort(self, model: str, effort: str | None) -> str | None:
        if effort is None:
            return None
        p = price_for(model)
        if p is not None and p.min_effort and effort in _EFFORT_ORDER and p.min_effort in _EFFORT_ORDER:
            if _EFFORT_ORDER.index(effort) < _EFFORT_ORDER.index(p.min_effort):
                return p.min_effort
        return effort

    def _input_items(self, model: str, messages: list[Message]) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        replay_reasoning = self.supports(model, "reasoning")
        for m in messages:
            if m.role == "system":
                continue
            if m.role == "user":
                items.append({"role": "user", "content": m.content})
            elif m.role == "tool":
                items.append({"type": "function_call_output", "call_id": m.tool_call_id or "", "output": m.content})
            elif m.role == "assistant":
                state = m.provider_state if _is_own_state(m.provider_state) else None
                if state is None and m.tool_calls:
                    state = self._replay.get(m.tool_calls[0].id)
                if state is not None:
                    same_model = state.get("model") == model
                    for it in state.get("items", []):
                        if it.get("type") == "reasoning" and not (replay_reasoning and same_model):
                            continue
                        items.append(_input_item(it))
                    continue
                if m.content:
                    items.append({"role": "assistant", "content": m.content})
                for tc in m.tool_calls:
                    items.append({"type": "function_call", "call_id": tc.id, "name": tc.name,
                                  "arguments": json.dumps(tc.arguments, ensure_ascii=False)})
        return items

    def _build_request(self, model: str, messages: list[Message], *, tools: list[dict[str, Any]] | None,
                       response_schema: dict[str, Any] | None, reasoning_effort: str | None,
                       max_output_tokens: int | None, temperature: float | None) -> dict[str, Any]:
        req: dict[str, Any] = {"model": model, "input": self._input_items(model, messages), "store": False}
        instructions = system_text(messages)
        if instructions:
            req["instructions"] = instructions
        if tools:
            req["tools"] = []
            for t in tools:
                schema, strict = to_strict_schema(t.get("parameters") or {"type": "object", "properties": {}})
                strict = bool(t.get("strict", strict)) and strict
                req["tools"].append({"type": "function", "name": t["name"], "description": t.get("description", ""),
                                     "parameters": schema, "strict": strict})
        if response_schema is not None:
            name, raw_schema = normalize_response_schema(response_schema)
            schema, strict = to_strict_schema(raw_schema)
            req["text"] = {"format": {"type": "json_schema", "name": name, "schema": schema, "strict": strict}}
        if self.supports(model, "reasoning"):
            req["include"] = ["reasoning.encrypted_content"]
            eff = self._effort(model, reasoning_effort)
            if eff:
                req["reasoning"] = {"effort": eff}
        if max_output_tokens is not None:
            req["max_output_tokens"] = int(max_output_tokens)
        if temperature is not None and self.supports(model, "temperature"):
            req["temperature"] = float(temperature)
        return req

    def _request_uses(self, req: dict[str, Any], param: str) -> bool:
        if param == "reasoning":
            return "reasoning" in req or "include" in req
        return param in req

    def _send(self, req: dict[str, Any]) -> Any:
        return self.client.responses.create(**req, timeout=self.timeout_s)

    # ---- response ------------------------------------------------------------------------------
    def _parse(self, raw: Any, *, model: str, response_schema: dict[str, Any] | None,
               tools: list[dict[str, Any]] | None) -> LLMResponse:
        out_items = list(get_field(raw, "output", None) or [])
        texts: list[str] = []
        refusals: list[str] = []
        calls: list[ToolCall] = []
        schemas = tool_schemas(tools)
        for it in out_items:
            typ = get_field(it, "type")
            if typ == "message":
                for part in get_field(it, "content", None) or []:
                    ptype = get_field(part, "type")
                    if ptype == "output_text":
                        texts.append(get_field(part, "text", "") or "")
                    elif ptype == "refusal":
                        refusals.append(get_field(part, "refusal", "") or "")
            elif typ == "function_call":
                name = get_field(it, "name", "")
                args = parse_arguments(get_field(it, "arguments"), provider=self.provider, model=model, tool=name)
                if name in schemas:
                    args = drop_optional_nulls(args, schemas[name])
                calls.append(ToolCall(id=get_field(it, "call_id") or get_field(it, "id") or f"call_{len(calls)}",
                                      name=name, arguments=args))
        text = "".join(texts)
        status = get_field(raw, "status")
        reason = get_field(get_field(raw, "incomplete_details"), "reason")
        resp_model = get_field(raw, "model") or model
        if refusals and not text and not calls:
            raise LLMBadResponse("model refused: " + " ".join(refusals)[:300], provider=self.provider, model=resp_model)
        if status == "incomplete" and not calls and (response_schema is not None or not text):
            raise LLMBadResponse(f"response incomplete ({reason or 'unknown reason'})", provider=self.provider,
                                 model=resp_model)
        if status == "failed":
            err = get_field(raw, "error")
            raise LLMBadResponse(f"response failed: {get_field(err, 'message', '') or err}", provider=self.provider,
                                 model=resp_model)
        parsed = None
        if response_schema is not None and not calls:
            parsed = parse_json_text(text, provider=self.provider, model=resp_model)
            _, raw_schema = normalize_response_schema(response_schema)
            parsed = drop_optional_nulls(parsed, raw_schema)
        u = get_field(raw, "usage")
        usage = Usage(
            input_tokens=int(get_field(u, "input_tokens", 0) or 0),
            output_tokens=int(get_field(u, "output_tokens", 0) or 0),
            cached_input_tokens=int(get_field(get_field(u, "input_tokens_details"), "cached_tokens", 0) or 0),
            reasoning_tokens=int(get_field(get_field(u, "output_tokens_details"), "reasoning_tokens", 0) or 0),
        )
        state = {"kind": _STATE_KIND, "model": model, "response_id": get_field(raw, "id"),
                 "items": [dump(it) for it in out_items]}
        if calls:
            self._remember(calls, state)
        return LLMResponse(text=text, tool_calls=calls, parsed=parsed, usage=usage, model=str(resp_model),
                           provider_state=state, finish_reason=reason or status)

    def _remember(self, calls: list[ToolCall], state: dict[str, Any]) -> None:
        for c in calls:
            self._replay[c.id] = state
            self._replay.move_to_end(c.id)
        while len(self._replay) > self._replay_cap:
            self._replay.popitem(last=False)


def _is_own_state(state: Any) -> bool:
    return isinstance(state, dict) and state.get("kind") == _STATE_KIND


_OUTPUT_ONLY_KEYS = {"parsed_arguments"}


def _input_item(item: dict[str, Any]) -> dict[str, Any]:
    """An output item as an input item (output-only fields removed)."""
    out = {k: v for k, v in item.items() if k not in _OUTPUT_ONLY_KEYS}
    if out.get("type") == "message":
        out["content"] = [{k: v for k, v in c.items() if k not in ("logprobs",)} if isinstance(c, dict) else c
                          for c in out.get("content", [])]
    return out
