"""Tests for the BLIND variant and the generic layout hooks it introduced (stacked CSV record
types, unit row, CSV footer, two-row XLSX header, nested JSON root, MPa units).

These tests check the GENERATOR only (files + ground truth); they never look at backend results.
Run from backend/:  ../.venv/bin/python -m pytest -q ../data/generator/tests/test_blind_generator.py
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest

DATA_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(DATA_DIR))

from generator.generate import generate  # noqa: E402

VERIFY = DATA_DIR / "generator" / "verify_ground_truth.py"


@pytest.fixture(scope="module")
def blind(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("blind")
    generate("blind", out)
    return out


def _gt(root: Path, name: str) -> dict:
    return json.loads((root / "ground_truth" / name).read_text(encoding="utf-8"))


def _hashes(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


def test_blind_is_deterministic_and_matches_committed_copy(blind):
    committed = DATA_DIR / "blind"
    if not (committed / "raw").exists():
        pytest.skip("data/blind not generated")
    mine = _hashes(blind)
    theirs = {k: v for k, v in _hashes(committed).items() if k.startswith(("raw/", "ground_truth/", "README"))}
    assert mine == theirs


def test_blind_ground_truth_reproduces_from_raw_files(blind):
    r = subprocess.run([sys.executable, str(VERIFY), "--data", str(blind)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]
    summary = json.loads(r.stdout[: r.stdout.rindex("}") + 1])
    assert summary["ok"] >= 200 and summary.get("mismatch", 0) == 0


def test_blind_labeled_synthetic(blind):
    man = json.loads((blind / "raw" / "_SYNTHETIC_MANIFEST.json").read_text(encoding="utf-8"))
    assert man["synthetic"] is True and man["variant"] == "blind"
    assert "SYNTHETIC" in (blind / "README.md").read_text(encoding="utf-8")


def test_stacked_csv_locators_point_at_the_right_record_type(blind):
    conv = _gt(blind, "conventions.json")
    parts = [f for f in conv["files"] if f["file"] == "SAP_PM_Stoerungen_Auftraege.csv"]
    assert {p["dataset"] for p in parts} == {"downtime", "work_order"}
    lines = (blind / "raw" / "SAP_PM_Stoerungen_Auftraege.csv").read_text(encoding="utf-8").splitlines()
    issues = _gt(blind, "data_issues.json")["issues"]
    blanks = next(i for i in issues if i["issue_type"] == "missing_value" and i["file"].startswith("SAP_PM"))
    for r in blanks["rows"]:  # physical row = 1-based line number; work orders come after all stoppages
        assert lines[r["physical_row"] - 1].startswith("AUFTR;")
        assert r["key"] in lines[r["physical_row"] - 1]
    dups = next(i for i in issues if i["issue_type"] == "exact_duplicate")
    for r in dups["rows"]:
        assert lines[r["physical_row"] - 1] == lines[r["physical_row"] - 2]
        assert lines[r["physical_row"] - 1].startswith("STÖR;")


def test_unit_row_and_footer_in_csv(blind):
    conv = _gt(blind, "conventions.json")
    fs = next(f for f in conv["files"] if f["dataset"] == "inspection")
    assert fs["unit_row"] and fs["footer_rows"]
    lines = (blind / "raw" / fs["file"]).read_text(encoding="utf-8").splitlines()
    assert "adet" in lines[1] and lines[-1].startswith("TOPLAM;")
    n_data = len(lines) - 3
    assert f"{n_data} kayıt" in lines[-1]


def test_two_row_xlsx_header(blind):
    conv = _gt(blind, "conventions.json")
    fs = next(f for f in conv["files"] if f["dataset"] == "production_run")
    assert fs["header_row_index"] == len(fs["title_rows"]) + 1
    df = pd.read_excel(blind / "raw" / fs["file"], sheet_name=fs["sheet"], header=None, nrows=4)
    band = [v for v in df.iloc[fs["header_row_index"] - 1].tolist() if isinstance(v, str)]
    assert "Süre (dk)" in band and "Miktar (adet)" in band
    assert df.iloc[fs["header_row_index"]].tolist()[0] == fs["columns"]["run_id"]


def test_nested_json_root_pointer(blind):
    conv = _gt(blind, "conventions.json")
    fs = next(f for f in conv["files"] if f["dataset"] == "sales_order")
    doc = json.loads((blind / "raw" / fs["file"]).read_text(encoding="utf-8"))
    recs = doc["export"]["daten"]["kundenauftraege"]
    facts = _gt(blind, "facts.json")["facts"]
    ptrs = [e["json_pointer"] for f in facts for e in f["evidence"] if e.get("json_pointer")]
    assert ptrs and all(p.startswith("/export/daten/kundenauftraege/") for p in ptrs)
    i = int(ptrs[0].rsplit("/", 1)[1])
    assert recs[i]["belegNr"]


def test_mpa_units_flagged(blind):
    issues = _gt(blind, "data_issues.json")["issues"]
    unit = next(i for i in issues if i["issue_type"] == "unit_inconsistency")
    assert "MPa" in unit["detail"] and unit["sensors"]
    assert "MPa" in _gt(blind, "conventions.json")["rules"]["units"]


def test_older_variants_have_no_new_convention_keys(tmp_path):
    """The optional layout keys must stay out of conventions.json when unused (byte-identical regeneration)."""
    from generator.ground_truth import _fs_dict
    from generator.variants import get_variant

    for name in ("demo", "heldout"):
        for fs in get_variant(name).files:
            d = _fs_dict(fs)
            assert not {"header_groups", "unit_row", "const_columns"} & set(d)
