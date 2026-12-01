"""Google Gemini adapter (google-genai SDK; key from ``GEMINI_API_KEY``).

* system messages -> ``config.system_instruction``; user / model turns -> ``contents``; tool
  results -> ``function_response`` parts (the function name is looked up from the call id).
* tools -> ``function_declarations`` with ``parameters_json_schema``; automatic function calling
  is disabled (the orchestrator runs the tools).
* ``response_schema`` -> ``response_mime_type=application/json`` + ``response_json_schema`` when no
  tools are offered (combining both is not supported by every model); with tools the schema is
  stated in the system instruction and a JSON text answer is parsed.
* ``reasoning_effort`` -> ``thinking_config.thinking_budget`` (none 0, low 1024, medium 4096, high 16384);
  the model's content (incl. thought signatures) is replayed via ``provider_state``.
* usage: prompt (incl. cached), cached, candidates + thoughts (= output), thoughts (= reasoning).
No Gemini prices are listed in ``pricing.yaml`` (cost_usd = None until added with a verified source).
"""
from __future__ import annotations

import itertools
import json
from typing import Any

from ._adapter import BaseAdapter, system_text, tool_name_lookup, tool_schemas
from .base import (
    LLMBadResponse,
    LLMResponse,
    Message,
    ToolCall,
    Usage,
    drop_optional_nulls,
    get_field,
    normalize_response_schema,
    parse_json_text,
)

__all__ = ["GeminiAdapter"]

_STATE_KIND = "gemini"
_THINKING_BUDGET = {"none": 0, "minimal": 512, "low": 1024, "medium": 4096, "high": 16384, "xhigh": 24576,
                    "max": 24576}
_ids = itertools.count(1)


class GeminiAdapter(BaseAdapter):
    provider = "gemini"
    downgradable = ("thinking", "temperature")

    def _make_client(self) -> Any:
        from google import genai

        http: dict[str, Any] = {"timeout": int(self.timeout_s * 1000)}
        if self.base_url:
            http["base_url"] = self.base_url
        return genai.Client(api_key=self._api_key, http_options=http)

    def list_models(self) -> list[str]:
        out = []
        for m in self.client.models.list():
            name = str(get_field(m, "name") or "")
            out.append(name.split("/", 1)[1] if name.startswith("models/") else name)
        return sorted(out)

    def _contents(self, messages: list[Message]) -> list[Any]:
        names = tool_name_lookup(messages)
        out: list[Any] = []

        def push(role: str, parts: list[dict[str, Any]]) -> None:
            if not parts:
                return
            last = out[-1] if out else None
            if isinstance(last, dict) and last.get("role") == role:
                last["parts"].extend(parts)
            else:
                out.append({"role": role, "parts": list(parts)})

        for m in messages:
            if m.role == "system":
                continue
            if m.role == "user":
                push("user", [{"text": m.content or " "}])
            elif m.role == "tool":
                fr: dict[str, Any] = {"name": m.name or names.get(m.tool_call_id or "", "tool"),
                                      "response": {"result": m.content}}
                if m.tool_call_id and not m.tool_call_id.startswith("gemini_call_"):
                    fr["id"] = m.tool_call_id
                push("user", [{"function_response": fr}])
            elif m.role == "assistant":
                st = m.provider_state
                if isinstance(st, dict) and st.get("kind") == _STATE_KIND and st.get("content") is not None:
                    out.append(st["content"])     # the SDK Content object (keeps thought signatures)
                    continue
                parts: list[dict[str, Any]] = []
                if m.content:
                    parts.append({"text": m.content})
                for tc in m.tool_calls:
                    fc: dict[str, Any] = {"name": tc.name, "args": tc.arguments}
                    if not tc.id.startswith("gemini_call_"):
                        fc["id"] = tc.id
                    parts.append({"function_call": fc})
                push("model", parts)
        return out

    def _build_request(self, model: str, messages: list[Message], *, tools: list[dict[str, Any]] | None,
                       response_schema: dict[str, Any] | None, reasoning_effort: str | None,
                       max_output_tokens: int | None, temperature: float | None) -> dict[str, Any]:
        config: dict[str, Any] = {"automatic_function_calling": {"disable": True}}
        sys = system_text(messages)
        if tools:
            config["tools"] = [{"function_declarations": [
                {"name": t["name"], "description": t.get("description", ""),
                 "parameters_json_schema": t.get("parameters") or {"type": "object", "properties": {}}}
                for t in tools]}]
        if response_schema is not None:
            _, schema = normalize_response_schema(response_schema)
            if tools:
                sys = (sys + "\n\n" if sys else "") + ("When you give the final answer (no tool call), reply with ONE "
                                                       "JSON object valid against this JSON schema:\n"
                                                       + json.dumps(schema, ensure_ascii=False))
            else:
                config["response_mime_type"] = "application/json"
                config["response_json_schema"] = schema
        if sys:
            config["system_instruction"] = sys
        if reasoning_effort in _THINKING_BUDGET and self.supports(model, "thinking"):
            config["thinking_config"] = {"thinking_budget": _THINKING_BUDGET[reasoning_effort]}
        if max_output_tokens is not None:
            config["max_output_tokens"] = int(max_output_tokens)
        if temperature is not None and self.supports(model, "temperature"):
            config["temperature"] = float(temperature)
        return {"model": model, "contents": self._contents(messages), "config": config}

    def _request_uses(self, req: dict[str, Any], param: str) -> bool:
        cfg = req.get("config") or {}
        return {"thinking": "thinking_config"}.get(param, param) in cfg

    def _send(self, req: dict[str, Any]) -> Any:
        return self.client.models.generate_content(**req)

    def _parse(self, raw: Any, *, model: str, response_schema: dict[str, Any] | None,
               tools: list[dict[str, Any]] | None) -> LLMResponse:
        cands = get_field(raw, "candidates", None) or []
        resp_model = get_field(raw, "model_version") or model
        if not cands:
            fb = get_field(raw, "prompt_feedback")
            raise LLMBadResponse(f"no candidates (blocked: {get_field(fb, 'block_reason', 'unknown')})",
                                 provider=self.provider, model=resp_model)
        cand = cands[0]
        content = get_field(cand, "content")
        finish = get_field(cand, "finish_reason")
        finish_s = str(get_field(finish, "value", finish)) if finish is not None else None
        texts: list[str] = []
        calls: list[ToolCall] = []
        schemas = tool_schemas(tools)
        for part in get_field(content, "parts", None) or []:
            fc = get_field(part, "function_call")
            if fc is not None:
                name = get_field(fc, "name", "") or ""
                args = get_field(fc, "args", None) or {}
                if not isinstance(args, dict):
                    raise LLMBadResponse(f"function_call '{name}' args are not an object", provider=self.provider,
                                         model=resp_model)
                args = dict(args)
                if name in schemas:
                    args = drop_optional_nulls(args, schemas[name])
                calls.append(ToolCall(id=get_field(fc, "id") or f"gemini_call_{next(_ids)}", name=name,
                                      arguments=args))
                continue
            if get_field(part, "thought"):
                continue
            t = get_field(part, "text")
            if t:
                texts.append(t)
        text = "".join(texts)
        if finish_s and finish_s.upper() in ("SAFETY", "RECITATION", "PROHIBITED_CONTENT", "BLOCKLIST") \
                and not text and not calls:
            raise LLMBadResponse(f"response blocked ({finish_s})", provider=self.provider, model=resp_model)
        parsed = None
        if response_schema is not None and not calls:
            if finish_s and finish_s.upper() == "MAX_TOKENS":
                raise LLMBadResponse("structured output truncated (max tokens)", provider=self.provider,
                                     model=resp_model)
            parsed = get_field(raw, "parsed") if isinstance(get_field(raw, "parsed"), dict) else None
            if parsed is None:
                parsed = parse_json_text(text, provider=self.provider, model=resp_model)
            _, raw_schema = normalize_response_schema(response_schema)
            parsed = drop_optional_nulls(parsed, raw_schema)
        u = get_field(raw, "usage_metadata")
        thoughts = int(get_field(u, "thoughts_token_count", 0) or 0)
        usage = Usage(input_tokens=int(get_field(u, "prompt_token_count", 0) or 0),
                      output_tokens=int(get_field(u, "candidates_token_count", 0) or 0) + thoughts,
                      cached_input_tokens=int(get_field(u, "cached_content_token_count", 0) or 0),
                      reasoning_tokens=thoughts)
        state = {"kind": _STATE_KIND, "model": model, "content": content}
        return LLMResponse(text=text, tool_calls=calls, parsed=parsed, usage=usage, model=str(resp_model),
                           provider_state=state, finish_reason=finish_s)
