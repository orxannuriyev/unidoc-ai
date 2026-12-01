"""POST /api/reports: KPI / data-quality / investigation reports as PDF and XLSX downloads."""
from __future__ import annotations

import io

import openpyxl
import pymupdf
import pytest

from nexus.core.audit import get_audit_log

from .api_support import FakeOrchestrator, build_fixture_warehouse, client_for


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    s, files, report = build_fixture_warehouse(tmp_path_factory.mktemp("api_reports"))
    c = client_for(s)
    state = c.app.state.nexus
    state.orchestrator_factory = lambda ctx, llm: FakeOrchestrator(ctx, llm)
    return {"settings": s, "client": c, "state": state, "report": report}


_FLAGS = pymupdf.TEXTFLAGS_TEXT & ~pymupdf.TEXT_PRESERVE_LIGATURES  # extract 'ffi', not the ligature glyph


def _text(data: bytes) -> str:
    return "\n".join(p.get_text(flags=_FLAGS) for p in pymupdf.open(stream=data, filetype="pdf")).replace("​", "")


def test_kpi_report_pdf_numbers_come_from_engine(env):
    c = env["client"]
    kpi = c.post("/api/analytics/kpi_calculate", json={"metric": "downtime", "time_expression": "last 30 days"}).json()
    r = c.post("/api/reports", json={"kind": "kpi", "format": "pdf",
                                     "params": {"metrics": ["downtime", "oee"], "time_expression": "last 30 days"}},
               headers={"X-User": "mgr"})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "application/pdf"
    assert r.headers["content-disposition"].startswith('attachment; filename="nexus-kpi-v1-')
    text = _text(r.content)
    assert "KPI report" in text and "SYNTHETIC DATA" in text and "last 30 days" in text
    assert f"{kpi['data']['value']:g}" in text  # same value as the KPI engine
    assert "insufficient" in text  # OEE inputs are missing in the fixtures -> reported, not zero
    assert "Evidence appendix" in text and "downtime_log.csv" in text
    e = get_audit_log(env["settings"]).read(limit=3, action="report.generate")[0]
    assert e["actor"] == "mgr" and e["details"]["kind"] == "kpi" and e["details"]["format"] == "pdf"


def test_kpi_report_xlsx(env):
    r = env["client"].post("/api/reports", json={"kind": "kpi", "format": "xlsx", "params": {"metrics": "downtime,mttr"}})
    assert r.status_code == 200
    wb = openpyxl.load_workbook(io.BytesIO(r.content))
    assert {"Summary", "Formulas", "Evidence", "Locators"} <= set(wb.sheetnames)
    t1 = wb[next(n for n in wb.sheetnames if n.startswith("T1"))]
    labels = [row[0].value for row in t1.iter_rows(min_row=3)]
    assert "Downtime" in labels and "Mean Time To Repair" in labels


def test_kpi_report_invalid_params(env):
    r = env["client"].post("/api/reports", json={"kind": "kpi", "params": {"group_by": ["planet"]}})
    assert r.status_code == 422


@pytest.mark.parametrize("fmt", ["pdf", "xlsx"])
def test_data_quality_report(env, fmt):
    r = env["client"].post("/api/reports", json={"kind": "data_quality", "format": fmt})
    assert r.status_code == 200
    if fmt == "pdf":
        text = _text(r.content)
        for s in ("Data-quality report", "Sources", "Issue list", "Pending entity aliases", "score = 100"):
            assert s in text, s
    else:
        wb = openpyxl.load_workbook(io.BytesIO(r.content))
        assert any(n.startswith("T") for n in wb.sheetnames) and "Formulas" in wb.sheetnames
    one = env["client"].post("/api/reports", json={"kind": "data_quality", "format": fmt,
                                                   "params": {"source_id": "downtime_log_csv"}})
    assert one.status_code == 200


@pytest.mark.parametrize("fmt", ["pdf", "xlsx"])
def test_investigation_report_from_stored_answer(env, fmt):
    c = env["client"]
    a = c.post("/api/copilot/ask", json={"question": "Why did CMP01 stop?"}).json()
    r = c.post("/api/reports", json={"kind": "investigation", "format": fmt, "answer_id": a["answer_id"]})
    assert r.status_code == 200, r.text
    if fmt == "pdf":
        text = _text(r.content)
        assert "Investigation report" in text and "Why did CMP01 stop?" in text and "SYNTHETIC DATA" in text
        assert "BKU-L1-CMP01" in text and "<script>alert(1)</script>" in text  # escaped text, not markup
        assert "Advisory only" in text and "downtime_log.csv" in text
    else:
        wb = openpyxl.load_workbook(io.BytesIO(r.content))
        ev = wb["Evidence"]
        assert [c.value for c in ev[2]][:2] == ["E1", "sql"]


def test_report_request_validation(env):
    c = env["client"]
    assert c.post("/api/reports", json={"kind": "investigation"}).status_code == 422
    assert c.post("/api/reports", json={"kind": "investigation", "answer_id": "ans_0000000000000000"}).status_code == 404
    assert c.post("/api/reports", json={"kind": "kpi", "format": "docx"}).status_code == 422
    assert c.post("/api/reports", json={"kind": "secrets"}).status_code == 422
