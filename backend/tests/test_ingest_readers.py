"""Readers: header detection, merged cells, delimiters/encodings, JSON flattening, Parquet, row numbers."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from nexus.ingest.readers import (
    decode_bytes,
    detect_header_row,
    find_record_arrays,
    read_csv,
    read_excel,
    read_json,
    read_parquet,
    read_source,
    sniff_delimiter,
)

_spec = importlib.util.spec_from_file_location(
    "ingest_fx", Path(__file__).parent / "fixtures" / "ingest" / "build_fixtures.py")
fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fx)  # type: ignore[union-attr]


@pytest.fixture(scope="module")
def files(tmp_path_factory):
    return fx.build(tmp_path_factory.mktemp("ingest_data"))


def test_excel_title_rows_header_detection_and_physical_rows(files):
    tables = {t.sheet: t for t in read_excel(files["xlsx"], "src")}
    assert set(tables) == {"Avadanlıqlar", "Xətlər", "Zavodlar"}
    eq = tables["Avadanlıqlar"]
    assert eq.header_row == 3
    assert eq.columns[0] == "Avadanlıq kodu"
    # first data row is Excel row 4 and holds the first equipment
    assert eq.row_numbers[0] == 4 and eq.rows[0][0] == "BKU-L1-CMP01"
    assert eq.row_numbers == [4, 5, 6, 7, 8]


def test_excel_vertical_merge_is_filled_down(files):
    eq = next(t for t in read_excel(files["xlsx"], "src") if t.sheet == "Avadanlıqlar")
    line_idx = eq.columns.index("Xətt")
    assert [r[line_idx] for r in eq.rows[:3]] == ["L1", "L1", "L1"]
    assert any("merged" in n for n in eq.notes)


def test_excel_blank_and_summary_rows(files):
    lines = next(t for t in read_excel(files["xlsx"], "src") if t.sheet == "Xətlər")
    assert lines.header_row == 3
    assert lines.row_numbers == [4, 6, 7]          # row 5 is blank
    assert lines.summary_rows == {7}               # "Cəmi"


def test_csv_semicolon_bom_crlf(files):
    (t,) = read_csv(files["production"], "src")
    assert t.columns[0] == "Sifariş №"
    assert t.rows[0][0] == "R-1001" and t.row_numbers[0] == 2
    assert t.rows[0][6] == "9 120,0"               # verbatim (comma decimal kept for normalize)
    assert "delimiter=';'" in t.notes[0]
    assert t.summary_rows == {6}


def test_csv_row_numbers_follow_physical_lines_with_multiline_fields(tmp_path):
    p = tmp_path / "m.csv"
    p.write_text('id,comment\nA,"line one\nline two"\nB,plain\n', encoding="utf-8")
    (t,) = read_csv(p, "s")
    assert [r[0] for r in t.rows] == ["A", "B"]
    assert t.row_numbers == [2, 4]                 # B starts on physical line 4


def test_encoding_fallback_and_delimiter_sniffing():
    txt, enc = decode_bytes("ad;dəyər\nx;1\n".encode("utf-8"))
    assert enc.startswith("utf-8") and "dəyər" in txt
    txt2, enc2 = decode_bytes("Müşteri;Şehir\nA;İzmir\n".encode("cp1254"))
    assert "Şehir" in txt2 and enc2 != "utf-8"
    assert sniff_delimiter("a;b;c\n1;2;3\n4;5;6\n") == ";"
    assert sniff_delimiter("a\tb\n1\t2\n") == "\t"
    assert sniff_delimiter("a,b,c\n1,2,3\n") == ","


def test_header_detection_skips_notes_above_header():
    grid = [["Report generated 2024-01-01", None, None], [None, None, None],
            ["Machine", "Start", "Minutes"], ["M1", "2024-01-01 08:00", 12], ["M2", "2024-01-01 09:00", 3]]
    idx, _ = detect_header_row(grid)
    assert idx == 2


def test_nested_json_records_flattened_with_child_table(files):
    tables = {t.sheet: t for t in read_json(files["maintenance"], "src")}
    wo = tables["$.export.workOrders"]
    assert {"woNumber", "asset.code", "asset.site", "createdAt", "parts._count"} <= set(wo.columns)
    assert wo.row_numbers == [1, 2, 3]
    child = tables["$.export.workOrders[*].parts"]
    assert child.columns[0] == "_parent_row"
    assert [r[0] for r in child.rows] == [1, 1]     # both parts belong to record 1


def test_json_dict_of_records_and_jsonl(tmp_path, files):
    p = tmp_path / "assets.json"
    p.write_text(json.dumps({"assets": {"M-1": {"name": "a", "line": "L1"}, "M-2": {"name": "b", "line": "L1"},
                                        "M-3": {"name": "c", "line": "L2"}}}), encoding="utf-8")
    (t,) = read_json(p, "s")
    assert t.columns[0] == "_key" and [r[0] for r in t.rows] == ["M-1", "M-2", "M-3"]
    (c,) = read_json(files["customers"], "s")
    assert c.row_numbers == [1, 2] and c.columns == ["customer", "name", "tier"]
    assert find_record_arrays([1, 2, 3])[0][1] == [{"value": 1}, {"value": 2}, {"value": 3}]


def test_parquet_native_values(files):
    (t,) = read_parquet(files["sensors"], "s")
    assert t.columns == ["ts", "asset", "temp_F", "vibration_mm_s", "pressure_psi"]
    assert t.row_numbers[0] == 1 and len(t.rows) == 30
    assert any("tz-aware" in n for n in t.notes)


def test_documents_delegate_to_parser(files):
    res = read_source(files["note"], "doc_src")
    assert res.kind == "document"
    assert res.chunks and all(ch.source_id == "doc_src" for ch in res.chunks)


def test_unsupported_extension(tmp_path):
    p = tmp_path / "x.exe"
    p.write_bytes(b"MZ")
    with pytest.raises(Exception):
        read_source(p, "s")


def test_nested_json_child_rows_carry_parent_and_position(tmp_path):
    """Child row N is element N of '<sheet>[*]'; _parent_row/_child_index locate it in the original record."""
    p = tmp_path / "wo.json"
    p.write_text(json.dumps({"workOrders": [{"wo": "W1", "parts": [{"part": "P-A"}, {"part": "P-B"}]},
                                            {"wo": "W2", "parts": []},
                                            {"wo": "W3", "parts": [{"part": "P-C"}]}]}), encoding="utf-8")
    tables = {t.sheet: t for t in read_json(p, "s")}
    child = tables["$.workOrders[*].parts"]
    assert child.columns[:2] == ["_parent_row", "_child_index"]
    got = [(r[0], r[1], r[child.columns.index("part")]) for r in child.rows]
    assert got == [(1, 1, "P-A"), (1, 2, "P-B"), (3, 1, "P-C")]
    assert child.row_numbers == [1, 2, 3] and any("_child_index" in n for n in child.notes)


def test_csv_with_one_huge_cell_keeps_all_rows(tmp_path):
    p = tmp_path / "downtime.csv"
    p.write_text("machine,reason\nM1," + "x" * 200_000 + "\nM2,jam\n", encoding="utf-8")
    (t,) = read_csv(p, "s")
    assert len(t.rows) == 2 and len(t.rows[0][1]) == 200_000 and t.rows[1] == ["M2", "jam"]
