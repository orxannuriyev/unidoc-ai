"""LLM layer contract: types, strict schemas, error classification, retries, pricing, usage, mock, factory."""
from __future__ import annotations

from typing import Literal

import httpx
import openai
import pytest
from pydantic import BaseModel, Field

from nexus.agent.llm import (
    LLMAuthError,
    LLMBadResponse,
    LLMClient,
    LLMInvalidRequest,
    LLMRateLimited,
    LLMResponse,
    LLMTimeout,
    LLMUnavailable,
    Message,
    MeteredLLM,
    MockLLM,
    ToolCall,
    Usage,
    UsageMeter,
    get_llm,
    json_response,
    llm_status,
    text_response,
    tool_call_response,
)
from nexus.agent.llm.base import (
    RetryPolicy,
    call_with_retries,
    classify_exception,
    drop_optional_nulls,
    model_for_role,
    normalize_response_schema,
    parse_json_text,
    redact,
    to_strict_schema,
)
from nexus.agent.llm.mock import MockScriptExhausted
from nexus.agent.llm.usage import estimate_cost, load_pricing, price_for
from nexus.core.config import Settings


def _http_error(cls: type, status: int, headers: dict[str, str] | None = None) -> Exception:
    req = httpx.Request("POST", "https://api.example.test/v1/responses")
    return cls("boom", response=httpx.Response(status, request=req, headers=headers or {}), body=None)


# --------------------------------------------------------------------------- types


def test_message_and_response_types() -> None:
    m = Message(role="assistant", tool_calls=[ToolCall(id="c1", name="kpi_calculate", arguments={"metric": "oee"})])
    assert m.content == "" and m.tool_call_id is None and m.name is None
    r = LLMResponse(text="hi", tool_calls=m.tool_calls, usage=Usage(input_tokens=3), model="x", latency_ms=1.0,
                    cost_usd=None, provider_state={"opaque": [1]})
    back = r.to_message()
    assert back.role == "assistant" and back.tool_calls[0].name == "kpi_calculate"
    assert back.provider_state == {"opaque": [1]}
    assert "provider_state" not in back.model_dump()          # never serialised (conversation memory)
    assert (Usage(input_tokens=1, output_tokens=2) + Usage(input_tokens=3, reasoning_tokens=1)).model_dump() == {
        "input_tokens": 4, "output_tokens": 2, "cached_input_tokens": 0, "reasoning_tokens": 1}
    assert isinstance(MockLLM([]), LLMClient)


# --------------------------------------------------------------------------- strict schema


class _Inner(BaseModel):
    code: str
    weight: float = 1.0


class _Params(BaseModel):
    question: str = Field(description="the question")
    limit: int = 10
    kind: Literal["a", "b"] | None = None
    tags: list[str] = []
    inner: _Inner | None = None
    items: list[_Inner] = []


def test_strict_schema_makes_all_required_and_optional_nullable() -> None:
    raw = _Params.model_json_schema()
    s, ok = to_strict_schema(raw)
    assert ok
    assert s["additionalProperties"] is False and set(s["required"]) == set(s["properties"])
    assert "title" not in s and "default" not in s["properties"]["limit"]
    assert s["properties"]["limit"]["type"] == ["integer", "null"]
    assert "(default: 10)" in s["properties"]["limit"]["description"]
    assert s["properties"]["question"] == {"type": "string", "description": "the question"}
    inner = s["$defs"]["_Inner"]
    assert inner["additionalProperties"] is False and inner["required"] == ["code", "weight"]
    # round trip: nulls the model had to send for optional fields are dropped again
    args = {"question": "q", "limit": None, "kind": None, "tags": None, "inner": {"code": "x", "weight": None},
            "items": [{"code": "y", "weight": None}]}
    cleaned = drop_optional_nulls(args, raw)
    assert cleaned == {"question": "q", "inner": {"code": "x"}, "items": [{"code": "y"}]}
    p = _Params.model_validate(cleaned)
    assert p.limit == 10 and p.inner.weight == 1.0


def test_strict_schema_falls_back_for_free_form_objects() -> None:
    class Loose(BaseModel):
        filters: dict[str, str] = {}

    s, ok = to_strict_schema(Loose.model_json_schema())
    assert not ok and "title" not in s
    s2, ok2 = to_strict_schema({"type": "object", "properties": {}})
    assert ok2 and s2["required"] == [] and s2["additionalProperties"] is False


def test_response_schema_normalisation_and_json_parsing() -> None:
    name, schema = normalize_response_schema({"name": "my out!", "schema": {"type": "object", "properties": {}}})
    assert name == "my_out_" and schema["type"] == "object"
    name, schema = normalize_response_schema({"type": "object", "title": "Thing", "properties": {}})
    assert name == "Thing"
    assert parse_json_text('```json\n{"a": 1}\n```', provider="p", model="m") == {"a": 1}
    with pytest.raises(LLMBadResponse):
        parse_json_text("not json", provider="p", model="m")
    with pytest.raises(LLMBadResponse):
        parse_json_text("[1, 2]", provider="p", model="m")


# --------------------------------------------------------------------------- errors & retries


def test_classify_exception_maps_sdk_errors() -> None:
    assert isinstance(classify_exception(_http_error(openai.RateLimitError, 429), provider="openai"), LLMRateLimited)
    assert isinstance(classify_exception(_http_error(openai.InternalServerError, 503), provider="openai"),
                      LLMUnavailable)
    assert isinstance(classify_exception(_http_error(openai.AuthenticationError, 401), provider="openai"),
                      LLMAuthError)
    bad = classify_exception(_http_error(openai.BadRequestError, 400), provider="openai")
    assert isinstance(bad, LLMInvalidRequest) and not bad.retriable and bad.status == 400
    t = classify_exception(openai.APITimeoutError(request=httpx.Request("POST", "https://x.test")), provider="openai")
    assert isinstance(t, LLMTimeout) and t.retriable
    c = classify_exception(openai.APIConnectionError(request=httpx.Request("POST", "https://x.test")),
                           provider="openai")
    assert isinstance(c, LLMUnavailable) and c.retriable
    ra = classify_exception(_http_error(openai.RateLimitError, 429, {"retry-after": "3"}), provider="openai")
    assert ra.retry_after == 3.0
    assert not LLMAuthError("x").retriable and LLMUnavailable("x").retriable


def test_secrets_are_redacted() -> None:
    e = classify_exception(RuntimeError("bad key sk-abcdefghijklmnopqrstuvwxyz012345"), provider="openai")
    assert "sk-abc" not in str(e) and "[REDACTED]" in str(e)
    assert redact("Authorization: Bearer abcdefghijklmnop.qrs") == "Authorization: [REDACTED]"


def test_retries_are_bounded_with_backoff() -> None:
    calls, sleeps = [], []

    def flaky() -> str:
        calls.append(1)
        if len(calls) < 3:
            raise _http_error(openai.RateLimitError, 429)
        return "ok"

    out, attempts = call_with_retries(flaky, provider="openai", model="m", policy=RetryPolicy(max_retries=2),
                                      sleep=sleeps.append)
    assert out == "ok" and attempts == 3 and len(sleeps) == 2 and sleeps[1] > sleeps[0] * 1.2

    calls.clear()
    sleeps.clear()

    def always_503() -> str:
        calls.append(1)
        raise _http_error(openai.InternalServerError, 503)

    with pytest.raises(LLMUnavailable):
        call_with_retries(always_503, provider="openai", model="m", policy=RetryPolicy(max_retries=2),
                          sleep=sleeps.append)
    assert len(calls) == 3 and len(sleeps) == 2

    calls.clear()

    def bad_request() -> str:
        calls.append(1)
        raise _http_error(openai.BadRequestError, 400)

    with pytest.raises(LLMInvalidRequest):
        call_with_retries(bad_request, provider="openai", model="m", policy=RetryPolicy(max_retries=5),
                          sleep=sleeps.append)
    assert len(calls) == 1  # 4xx is never retried


def test_retry_after_header_is_honoured_and_capped() -> None:
    p = RetryPolicy(max_retry_after_s=5)
    assert p.delay(0, LLMRateLimited("x", retry_after=2.0)) == 2.0
    assert p.delay(0, LLMRateLimited("x", retry_after=120.0)) == 5.0
    assert 0 < p.delay(3) <= p.max_delay_s * (1 + p.jitter)


# --------------------------------------------------------------------------- pricing & usage


def test_pricing_table_marks_prices_to_verify_and_unknown_models_cost_none() -> None:
    table = load_pricing()
    assert table and all(p.status == "to verify" and p.source and p.retrieved for p in table.values())
    assert price_for("gpt-6.1-terra").input == 1.00
    assert price_for("gpt-6.1-terra-2026-10-01").model == "gpt-6.1-terra"   # dated snapshot
    assert price_for("some-unknown-model") is None
    assert estimate_cost("some-unknown-model", Usage(input_tokens=1000, output_tokens=10)) is None
    u = Usage(input_tokens=1_000_000, cached_input_tokens=400_000, output_tokens=100_000, reasoning_tokens=50_000)
    # 600k * $1 + 400k * $0.05 + 100k * $5  (per 1M)
    assert estimate_cost("gpt-6.1-terra", u) == pytest.approx(0.6 + 0.02 + 0.5)


def test_usage_meter_and_metered_client() -> None:
    meter = UsageMeter()
    inner = MockLLM([
        LLMResponse(text="a", model="gpt-6.1-terra", usage=Usage(input_tokens=100, output_tokens=10), latency_ms=5,
                    cost_usd=0.00015),
        LLMResponse(text="b", model="mystery", usage=Usage(input_tokens=50, output_tokens=5), latency_ms=7,
                    cost_usd=None),
        LLMRateLimited("slow down"),
    ])
    llm = MeteredLLM(inner, meter, purpose="planner")
    llm.complete([Message.user("x")], role="fast")
    llm.complete([Message.user("y")], role="strong")
    with pytest.raises(LLMRateLimited):
        llm.complete([Message.user("z")])
    d = meter.to_dict()
    assert d["calls"] == 2 and d["errors"] == 1 and d["input_tokens"] == 150 and d["output_tokens"] == 15
    assert d["cost_usd"] == pytest.approx(0.00015) and d["unpriced_calls"] == 1
    assert set(d["by_model"]) == {"gpt-6.1-terra", "mystery"} and set(d["by_role"]) >= {"fast", "strong"}
    assert d["by_purpose"]["planner"]["calls"] == 2
    other = UsageMeter()
    other.merge(meter)
    assert other.calls == 2


# --------------------------------------------------------------------------- mock


def test_mock_llm_script_items_and_recording() -> None:
    seen = {}

    def dynamic(messages: list[Message], kw: dict) -> LLMResponse:
        seen["role"] = kw["role"]
        seen["n_tools"] = len(kw["tools"] or [])
        return text_response(f"echo {messages[-1].content}")

    mock = MockLLM([tool_call_response(("kpi_calculate", {"metric": "oee"})), dynamic,
                    LLMResponse(parsed={"sql": "SELECT 1"}), LLMTimeout("t")])
    r1 = mock.complete([Message.user("q")], tools=[{"name": "kpi_calculate", "parameters": {}}])
    assert r1.tool_calls[0].name == "kpi_calculate" and r1.tool_calls[0].arguments == {"metric": "oee"}
    r2 = mock.complete([Message.user("hello")], role="strong", tools=[{"name": "a"}, {"name": "b"}])
    assert r2.text == "echo hello" and seen == {"role": "strong", "n_tools": 2}
    r3 = mock.complete([Message.user("x")], response_schema={"type": "object"})
    assert r3.parsed == {"sql": "SELECT 1"} and r3.text == '{"sql": "SELECT 1"}' and r3.model == "mock"
    with pytest.raises(LLMTimeout):
        mock.complete([Message.user("x")])
    with pytest.raises(MockScriptExhausted):
        mock.complete([Message.user("x")])
    assert len(mock.calls) == 5 and mock.calls[1]["role"] == "strong"
    # recorded messages are copies
    msgs = [Message.user("orig")]
    MockLLM([text_response("x")]).complete(msgs)
    assert msgs[0].content == "orig"
    m2 = MockLLM([text_response('{"a": 2}')])
    assert m2.complete([Message.user("x")], response_schema={"type": "object"}).parsed == {"a": 2}
    assert MockLLM(default=json_response({"k": 1})).complete([Message.user("x")]).parsed == {"k": 1}


def test_tool_call_loop_with_mock() -> None:
    """A minimal agent loop: tool call -> tool result message -> final answer (what the orchestrator does)."""
    llm = MockLLM([
        tool_call_response(("add", {"a": 2, "b": 3})),
        lambda msgs, kw: text_response(f"sum is {msgs[-1].content}"),
    ])
    tools = [{"name": "add", "description": "add", "parameters": {"type": "object", "properties": {
        "a": {"type": "integer"}, "b": {"type": "integer"}}, "required": ["a", "b"]}}]
    msgs = [Message.system("s"), Message.user("2+3?")]
    for _ in range(4):
        r = llm.complete(msgs, tools=tools)
        if not r.tool_calls:
            break
        msgs.append(r.to_message())
        for tc in r.tool_calls:
            msgs.append(Message.tool(tc.id, str(tc.arguments["a"] + tc.arguments["b"]), name=tc.name))
    assert r.text == "sum is 5"
    assert [m.role for m in llm.calls[1]["messages"]] == ["system", "user", "assistant", "tool"]


# --------------------------------------------------------------------------- factory & settings


def test_role_model_mapping_from_settings() -> None:
    s = Settings(llm_model="m-default", llm_model_fast="m-fast", llm_model_strong="m-strong")
    assert [model_for_role(s, r) for r in ("fast", "default", "strong")] == ["m-fast", "m-default", "m-strong"]


def test_get_llm_offline_without_key(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    import nexus.core.config as cfg

    monkeypatch.setattr(cfg, "REPO_ROOT", tmp_path)  # no .env fallback
    for k in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    for prov in ("openai", "anthropic", "gemini", "none"):
        assert get_llm(Settings(llm_provider=prov)) is None
    st = llm_status(Settings(llm_provider="openai"))
    assert st["mode"] == "offline" and not st["has_key"] and "key" not in str(st["models"]).lower()
    # a local OpenAI-compatible server needs no key
    llm = get_llm(Settings(llm_provider="openai_compatible", llm_base_url="http://localhost:8001/v1"))
    assert llm is not None and llm.provider == "openai_compatible"


def test_get_llm_builds_adapters_from_env_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-a-real-key-000000")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    from nexus.agent.llm.anthropic_client import AnthropicAdapter
    from nexus.agent.llm.gemini_client import GeminiAdapter
    from nexus.agent.llm.openai_responses import OpenAIResponsesAdapter

    o = get_llm(Settings(llm_provider="openai", llm_model="gpt-6.1-terra", llm_max_retries=1, llm_timeout_s=7))
    assert isinstance(o, OpenAIResponsesAdapter) and o.model_for("fast") == Settings().llm_model_fast
    assert o.policy.max_retries == 1 and o.timeout_s == 7
    assert o.client.max_retries == 0       # our own bounded retries, not the SDK's
    assert isinstance(get_llm(Settings(llm_provider="anthropic", llm_model="claude-x")), AnthropicAdapter)
    assert isinstance(get_llm(Settings(llm_provider="gemini", llm_model="gemini-x")), GeminiAdapter)
    assert llm_status(Settings(llm_provider="openai"))["mode"] == "llm"
