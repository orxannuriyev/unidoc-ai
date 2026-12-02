"""Orchestrator: offline investigations on the fixture warehouse and LLM mode with a scripted MockLLM.

No network: the LLM is always ``nexus.agent.llm.MockLLM``.
"""
from __future__ import annotations

import re

import pytest

from nexus.agent.llm import LLMUnavailable, MockLLM, json_response, text_response, tool_call_response
from nexus.agent.memory import ConversationStore
from nexus.agent.orchestrator import Orchestrator
from nexus.core.evidence import FindingStatus

from .test_agent_support import FX_AS_OF, fixture_ctx  # noqa: F401


def _cited_ids(md: str) -> set[str]:
    return set(re.findall(r"\[(E\d+)\]", md))


# ----------------------------------------------------------------------------- offline


def test_offline_root_cause_cites_real_evidence(fixture_ctx):
    events: list[dict] = []
    ans = Orchestrator(fixture_ctx).ask("Why did line 1 stop on 4 March 2024?", mode="offline", on_event=events.append)
    assert ans.mode == "offline" and not ans.abstained and ans.intent == "root_cause"
    ledger_ids = {e.id for e in ans.evidence}
    assert _cited_ids(ans.answer_markdown) <= ledger_ids
    assert any("BKU-L1-CMP01" in f.claim and f.status == FindingStatus.verified for f in ans.findings)
    assert "Equipment:BKU-L1-CMP01" in ans.entities
    # the event finding resolves to the original downtime row
    files = {loc.source_file for e in ans.evidence for loc in e.locators}
    assert any(f and f.startswith("downtime_log") for f in files)
    v = ans.verification
    assert v["claims_total"] > 0 and v["unsupported"] == 0 and v["numbers_checked"] == v["numbers_matched"]
    assert ans.time_window and ans.time_window["start"].startswith("2024-03-03T20:00")
    types = [e["type"] for e in events]
    for t in ("status", "understanding", "plan", "tool_call", "tool_result", "evidence", "finding", "answer_delta", "answer"):
        assert t in types, t
    assert types[-1] == "answer"
    assert any(s.kind == "verify" for s in ans.trace)


def test_offline_kpi_answer_equals_kpi_engine(fixture_ctx):
    from nexus.analytics.kpi import KpiEngine, KpiParams, _fmt_value  # noqa: F401

    ans = Orchestrator(fixture_ctx).ask("What was the unplanned downtime of Bottling line 1 in March 2024?", mode="offline")
    assert ans.intent == "kpi_query" and not ans.abstained
    direct = KpiEngine(fixture_ctx.connect, as_of=FX_AS_OF).compute(
        KpiParams(metric="unplanned_downtime", line=["L1"], time_expression="March 2024"))
    assert direct.status == "ok"
    kpi_ev = [e for e in ans.evidence if e.tool == "kpi_calculate" and e.formula]
    assert kpi_ev and kpi_ev[0].output == pytest.approx(direct.value)
    assert f"{direct.value:,.1f} min" in ans.answer_markdown


def test_out_of_scope_abstains_without_tools(fixture_ctx):
    ans = Orchestrator(fixture_ctx).ask("What is the weather in Paris tomorrow?", mode="offline")
    assert ans.abstained and ans.intent == "out_of_scope"
    assert not ans.evidence and not any(s.kind == "tool_call" for s in ans.trace)


def test_nothing_found_widens_window_then_abstains_honestly(fixture_ctx):
    ans = Orchestrator(fixture_ctx).ask("Why did the packaging line stop on 1 January 2020?", mode="offline")
    assert any(s.kind == "correct" for s in ans.trace)
    assert ans.abstained
    assert "could not find enough verified evidence" in ans.answer_markdown


def test_memory_followup_other_line(fixture_ctx, tmp_path):
    store = ConversationStore(root=tmp_path / "conv")
    orch = Orchestrator(fixture_ctx, store=store)
    a1 = orch.ask("What was the OEE of Bottling line 1 in March 2024?", conversation_id="c1", mode="offline")
    a2 = orch.ask("and the other line?", conversation_id="c1", mode="offline")
    assert a1.entities == ["ProductionLine:L1"]
    assert a2.entities == ["ProductionLine:L2"] and a2.intent == "kpi_query"
    conv = store.get("c1")
    assert len(conv["turns"]) == 2 and conv["turns"][1]["entities"] == ["ProductionLine:L2"]


def test_tool_call_budget_is_enforced(fixture_ctx):
    from nexus.core.context import AppContext

    s = fixture_ctx.settings.model_copy(update={"max_tool_calls": 2})
    ctx = AppContext(s, version=fixture_ctx.version)
    ans = Orchestrator(ctx).ask("Why did line 1 stop on 4 March 2024?", mode="offline")
    assert ans.usage["tool_calls"] <= 2
    assert any("budget" in (st.output_summary or "") for st in ans.trace)


# ----------------------------------------------------------------------------- LLM mode (scripted)


def _first_eid(messages, tool: str) -> str:
    for m in messages:
        if m.role == "tool" and m.name == tool:
            ids = re.findall(r'"id": "(E\d+)"', m.content)
            if ids:
                return ids[0]
    raise AssertionError(f"no evidence from {tool} in the conversation")


def test_llm_mode_tool_loop_synthesis_and_verification(fixture_ctx):
    from nexus.analytics.kpi import KpiEngine, KpiParams

    value = KpiEngine(fixture_ctx.connect, as_of=FX_AS_OF).compute(
        KpiParams(metric="unplanned_downtime", line=["L1"])).value

    def synth(messages, kwargs):
        assert kwargs["response_schema"] is not None
        e = _first_eid(messages, "kpi_calculate")
        return json_response({
            "headline": f"Line L1 lost {value:,.1f} min to unplanned stops",
            "sections": [
                {"section": "what_happened", "claims": [
                    {"text": f"Unplanned downtime on L1 was {value:,.1f} min", "evidence_ids": [e],
                     "status": "verified", "basis": None},
                    {"text": "The stops cost 99,999 AZN", "evidence_ids": [e], "status": "verified", "basis": None},
                    {"text": "Line L1 had 7 stops", "evidence_ids": ["E99"], "status": "verified", "basis": None}]},
                {"section": "why", "claims": [
                    {"text": "The stops were caused by operator error", "evidence_ids": [e], "status": "verified",
                     "basis": None}]},
                {"section": "actions", "claims": [
                    {"text": "Review the bearing maintenance plan", "evidence_ids": [e], "status": "inferred",
                     "basis": None}]},
            ],
            "abstain": False, "abstain_reason": None, "uncertainty": ["mock uncertainty"]})

    llm = MockLLM([
        tool_call_response(("kpi_calculate", {"metric": "unplanned_downtime", "line": ["L1"]}),
                           ("entity_resolve", {"text": "Bottling line 1"})),
        text_response("I have what I need."),
        synth,
    ])
    events: list[dict] = []
    orch = Orchestrator(fixture_ctx, llm=llm)
    orch.settings = orch.settings.model_copy(update={"llm_direct_synthesis": False})   # this test exercises the tool loop
    ans = orch.ask("How much unplanned downtime did Bottling line 1 have?",
                                                 mode="llm", on_event=events.append)
    assert ans.mode == "llm" and not ans.abstained
    md = ans.answer_markdown
    assert f"{value:,.1f} min" in md
    assert "99,999" not in md and "E99" not in md          # fabricated number / citation stripped
    assert "hypothesis" in md                                # causal wording without documented basis
    st = {f.claim: f for f in ans.findings}
    assert st["The stops cost 99,999 AZN"].status == FindingStatus.insufficient
    assert st["The stops were caused by operator error"].status == FindingStatus.inferred
    assert ans.verification["unsupported"] == 2
    assert ans.recommendations and all(r["advisory"] for r in ans.recommendations)
    # LLM calls are exact; tool calls include the deterministic seed plan (llm_seed_with_plan) + the 2 LLM calls
    assert ans.usage["calls"] == 3 and ans.usage["tool_calls"] >= 2
    # tool results reach the model fenced as untrusted data; the system prompt carries the policy
    second = llm.calls[1]["messages"]
    assert "UNTRUSTED" in second[0].content
    tool_msgs = [m for m in second if m.role == "tool"]
    assert tool_msgs and all("<<<UNTRUSTED_DATA" in m.content for m in tool_msgs)
    assert llm.calls[0]["tools"] and {t["name"] for t in llm.calls[0]["tools"]} >= {"kpi_calculate", "sql_query"}
    assert {"tool_call", "tool_result", "evidence", "answer"} <= {e["type"] for e in events}


def test_llm_failure_falls_back_to_offline_with_warning(fixture_ctx):
    llm = MockLLM([LLMUnavailable("provider down", provider="mock")])
    ans = Orchestrator(fixture_ctx, llm=llm).ask("Why did line 1 stop on 4 March 2024?", mode="auto")
    assert ans.mode == "offline" and not ans.abstained
    assert any("offline deterministic mode" in u for u in ans.uncertainty)


def test_llm_without_evidence_falls_back(fixture_ctx):
    llm = MockLLM([text_response("Production stopped because of gremlins.")])
    ans = Orchestrator(fixture_ctx, llm=llm).ask("Why did line 1 stop on 4 March 2024?", mode="llm")
    assert ans.mode == "offline"
    assert "gremlins" not in ans.answer_markdown


def test_auto_mode_without_key_is_offline(fixture_ctx):
    ans = Orchestrator(fixture_ctx).ask("What was the OEE of Bottling line 1 in March 2024?", mode="auto")
    assert ans.mode == "offline"


def test_llm_mode_requested_without_llm_warns(fixture_ctx):
    ans = Orchestrator(fixture_ctx).ask("What was the OEE of Bottling line 1 in March 2024?", mode="llm")
    assert ans.mode == "offline" and any("no LLM is configured" in u for u in ans.uncertainty)


def test_kpi_breakdown_by_line_and_daily_trend(fixture_ctx):
    orch = Orchestrator(fixture_ctx)
    ans = orch.ask("Unplanned downtime by line in March 2024", mode="offline")
    assert ans.intent == "kpi_query" and not ans.abstained
    per_line = [f for f in ans.findings if " — L1:" in f.claim or " — L2:" in f.claim]
    assert len(per_line) == 2 and all(f.status == FindingStatus.verified for f in per_line)
    assert ans.charts and ans.charts[0].evidence_ids
    assert not any("could not interpret" in u for u in ans.uncertainty)
    trend = orch.ask("daily downtime trend in March 2024", mode="offline")
    assert trend.charts and trend.charts[0].type == "line"
    assert trend.verification["unsupported"] == 0
