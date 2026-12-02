"""Adaptive visual selection: chosen from result shape + question understanding, never invented."""
from types import SimpleNamespace

from nexus.agent.visuals import select_visuals
from nexus.core.evidence import Answer, ChartSpec, EvidenceKind, EvidenceRef, FindingStatus, SourceLocator, TimelineEvent


def _u(intent, **kw):
    return SimpleNamespace(intent=intent, time_grain=kw.get("time_grain"), group_by=kw.get("group_by", []))


def _ans(intent, **kw):
    return Answer(question="q", answer_markdown="x", intent=intent, **kw)


def test_simple_factual_answer_gets_no_visual():
    a = _ans("kpi_query", charts=[ChartSpec(type="line", title="OEE", x="period", y=["value"], data=[{"period": "2026-10", "value": 0.8}])])
    assert select_visuals(_u("kpi_query"), a) == []


def test_trend_gets_line_chart_as_primary():
    data = [{"period": f"2026-09-{d:02d}", "value": float(d)} for d in range(1, 9)]
    a = _ans("kpi_query", charts=[ChartSpec(type="line", title="Downtime by week", x="period", y=["value"], data=data)])
    v = select_visuals(_u("kpi_query", time_grain="week"), a)
    assert v[0].kind == "line" and v[0].role == "primary" and v[0].chart_index == 0


def test_comparison_gets_bar_and_root_cause_gets_timeline():
    bars = ChartSpec(type="bar", title="OEE by line", x="line", y=["value"], data=[{"line": f"L{i}", "value": i} for i in range(4)])
    v = select_visuals(_u("comparison", group_by=["line"]), _ans("comparison", charts=[bars]))
    assert v[0].kind == "bar" and v[0].role == "primary"
    tl = [TimelineEvent(id=f"T{i}", ts=f"2026-11-2{i}T00:00:00", kind="downtime", label="stop", status=FindingStatus.verified) for i in range(5)]
    v = select_visuals(_u("root_cause"), _ans("root_cause", timeline=tl, charts=[bars]))
    assert v[0].kind == "timeline" and [x.role for x in v].count("primary") == 1


def test_list_answer_gets_table_linked_to_source_rows():
    ev = EvidenceRef(id="E1", kind=EvidenceKind.sql, title="work orders", preview=[{"wo_id": "W1", "status": "done"}, {"wo_id": "W2", "status": "open"}],
                     locators=[SourceLocator(record_id="r1"), SourceLocator(record_id="r2")])
    v = select_visuals(_u("lookup"), _ans("lookup", evidence=[ev]))
    assert v[0].kind == "table" and v[0].role == "primary"
    assert [r["record_id"] for r in v[0].data["rows"]] == ["r1", "r2"] and v[0].evidence_ids == ["E1"]


def test_abstained_answer_has_no_visuals():
    assert select_visuals(_u("root_cause"), _ans("root_cause", abstained=True)) == []
