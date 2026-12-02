"""Shared helpers for the end-to-end dataset tests (demo + held-out).

``build_dataset`` registers every file of ``data/<variant>/raw`` into an isolated data dir and
builds + publishes one warehouse version with the production pipeline and the default
post-build hooks (knowledge graph + document index), exactly as the API would.
"""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

import duckdb

from nexus.core.config import REPO_ROOT, Settings
from nexus.ingest.pipeline import BuildReport, build_warehouse
from nexus.storage.sources import SourceRegistry

DATA_ROOT = REPO_ROOT / "data"
#: the multilingual MiniLM model cached by the documents module (never downloaded by tests)
REPO_MODELS = REPO_ROOT / "var" / "models"


def local_model_available() -> bool:
    return any(REPO_MODELS.glob("models--Qdrant--paraphrase-multilingual-MiniLM-L12-v2*"))


def make_settings(data_dir: Path) -> Settings:
    """Isolated settings; dense retrieval only when the local model is already cached (no network)."""
    kw: dict[str, Any] = {"data_dir": data_dir, "models_dir": REPO_MODELS}
    kw["embedding_provider"] = "local" if local_model_available() else "none"
    s = Settings(**kw)
    for p in (s.data_dir, s.warehouse_dir, s.uploads_dir, s.index_dir):
        p.mkdir(parents=True, exist_ok=True)
    return s


def build_dataset(variant: str, data_dir: Path, *, hooks: dict[str, Any] | None = None,
                  table_ai: Any = None) -> tuple[Settings, BuildReport]:
    s = make_settings(data_dir)
    reg = SourceRegistry(Path(s.data_dir) / "sources.json")
    reg.register_directory(DATA_ROOT / variant / "raw", origin="demo" if variant == "demo" else "local")
    report = build_warehouse(settings=s, actor="e2e-test", hooks=hooks, table_ai=table_ai)
    return s, report


def load_issues(variant: str) -> list[dict[str, Any]]:
    d = json.loads((DATA_ROOT / variant / "ground_truth" / "data_issues.json").read_text(encoding="utf-8"))
    return d["issues"] if isinstance(d, dict) else d


def issue_checks(con: duckdb.DuckDBPyConnection, issues: list[dict[str, Any]]) -> dict[str, Any]:
    """Verify the generator's injected data issues are handled (generic per issue type)."""
    out: dict[str, Any] = {}
    tables = [r[0] for r in con.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'").fetchall()]
    for iss in issues:
        t = iss["issue_type"]
        if t == "exact_duplicate":
            ok = 0
            for r in iss["rows"]:
                hit = False
                for tb in tables:
                    n = con.execute(f'SELECT count(*) FROM main."{tb}" WHERE _source_file = ? AND _source_row = ? '
                                    "AND _is_duplicate", [r["file"].split("/")[-1], int(r["physical_row"])]).fetchone()[0]
                    hit = hit or n > 0
                ok += hit
            out["exact_duplicates_flagged"] = f"{ok}/{len(iss['rows'])}"
        elif t == "impossible_value":
            n = con.execute("SELECT count(*) FROM main.sensor_reading WHERE value >= 9999").fetchone()[0]
            out["sentinel_values_left"] = int(n)
        elif t == "footer_row":
            sid = con.execute("SELECT source_id FROM meta.sources WHERE file_name = ?", [iss["file"]]).fetchone()
            n = con.execute("SELECT count(*) FROM meta.quality_issues WHERE issue_type = 'summary_row' AND source_id = ? "
                            "AND sheet = ?", [sid[0] if sid else None, iss.get("sheet") or "-"]).fetchone()[0]
            out["footer_rows_excluded"] = int(n)
    return out


def document_checks(con: duckdb.DuckDBPyConnection, conventions: dict[str, Any]) -> dict[str, Any]:
    chunks = Counter(r[0] for r in con.execute("SELECT source_file FROM meta.document_chunks").fetchall())
    suspicious = {r[0] for r in con.execute(
        "SELECT DISTINCT source_file FROM meta.document_chunks WHERE suspicious").fetchall()}
    docs = conventions["documents"]
    return {
        "documents": len(docs),
        "documents_chunked": sum(1 for d in docs if chunks.get(d["file"].split("/")[-1], 0) > 0),
        "injection_docs": [d["file"] for d in docs if d.get("contains_prompt_injection")],
        "injection_docs_flagged": [d["file"] for d in docs if d.get("contains_prompt_injection")
                                   and d["file"].split("/")[-1] in suspicious],
        "clean_docs_flagged": sorted(f for f in suspicious
                                     if not any(d["file"].endswith(f) and d.get("contains_prompt_injection") for d in docs)),
    }


#: event / fact classes whose rows must each become a graph node (business key, else lineage id)
EVENT_CLASSES = {"DowntimeEvent": ("downtime_event", "downtime_id"), "Failure": ("failure", "failure_id"),
                 "MaintenanceWorkOrder": ("maintenance_work_order", "wo_id"),
                 "ProductionRun": ("production_run", "run_id"),
                 "QualityInspection": ("quality_inspection", "inspection_id"), "SalesOrder": ("sales_order", "order_id")}


def graph_event_coverage(con: duckdb.DuckDBPyConnection, graph: Any) -> dict[str, tuple[int, int]]:
    """class -> (graph nodes, distinct non-duplicate canonical events keyed by id else _record_id)."""
    nodes = Counter(a.get("cls") for _, a in graph.g.nodes(data=True) if not a.get("stub"))
    out: dict[str, tuple[int, int]] = {}
    for cls, (table, idc) in EVENT_CLASSES.items():
        try:
            n = con.execute(f"SELECT count(DISTINCT coalesce(NULLIF(trim(CAST({idc} AS VARCHAR)), ''), _record_id)) "
                            f"FROM main.{table} WHERE NOT coalesce(_is_duplicate, false)").fetchone()[0]
        except duckdb.Error:
            continue
        out[cls] = (int(nodes.get(cls, 0)), int(n))
    return out
