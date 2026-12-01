"""Anthropic Messages API adapter (provider independence; key from ``ANTHROPIC_API_KEY``).

* system messages -> ``system``; consecutive same-role turns are merged (the API alternates
  user/assistant); tool results become ``tool_result`` blocks in a user turn.
* tools -> ``{name, description, input_schema}``.
* ``response_schema`` -> a forced tool ``emit_structured_output`` whose input is the answer
  (works on every model generation); with other tools present it is offered alongside them.
* ``reasoning_effort`` -> extended thinking budget (none: off, low 1024, medium 4096,
  high 16384 tokens) when no tool is forced; thinking blocks are replayed via ``provider_state``.
* usage: ``input_tokens`` = input + cache reads + cache writes (cache-write premium not priced).

Model ids come from settings (``NEXUS_LLM_MODEL*``); there are no Anthropic defaults here and no
Anthropic prices in ``pricing.yaml`` (cost_usd = None until added with a verified source).
"""
from __future__ import annotations

import json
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
    parse_json_text,
)

__all__ = ["AnthropicAdapter", "STRUCTURED_TOOL"]

STRUCTURED_TOOL = "emit_structured_output"
_STATE_KIND = "anthropic"
_THINKING_BUDGET = {"minimal": 1024, "low": 1024, "medium": 4096, "high": 16384, "xhigh": 32000, "max": 32000}


class AnthropicAdapter(BaseAdapter):
    provider = "anthropic"
    downgradable = ("thinking", "temperature")

    def __init__(self, settings: Any = None, *, default_max_tokens: int = 4096, **kw: Any) -> None:
        super().__init__(settings, **kw)
        self.default_max_tokens = default_max_tokens

    def _make_client(self) -> Any:
        import anthropic

        kw: dict[str, Any] = {"api_key": self._api_key, "max_retries": 0, "timeout": self.timeout_s}
        if self.base_url:
            kw["base_url"] = self.base_url
        return anthropic.Anthropic(**kw)

    def list_models(self) -> list[str]:
        return sorted(str(get_field(m, "id")) for m in self.client.models.list())

    def _messages(self, messages: list[Message]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []

        def push(role: str, blocks: list[dict[str, Any]]) -> None:
            if not blocks:
                return
            if out and out[-1]["role"] == role:
                out[-1]["content"].extend(blocks)
            else:
                out.append({"role": role, "content": list(blocks)})

        for m in messages:
            if m.role == "system":
                continue
            if m.role == "user":
                push("user", [{"type": "text", "text": m.content or " "}])
            elif m.role == "tool":
                push("user", [{"type": "tool_result", "tool_use_id": m.tool_call_id or "", "content": m.content}])
            elif m.role == "assistant":
                st = m.provider_state
                if isinstance(st, dict) and st.get("kind") == _STATE_KIND and st.get("content"):
                    push("assistant", [dict(b) for b in st["content"]])
                    continue
                blocks: list[dict[str, Any]] = []
                if m.content:
                    blocks.append({"type": "text", "text": m.content})
                for tc in m.tool_calls:
                    blocks.append({"type": "tool_use", "id": tc.id, "name": tc.name, "input": tc.arguments})
                push("assistant", blocks)
        return out

    def _build_request(self, model: str, messages: list[Message], *, tools: list[dict[str, Any]] | None,
                       response_schema: dict[str, Any] | None, reasoning_effort: str | None,
                       max_output_tokens: int | None, temperature: float | None) -> dict[str, Any]:
        max_tokens = int(max_output_tokens or self.default_max_tokens)
        req: dict[str, Any] = {"model": model, "max_tokens": max_tokens, "messages": self._messages(messages)}
        sys = system_text(messages)
        if sys:
            req["system"] = sys
        api_tools = [{"name": t["name"], "description": t.get("description", ""),
                      "input_schema": t.get("parameters") or {"type": "object", "properties": {}}}
                     for t in (tools or [])]
        forced = False
        if response_schema is not None:
            _, schema = normalize_response_schema(response_schema)
            api_tools.append({"name": STRUCTURED_TOOL,
                              "description": "Return the final answer as structured data (call exactly once).",
                              "input_schema": schema})
            if not tools:
                req["tool_choice"] = {"type": "tool", "name": STRUCTURED_TOOL}
                forced = True
        if api_tools:
            req["tools"] = api_tools
        budget = _THINKING_BUDGET.get(reasoning_effort or "none")
        if budget and not forced and self.supports(model, "thinking") and budget < max_tokens:
            req["thinking"] = {"type": "enabled", "budget_tokens": budget}
        if temperature is not None and "thinking" not in req and self.supports(model, "temperature"):
            req["temperature"] = float(temperature)
        return req

    def _send(self, req: dict[str, Any]) -> Any:
        return self.client.messages.create(**req, timeout=self.timeout_s)

    def _parse(self, raw: Any, *, model: str, response_schema: dict[str, Any] | None,
               tools: list[dict[str, Any]] | None) -> LLMResponse:
        blocks = list(get_field(raw, "content", None) or [])
        resp_model = get_field(raw, "model") or model
        stop = get_field(raw, "stop_reason")
        texts: list[str] = []
        calls: list[ToolCall] = []
        parsed = None
        schemas = tool_schemas(tools)
        for b in blocks:
            typ = get_field(b, "type")
            if typ == "text":
                texts.append(get_field(b, "text", "") or "")
            elif typ == "tool_use":
                name = get_field(b, "name", "")
                args = get_field(b, "input", None) or {}
                if not isinstance(args, dict):
                    raise LLMBadResponse(f"tool_use '{name}' input is not an object", provider=self.provider,
                                         model=resp_model)
                if name == STRUCTURED_TOOL and response_schema is not None:
                    parsed = dict(args)
                    continue
                if name in schemas:
                    args = drop_optional_nulls(args, schemas[name])
                calls.append(ToolCall(id=get_field(b, "id") or f"toolu_{len(calls)}", name=name, arguments=dict(args)))
        if stop == "refusal" and not calls and parsed is None:
            raise LLMBadResponse("model refused", provider=self.provider, model=resp_model)
        if response_schema is not None and parsed is None and not calls:
            if stop == "max_tokens":
                raise LLMBadResponse("structured output truncated (max_tokens)", provider=self.provider,
                                     model=resp_model)
            # some models answer in text despite the tool: accept a JSON object in the text
            parsed = parse_json_text("".join(texts), provider=self.provider, model=resp_model)
        if parsed is not None and response_schema is not None:
            _, raw_schema = normalize_response_schema(response_schema)
            parsed = drop_optional_nulls(parsed, raw_schema)
        u = get_field(raw, "usage")
        cache_read = int(get_field(u, "cache_read_input_tokens", 0) or 0)
        cache_write = int(get_field(u, "cache_creation_input_tokens", 0) or 0)
        usage = Usage(input_tokens=int(get_field(u, "input_tokens", 0) or 0) + cache_read + cache_write,
                      output_tokens=int(get_field(u, "output_tokens", 0) or 0),
                      cached_input_tokens=cache_read)
        state = {"kind": _STATE_KIND, "model": model,
                 "content": [dump(b) for b in blocks if get_field(b, "type") != "tool_use"
                             or get_field(b, "name") != STRUCTURED_TOOL]}
        text = "".join(texts)
        if parsed is not None and not text:
            text = json.dumps(parsed, ensure_ascii=False)
        return LLMResponse(text=text, tool_calls=calls, parsed=parsed, usage=usage, model=str(resp_model),
                           provider_state=state, finish_reason=stop)
