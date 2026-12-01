"""Shared skeleton of the provider adapters: role -> model, retries, timeouts, capability
downgrade (drop a parameter the model rejects and retry once), cost estimate and logging."""
from __future__ import annotations

import re
import time
from typing import Any, Callable

from .base import (
    LLMBadResponse,
    LLMError,
    LLMInvalidRequest,
    LLMResponse,
    Message,
    ModelRole,
    RetryPolicy,
    call_with_retries,
    log_llm_event,
    model_for_role,
    ms_since,
)
from .usage import estimate_cost, price_for

_PARAM_WORDS = {
    "reasoning": re.compile(r"reasoning|effort|encrypted_content|include", re.I),
    "temperature": re.compile(r"temperature", re.I),
    "thinking": re.compile(r"thinking|budget_tokens", re.I),
    "strict": re.compile(r"strict|json_schema|response_format|schema", re.I),
    "max_completion_tokens": re.compile(r"max_completion_tokens", re.I),
}


class BaseAdapter:
    provider = "base"
    #: request parameters this adapter may drop when a model rejects them (order = preference)
    downgradable: tuple[str, ...] = ()

    def __init__(self, settings: Any = None, *, client: Any = None, api_key: str | None = None,
                 models: dict[str, str] | None = None, timeout_s: float | None = None,
                 max_retries: int | None = None, sleep: Callable[[float], None] = time.sleep,
                 base_url: str | None = None) -> None:
        if settings is None:
            from nexus.core.config import get_settings

            settings = get_settings()
        self.settings = settings
        self.models = {r: model_for_role(settings, r) for r in ("fast", "default", "strong")}
        if models:
            self.models.update({k: v for k, v in models.items() if v})
        self.timeout_s = float(timeout_s if timeout_s is not None else getattr(settings, "llm_timeout_s", 60.0))
        self.policy = RetryPolicy(max_retries=int(max_retries if max_retries is not None
                                                  else getattr(settings, "llm_max_retries", 2)))
        self.base_url = base_url
        self._client = client
        self._api_key = api_key
        self._sleep = sleep
        self._unsupported: dict[str, set[str]] = {}

    # ---- client -----------------------------------------------------------------------
    @property
    def client(self) -> Any:
        if self._client is None:
            self._client = self._make_client()
        return self._client

    def _make_client(self) -> Any:  # pragma: no cover - overridden
        raise NotImplementedError

    def model_for(self, role: str) -> str:
        return self.models.get(role) or self.models["default"]

    def supports(self, model: str, param: str) -> bool:
        if param in self._unsupported.get(model, set()):
            return False
        if param == "reasoning":
            p = price_for(model)
            return True if p is None else p.reasoning
        return True

    # ---- template -------------------------------------------------------------------------
    def complete(self, messages: list[Message], *, tools: list[dict[str, Any]] | None = None,
                 response_schema: dict[str, Any] | None = None, role: ModelRole = "default",
                 reasoning_effort: str | None = None, max_output_tokens: int | None = None,
                 temperature: float | None = None) -> LLMResponse:
        model = self.model_for(role)
        t0 = time.perf_counter()
        total_attempts = 0
        for _ in range(len(self.downgradable) + 1):
            req = self._build_request(model, messages, tools=tools, response_schema=response_schema,
                                      reasoning_effort=reasoning_effort, max_output_tokens=max_output_tokens,
                                      temperature=temperature)
            try:
                raw, attempts = call_with_retries(lambda: self._send(req), provider=self.provider, model=model,
                                                  policy=self.policy, sleep=self._sleep)
                total_attempts += attempts
                break
            except LLMInvalidRequest as e:
                total_attempts += 1
                param = self._rejected_param(e, model, req)
                if param is None:
                    self._log_error(e, model, role, t0, total_attempts)
                    raise
                self._unsupported.setdefault(model, set()).add(param)
                log_llm_event("downgrade", provider=self.provider, model=model, dropped=param)
            except LLMError as e:
                self._log_error(e, model, role, t0, total_attempts + 1)
                raise
        else:  # pragma: no cover - every downgradable parameter rejected
            raise LLMInvalidRequest("request rejected after dropping optional parameters", provider=self.provider,
                                    model=model)
        try:
            resp = self._parse(raw, model=model, response_schema=response_schema, tools=tools)
        except LLMError as e:
            self._log_error(e, model, role, t0, total_attempts)
            raise
        except Exception as e:  # noqa: BLE001 - unexpected SDK shape
            err = LLMBadResponse(f"could not parse {self.provider} response: {type(e).__name__}: {e}",
                                 provider=self.provider, model=model)
            self._log_error(err, model, role, t0, total_attempts)
            raise err from e
        resp.latency_ms = ms_since(t0)
        resp.attempts = total_attempts
        if not resp.model:
            resp.model = model
        resp.cost_usd = estimate_cost(resp.model, resp.usage)
        if resp.cost_usd is None and resp.model != model:
            resp.cost_usd = estimate_cost(model, resp.usage)
        log_llm_event("call", provider=self.provider, model=resp.model, role=role, latency_ms=resp.latency_ms,
                      attempts=total_attempts, input_tokens=resp.usage.input_tokens,
                      cached_input_tokens=resp.usage.cached_input_tokens, output_tokens=resp.usage.output_tokens,
                      reasoning_tokens=resp.usage.reasoning_tokens, cost_usd=resp.cost_usd,
                      tool_calls=len(resp.tool_calls), structured=response_schema is not None,
                      finish_reason=resp.finish_reason)
        return resp

    def _rejected_param(self, e: LLMInvalidRequest, model: str, req: dict[str, Any]) -> str | None:
        msg = str(e)
        for p in self.downgradable:
            if p in self._unsupported.get(model, set()) or not self._request_uses(req, p):
                continue
            if _PARAM_WORDS.get(p, re.compile(re.escape(p), re.I)).search(msg):
                return p
        return None

    def _request_uses(self, req: dict[str, Any], param: str) -> bool:
        return param in req

    def _log_error(self, e: LLMError, model: str, role: str, t0: float, attempts: int) -> None:
        log_llm_event("error", provider=self.provider, model=model, role=role, error=type(e).__name__,
                      status=e.status, latency_ms=ms_since(t0), attempts=attempts)

    # ---- provider specific ------------------------------------------------------------------
    def _build_request(self, model: str, messages: list[Message], **kw: Any) -> dict[str, Any]:  # pragma: no cover
        raise NotImplementedError

    def _send(self, req: dict[str, Any]) -> Any:  # pragma: no cover
        raise NotImplementedError

    def _parse(self, raw: Any, *, model: str, response_schema: dict[str, Any] | None,
               tools: list[dict[str, Any]] | None) -> LLMResponse:  # pragma: no cover
        raise NotImplementedError

    def list_models(self) -> list[str]:  # pragma: no cover
        raise NotImplementedError


def tool_schemas(tools: list[dict[str, Any]] | None) -> dict[str, dict[str, Any]]:
    """name -> ORIGINAL parameters schema (used to drop strict-mode nulls from arguments)."""
    return {t["name"]: (t.get("parameters") or {"type": "object", "properties": {}}) for t in (tools or [])}


def system_text(messages: list[Message]) -> str:
    return "\n\n".join(m.content for m in messages if m.role == "system" and m.content)


def tool_name_lookup(messages: list[Message]) -> dict[str, str]:
    """tool_call_id -> tool name from the assistant turns (some providers need the name)."""
    out: dict[str, str] = {}
    for m in messages:
        for tc in m.tool_calls:
            out[tc.id] = tc.name
    return out
