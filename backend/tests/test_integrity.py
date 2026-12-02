"""Integrity layer: cross-source conflicts and knowledge gaps come only from real execution results."""
from types import SimpleNamespace

from nexus.agent.integrity import collect_conflicts, collect_gaps, detect_missing_concept
from nexus.core.evidence import Answer, EvidenceKind, EvidenceRef, SourceLocator, ToolResult
from nexus.core.tooling import EvidenceLedger as Ledger


def test_missing_concepts_are_detected_without_false_hits():
    assert detect_missing_concept("otan ay enerji serfiyyati ne qeder olub", []) == "energy"
    assert detect_missing_concept("which supplier delivered late", []) == "procurement"
    assert detect_missing_concept("still water line oee last month", []) is None
    assert detect_missing_concept("energy per line", ["energy_reading"]) is None   # loaded -> not a gap


def test_ledger_renumbering_keeps_conflict_links():
    led = Ledger()
    led.absorb(ToolResult(tool="x", evidence=[EvidenceRef(id="E1", kind=EvidenceKind.record, title="a")]))
    res = ToolResult(tool="rca", evidence=[EvidenceRef(id="E1", kind=EvidenceKind.document, title="doc", conflicts_with=["E2"]),
                                           EvidenceRef(id="E2", kind=EvidenceKind.record, title="log", conflicts_with=["E1"])])
    led.absorb(res)
    doc, log = res.evidence
    assert doc.conflicts_with == [log.id] and log.conflicts_with == [doc.id] and doc.id != "E1"


def test_tool_contradictions_become_two_sided_conflicts_with_ledger_ids():
    doc = EvidenceRef(id="E7", kind=EvidenceKind.document, title="report", locators=[SourceLocator(source_file="IR.pdf", page=1)])
    log = EvidenceRef(id="E8", kind=EvidenceKind.record, title="log", locators=[SourceLocator(source_file="log.xlsx", sheet="S", row=533)])
    res = ToolResult(tool="root_cause_analysis", evidence=[doc, log], data={"incidents": [{"contradictions": [
        {"what": "downtime duration", "doc": "IR.pdf", "documented_value": "240 min", "structured_value": "395 min",
         "doc_eid": "E1", "doc_evidence_ids": ["E1"], "log_evidence_id": "E2", "phrase": "approx 4 h", "corroborating": []}]}]})
    ans = Answer(question="q", answer_markdown="x", evidence=[doc, log])
    cs = collect_conflicts(ans, [SimpleNamespace(result=res)], "en")
    assert len(cs) == 1 and [s.evidence_id for s in cs[0].sides] == ["E7", "E8"]
    assert cs[0].sides[0].label == "IR.pdf › p.1" and cs[0].sides[1].value == "395 min"


def test_sensor_gaps_are_merged_and_no_match_is_explained():
    res = ToolResult(tool="root_cause_analysis", status="insufficient", summary="No matching stop events in the scope/window",
                     warnings=["root_cause_analysis: sensor A-TT1: data gap of 7.0 h before the stop",
                               "root_cause_analysis: sensor A-PT1: data gap of 7.0 h before the stop"])
    gaps = collect_gaps(SimpleNamespace(missing_concept=None), Answer(question="q", answer_markdown="x"),
                        [SimpleNamespace(result=res)], None, None, "en")
    kinds = [g.kind for g in gaps]
    assert kinds.count("data_gap") == 1 and "A-TT1" in gaps[0].detail and "A-PT1" in gaps[0].detail
    assert "no_match" in kinds
