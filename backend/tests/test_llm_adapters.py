"""Provider adapters: request/response mapping against mocked SDK clients (no network)."""
from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import anthropic
import httpx
import openai
import pytest
from anthropic.types import Message as AnthropicMessage
from google.genai import errors as genai_errors
from google.genai import types as gtypes
from openai.types.responses import Response

from nexus.agent.llm import LLMBadResponse, LLMInvalidRequest, LLMRateLimited, LLMTimeout, Message, ToolCall
from nexus.agent.llm.anthropic_client import STRUCTURED_TOOL, AnthropicAdapter
from nexus.agent.llm.chat_completions import ChatCompletionsAdapter
from nexus.agent.llm.gemini_client import GeminiAdapter
from nexus.agent.llm.openai_responses import OpenAIResponsesAdapter
from nexus.core.config import Settings

SETTINGS = Settings(llm_provider="openai", llm_model="gpt-6.1-terra", llm_model_strong="gpt-6.2-sol",
                    llm_model_fast="gpt-6-luna", llm_max_retries=2, llm_timeout_s=12)

KPI_TOOL = {"name": "kpi_calculate", "description": "Compute a KPI.",
            "parameters": {"type": "object", "title": "KpiParams",
                           "properties": {"metric": {"type": "string"},
                                          "limit": {"type": "integer", "default": 10}},
                           "required": ["metric"]}}
OUT_SCHEMA = {"name": "answer", "schema": {"type": "object", "properties": {"value": {"type": "number"},
                                                                         "note": {"type": "string"}},
                                           "required": ["value"]}}


def _req() -> httpx.Request:
    return httpx.Request("POST", "https://api.example.test/v1/x")


def _err(cls: type, status: int, msg: str = "boom") -> Exception:
    return cls(msg, response=httpx.Response(status, request=_req()), body=None)


class Recorder:
    """Fake SDK endpoint: records kwargs, returns / raises scripted items."""

    def __init__(self, *items: Any) -> None:
        self.items = list(items)
        self.calls: list[dict[str, Any]] = []

    def __call__(self, **kw: Any) -> Any:
        self.calls.append(kw)
        item = self.items.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


# --------------------------------------------------------------------------- OpenAI Responses


def _oa_response(output: list[dict[str, Any]], *, status: str = "completed", model: str = "gpt-6.1-terra-2026-10-01",
                 usage: tuple[int, int, int, int] = (100, 40, 20, 12), **extra: Any) -> Response:
    inp, cached, out, reasoning = usage
    return Response.model_validate({
        "id": "resp_1", "object": "response", "created_at": 0, "model": model, "status": status,
        "parallel_tool_calls": True, "tool_choice": "auto", "tools": [], "output": output,
        "usage": {"input_tokens": inp, "input_tokens_details": {"cached_tokens": cached, "cache_write_tokens": 0},
                  "output_tokens": out, "output_tokens_details": {"reasoning_tokens": reasoning},
                  "total_tokens": inp + out}, **extra})


def _oa_adapter(*items: Any) -> tuple[OpenAIResponsesAdapter, Recorder]:
    rec = Recorder(*items)
    client = SimpleNamespace(responses=SimpleNamespace(create=rec),
                             models=SimpleNamespace(list=lambda: [SimpleNamespace(id="gpt-6.1-terra"),
                                                                  SimpleNamespace(id="gpt-6-luna")]))
    return OpenAIResponsesAdapter(SETTINGS, client=client, sleep=lambda s: None), rec


REASONING = {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "ENC=="}
CALL = {"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "kpi_calculate",
        "arguments": json.dumps({"metric": "oee", "limit": None}), "status": "completed"}


def _msg(text: str) -> dict[str, Any]:
    return {"type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
            "content": [{"type": "output_text", "text": text, "annotations": []}]}


def test_openai_responses_request_mapping_and_tool_call_parsing() -> None:
    llm, rec = _oa_adapter(_oa_response([REASONING, CALL]))
    msgs = [Message.system("You are the planner."), Message.system("Policy."), Message.user("OEE of line 1?")]
    r = llm.complete(msgs, tools=[KPI_TOOL], role="default", reasoning_effort="low", max_output_tokens=500)
    kw = rec.calls[0]
    assert kw["model"] == "gpt-6.1-terra" and kw["store"] is False and kw["timeout"] == 12
    assert kw["instructions"] == "You are the planner.\n\nPolicy."
    assert kw["input"] == [{"role": "user", "content": "OEE of line 1?"}]
    assert kw["include"] == ["reasoning.encrypted_content"] and kw["reasoning"] == {"effort": "low"}
    assert kw["max_output_tokens"] == 500 and "temperature" not in kw
    tool = kw["tools"][0]
    assert tool["type"] == "function" and tool["strict"] is True and tool["name"] == "kpi_calculate"
    assert tool["parameters"]["additionalProperties"] is False
    assert tool["parameters"]["required"] == ["metric", "limit"]
    assert tool["parameters"]["properties"]["limit"]["type"] == ["integer", "null"]
    # response
    assert r.tool_calls == [ToolCall(id="call_1", name="kpi_calculate", arguments={"metric": "oee"})]  # null dropped
    assert r.usage.input_tokens == 100 and r.usage.cached_input_tokens == 40
    assert r.usage.output_tokens == 20 and r.usage.reasoning_tokens == 12
    assert r.model == "gpt-6.1-terra-2026-10-01"
    # cost from pricing.yaml (snapshot id -> base price): (60*1 + 40*0.05 + 20*5) / 1e6
    assert r.cost_usd == pytest.approx((60 * 1.0 + 40 * 0.05 + 20 * 5.0) / 1e6)
    assert r.latency_ms >= 0 and r.attempts == 1


def test_openai_reasoning_items_replayed_across_tool_turns() -> None:
    llm, rec = _oa_adapter(_oa_response([REASONING, CALL]), _oa_response([_msg("OEE is 71%")]),
                           _oa_response([_msg("again")]))
    msgs = [Message.system("s"), Message.user("q")]
    r1 = llm.complete(msgs, tools=[KPI_TOOL])
    msgs += [r1.to_message(), Message.tool("call_1", '{"oee": 0.71}', name="kpi_calculate")]
    r2 = llm.complete(msgs, tools=[KPI_TOOL])
    assert r2.text == "OEE is 71%" and not r2.tool_calls
    items = rec.calls[1]["input"]
    assert [i.get("type", "message") for i in items] == ["message", "reasoning", "function_call",
                                                          "function_call_output"]
    assert items[1]["encrypted_content"] == "ENC==" and items[2]["call_id"] == "call_1"
    assert items[3] == {"type": "function_call_output", "call_id": "call_1", "output": '{"oee": 0.71}'}
    # a caller that rebuilt the assistant Message without provider_state still gets the replay (LRU by call id)
    rebuilt = [Message.system("s"), Message.user("q"),
               Message.assistant(tool_calls=[ToolCall(id="call_1", name="kpi_calculate", arguments={"metric": "oee"})]),
               Message.tool("call_1", "{}")]
    llm.complete(rebuilt, tools=[KPI_TOOL])
    assert any(i.get("type") == "reasoning" for i in rec.calls[2]["input"])


def test_openai_reasoning_not_replayed_to_a_different_model() -> None:
    llm, rec = _oa_adapter(_oa_response([REASONING, CALL]), _oa_response([_msg("done")]))
    r1 = llm.complete([Message.user("q")], tools=[KPI_TOOL], role="default")
    llm.complete([Message.user("q"), r1.to_message(), Message.tool("call_1", "{}")], tools=[KPI_TOOL], role="strong")
    types_ = [i.get("type") for i in rec.calls[1]["input"]]
    assert "reasoning" not in types_ and "function_call" in types_ and rec.calls[1]["model"] == "gpt-6.2-sol"


def test_openai_structured_output_strict_json_schema() -> None:
    llm, rec = _oa_adapter(_oa_response([_msg('{"value": 0.71, "note": null}')]))
    r = llm.complete([Message.user("q")], response_schema=OUT_SCHEMA, role="fast", reasoning_effort="none")
    fmt = rec.calls[0]["text"]["format"]
    assert fmt["type"] == "json_schema" and fmt["name"] == "answer" and fmt["strict"] is True
    assert fmt["schema"]["required"] == ["value", "note"] and fmt["schema"]["additionalProperties"] is False
    assert rec.calls[0]["model"] == "gpt-6-luna" and rec.calls[0]["reasoning"] == {"effort": "none"}
    assert r.parsed == {"value": 0.71}         # optional null dropped


def test_openai_min_effort_from_pricing_table() -> None:
    llm, rec = _oa_adapter(_oa_response([_msg("x")]))
    llm.complete([Message.user("q")], role="strong", reasoning_effort="none")
    assert rec.calls[0]["reasoning"] == {"effort": "low"}  # gpt-6.2-sol rejects "none"


def test_openai_bad_structured_output_refusal_and_incomplete() -> None:
    llm, _ = _oa_adapter(_oa_response([_msg("not json")]))
    with pytest.raises(LLMBadResponse):
        llm.complete([Message.user("q")], response_schema=OUT_SCHEMA)
    refusal = {"type": "message", "id": "m", "role": "assistant", "status": "completed",
               "content": [{"type": "refusal", "refusal": "I can't"}]}
    llm, _ = _oa_adapter(_oa_response([refusal]))
    with pytest.raises(LLMBadResponse, match="refused"):
        llm.complete([Message.user("q")])
    llm, _ = _oa_adapter(_oa_response([_msg('{"value": 1')], status="incomplete",
                                      incomplete_details={"reason": "max_output_tokens"}))
    with pytest.raises(LLMBadResponse, match="max_output_tokens"):
        llm.complete([Message.user("q")], response_schema=OUT_SCHEMA)


def test_openai_retries_on_429_and_5xx_then_succeeds() -> None:
    llm, rec = _oa_adapter(_err(openai.RateLimitError, 429), _err(openai.InternalServerError, 500),
                           _oa_response([_msg("ok")]))
    sleeps: list[float] = []
    llm._sleep = sleeps.append
    r = llm.complete([Message.user("q")])
    assert r.text == "ok" and r.attempts == 3 and len(rec.calls) == 3 and len(sleeps) == 2


def test_openai_retries_are_bounded() -> None:
    llm, rec = _oa_adapter(*[_err(openai.RateLimitError, 429)] * 5)
    with pytest.raises(LLMRateLimited):
        llm.complete([Message.user("q")])
    assert len(rec.calls) == 3  # 1 + llm_max_retries
    llm, rec = _oa_adapter(openai.APITimeoutError(request=_req()), openai.APITimeoutError(request=_req()),
                           openai.APITimeoutError(request=_req()))
    with pytest.raises(LLMTimeout):
        llm.complete([Message.user("q")])
    assert len(rec.calls) == 3


def test_openai_downgrades_rejected_reasoning_parameter() -> None:
    llm, rec = _oa_adapter(_err(openai.BadRequestError, 400, "Unsupported parameter: 'reasoning.effort'"),
                           _oa_response([_msg("ok")]), _oa_response([_msg("ok2")]))
    r = llm.complete([Message.user("q")], reasoning_effort="low")
    assert r.text == "ok" and "reasoning" in rec.calls[0] and "reasoning" not in rec.calls[1]
    assert "include" not in rec.calls[1]
    llm.complete([Message.user("q")], reasoning_effort="low")   # remembered per model
    assert "reasoning" not in rec.calls[2]


def test_openai_other_400_not_retried() -> None:
    llm, rec = _oa_adapter(_err(openai.BadRequestError, 400, "Invalid schema for function"))
    with pytest.raises(LLMInvalidRequest):
        llm.complete([Message.user("q")], tools=[KPI_TOOL])
    assert len(rec.calls) == 1


def test_openai_non_strict_tool_schema_and_list_models() -> None:
    loose = {"name": "free", "description": "", "parameters": {"type": "object", "properties": {
        "filters": {"type": "object", "additionalProperties": True}}}}
    llm, rec = _oa_adapter(_oa_response([_msg("x")]))
    llm.complete([Message.user("q")], tools=[loose], temperature=0.2)
    assert rec.calls[0]["tools"][0]["strict"] is False and rec.calls[0]["temperature"] == 0.2
    assert llm.list_models() == ["gpt-6-luna", "gpt-6.1-terra"]


# --------------------------------------------------------------------------- Chat Completions


def _cc_response(message: dict[str, Any], finish: str = "stop") -> dict[str, Any]:
    return {"id": "x", "model": "local-model", "choices": [{"index": 0, "message": message, "finish_reason": finish}],
            "usage": {"prompt_tokens": 30, "completion_tokens": 7, "prompt_tokens_details": {"cached_tokens": 10},
                      "completion_tokens_details": {"reasoning_tokens": 2}}}


def _cc_adapter(*items: Any, **kw: Any) -> tuple[ChatCompletionsAdapter, Recorder]:
    rec = Recorder(*items)
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=rec)))
    s = Settings(llm_provider="openai_compatible", llm_model="local-model", llm_base_url="http://localhost:8001/v1")
    return ChatCompletionsAdapter(s, client=client, sleep=lambda s: None, **kw), rec


def test_chat_completions_mapping_tool_loop() -> None:
    call_msg = {"role": "assistant", "content": None, "tool_calls": [
        {"id": "c1", "type": "function", "function": {"name": "kpi_calculate", "arguments": '{"metric": "mttr"}'}}]}
    llm, rec = _cc_adapter(_cc_response(call_msg, "tool_calls"), _cc_response({"role": "assistant", "content": "done"}))
    msgs = [Message.system("sys"), Message.user("q")]
    r1 = llm.complete(msgs, tools=[KPI_TOOL], max_output_tokens=64, reasoning_effort="low")
    kw = rec.calls[0]
    assert kw["messages"][0] == {"role": "system", "content": "sys"} and kw["max_tokens"] == 64
    assert kw["tools"][0]["function"]["strict"] is True and kw["reasoning_effort"] == "low"
    assert r1.tool_calls[0].arguments == {"metric": "mttr"}
    assert r1.usage.input_tokens == 30 and r1.usage.cached_input_tokens == 10 and r1.usage.reasoning_tokens == 2
    assert r1.cost_usd is None  # unknown local model -> no invented price
    msgs += [r1.to_message(), Message.tool("c1", "42")]
    r2 = llm.complete(msgs, tools=[KPI_TOOL])
    sent = rec.calls[1]["messages"]
    assert sent[2]["tool_calls"][0]["function"]["arguments"] == '{"metric": "mttr"}'
    assert sent[3] == {"role": "tool", "tool_call_id": "c1", "content": "42"} and r2.text == "done"


def test_chat_completions_structured_output_downgrades_to_json_object() -> None:
    llm, rec = _cc_adapter(_err(openai.BadRequestError, 400, "response_format json_schema is not supported"),
                           _cc_response({"role": "assistant", "content": '{"value": 3}'}))
    r = llm.complete([Message.system("s"), Message.user("q")], response_schema=OUT_SCHEMA)
    assert rec.calls[0]["response_format"]["type"] == "json_schema"
    assert rec.calls[1]["response_format"] == {"type": "json_object"}
    assert rec.calls[1]["messages"][1]["role"] == "system" and "JSON schema" in rec.calls[1]["messages"][1]["content"]
    assert r.parsed == {"value": 3}


# --------------------------------------------------------------------------- Anthropic


def _an_msg(content: list[dict[str, Any]], stop: str = "end_turn") -> AnthropicMessage:
    return AnthropicMessage.model_validate({"id": "m1", "type": "message", "role": "assistant", "model": "claude-x",
                                            "content": content, "stop_reason": stop, "stop_sequence": None,
                                            "usage": {"input_tokens": 10, "output_tokens": 5,
                                                      "cache_read_input_tokens": 3,
                                                      "cache_creation_input_tokens": 2}})


def _an_adapter(*items: Any) -> tuple[AnthropicAdapter, Recorder]:
    rec = Recorder(*items)
    client = SimpleNamespace(messages=SimpleNamespace(create=rec))
    s = Settings(llm_provider="anthropic", llm_model="claude-x", llm_model_strong="claude-y", llm_model_fast="claude-z")
    return AnthropicAdapter(s, client=client, sleep=lambda s: None), rec


def test_anthropic_tool_loop_mapping_and_thinking_replay() -> None:
    first = _an_msg([{"type": "thinking", "thinking": "hmm", "signature": "SIG"},
                     {"type": "tool_use", "id": "toolu_1", "name": "kpi_calculate", "input": {"metric": "oee"}}],
                    "tool_use")
    llm, rec = _an_adapter(first, _an_msg([{"type": "text", "text": "OEE 71%"}]))
    msgs = [Message.system("sys"), Message.user("q")]
    r1 = llm.complete(msgs, tools=[KPI_TOOL], reasoning_effort="low", max_output_tokens=4000)
    kw = rec.calls[0]
    assert kw["system"] == "sys" and kw["max_tokens"] == 4000
    assert kw["thinking"] == {"type": "enabled", "budget_tokens": 1024}
    assert kw["tools"][0]["input_schema"] == KPI_TOOL["parameters"]
    assert r1.tool_calls[0].id == "toolu_1" and r1.usage.input_tokens == 15 and r1.usage.cached_input_tokens == 3
    msgs += [r1.to_message(), Message.tool("toolu_1", '{"oee": 0.71}'), Message.tool("toolu_x", "{}")]
    r2 = llm.complete(msgs, tools=[KPI_TOOL])
    sent = rec.calls[1]["messages"]
    assert [m["role"] for m in sent] == ["user", "assistant", "user"]
    assert sent[1]["content"][0]["type"] == "thinking" and sent[1]["content"][0]["signature"] == "SIG"
    assert [b["tool_use_id"] for b in sent[2]["content"]] == ["toolu_1", "toolu_x"]   # merged tool results
    assert r2.text == "OEE 71%"


def test_anthropic_structured_output_via_forced_tool_and_errors() -> None:
    llm, rec = _an_adapter(_an_msg([{"type": "tool_use", "id": "t", "name": STRUCTURED_TOOL,
                                     "input": {"value": 5, "note": None}}], "tool_use"),
                           _err(anthropic.RateLimitError, 429), _an_msg([{"type": "text", "text": "x"}]))
    r = llm.complete([Message.user("q")], response_schema=OUT_SCHEMA, reasoning_effort="high")
    kw = rec.calls[0]
    assert kw["tool_choice"] == {"type": "tool", "name": STRUCTURED_TOOL} and "thinking" not in kw
    assert r.parsed == {"value": 5} and not r.tool_calls
    assert llm.complete([Message.user("q")]).text == "x" and len(rec.calls) == 3   # 429 retried


# --------------------------------------------------------------------------- Gemini


def _gm_resp(parts: list[dict[str, Any]], finish: str = "STOP") -> gtypes.GenerateContentResponse:
    return gtypes.GenerateContentResponse.model_validate({
        "candidates": [{"content": {"role": "model", "parts": parts}, "finish_reason": finish}],
        "usage_metadata": {"prompt_token_count": 10, "candidates_token_count": 4, "thoughts_token_count": 6,
                           "cached_content_token_count": 2}, "model_version": "gemini-x-001"})


def _gm_adapter(*items: Any) -> tuple[GeminiAdapter, Recorder]:
    rec = Recorder(*items)
    client = SimpleNamespace(models=SimpleNamespace(generate_content=rec))
    s = Settings(llm_provider="gemini", llm_model="gemini-x", llm_model_strong="gemini-y", llm_model_fast="gemini-z")
    return GeminiAdapter(s, client=client, sleep=lambda s: None), rec


def test_gemini_tool_loop_mapping() -> None:
    llm, rec = _gm_adapter(_gm_resp([{"text": "thinking...", "thought": True},
                                     {"function_call": {"name": "kpi_calculate", "args": {"metric": "oee"}},
                                      "thought_signature": b"sig"}]),
                           _gm_resp([{"text": "OEE 71%"}]))
    msgs = [Message.system("sys"), Message.user("q")]
    r1 = llm.complete(msgs, tools=[KPI_TOOL], reasoning_effort="medium")
    cfg = rec.calls[0]["config"]
    assert cfg["system_instruction"] == "sys" and cfg["automatic_function_calling"] == {"disable": True}
    assert cfg["tools"][0]["function_declarations"][0]["parameters_json_schema"] == KPI_TOOL["parameters"]
    assert cfg["thinking_config"] == {"thinking_budget": 4096}
    assert r1.text == "" and r1.tool_calls[0].name == "kpi_calculate"
    assert r1.usage.output_tokens == 10 and r1.usage.reasoning_tokens == 6 and r1.usage.cached_input_tokens == 2
    msgs += [r1.to_message(), Message.tool(r1.tool_calls[0].id, '{"oee": 0.71}')]
    r2 = llm.complete(msgs, tools=[KPI_TOOL])
    contents = rec.calls[1]["contents"]
    assert contents[0] == {"role": "user", "parts": [{"text": "q"}]}
    assert contents[1].parts[1].thought_signature == b"sig"      # model content replayed as is
    fr = contents[2]["parts"][0]["function_response"]
    assert fr["name"] == "kpi_calculate" and fr["response"] == {"result": '{"oee": 0.71}'}
    assert r2.text == "OEE 71%"


def test_gemini_structured_output_and_rate_limit() -> None:
    llm, rec = _gm_adapter(genai_errors.ClientError(429, {"error": {"message": "quota", "status": "RESOURCE_EXHAUSTED"}}),
                           _gm_resp([{"text": '{"value": 2}'}]))
    r = llm.complete([Message.user("q")], response_schema=OUT_SCHEMA)
    cfg = rec.calls[1]["config"]
    assert cfg["response_mime_type"] == "application/json" and cfg["response_json_schema"]["required"] == ["value"]
    assert r.parsed == {"value": 2} and r.attempts == 2 and r.cost_usd is None


def test_structured_logging_has_metrics_but_no_content_or_keys(caplog: pytest.LogCaptureFixture) -> None:
    import logging

    llm, _ = _oa_adapter(_err(openai.RateLimitError, 429), _oa_response([_msg("ANSWER_TEXT_123")]))
    llm._api_key = "sk-live-should-never-be-logged-0000"
    # the API's JSON logging setup (other tests) may disable propagation on the "nexus" logger tree
    saved = {n: logging.getLogger(n).propagate for n in ("nexus", "nexus.llm")}
    for n in saved:
        logging.getLogger(n).propagate = True
    with caplog.at_level(logging.INFO, logger="nexus.llm"):
        llm.complete([Message.system("SYSTEM_SECRET_PROMPT"), Message.user("USER_QUESTION_XYZ")], role="fast")
    for n, v in saved.items():
        logging.getLogger(n).propagate = v
    text = caplog.text
    assert '"event": "retry"' in text and '"event": "call"' in text and '"input_tokens": 100' in text
    for secret in ("SYSTEM_SECRET_PROMPT", "USER_QUESTION_XYZ", "ANSWER_TEXT_123", "sk-live"):
        assert secret not in text
