"""Verifier: citations, number formats / tolerance, causal language, contradictions, stripping."""
from __future__ import annotations

import pytest

from nexus.core.evidence import CauseBasis, EvidenceKind, EvidenceRef, Finding, FindingStatus
from nexus.agent.verifier import evidence_numbers, find_contradictions, parse_numbers, verify_answer, verify_text


def _rec(eid: str, row: dict, **kw) -> EvidenceRef:
    return EvidenceRef(id=eid, kind=EvidenceKind.record, title=kw.pop("title", "log.xlsx row 5"), preview=[row], **kw)


def _items() -> dict[str, EvidenceRef]:
    return {
        "E1": _rec("E1", {"downtime_id": "DT-7", "equipment_id": "PMP-204", "line_id": "L1", "duration_min": 455.0,
                          "start_ts": "2026-11-29T02:40:00"}),
        "E2": EvidenceRef(id="E2", kind=EvidenceKind.computation, title="OEE (line=L1)", formula="A x P x Q",
                          output=0.79213, inputs={"components": {"good": 12345.5}}),
        "E3": EvidenceRef(id="E3", kind=EvidenceKind.document, title="incident.pdf, p.2",
                          excerpt="On 2026-11-29 the stop of PMP-204 lasted about 4 hours due to a seal failure."),
        "E4": EvidenceRef(id="E4", kind=EvidenceKind.sql, title="query", row_count=14,
                          preview=[{"line_id": "L1", "total": 1234567.0}]),
    }


@pytest.mark.parametrize("text,expected", [
    ("1,234.5 units", [1234.5]),
    ("1 234,5 vahid", [1234.5]),
    ("1.234,5", [1234.5]),
    ("85.3%", [85.3]),
    ("85,3%", [85.3]),
    ("7.1 mm/s", [7.1]),
    ("12 345,67", [12345.67]),
])
def test_number_formats(text, expected):
    nums = parse_numbers(text)
    assert nums, text
    assert any(abs(v - expected[0]) < 1e-9 for v in nums[0].values)


def test_identifiers_dates_times_and_citations_are_not_quantities():
    text = "WO-26-00128 on BKU-L1 at 2026-11-29 06:40 (29.11.2026) in 2026, see [E12] and F3, p.1, bearing 6316-C3"
    assert parse_numbers(text) == []


def test_supported_claims_and_rounding():
    items = _items()
    md = ("- PMP-204 stopped for 455 min [E1]\n"
          "- OEE was 79.2% [E2]\n"
          "- That is 7.58 h of downtime [E1]\n"
          "- 14 events were found; the largest total is 1,234,567 [E4]")
    res = verify_text(md, items)
    assert res.report["claims_total"] == 4
    assert res.report["unsupported"] == 0, res.unsupported
    assert res.report["numbers_checked"] == res.report["numbers_matched"] == 5


def test_fabricated_number_is_stripped_and_reported():
    items = _items()
    md = "### What happened\n- PMP-204 stopped for 455 min [E1]\n- It cost 98,000 AZN [E1]"
    res = verify_text(md, items)
    assert res.report["unsupported"] == 1
    assert "98,000" not in res.text and "455 min" in res.text
    assert "not found in the cited evidence" in res.unsupported[0]["reasons"][0]


def test_unknown_citation_and_uncited_number_are_unsupported():
    items = _items()
    res = verify_text("- Line L1 lost 455 min [E99]\n- Output dropped by 12 %", items)
    assert res.report["unsupported"] == 2
    assert res.report["citations_valid"] == 0
    assert res.text.strip() == ""


def test_causal_claim_needs_documented_basis():
    items = _items()
    md = "- The stop of PMP-204 was caused by a seal failure [E3]"
    res = verify_text(md, items, findings=[])
    assert res.report["causal_claims"] == 1 and res.report["causal_downgraded"] == 1
    assert "hypothesis" in res.text
    documented = [Finding(id="F1", claim="seal failure", status=FindingStatus.verified, evidence_ids=["E3"],
                          basis=CauseBasis.documented)]
    res2 = verify_text(md, items, findings=documented)
    assert res2.report["causal_downgraded"] == 0
    hedged = verify_text("- Vibration rose before the stop; temporal precedence, not proof of cause [E1]", items)
    assert hedged.report["causal_downgraded"] == 0


def test_azerbaijani_causal_words_detected():
    items = _items()
    res = verify_text("- Dayanmaya rulman nasazlığı səbəb oldu [E1]", items, findings=[])
    assert res.report["causal_downgraded"] == 1


def test_contradiction_document_vs_record():
    items = _items()
    found = find_contradictions(items)
    assert found and found[0]["quantity"].startswith("downtime duration")
    vals = {v["evidence_id"]: v["value"] for v in found[0]["values"]}
    assert vals == {"E3": 240.0, "E1": 455.0}
    assert "E1" in items["E3"].conflicts_with and "E3" in items["E1"].conflicts_with


def test_no_contradiction_when_values_agree():
    items = _items()
    items["E3"] = EvidenceRef(id="E3", kind=EvidenceKind.document, title="ir.pdf",
                              excerpt="29.11.2026: PMP-204 was down for 455 min after the trip.")
    assert find_contradictions(items) == []


def test_no_contradiction_for_a_different_event_of_the_same_asset():
    items = _items()
    items["E3"] = EvidenceRef(id="E3", kind=EvidenceKind.document, title="ir.pdf",
                              excerpt="On 17.04.2026 PMP-204 was down for 2 h (gearbox).")
    assert find_contradictions(items) == []


def test_verify_answer_downgrades_findings():
    items = _items()
    findings = [
        Finding(id="F1", claim="PMP-204 stopped 455 min", status=FindingStatus.verified, evidence_ids=["E1"]),
        Finding(id="F2", claim="It cost 98000 AZN", status=FindingStatus.verified, evidence_ids=["E1"]),
        Finding(id="F3", claim="Seal failure caused the stop", status=FindingStatus.verified, evidence_ids=["E3"]),
        Finding(id="F4", claim="Ghost", status=FindingStatus.verified, evidence_ids=["E77"]),
    ]
    md = "- PMP-204 stopped 455 min [E1]"
    text, vf, rep, unsupported = verify_answer(md, findings, items)
    st = {f.id: f.status for f in vf}
    assert st["F1"] == FindingStatus.verified
    assert st["F2"] == FindingStatus.insufficient
    assert st["F3"] == FindingStatus.inferred and vf[2].basis == CauseBasis.hypothesis
    assert st["F4"] == FindingStatus.insufficient and vf[3].evidence_ids == []
    assert rep["findings_downgraded"] == 3 and rep["findings_verified"] == 1


def test_uncertainty_section_is_not_verified_as_claims():
    items = _items()
    md = "- PMP-204 stopped 455 min [E1]\n\n### Uncertainty and data gaps\n- result truncated to 5000 rows"
    res = verify_text(md, items)
    assert res.report["claims_total"] == 1 and "5000 rows" in res.text


def test_evidence_numbers_reads_previews_outputs_and_excerpts():
    vals = evidence_numbers(_items()["E2"]) + evidence_numbers(_items()["E3"])
    assert 0.79213 in vals and 12345.5 in vals and 4.0 in vals
