"""Schema mapping: classification, header/value evidence, AZ headers, overrides, optional hooks, profiling."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from nexus.ingest.canonical import load_schema
from nexus.ingest.profiling import profile_table, profile_values
from nexus.ingest.readers import SourceTable, read_csv, read_excel, read_json, read_parquet
from nexus.ingest.schema_mapping import header_key, header_score, map_table
from nexus.storage.overrides import ColumnMappingOverride, Overrides, TableMappingOverride

_spec = importlib.util.spec_from_file_location(
    "ingest_fx", Path(__file__).parent / "fixtures" / "ingest" / "build_fixtures.py")
fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fx)  # type: ignore[union-attr]

SCHEMA = load_schema()


@pytest.fixture(scope="module")
def files(tmp_path_factory):
    return fx.build(tmp_path_factory.mktemp("ingest_map"))


def _map(t: SourceTable, **kw):
    return map_table(t, profile_table(t), SCHEMA, **kw)


def _table(columns, rows, name="x.csv", sheet="-"):
    return SourceTable(source_id="s", source_file=name, sheet=sheet, columns=columns, rows=rows,
                       row_numbers=list(range(2, len(rows) + 2)), header_row=1)


def test_schema_loads_all_tables_with_lineage():
    assert len(SCHEMA.tables) >= 20
    eq = SCHEMA.tables["equipment"]
    cols = [c for c, _ in eq.ddl_columns()]
    assert cols[0] == "equipment_id" and "line_id_raw" in cols
    assert cols[-6:] == ["_record_id", "_source_id", "_source_file", "_source_sheet", "_source_row", "_is_duplicate"]
    order = SCHEMA.ordered_tables()
    assert order.index("site") < order.index("line") < order.index("equipment") < order.index("downtime_event")


def test_header_key_normalization():
    assert header_key("Duration (h)") == "duration"
    assert header_key("Avadanlıq kodu") == "avadanliq_kodu"
    assert header_key("startTime") == "start_time"
    assert header_key("temp_F") == "temp"


def test_header_score_synonyms_and_context_stripping():
    dt = SCHEMA.tables["downtime_event"]
    s, m = header_score("Downtime Start Time", dt, dt.columns["start_ts"])
    assert s >= 0.88, m
    eq = SCHEMA.tables["equipment"]
    s2, _ = header_score("Avadanlıq kodu", eq, eq.columns["equipment_id"])
    assert s2 >= 0.95
    s3, _ = header_score("line_name", eq, eq.columns["line_id"])
    assert s3 < 0.8   # a name is not the id


@pytest.mark.parametrize("key,sheet,expected", [
    ("downtime", "-", "downtime_event"),
    ("production", "-", "production_run"),
    ("customers", "$", "customer"),
    ("products", "$.data.products", "product"),
    ("maintenance", "$.export.workOrders", "maintenance_work_order"),
])
def test_fixture_tables_classified(files, key, sheet, expected):
    p = files[key]
    reader = {".csv": read_csv, ".json": read_json, ".jsonl": read_json}[p.suffix]
    t = next(t for t in reader(p, "s") if t.sheet == sheet)
    tm = _map(t)
    assert tm.canonical_table == expected
    assert tm.status in ("auto", "needs_review")


def test_azerbaijani_excel_sheets(files):
    tables = {t.sheet: t for t in read_excel(files["xlsx"], "s")}
    eq = _map(tables["Avadanlıqlar"])
    assert eq.canonical_table == "equipment" and eq.status == "auto"
    m = {c.source_column: c.canonical_column for c in eq.columns}
    assert m["Avadanlıq kodu"] == "equipment_id" and m["Xətt"] == "line_id"
    assert m["Quraşdırılma tarixi"] == "install_date" and m["Alternativ adlar"] == "aliases"
    assert _map(tables["Xətlər"]).canonical_table == "line"
    assert _map(tables["Zavodlar"]).canonical_table == "site"


def test_wide_sensor_layout_detected(files):
    (t,) = read_parquet(files["sensors"], "s")
    tm = _map(t)
    assert tm.canonical_table == "sensor_reading" and tm.layout == "wide_sensor"
    assert tm.wide["entity"] == "asset" and len(tm.wide["measures"]) == 3
    units = {m["column"]: m["unit"] for m in tm.wide["measures"]}
    assert units == {"temp_F": "degF", "vibration_mm_s": "mm/s", "pressure_psi": "psi"}


def test_unrelated_table_stays_unmapped(files):
    (t,) = read_csv(files["unmappable"], "s")
    tm = _map(t)
    assert tm.canonical_table is None and all(c.status == "unmapped" for c in tm.columns)


def test_value_evidence_rejects_non_timestamp_column():
    t = _table(["machine", "start", "minutes"], [["M1", "not a date", "5"], ["M2", "also no", "7"], ["M3", "x", "1"]])
    tm = _map(t)
    assert all(c.canonical_column != "start_ts" for c in tm.columns)


def test_id_overlap_maps_cryptic_column():
    t = _table(["col_a", "Start Time", "End Time"],
               [["BKU-L1-CMP01", "2024-01-01 08:00", "2024-01-01 09:00"],
                ["BKU-L1-FIL01", "2024-01-02 08:00", "2024-01-02 09:00"],
                ["BKU-L2-PKG01", "2024-01-03 08:00", "2024-01-03 10:00"]], name="stops.csv")
    known = {"equipment": {"BKU-L1-CMP01", "BKU-L1-FIL01", "BKU-L2-PKG01"}}
    tm = _map(t, known_ids=known, restrict_to="downtime_event")
    m = {c.source_column: c for c in tm.columns}
    assert m["col_a"].canonical_column == "equipment_id" and "id_overlap" in m["col_a"].method


def test_overrides_win(files):
    t = next(t for t in read_csv(files["downtime"], "dt"))
    ov = Overrides(column_mappings=[
        ColumnMappingOverride(source_id="dt", source_column="Comment", canonical_table="downtime_event",
                              canonical_column="reason_code"),
        ColumnMappingOverride(source_id="dt", source_column="Reason", status="rejected")])
    tm = _map(t, overrides=ov)
    m = {c.source_column: c for c in tm.columns}
    assert m["Comment"].canonical_column == "reason_code" and m["Comment"].status == "confirmed"
    assert m["Reason"].canonical_column is None and m["Reason"].status == "rejected"
    tm2 = _map(t, overrides=Overrides(table_mappings=[TableMappingOverride(source_id="dt", canonical_table=None)]))
    assert tm2.canonical_table is None and tm2.status == "confirmed"


def test_llm_hook_is_optional_and_capped_at_review():
    t = _table(["Event ID", "Start Time", "End Time", "xq7"],
               [["E1", "2024-01-01 08:00", "2024-01-01 09:00", "BEARING"],
                ["E2", "2024-01-02 08:00", "2024-01-02 09:00", "JAM"]], name="downtime.csv")
    calls = []

    def llm(req):
        calls.append(req)
        assert all(c["name"] == "xq7" for c in req.columns)
        return [{"source_column": "xq7", "canonical_column": "reason_code", "confidence": 0.99},
                {"source_column": "xq7", "canonical_column": "does_not_exist", "confidence": 0.9}]

    tm = _map(t, llm_mapper=llm)
    m = {c.source_column: c for c in tm.columns}
    assert calls and m["xq7"].canonical_column == "reason_code"
    assert m["xq7"].status == "needs_review" and m["xq7"].method == "llm" and m["xq7"].score < 0.8

    def broken(req):
        raise RuntimeError("provider down")

    tm2 = _map(t, llm_mapper=broken)        # never breaks ingestion
    assert tm2.canonical_table == "downtime_event"


def test_embedding_hook_used_when_better():
    t = _table(["stoppage reason"], [["a"], ["b"], ["c"]])
    dt = SCHEMA.tables["downtime_event"]

    def embed(texts):
        return [[1.0, 0.0] if ("reason" in x) else [0.0, 1.0] for x in texts]

    tm = map_table(t, profile_table(t), SCHEMA, embed_fn=embed, restrict_to="downtime_event")
    assert tm.canonical_table == "downtime_event"
    assert dt  # schema object intact


def test_profiling_types_and_stats():
    p = profile_values("qty", ["1", "2", "3", None, "4"])
    assert p.inferred_type == "int" and p.null_count == 1 and p.null_pct == 20.0 and p.stats["max"] == 4.0
    p2 = profile_values("created_at", [1709539200000, 1709625600000])
    assert p2.inferred_type == "ts"
    p3 = profile_values("code", ["BKU-L1-CMP01", "BKU-L1-CMP02", "BKU-L2-PKG01"])
    assert p3.inferred_type == "id" and p3.stats["shapes"][0][0] == "A-A9-A9"
    p4 = profile_values("d", ["15.03.2019", "20.03.2019"])
    assert p4.inferred_type == "date" and p4.stats["dayfirst"] is True
    p5 = profile_values("price", ["12,5", "13,75", "9,0"])
    assert p5.inferred_type == "float" and p5.decimal_comma
