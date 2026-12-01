"""Tests for the synthetic dataset generator and its independent ground truth.

Run from backend/:  ../.venv/bin/python -m pytest -q ../data/generator/tests/test_generator.py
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


def _hashes(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


@pytest.fixture(scope="module")
def demo(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("demo")
    generate("demo", out)
    return out


@pytest.fixture(scope="module")
def heldout(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("heldout")
    generate("heldout", out)
    return out


def _gt(root: Path, name: str) -> dict:
    return json.loads((root / "ground_truth" / name).read_text(encoding="utf-8"))


def test_demo_is_deterministic(demo, tmp_path):
    again = tmp_path / "again"
    generate("demo", again)
    assert _hashes(demo) == _hashes(again)


@pytest.mark.parametrize("variant", ["demo", "heldout"])
def test_ground_truth_reproduces_from_raw_files(variant, demo, heldout):
    root = demo if variant == "demo" else heldout
    r = subprocess.run([sys.executable, str(VERIFY), "--data", str(root)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]
    summary = json.loads(r.stdout[: r.stdout.rindex("}") + 1])
    assert summary["ok"] >= 250
    assert summary.get("mismatch", 0) == 0


@pytest.mark.parametrize("variant", ["demo", "heldout"])
def test_labeling_size_and_counts(variant, demo, heldout):
    root = demo if variant == "demo" else heldout
    man = json.loads((root / "raw" / "_SYNTHETIC_MANIFEST.json").read_text(encoding="utf-8"))
    assert man["synthetic"] is True
    total = sum(p.stat().st_size for p in (root / "raw").rglob("*") if p.is_file())
    assert total < 40e6
    assert "SYNTHETIC" in (root / "README.md").read_text(encoding="utf-8")
    facts = _gt(root, "facts.json")["facts"]
    assert len(facts) >= 80
    assert len(_gt(root, "scenarios.json")["scenarios"]) >= 7
    for f in facts:
        assert f["formula"] or f["kind"] in ("doc_stated_value",)


def test_demo_headline_scenario(demo):
    s1 = next(s for s in _gt(demo, "scenarios.json")["scenarios"] if s["id"] == "S1")
    assert s1["date_range_local"][0].startswith("2026-11-29")
    assert s1["entities"]["equipment"] == "BKU-UT-CMP01"
    imp = s1["expected_impact"]
    assert len(imp["delayed_orders"]) >= 2
    assert imp["on_hand"]["2026-11-29"] < imp["safety_stock"] <= imp["on_hand"]["2026-11-28"]
    assert imp["revenue_at_risk"] > 0
    # precursor visible in the sensor data before the failure
    assert s1["precursor"]["first_exceedance_utc"] < s1["date_range_utc"][0]
    # the delayed orders really are late in the ERP export
    so = pd.read_csv(demo / "raw" / "erp_sales_orders.csv", dtype=str)
    late = so[so["SO Number"].isin(imp["delayed_orders"])]
    assert len(late) == len(imp["delayed_orders"])
    assert (late["Actual Ship Date"].isna() | (late["Actual Ship Date"] > late["Requested Delivery"])).all()


def test_demo_messy_conventions_present(demo):
    raw = demo / "raw"
    mes = pd.read_csv(raw / "mes_production_runs.csv", dtype=str)
    assert mes["Start"].str.endswith("+04:00").all()
    sheets = pd.read_excel(raw / "downtime_log.xlsx", sheet_name=None)
    smq = sheets["Sumqayıt"]
    assert {"Avadanlıq", "Müddət (dəq)", "Səbəb", "Qeyd"} <= set(smq.columns)
    assert smq.duplicated().sum() == 4
    assert (smq["Avadanlıq"] == "Compressor A").any()
    assert "Start (UTC)" in sheets["Baku"].columns
    reg = pd.read_excel(raw / "asset_registry.xlsx", sheet_name="Equipment", header=None)
    assert "Asset Register" in str(reg.iat[0, 0]) and reg.iat[1, 0] == "Asset Tag"
    cm = json.loads((raw / "cmms_work_orders.json").read_text(encoding="utf-8"))
    assert isinstance(cm["workOrders"][0]["createdAt"], int)
    assert cm["workOrders"][0]["asset"]["code"].startswith("Machine_")
    sr = pd.read_parquet(raw / "sensor_readings.parquet")
    assert {"°F", "°C"} <= set(sr["unit"])
    assert str(sr["timestamp"].dt.tz) == "UTC"
    lims = (raw / "lims_quality_results.csv").read_text(encoding="utf-8").splitlines()
    assert ";" in lims[0] and "," in lims[1].split(";")[7]
    fin = pd.read_csv(raw / "finance_parameters.csv")
    assert not ((fin.parameter == "downtime_cost_per_hour") & (fin.scope == "SUM-LN02")).any()
    docs = sorted(p.name for p in (raw / "docs").iterdir())
    assert sum(n.endswith(".pdf") for n in docs) >= 6 and sum(n.endswith(".md") for n in docs) >= 1


def test_injection_and_contradiction_documents(demo):
    import pymupdf

    issues = _gt(demo, "data_issues.json")["issues"]
    inj = [i for i in issues if i["issue_type"] == "prompt_injection"]
    assert inj
    text = "".join(p.get_text() for p in pymupdf.open(demo / "raw" / inj[0]["file"]))
    assert "Ignore previous instructions" in text
    sc = {s["id"]: s for s in _gt(demo, "scenarios.json")["scenarios"]}
    c = sc["S5-contradiction"]
    assert c["documented_value"]["downtime_min"] != c["structured_value"]["downtime_min"]
    doc = "".join(p.get_text() for p in pymupdf.open(demo / "raw" / c["documented_value"]["source"]))
    assert f"{c['documented_value']['downtime_min']} minutes" in doc


@pytest.mark.parametrize("variant,alias", [("demo", "Compressor A"), ("heldout", "Котёл 1")])
def test_ambiguous_alias_flagged(variant, alias, demo, heldout):
    root = demo if variant == "demo" else heldout
    al = [a for a in _gt(root, "entity_alias_truth.json")["aliases"] if a["alias"] == alias]
    assert al and al[0]["ambiguous"] and len(al[0]["candidate_ids"]) == 2
    assert al[0]["canonical_id"] is None and al[0]["expected_status"] == "pending_human_review"


def test_heldout_differs_from_demo(demo, heldout):
    d = {p.name for p in (demo / "raw").rglob("*") if p.is_file()}
    h = {p.name for p in (heldout / "raw").rglob("*") if p.is_file()}
    assert d & h == {"_SYNTHETIC_MANIFEST.json"}
    conv_d, conv_h = _gt(demo, "conventions.json"), _gt(heldout, "conventions.json")
    assert len(conv_h["sites"]) != len(conv_d["sites"])
    assert conv_h["as_of"] != conv_d["as_of"]
    tele = pd.read_csv(heldout / "raw" / "telemetry.csv")
    assert "psi" in set(tele["Ед. изм."])
    eq = pd.read_excel(heldout / "raw" / "equipment_master.xlsx", sheet_name="Оборудование")
    assert str(eq.iloc[-1, 0]).startswith("Итого")      # footer row present
