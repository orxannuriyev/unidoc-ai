"""End-to-end warehouse build on the messy fixtures: lineage, normalization, ER queue, DQ, hooks, determinism."""
from __future__ import annotations

import csv
import importlib.util
import json
from pathlib import Path

import duckdb
import openpyxl
import pytest

from nexus.core.audit import AuditLog
from nexus.core.context import AppContext
from nexus.ingest import pipeline
from nexus.ingest.canonical import load_schema
from nexus.ingest.entity_resolution import confirm_alias, list_pending
from nexus.ingest.pipeline import HookUnavailable, build_warehouse
from nexus.storage.sources import SourceRegistry
from nexus.storage.warehouse import WarehouseManager

_spec = importlib.util.spec_from_file_location(
    "ingest_fx", Path(__file__).parent / "fixtures" / "ingest" / "build_fixtures.py")
fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fx)  # type: ignore[union-attr]

SCHEMA = load_schema()
AS_OF = "2024-03-31T00:00:00"


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    root = tmp_path_factory.mktemp("ingest_e2e")
    files = fx.build(root / "raw")
    s = fx.make_settings(root / "var")
    reg = SourceRegistry(Path(s.data_dir) / "sources.json")
    reg.register_directory(root / "raw", origin="demo")
    calls: list = []

    def probe(h):
        calls.append(h)
        con = h.connect_readonly()
        n = con.execute("SELECT count(*) FROM main.equipment").fetchone()[0]
        con.close()
        return {"equipment": n}

    def unavailable(h):
        raise HookUnavailable("no such module")

    def failing(h):
        raise RuntimeError("boom")

    report = build_warehouse(settings=s, as_of=AS_OF, actor="tester",
                             hooks={"probe": probe, "missing": unavailable, "failing": failing,
                                    "graph": pipeline._graph_hook})
    mgr = WarehouseManager(s.warehouse_dir)
    con = mgr.connect(report.version)
    yield {"files": files, "settings": s, "report": report, "con": con, "calls": calls, "mgr": mgr}
    con.close()


def q(con, sql, *params):
    return con.execute(sql, list(params)).fetchall()


def test_published_with_report(env):
    r = env["report"]
    assert r.published and r.version == "v1" and env["mgr"].current_version() == "v1"
    assert (env["mgr"].version_dir("v1") / "build_report.json").exists()
    assert all(s.status == "ok" for s in r.sources)
    assert {s.file_name for s in r.sources} >= {"downtime_log.csv", "cmms_export.json", "sensor_wide.parquet"}
    assert "_SYNTHETIC_MANIFEST.json" not in {s.file_name for s in r.sources}
    assert set(r.timings_ms) >= {"read_profile", "schema_mapping", "normalize_resolve", "canonical_write", "hooks"}


def test_all_canonical_tables_created_with_exact_columns(env):
    con = env["con"]
    for name, t in SCHEMA.tables.items():
        cols = q(con, "SELECT column_name, data_type FROM information_schema.columns "
                      "WHERE table_schema='main' AND table_name=? ORDER BY ordinal_position", name)
        assert [c for c, _ in cols] == [c for c, _ in t.ddl_columns()], name
        types = dict(cols)
        for c in t.columns.values():
            assert types[c.name] == c.duck_type, (name, c.name)
    # failure has no primary source in the fixtures: it is derived (derive_from) from the single
    # corrective work order, with lineage pointing at that work order's source record
    rows = q(con, "SELECT failure_id, equipment_id, _record_id FROM main.failure")
    assert len(rows) == 1 and rows[0][0] == "WO-5001" and rows[0][2].endswith("#failure")


def test_meta_tables_present(env):
    con = env["con"]
    tables = {r[0] for r in q(con, "SELECT table_name FROM information_schema.tables WHERE table_schema='meta'")}
    assert tables >= {"sources", "column_profiles", "column_mappings", "entity_aliases", "quality_issues",
                      "relationships", "document_chunks", "build_info", "source_tables", "document_mentions"}
    assert q(con, "SELECT bool_and(synthetic) FROM meta.sources")[0][0] is True
    info = dict(q(con, "SELECT key, value FROM meta.build_info"))
    assert info["version"] == "v1" and "physical" in info["row_numbering"] and "Asia/Baku" in info["naive_timestamp_policy"]


def test_lineage_csv_rows_point_to_original_lines(env):
    con = env["con"]
    lines = env["files"]["downtime"].read_text(encoding="utf-8").splitlines()
    rows = q(con, "SELECT downtime_id, _source_row, _source_file, _source_sheet, _record_id FROM main.downtime_event")
    assert rows
    for did, row, f, sheet, rid in rows:
        assert lines[row - 1].split(",")[0] == did          # physical line `row` holds this event
        assert f == "downtime_log.csv" and sheet == "-" and rid == f"downtime_log_csv:-:{row}"


def test_lineage_excel_rows_point_to_original_cells(env):
    con = env["con"]
    ws = openpyxl.load_workbook(env["files"]["xlsx"])["Avadanlıqlar"]
    for eid, row, sheet in q(con, "SELECT equipment_id, _source_row, _source_sheet FROM main.equipment"):
        assert sheet == "Avadanlıqlar" and ws.cell(row=row, column=1).value == eid
    (row,) = q(con, "SELECT _source_row FROM main.line WHERE line_id='L2'")[0]
    assert openpyxl.load_workbook(env["files"]["xlsx"])["Xətlər"].cell(row=row, column=1).value == "L2"


def test_lineage_semicolon_csv_json_and_parquet(env):
    con = env["con"]
    raw = env["files"]["production"].read_text(encoding="utf-8-sig").splitlines()
    for run, row in q(con, "SELECT run_id, _source_row FROM main.production_run"):
        assert raw[row - 1].split(";")[0] == run
    doc = json.loads(env["files"]["maintenance"].read_text())["export"]["workOrders"]
    for wo, row, sheet in q(con, "SELECT wo_id, _source_row, _source_sheet FROM main.maintenance_work_order"):
        assert doc[row - 1]["woNumber"] == wo and sheet == "$.export.workOrders"
    rid = q(con, "SELECT _record_id FROM main.sensor_reading WHERE sensor_id LIKE '%.temp' AND _source_row = 18")[0][0]
    assert rid == "sensor_wide_parquet:-:18#temp_f"


def test_raw_tables_keep_verbatim_values(env):
    con = env["con"]
    raw_table = q(con, "SELECT raw_table FROM meta.source_tables WHERE source_id='downtime_log_csv'")[0][0]
    rows = q(con, f"SELECT \"Machine\", \"Duration (h)\", _source_row FROM {raw_table} ORDER BY _source_row")
    assert rows[0] == ("Machine_01", "2.5", 2)
    misc = q(con, "SELECT raw_table, canonical_table FROM meta.source_tables WHERE source_id='misc_notes_csv'")[0]
    assert misc[1] is None and q(con, f"SELECT count(*) FROM {misc[0]}")[0][0] == 3


def test_timestamps_offsets_converted_to_utc(env):
    con = env["con"]
    start, end, dur = q(con, "SELECT start_ts, end_ts, duration_min FROM main.downtime_event WHERE downtime_id='DT-001'")[0]
    assert str(start) == "2024-03-04 04:00:00" and str(end) == "2024-03-04 06:30:00"
    assert dur == pytest.approx(150.0)                       # hours -> minutes
    # naive dd.mm.yyyy production times interpreted in the site timezone (Asia/Baku, UTC+4)
    assert str(q(con, "SELECT start_ts FROM main.production_run WHERE run_id='R-1001'")[0][0]) == "2024-03-13 04:00:00"
    # epoch-ms JSON
    assert str(q(con, "SELECT created_ts FROM main.maintenance_work_order WHERE wo_id='WO-5001'")[0][0]) == "2024-03-04 06:00:00"
    assert str(q(con, "SELECT install_date FROM main.equipment WHERE equipment_id='BKU-L1-CMP01'")[0][0]) == "2019-03-15"


def test_units_converted(env):
    con = env["con"]
    lo, hi = q(con, "SELECT min(value), max(value) FROM main.sensor_reading WHERE sensor_id='BKU-L1-CMP01.temp'")[0]
    assert lo == pytest.approx(70.0)                          # 158 °F
    p = q(con, "SELECT min(value) FROM main.sensor_reading WHERE sensor_id='BKU-L1-CMP01.pressure'")[0][0]
    assert p == pytest.approx(100 * 0.0689475729)
    vals = [v for (v,) in q(con, "SELECT value FROM main.sensor_reading WHERE sensor_id='TT-901' ORDER BY ts")]
    assert vals[:6] == pytest.approx([20.0, 21.0, 21.111111, 23.0, 22.222222, 25.0], rel=1e-5)   # per-row °F/°C
    assert vals[6] is None                                    # 9999 °F placeholder nulled (before conversion)
    sent = q(con, "SELECT \"row\", detail FROM meta.quality_issues WHERE issue_type='sentinel_value'")
    assert sent and sent[0][0] == 8 and "9999" in sent[0][1]
    units = dict(q(con, "SELECT sensor_id, unit FROM main.sensor"))
    assert units["BKU-L1-CMP01.temp"] == "degC" and units["BKU-L1-CMP01.pressure"] == "bar"
    assert q(con, "SELECT produced_qty FROM main.production_run WHERE run_id='R-1002'")[0][0] == pytest.approx(8400.5)


def test_entity_resolution_in_warehouse(env):
    con = env["con"]
    got = dict(q(con, "SELECT downtime_id, equipment_id FROM main.downtime_event WHERE NOT _is_duplicate"))
    assert got["DT-001"] == got["DT-002"] == got["DT-003"] == "BKU-L1-CMP01"     # Machine_01, M-001, Compressor A
    assert got["DT-004"] == "BKU-L2-CMP01"                                        # CMP01 + line L2 context
    assert got["DT-006"] == "BKU-L1-CMP01"
    assert got["DT-005"] is None                                                  # "Compressor" is ambiguous
    raw = q(con, "SELECT equipment_id_raw FROM main.downtime_event WHERE downtime_id='DT-005'")[0][0]
    assert raw == "Compressor"
    pending = list_pending(con, "equipment")
    assert any(p["alias"] == "Compressor" and len(p["evidence"]["candidates"]) >= 2 for p in pending)
    assert q(con, "SELECT equipment_id FROM main.maintenance_work_order WHERE wo_id='WO-5003'")[0][0] == "BKU-L2-PKG01"
    assert env["report"].pending_aliases >= 1


def test_duplicates_and_quality_issues(env):
    con = env["con"]
    dups = q(con, "SELECT _source_row, _is_duplicate FROM main.downtime_event WHERE downtime_id='DT-002' ORDER BY 1")
    assert dups == [(3, False), (8, True)]
    issues = {r[0] for r in q(con, "SELECT DISTINCT issue_type FROM meta.quality_issues")}
    assert issues >= {"duplicate_row", "end_before_start", "negative_value", "outlier", "summary_row",
                      "ambiguous_reference", "missing_values"}
    assert q(con, "SELECT \"row\" FROM meta.quality_issues WHERE issue_type='end_before_start'")[0][0] == 9
    assert q(con, "SELECT \"row\", \"column\" FROM meta.quality_issues WHERE issue_type='outlier'")[0] == (18, "value")
    assert q(con, "SELECT count(*) FROM main.production_run WHERE run_id ILIKE 'C%mi'")[0][0] == 0   # summary excluded
    scores = dict(q(con, "SELECT source_id, quality_score FROM meta.source_tables WHERE sheet='-'"))
    assert 0 < scores["downtime_log_csv"] < 100 and scores["misc_notes_csv"] == 100.0


def test_profiles_mappings_relationships_documents(env):
    con = env["con"]
    prof = q(con, "SELECT inferred_type, null_pct FROM meta.column_profiles WHERE source_id='downtime_log_csv' "
                  "AND \"column\"='Start Time'")[0]
    assert prof == ("ts", 0.0)
    m = q(con, "SELECT canonical_table, canonical_column, status FROM meta.column_mappings "
               "WHERE source_id='downtime_log_csv' AND source_column='Machine'")[0]
    assert m == ("downtime_event", "equipment_id", "auto")
    rels = {(a, b, c) for a, b, c, _d in q(con, "SELECT from_table, from_column, to_table, method FROM meta.relationships")}
    assert ("downtime_event", "equipment_id", "equipment") in rels and ("line", "site_id", "site") in rels
    assert q(con, "SELECT count(*) FROM meta.document_chunks")[0][0] >= 1
    ments = q(con, "SELECT entity_type, entity_id FROM meta.document_mentions")
    assert ("equipment", "BKU-L1-CMP01") in ments


def test_hooks_isolated(env):
    h = env["report"].hooks
    assert h["probe"]["status"] == "ok" and h["probe"]["equipment"] == 5
    assert h["missing"]["status"] == "skipped" and h["failing"]["status"] == "failed"
    assert h["graph"]["status"] == "ok" and h["graph"]["nodes"] > 0
    assert env["calls"][0].mentions and env["calls"][0].chunks
    ctx = AppContext(env["settings"])
    assert ctx.version == "v1" and ctx.graph is not None


def test_audit_written(env):
    log = AuditLog(env["settings"].audit_log_path).read(action="warehouse.build")
    assert log and log[0]["actor"] == "tester" and log[0]["target"] == "v1"


def _snapshot(con: duckdb.DuckDBPyConnection) -> dict:
    out = {}
    for t in SCHEMA.tables:
        out[t] = sorted(map(repr, q(con, f'SELECT * FROM main."{t}"')))
    for t in ("column_mappings", "entity_aliases", "quality_issues", "relationships"):
        out[t] = sorted(map(repr, q(con, f"SELECT * FROM meta.{t}")))
    return out


def test_rebuild_is_deterministic_and_applies_confirmations(env):
    s = env["settings"]
    r2 = build_warehouse(settings=s, as_of=AS_OF, hooks={})
    mgr = env["mgr"]
    with mgr.connection("v1") as a, mgr.connection(r2.version) as b:
        assert _snapshot(a) == _snapshot(b)
    # a human resolves the ambiguous alias -> next build applies it
    with mgr.connection(r2.version) as con:
        confirm_alias("equipment", "Compressor", "BKU-L1-CMP02", actor="reviewer", con=con, settings=s)
        with pytest.raises(ValueError):
            confirm_alias("equipment", "Compressor", "NOPE", con=con, settings=s)
    r3 = build_warehouse(settings=s, as_of=AS_OF, hooks={})
    with mgr.connection(r3.version) as con:
        assert q(con, "SELECT equipment_id FROM main.downtime_event WHERE downtime_id='DT-005'")[0][0] == "BKU-L1-CMP02"
        st = q(con, "SELECT status FROM meta.entity_aliases WHERE alias='Compressor' AND canonical_id='BKU-L1-CMP02'")
        assert ("confirmed",) in st
        assert not [p for p in list_pending(con, "equipment") if p["alias"] == "Compressor"]
    assert AuditLog(s.audit_log_path).read(action="alias.confirm")[0]["actor"] == "reviewer"


def test_bad_file_does_not_stop_build(tmp_path):
    s = fx.make_settings(tmp_path / "var")
    good = tmp_path / "ok.csv"
    good.write_text("customer,name\nC1,A\nC2,B\nC3,C\n", encoding="utf-8")
    bad = tmp_path / "broken.json"
    bad.write_text("{not json", encoding="utf-8")
    reg = SourceRegistry(Path(s.data_dir) / "sources.json")
    reg.register_file(good)
    reg.register_file(bad)
    r = build_warehouse(settings=s, hooks={})
    status = {x.file_name: x.status for x in r.sources}
    assert status == {"ok.csv": "ok", "broken.json": "error"} and r.published
    assert r.canonical_counts["customer"] == 3


def test_empty_registry_builds_empty_canonical_model(tmp_path):
    s = fx.make_settings(tmp_path / "var")
    r = build_warehouse(settings=s, hooks={}, publish=False)
    assert not r.published and set(r.canonical_counts) == set(SCHEMA.tables)
    assert WarehouseManager(s.warehouse_dir).current_version() is None


def test_second_master_header_timezone_and_overrides(tmp_path):
    """Second equipment master (CMMS codes), header-declared UTC, recursive dirs + manifest, unit/tz overrides."""
    from nexus.storage.overrides import OverrideStore, TimezoneOverride, UnitOverride

    s = fx.make_settings(tmp_path / "var")
    raw = tmp_path / "raw"
    (raw / "sub").mkdir(parents=True)
    (raw / "_SYNTHETIC_MANIFEST.json").write_text(json.dumps({"synthetic": True}), encoding="utf-8")
    (raw / "equipment_master.csv").write_text(
        "equipment_id,name,aliases\nBKU-L1-CMP01,Compressor A,Machine_01|M-001\nBKU-L1-FIL01,Filler 1,\n", encoding="utf-8")
    (raw / "sub" / "cmms_assets.csv").write_text(
        "asset_code,asset_name,manufacturer\nM-001,Air compressor A,Atlas\nM-099,Brand new pump,KSB\n", encoding="utf-8")
    (raw / "sub" / "stops.csv").write_text(
        "Stop ID,Machine,Start (UTC),End (UTC),Duration\n"
        "S1,M-001,2024-03-04 08:00,2024-03-04 09:00,1.5\n"
        "S2,M-099,2024-03-05 08:00,2024-03-05 08:30,0.5\n"
        "S3,Filler 1,2024-03-06 08:00,2024-03-06 10:00,2\n", encoding="utf-8")
    (raw / "sub" / "runs.csv").write_text(
        "run_id,start_time,end_time\nR1,2024-03-04 08:00,2024-03-04 16:00\n", encoding="utf-8")
    reg = SourceRegistry(Path(s.data_dir) / "sources.json")
    recs = reg.register_directory(raw)
    assert len(recs) == 4 and all(r.synthetic for r in recs)        # manifest found from sub-directory files
    store = OverrideStore(Path(s.data_dir) / "overrides.json")
    store.update("units", UnitOverride(source_id="stops_csv", source_column="Duration", unit="h"))
    store.update("timezones", TimezoneOverride(source_id="runs_csv", timezone="+04:00"))
    r = build_warehouse(settings=s, hooks={}, as_of=AS_OF)
    con = WarehouseManager(s.warehouse_dir).connect(r.version)
    try:
        eq = q(con, "SELECT equipment_id, _is_duplicate, _source_file FROM main.equipment ORDER BY _source_file, _source_row")
        assert ("BKU-L1-CMP01", True, "cmms_assets.csv") in eq        # same asset under its CMMS code: flagged
        assert ("M-099", False, "cmms_assets.csv") in eq               # genuinely new asset: kept
        assert q(con, "SELECT count(*) FROM main.equipment WHERE NOT _is_duplicate")[0][0] == 3
        stops = {k: (str(a), d, e) for k, a, d, e in q(con, "SELECT downtime_id, start_ts, duration_min, equipment_id "
                                                            "FROM main.downtime_event")}
        assert stops["S1"] == ("2024-03-04 08:00:00", 90.0, "BKU-L1-CMP01")   # header says UTC; unit override h
        assert stops["S2"][2] == "M-099" and stops["S3"][2] == "BKU-L1-FIL01"
        assert str(q(con, "SELECT start_ts FROM main.production_run")[0][0]) == "2024-03-04 04:00:00"  # tz override
        dup = q(con, "SELECT detail FROM meta.quality_issues WHERE issue_type='duplicate_entity'")
        assert dup and "BKU-L1-CMP01" in dup[0][0]
    finally:
        con.close()


def test_unresolved_polymorphic_reference_is_null_not_raw_text():
    """financial_parameter.scope-like columns: pending/unresolved values never pose as canonical ids."""
    from types import SimpleNamespace

    import pandas as pd

    from nexus.ingest.entity_resolution import EntityResolver
    from nexus.ingest.quality import IssueCollector

    r = EntityResolver()
    r.add_entity("site", "BKU", names=["Baku"])
    r.add_entity("site", "PTR", names=["Petropavl"])
    r.add_entity("line", "BKU-L1", names=["Baku Line 1"], context={"site": "BKU"})
    df = pd.DataFrame({"scope": ["Baku", "*", "Петропавловск", "Atlantis", None], "_source_row": [2, 3, 4, 5, 6]})
    st = SimpleNamespace(src=SimpleNamespace(source_id="fin"), table=SimpleNamespace(sheet="-"), ref_stats={})
    col = SimpleNamespace(name="scope", references_any=["equipment", "line", "site"])
    issues = IssueCollector()
    pipeline._resolve_polymorphic(df, col, r, st, issues)
    assert df["scope"].tolist()[:2] == ["BKU", "*"]
    assert df["scope"].iloc[2:5].isna().all()
    assert df["scope_raw"].tolist()[2:4] == ["Петропавловск", "Atlantis"]
    assert {i.issue_type for i in issues.issues} <= {"ambiguous_reference", "unresolved_reference"}
    assert len(issues.issues) == 2 and all("left NULL" in i.detail for i in issues.issues)
    queued = {a.alias for a in r.aliases.values() if a.status == "pending"}
    assert {"Петропавловск", "Atlantis"} <= queued
