"""Health, status, tool catalog, evaluation results and the audit log."""
from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, Query

from nexus.core.audit import get_audit_log
from nexus.core.config import REPO_ROOT
from nexus.core.tooling import registry

from ..deps import ANALYTICS_TOOLS, SIMULATION_TOOL, AppState, get_state
from ..services import build_info, try_fetch

router = APIRouter(tags=["system"])
EVAL_RESULTS_DIR = REPO_ROOT / "eval" / "results"
MAX_EVAL_FILE_BYTES = 5 * 1024 * 1024


@router.get("/health")
def health() -> dict[str, Any]:
    """Liveness: the process is up (does not touch the warehouse)."""
    from ..main import API_VERSION

    return {"status": "ok", "api_version": API_VERSION}


@router.get("/status")
def status(state: AppState = Depends(get_state)) -> dict[str, Any]:
    """Warehouse version, as-of, build info, row counts, LLM availability / mode and the synthetic flag."""
    ctx = state.context(required=False)
    out: dict[str, Any] = {
        "warehouse": {"version": None, "versions": state.warehouse.list_versions(), "ready": False},
        "llm": state.llm_status(),
        "jobs": {"active_build": (j.job_id if (j := state.jobs.active("build")) else None)},
        "data_dir": None,  # never expose server paths
    }
    if ctx is None:
        out["synthetic"] = False
        out["message"] = "no warehouse published yet: register sources (POST /api/sources/demo) and build (POST /api/build)"
        return out
    con = ctx.connect()
    try:
        info = build_info(con)
        synthetic_sources = [r["source_id"] for r in try_fetch(con, "SELECT source_id FROM meta.sources WHERE synthetic")]
        n_sources = try_fetch(con, "SELECT count(*) AS n FROM meta.sources")
        pending = try_fetch(con, "SELECT count(DISTINCT (entity_type, alias)) AS n FROM meta.entity_aliases "
                                 "WHERE status = 'pending'")
        issues = try_fetch(con, "SELECT count(*) AS n FROM meta.quality_issues")
        chunks = try_fetch(con, "SELECT count(*) AS n, count(DISTINCT doc_id) AS docs FROM meta.document_chunks")
    finally:
        con.close()
    g = ctx.graph
    out["warehouse"].update({
        "version": ctx.version, "ready": True, "as_of": info.get("as_of"), "as_of_source": info.get("as_of_source"),
        "built_at": info.get("built_at"), "built_by": info.get("built_by"), "counts": info.get("counts") or {},
        "hooks": info.get("hooks") or {}, "naive_timestamp_policy": info.get("naive_timestamp_policy"),
        "sources": n_sources[0]["n"] if n_sources else 0,
        "pending_aliases": pending[0]["n"] if pending else 0,
        "quality_issues": issues[0]["n"] if issues else 0,
        "documents": chunks[0]["docs"] if chunks else 0, "document_chunks": chunks[0]["n"] if chunks else 0,
    })
    out["graph"] = ({"loaded": True, "nodes": g.g.number_of_nodes(), "edges": g.g.number_of_edges()} if g is not None
                    else {"loaded": False, "error": ctx.load_errors.get("graph")})
    out["doc_index"] = {"loaded": ctx.doc_index is not None, "error": ctx.load_errors.get("doc_index")}
    out["synthetic"] = bool(synthetic_sources)
    out["synthetic_sources"] = synthetic_sources
    return out


@router.get("/tools")
def tools(state: AppState = Depends(get_state)) -> dict[str, Any]:
    """Catalog of registered agent tools with their JSON parameter schemas."""
    state.ensure_tools_loaded()
    reg = registry()
    items = []
    for name, spec in sorted(reg.items()):
        sch = spec.json_schema()
        items.append({**sch, "category": spec.category, "read_only": spec.read_only,
                      "api": ("analytics" if name in ANALYTICS_TOOLS else "simulate" if name == SIMULATION_TOOL else None)})
    if "kpi_calculate" not in reg:  # always runnable through the KPI engine
        from nexus.analytics.kpi import KpiParams

        items.append({"name": "kpi_calculate", "description": "Deterministic KPI engine (semantic layer metrics).",
                      "parameters": KpiParams.model_json_schema(), "category": "analytics", "read_only": True,
                      "api": "analytics", "fallback": True})
    return {"tools": items, "analytics_runnable": list(ANALYTICS_TOOLS),
            "unavailable": sorted(set(ANALYTICS_TOOLS) - set(reg) - {"kpi_calculate"}),
            "load_errors": state.tool_load_errors}


@router.get("/eval/results")
def eval_results(include_content: bool = Query(True)) -> dict[str, Any]:
    """Evaluation runs stored as ``eval/results/*.json`` (empty list when none exist yet)."""
    out: list[dict[str, Any]] = []
    d = EVAL_RESULTS_DIR
    if d.is_dir():
        for p in sorted(d.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True)[:100]:
            item: dict[str, Any] = {"name": p.name, "size_bytes": p.stat().st_size,
                                    "modified": p.stat().st_mtime}
            if include_content:
                if p.stat().st_size > MAX_EVAL_FILE_BYTES:
                    item["error"] = "file too large to inline"
                else:
                    try:
                        item["content"] = json.loads(p.read_text(encoding="utf-8"))
                    except (OSError, json.JSONDecodeError) as e:
                        item["error"] = f"unreadable: {type(e).__name__}"
            out.append(item)
    return {"results": out, "directory": "eval/results"}


@router.get("/audit")
def audit(limit: int = Query(100, ge=1, le=1000), action: str | None = Query(None, max_length=64),
          state: AppState = Depends(get_state)) -> dict[str, Any]:
    """Most recent audit-log entries (hash-chained JSONL) and the chain verification result."""
    log = get_audit_log(state.settings)
    ok, msg = log.verify()
    return {"entries": log.read(limit=limit, action=action), "chain_ok": ok, "chain_message": msg}
