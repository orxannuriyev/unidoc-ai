"""End-to-end agent on the DEMO dataset (built into a temp dir with the production pipeline).

Ground truth (data/demo/ground_truth) is read ONLY here, to check the answers; nothing in
backend/nexus knows about it. Offline mode (no LLM key, no network).

Run: cd backend && ../.venv/bin/python -m pytest -q tests/test_agent_e2e_demo.py -s
"""
from __future__ import annotations

import json
import re

import pytest

from nexus.agent.orchestrator import Orchestrator
from nexus.agent.memory import ConversationStore
from nexus.core.context import AppContext
from nexus.core.evidence import FindingStatus

from .e2e_support import DATA_ROOT, build_dataset

VARIANT = "demo"
pytestmark = pytest.mark.skipif(not (DATA_ROOT / VARIANT / "raw").exists(), reason="demo dataset not generated")


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    s, report = build_dataset(VARIANT, tmp_path_factory.mktemp("agent_e2e_demo"))
    assert report.published
    s = s.model_copy(update={"llm_provider": "none"})
    ctx = AppContext(s)
    gt = DATA_ROOT / VARIANT / "ground_truth"
    scenarios = json.loads((gt / "scenarios.json").read_text(encoding="utf-8"))
    aliases = json.loads((gt / "entity_alias_truth.json").read_text(encoding="utf-8"))
    aliases = aliases if isinstance(aliases, list) else aliases.get("aliases", aliases)
    s1 = next(x for x in scenarios["scenarios"] if x["id"] == "S1")
    store = ConversationStore(root=tmp_path_factory.mktemp("conv"))
    return {"ctx": ctx, "s1": s1, "aliases": aliases, "orch": Orchestrator(ctx, store=store), "store": store}


def _gt_rows(s1: dict) -> set[tuple[str, int]]:
    """(file, physical row) of the ground-truth evidence of the documented failure step."""
    out = set()
    for step in s1["causal_chain"]:
        if step.get("type") in ("failure", "propagation"):
            for ev in step.get("evidence") or []:
                row = ev.get("physical_row") or ev.get("row")
                out.add((ev["file"], int(row)))
    return out


def _check_root_cause(ans, s1: dict) -> None:
    eq = s1["entities"]["equipment"]
    assert not ans.abstained, ans.answer_markdown
    assert ans.intent == "root_cause"
    ledger = {e.id: e for e in ans.evidence}
    cited = set(re.findall(r"\[(E\d+)\]", ans.answer_markdown))
    assert cited and cited <= set(ledger)
    hits = [f for f in ans.findings if eq in f.claim and f.status == FindingStatus.verified and f.evidence_ids]
    assert hits, [f.claim for f in ans.findings]
    for f in hits:
        assert all(e in ledger for e in f.evidence_ids)
    assert f"Equipment:{eq}" in ans.entities
    # the cited evidence resolves to the ground-truth source rows (file + physical row)
    locs = {(loc.source_file, loc.row) for f in hits for e in f.evidence_ids for loc in ledger[e].locators}
    want = _gt_rows(s1)
    assert locs & want, (sorted(want), sorted(x for x in locs if x[0])[:20])
    # a documented cause is reported (failure record / work-order text / document), not only correlations
    assert any(f.basis is not None and f.basis.value == "documented" and f.status == FindingStatus.verified
               for f in ans.findings)
    v = ans.verification
    assert v["unsupported"] == 0, v.get("unsupported_claims")
    assert v["numbers_checked"] == v["numbers_matched"]
    # the investigation window is the as-of day before ("yesterday") and contains the S1 stop
    start_utc = s1["date_range_utc"][0].replace(" ", "T")
    assert ans.time_window and ans.time_window["start"] <= start_utc < ans.time_window["end"]
    assert ans.timeline and ans.impact_chain


def test_why_did_production_stop_yesterday_en(demo):
    ans = demo["orch"].ask("Why did production stop yesterday?", mode="offline")
    _check_root_cause(ans, demo["s1"])
    assert "### Why" in ans.answer_markdown
    print(f"\n[en] {ans.usage['elapsed_ms'] / 1000:.1f}s, {ans.usage['tool_calls']} tool calls, "
          f"{len(ans.evidence)} evidence, verification {ans.verification['supported']}/{ans.verification['claims_total']}")


def test_why_did_production_stop_yesterday_az(demo):
    ans = demo["orch"].ask("Dünən istehsal niyə dayandı?", mode="offline")
    _check_root_cause(ans, demo["s1"])
    assert "### Niyə" in ans.answer_markdown


def test_kpi_answer_equals_kpi_engine(demo):
    from nexus.analytics.kpi import KpiEngine, KpiParams

    line = demo["s1"]["entities"]["lines"][0]
    ans = demo["orch"].ask("What was the OEE of Baku Line 1 last week?", mode="offline")
    assert ans.intent == "kpi_query" and not ans.abstained
    assert ans.entities == [f"ProductionLine:{line}"]
    ctx = demo["ctx"]
    con = ctx.connect()
    try:
        as_of = con.execute("SELECT value FROM meta.build_info WHERE key='as_of'").fetchone()[0]
    finally:
        con.close()
    direct = KpiEngine(ctx.connect, as_of=as_of).compute(KpiParams(metric="oee", line=[line], time_expression="last week"))
    kpi_ev = [e for e in ans.evidence if e.tool == "kpi_calculate" and e.formula]
    assert kpi_ev[0].output == pytest.approx(direct.value)
    assert f"{direct.value * 100:.1f}%" in ans.answer_markdown


def test_out_of_scope_abstains(demo):
    ans = demo["orch"].ask("Who won the football world cup in 2018?", mode="offline")
    assert ans.abstained and ans.intent == "out_of_scope" and not ans.evidence


def test_ambiguous_compressor_a_triggers_clarification_then_resolves(demo):
    truth = next(a for a in demo["aliases"] if a["alias"] == "Compressor A" and a["ambiguous"])
    ans = demo["orch"].ask("Why did Compressor A stop?", conversation_id="amb", mode="offline")
    assert ans.intent == "clarify" and not ans.evidence
    opts = ans.verification["clarification"]["options"]
    assert {o["node_id"] for o in opts} == {f"Equipment:{c}" for c in truth["candidate_ids"]}
    # the user picks option 1: the original question is investigated for that asset only
    ans2 = demo["orch"].ask("1", conversation_id="amb", mode="offline")
    assert ans2.intent == "root_cause"
    assert ans2.entities[0] == opts[0]["node_id"]
