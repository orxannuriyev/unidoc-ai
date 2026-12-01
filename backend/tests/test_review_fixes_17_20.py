"""Regression tests for the WF1 low-severity review findings 17-20.

17  BM25-only document search returned nothing on tiny corpora (Okapi IDF <= 0).
18  read-error messages stored absolute server paths in meta.quality_issues (SQL-readable).
19  empty inputs (0-byte CSV, workbook with only empty sheets, JSON without records) were a silent 'ok'.
20  valid ``FETCH FIRST n ROWS ONLY`` queries were rejected as INVALID_LIMIT by the SQL guard.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import duckdb
import openpyxl
import pytest

from nexus.documents.index import HybridIndex
from nexus.documents.parser import Chunk
from nexus.ingest.pipeline import build_warehouse, redact_paths
from nexus.ingest.readers import read_source
from nexus.sql.guard import validate_sql
from nexus.storage.sources import SourceRegistry
from nexus.storage.warehouse import WarehouseManager

_spec = importlib.util.spec_from_file_location(
    "ingest_fx", Path(__file__).parent / "fixtures" / "ingest" / "build_fixtures.py")
fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fx)  # type: ignore[union-attr]


# ----------------------------------------------------------------------------- 17 BM25 on tiny corpora
def _chunk(i: int, text: str) -> Chunk:
    return Chunk(chunk_id=f"c{i}", doc_id=f"d{i}", source_id="s", source_file=f"f{i}.pdf", text=text)


@pytest.mark.parametrize("corpus", [
    ["Feedwater pump bearing failure on boiler 1"],
    ["Feedwater pump bearing failure on boiler 1", "Homogenizer valve wear notes"],
])
def test_bm25_only_search_finds_hits_in_tiny_corpora(corpus):
    idx = HybridIndex.build([_chunk(i, t) for i, t in enumerate(corpus)])   # no embedder -> BM25 only
    assert not idx.has_dense
    hits = idx.search("feedwater pump bearing", k=5)
    assert [h.chunk.chunk_id for h in hits] == ["c0"]
    assert hits[0].bm25_score and hits[0].bm25_score > 0
    assert idx.search("zebra", k=5) == []                      # no false positives for unknown terms


def test_bm25_idf_is_positive_and_ordered_by_document_frequency():
    idx = HybridIndex.build([_chunk(1, "pump bearing"), _chunk(2, "pump seal"), _chunk(3, "pump valve wear")])
    idf = idx._bm25.idf
    assert min(idf.values()) > 0
    assert idf["pump"] < idf["seal"]                             # rarer term weighs more
    hits = idx.search("pump seal", k=3)
    assert hits[0].chunk.chunk_id == "c2" and len(hits) == 3     # term in every doc still contributes


# ----------------------------------------------------------------------------- 18 no server paths
def test_redact_paths_keeps_only_file_names():
    p = Path("/srv/nexus data/var/uploads/ab12/plant data.csv")
    msg = f"FileNotFoundError: [Errno 2] No such file or directory: '{p}' (see /srv/nexus data/var/x/y.log)"
    out = redact_paths(msg, p, "plant data.csv", roots=[Path("/srv/nexus data/var")])
    assert "plant data.csv" in out and "/srv" not in out and "uploads" not in out
    assert redact_paths("OSError: C:\\data\\uploads\\f.xlsx is locked") == "OSError: f.xlsx is locked"
    assert redact_paths("rate 12/03/2025 in Stk/h") == "rate 12/03/2025 in Stk/h"   # not paths


def _build(tmp_path: Path, files: dict[str, bytes | str], delete: tuple[str, ...] = ()) -> tuple:
    s = fx.make_settings(tmp_path / "var")
    raw = tmp_path / "in put"            # a space in the directory, like many real upload paths
    raw.mkdir()
    reg = SourceRegistry(Path(s.data_dir) / "sources.json")
    for name, content in files.items():
        f = raw / name
        if isinstance(content, bytes):
            f.write_bytes(content)
        elif content == "<xlsx-empty>":
            wb = openpyxl.Workbook()
            wb.create_sheet("Second")
            wb.save(f)
        else:
            f.write_text(content, encoding="utf-8")
        reg.register_file(f)
    for name in delete:
        (raw / name).unlink()
    r = build_warehouse(settings=s, hooks={})
    con = WarehouseManager(s.warehouse_dir).connect(r.version)
    return s, r, con, raw


def test_read_error_stores_file_name_not_server_path(tmp_path):
    s, r, con, raw = _build(tmp_path, {"ok.csv": "customer,name\nC1,A\n", "gone.csv": "a,b\n1,2\n",
                                       "broken.json": "{not json"}, delete=("gone.csv",))
    try:
        rows = con.execute("SELECT source_id, detail FROM meta.quality_issues WHERE issue_type = 'read_error'"
                           ).fetchall()
    finally:
        con.close()
    details = {sid: d for sid, d in rows}
    assert set(details) == {"gone_csv", "broken_json"}
    assert "gone.csv" in details["gone_csv"]
    for text in [*details.values(), *r.warnings, *(x.error or "" for x in r.sources)]:
        assert str(tmp_path) not in text and str(raw) not in text and "/" not in text.split(":", 1)[-1], text


# ----------------------------------------------------------------------------- 19 empty inputs
@pytest.mark.parametrize("name,content,expect", [
    ("empty.csv", b"", "empty file (0 bytes)"),
    ("blank.xlsx", "<xlsx-empty>", "workbook has no non-empty sheet"),
    ("none.json", "[]", "no records found"),
    ("envelope.json", '{"export": {"items": []}}', "no records found"),
    ("empty.jsonl", b"", "empty file (0 bytes)"),
    ("header_only.csv", "customer,name\n", "header only, no data rows"),
])
def test_empty_inputs_are_reported(tmp_path, name, content, expect):
    s, r, con, _ = _build(tmp_path, {"ok.csv": "customer,name\nC1,A\nC2,B\n", name: content})
    try:
        issues = con.execute("SELECT source_id, issue_type, detail, severity FROM meta.quality_issues "
                             "WHERE issue_type = 'empty_source'").fetchall()
        customers = con.execute("SELECT count(*) FROM main.customer").fetchone()[0]
    finally:
        con.close()
    src = next(x for x in r.sources if x.file_name == name)
    assert any(expect in w for w in src.warnings), src.warnings
    assert any(name in w and expect in w for w in r.warnings), r.warnings
    assert [(i[1], i[3]) for i in issues] == [("empty_source", "medium")] and expect in issues[0][2]
    assert r.published and customers == 2          # an empty file never blocks the build


def test_single_json_object_is_still_one_record(tmp_path):
    f = tmp_path / "one.json"
    f.write_text(json.dumps({"customer": "C9", "name": "Solo", "tags": []}), encoding="utf-8")
    res = read_source(f, "one_json")
    assert len(res.tables) == 1 and res.tables[0].n_rows == 1 and not res.warnings


def test_empty_sheet_next_to_data_sheet_gets_a_table_issue(tmp_path):
    wb = openpyxl.Workbook()
    wb.active.title = "Customers"
    wb.active.append(["customer", "name"])
    wb.active.append(["C1", "A"])
    hdr = wb.create_sheet("Later")
    hdr.append(["customer", "name"])
    f = tmp_path / "book.xlsx"
    wb.save(f)
    res = read_source(f, "book_xlsx")
    assert res.warnings == ["sheet 'Later': header only, no data rows"]


# ----------------------------------------------------------------------------- 20 FETCH FIRST
@pytest.mark.parametrize("sql,limit", [
    ("SELECT a FROM range(10) t(a) ORDER BY a FETCH FIRST 5 ROWS ONLY", 5),
    ("SELECT a FROM range(10) t(a) ORDER BY a FETCH FIRST ROW ONLY", 1),
    ("SELECT a FROM range(10) t(a) ORDER BY a OFFSET 2 ROWS FETCH NEXT 3 ROWS ONLY", 3),
    ("SELECT a FROM range(10) t(a) ORDER BY a FETCH FIRST 100000 ROWS ONLY", 5000),
])
def test_fetch_first_is_accepted_and_bounded(sql, limit):
    r = validate_sql(sql)
    assert r.ok, r.errors
    assert r.limit == limit and "LIMIT" in r.sql_normalized.upper()
    rows = duckdb.sql(r.sql_normalized).fetchall()
    assert len(rows) == min(limit, 10 - (2 if "OFFSET" in sql else 0))
    if "OFFSET" in sql:
        assert [x[0] for x in rows] == [2, 3, 4]


@pytest.mark.parametrize("sql", [
    "SELECT a FROM range(10) t(a) FETCH FIRST 50 PERCENT ROWS ONLY",
    "SELECT a FROM range(10) t(a) ORDER BY a FETCH FIRST 3 ROWS WITH TIES",
])
def test_unbounded_fetch_variants_are_rejected_with_a_hint(sql):
    r = validate_sql(sql)
    assert not r.ok and r.errors[0].code == "INVALID_LIMIT" and r.errors[0].hint
