"""Chat Completions adapter for OpenAI-compatible endpoints (vLLM, llama.cpp, Ollama, gateways).

Current OpenAI reasoning models do not support tool calling with reasoning through Chat
Completions (RESEARCH.md §4.2), so the OpenAI provider uses :mod:`openai_responses`; this adapter
exists for ``llm_provider = openai_compatible`` (``settings.llm_base_url``) and future local
models.

Structured output modes (``structured_mode``):
* ``json_schema`` (default): ``response_format={type: json_schema, json_schema: {name, schema, strict}}``;
* ``json_object``: ``response_format={type: json_object}`` + the schema in a system message;
* ``prompt``: schema in a system message only (servers without response_format support).
A server rejecting ``json_schema`` is downgraded to ``json_object`` automatically, then to ``prompt``.
"""
from __future__ import annotations

import json
from typing import Any, Literal

from ._adapter import BaseAdapter, tool_schemas
from .base import (
    LLMBadResponse,
    LLMInvalidRequest,
    LLMResponse,
    Message,
    ModelRole,
    ToolCall,
    Usage,
    drop_optional_nulls,
    get_field,
    normalize_response_schema,
    parse_arguments,
    parse_json_text,
    to_strict_schema,
)

__all__ = ["ChatCompletionsAdapter"]

StructuredMode = Literal["json_schema", "json_object", "prompt"]


class ChatCompletionsAdapter(BaseAdapter):
    provider = "openai_compatible"
    downgradable = ("reasoning", "temperature", "max_completion_tokens")

    def __init__(self, settings: Any = None, *, structured_mode: StructuredMode = "json_schema",
                 use_max_completion_tokens: bool | None = None, send_reasoning_effort: bool = True,
                 **kw: Any) -> None:
        if "base_url" not in kw and settings is not None:
            kw["base_url"] = getattr(settings, "llm_base_url", None)
        super().__init__(settings, **kw)
        if self.base_url is None:
            self.base_url = getattr(self.settings, "llm_base_url", None)
        self.structured_mode: StructuredMode = structured_mode
        # OpenAI itself wants max_completion_tokens; most compatible servers still read max_tokens
        self.use_max_completion_tokens = (self.base_url is None) if use_max_completion_tokens is None \
            else use_max_completion_tokens
        self.send_reasoning_effort = send_reasoning_effort

    def _make_client(self) -> Any:
        import openai

        kw: dict[str, Any] = {"api_key": self._api_key or "not-needed", "max_retries": 0, "timeout": self.timeout_s}
        if self.base_url:
            kw["base_url"] = self.base_url
        return openai.OpenAI(**kw)

    def list_models(self) -> list[str]:
        return sorted(str(get_field(m, "id")) for m in self.client.models.list())

    def supports(self, model: str, param: str) -> bool:
        if param == "reasoning":
            return self.send_reasoning_effort and "reasoning" not in self._unsupported.get(model, set())
        return super().supports(model, param)

    # ---- request ---------------------------------------------------------------------------
    def _messages(self, messages: list[Message], schema_note: str | None) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for m in messages:
            if m.role == "system":
                out.append({"role": "system", "content": m.content})
            elif m.role == "user":
                out.append({"role": "user", "content": m.content})
            elif m.role == "assistant":
                d: dict[str, Any] = {"role": "assistant", "content": m.content or None}
                if m.tool_calls:
                    d["tool_calls"] = [{"id": tc.id, "type": "function",
                                        "function": {"name": tc.name,
                                                     "arguments": json.dumps(tc.arguments, ensure_ascii=False)}}
                                       for tc in m.tool_calls]
                out.append(d)
            elif m.role == "tool":
                d = {"role": "tool", "tool_call_id": m.tool_call_id or "", "content": m.content}
                out.append(d)
        if schema_note:
            # after the leading system messages, so the static prefix stays cacheable
            idx = 0
            while idx < len(out) and out[idx]["role"] == "system":
                idx += 1
            out.insert(idx, {"role": "system", "content": schema_note})
        return out

    def _build_request(self, model: str, messages: list[Message], *, tools: list[dict[str, Any]] | None,
                       response_schema: dict[str, Any] | None, reasoning_effort: str | None,
                       max_output_tokens: int | None, temperature: float | None) -> dict[str, Any]:
        schema_note = None
        req: dict[str, Any] = {"model": model}
        if response_schema is not None:
            name, raw_schema = normalize_response_schema(response_schema)
            schema, strict = to_strict_schema(raw_schema)
            mode = self.structured_mode
            if mode == "json_schema":
                req["response_format"] = {"type": "json_schema",
                                          "json_schema": {"name": name, "schema": schema, "strict": strict}}
            else:
                schema_note = ("Reply with ONE JSON object (no prose, no code fences) that validates against this "
                               "JSON schema:\n" + json.dumps(raw_schema, ensure_ascii=False))
                if mode == "json_object":
                    req["response_format"] = {"type": "json_object"}
        req["messages"] = self._messages(messages, schema_note)
        if tools:
            req["tools"] = []
            for t in tools:
                schema, strict = to_strict_schema(t.get("parameters") or {"type": "object", "properties": {}})
                fn = {"name": t["name"], "description": t.get("description", ""), "parameters": schema}
                if strict:
                    fn["strict"] = True
                req["tools"].append({"type": "function", "function": fn})
        if reasoning_effort and self.supports(model, "reasoning"):
            req["reasoning_effort"] = reasoning_effort
        if max_output_tokens is not None:
            if self.use_max_completion_tokens and self.supports(model, "max_completion_tokens"):
                req["max_completion_tokens"] = int(max_output_tokens)
            else:
                req["max_tokens"] = int(max_output_tokens)
        if temperature is not None and self.supports(model, "temperature"):
            req["temperature"] = float(temperature)
        return req

    def _request_uses(self, req: dict[str, Any], param: str) -> bool:
        if param == "reasoning":
            return "reasoning_effort" in req
        return param in req

    def complete(self, messages: list[Message], *, tools: list[dict[str, Any]] | None = None,
                 response_schema: dict[str, Any] | None = None, role: ModelRole = "default",
                 reasoning_effort: str | None = None, max_output_tokens: int | None = None,
                 temperature: float | None = None) -> LLMResponse:
        while True:
            try:
                return super().complete(messages, tools=tools, response_schema=response_schema, role=role,
                                        reasoning_effort=reasoning_effort, max_output_tokens=max_output_tokens,
                                        temperature=temperature)
            except LLMInvalidRequest as e:
                msg = str(e).lower()
                if response_schema is None or not any(w in msg for w in ("response_format", "json_schema",
                                                                         "json_object", "schema")):
                    raise
                if self.structured_mode == "json_schema":
                    self.structured_mode = "json_object"
                elif self.structured_mode == "json_object":
                    self.structured_mode = "prompt"
                else:
                    raise

    def _send(self, req: dict[str, Any]) -> Any:
        return self.client.chat.completions.create(**req, timeout=self.timeout_s)

    # ---- response --------------------------------------------------------------------------
    def _parse(self, raw: Any, *, model: str, response_schema: dict[str, Any] | None,
               tools: list[dict[str, Any]] | None) -> LLMResponse:
        choices = get_field(raw, "choices", None) or []
        resp_model = get_field(raw, "model") or model
        if not choices:
            raise LLMBadResponse("no choices in response", provider=self.provider, model=resp_model)
        ch = choices[0]
        msg = get_field(ch, "message")
        finish = get_field(ch, "finish_reason")
        text = get_field(msg, "content", "") or ""
        refusal = get_field(msg, "refusal")
        schemas = tool_schemas(tools)
        calls: list[ToolCall] = []
        for i, tc in enumerate(get_field(msg, "tool_calls", None) or []):
            fn = get_field(tc, "function")
            name = get_field(fn, "name", "")
            args = parse_arguments(get_field(fn, "arguments"), provider=self.provider, model=resp_model, tool=name)
            if name in schemas:
                args = drop_optional_nulls(args, schemas[name])
            calls.append(ToolCall(id=get_field(tc, "id") or f"call_{i}", name=name, arguments=args))
        if refusal and not text and not calls:
            raise LLMBadResponse(f"model refused: {str(refusal)[:300]}", provider=self.provider, model=resp_model)
        parsed = None
        if response_schema is not None and not calls:
            if finish == "length":
                raise LLMBadResponse("structured output truncated (max tokens)", provider=self.provider,
                                     model=resp_model)
            parsed = parse_json_text(text, provider=self.provider, model=resp_model)
            _, raw_schema = normalize_response_schema(response_schema)
            parsed = drop_optional_nulls(parsed, raw_schema)
        u = get_field(raw, "usage")
        usage = Usage(
            input_tokens=int(get_field(u, "prompt_tokens", 0) or 0),
            output_tokens=int(get_field(u, "completion_tokens", 0) or 0),
            cached_input_tokens=int(get_field(get_field(u, "prompt_tokens_details"), "cached_tokens", 0) or 0),
            reasoning_tokens=int(get_field(get_field(u, "completion_tokens_details"), "reasoning_tokens", 0) or 0),
        )
        return LLMResponse(text=text, tool_calls=calls, parsed=parsed, usage=usage, model=str(resp_model),
                           finish_reason=finish)
