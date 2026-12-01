"""Model-verification CLI (``python -m nexus.agent.llm.check``) with scripted clients — no network."""
from __future__ import annotations

from typing import Any

import pytest

from nexus.agent.llm import LLMResponse, LLMUnavailable, MockLLM, ToolCall, Usage, json_response
from nexus.agent.llm import check
from nexus.core.config import Settings


class FakeAdapter(MockLLM):
    provider = "openai"

    def __init__(self, script: list[Any], models: list[str] | None) -> None:
        super().__init__(script)
        self._models = models

    def model_for(self, role: str) -> str:
        return {"fast": "gpt-6-luna", "default": "gpt-6.1-terra", "strong": "gpt-6.2-sol"}[role]

    def list_models(self) -> list[str]:
        if self._models is None:
            raise LLMUnavailable("listing not allowed")
        return self._models


def _call() -> LLMResponse:
    return LLMResponse(tool_calls=[ToolCall(id="c1", name="add_numbers", arguments={"a": 2, "b": 3})],
                       model="gpt-6.1-terra", usage=Usage(input_tokens=50, output_tokens=10), latency_ms=120.0,
                       cost_usd=0.0001)


def test_run_checks_all_pass() -> None:
    llm = FakeAdapter([_call(), LLMResponse(text="5", model="gpt-6.1-terra", latency_ms=80.0),
                       json_response({"answer": 120, "unit": "min", "note": None})],
                      models=["gpt-6-luna", "gpt-6.1-terra-2026-10-01", "gpt-6.2-sol"])
    rep = check.run_checks(llm, Settings(), roles=["default"])
    assert rep["ok"], rep
    assert all(v["available"] for v in rep["configured"].values())
    assert [c["check"] for c in rep["checks"]] == ["default:tool_call", "default:tool_result_turn",
                                                   "default:structured_output"]
    # the tool-result turn carried the assistant turn and the tool result
    roles = [m.role for m in llm.calls[1]["messages"]]
    assert roles == ["system", "user", "assistant", "tool"] and llm.calls[2]["response_schema"] is check._SCHEMA
    assert rep["usage"]["calls"] == 3


def test_run_checks_reports_missing_models_and_failures() -> None:
    llm = FakeAdapter([LLMResponse(text="no tool", model="m"), LLMUnavailable("down")], models=["gpt-6-luna"])
    rep = check.run_checks(llm, Settings(), roles=["fast"])
    assert not rep["ok"]
    assert rep["configured"]["default"]["available"] is False and rep["configured"]["fast"]["available"] is True
    assert rep["checks"][0]["passed"] is False and rep["checks"][1]["error"]["type"] == "LLMUnavailable"
    rep2 = check.run_checks(FakeAdapter([], models=None), Settings(), roles=[], roundtrip=False)
    assert rep2["available_models"] is None and rep2["list_models_error"]["type"] == "LLMUnavailable"


def test_cli_offline_exit_code(monkeypatch: pytest.MonkeyPatch, tmp_path, capsys: pytest.CaptureFixture) -> None:
    import nexus.core.config as cfg

    monkeypatch.setattr(cfg, "REPO_ROOT", tmp_path)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(cfg, "get_settings", lambda: Settings(llm_provider="openai"))
    assert check.main([]) == 2
    assert "offline mode" in capsys.readouterr().out


def test_cli_prints_report(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    import nexus.core.config as cfg

    fake = FakeAdapter([], models=["gpt-6-luna", "gpt-6.1-terra", "gpt-6.2-sol"])
    monkeypatch.setattr(cfg, "get_settings", lambda: Settings())
    monkeypatch.setattr(check, "get_llm", lambda s: fake)
    assert check.main(["--no-roundtrip"]) == 0
    out = capsys.readouterr().out
    assert "gpt-6.1-terra" in out and "RESULT: OK" in out and "sk-" not in out
