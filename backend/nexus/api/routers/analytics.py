"""Risk & predictive analytics runner and the what-if simulator.

``POST /api/analytics/{tool_name}`` runs one allow-listed, registered, read-only analytics /
investigation tool with validated parameters and returns its ``ToolResult``. ``kpi_calculate``
falls back to the KPI engine directly when the agent tool registry is not loaded.
"""
from __future__ import annotations

import logging
import time
from typing import Any

from fastapi import APIRouter, Body, Depends, Path
from pydantic import ValidationError

from nexus.core.tooling import registry, run_tool

from ..deps import ANALYTICS_TOOLS, SIMULATION_TOOL, AppState, get_state, to_jsonable
from ..errors import ApiError
from ..schemas import SimulateCompareRequest

router = APIRouter(tags=["analytics"])
log = logging.getLogger("nexus.api.analytics")


def run_registered(state: AppState, name: str, params: dict[str, Any]) -> dict[str, Any]:
    ctx = state.context()
    assert ctx is not None
    state.ensure_tools_loaded()
    spec = registry().get(name)
    if spec is None:
        if name == "kpi_calculate":
            from nexus.analytics.kpi import KpiParams, kpi_tool

            try:
                p = KpiParams.model_validate(params)
            except ValidationError as e:
                raise ApiError(422, "invalid_params", "invalid tool parameters", detail=_errs(e)) from e
            t0 = time.perf_counter()
            res = kpi_tool(ctx, p)
            res.elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
            return {"warehouse_version": ctx.version, **res.model_dump(mode="json")}
        raise ApiError(503, "tool_unavailable", f"tool {name!r} is not available in this build",
                       detail={"load_errors": state.tool_load_errors})
    try:
        spec.params.model_validate(params)
    except ValidationError as e:
        raise ApiError(422, "invalid_params", "invalid tool parameters", detail=_errs(e)) from e
    res = run_tool(ctx, name, params)
    return {"warehouse_version": ctx.version, **res.model_dump(mode="json")}


def _errs(e: ValidationError) -> list[dict[str, Any]]:
    return [{"loc": list(x.get("loc", [])), "msg": x.get("msg"), "type": x.get("type")} for x in e.errors()[:20]]


@router.post("/analytics/{tool_name}")
def run_analytics(tool_name: str = Path(pattern=r"^[a-z_]{1,64}$"),
                  params: dict[str, Any] = Body(default_factory=dict, description="tool parameters (JSON schema: GET /api/tools)"),
                  state: AppState = Depends(get_state)) -> dict[str, Any]:
    if tool_name not in ANALYTICS_TOOLS:
        raise ApiError(404, "unknown_tool", f"{tool_name!r} is not an analytics tool runnable through the API",
                       detail={"allowed": list(ANALYTICS_TOOLS)})
    return run_registered(state, tool_name, params)


@router.post("/simulate")
def simulate(params: dict[str, Any] = Body(default_factory=dict), state: AppState = Depends(get_state)) -> dict[str, Any]:
    """What-if scenario (``scenario_simulate``): deterministic, advisory, with stated assumptions."""
    return run_registered(state, SIMULATION_TOOL, params)


def _numeric_leaves(d: Any, prefix: str = "", depth: int = 0, out: dict[str, float] | None = None) -> dict[str, float]:
    out = {} if out is None else out
    if depth > 2 or len(out) > 60:
        return out
    if isinstance(d, dict):
        for k, v in d.items():
            key = f"{prefix}.{k}" if prefix else str(k)
            if isinstance(v, bool):
                continue
            if isinstance(v, (int, float)):
                out[key] = v
            elif isinstance(v, dict):
                _numeric_leaves(v, key, depth + 1, out)
    return out


@router.post("/simulate/compare")
def simulate_compare(req: SimulateCompareRequest, state: AppState = Depends(get_state)) -> dict[str, Any]:
    """Run up to 6 scenarios and line up their numeric outputs side by side (no numbers are derived here)."""
    results = []
    for i, sc in enumerate(req.scenarios):
        r = run_registered(state, SIMULATION_TOOL, sc.params)
        results.append({"label": sc.label or f"Scenario {i + 1}", "params": to_jsonable(sc.params), "result": r})
    leaves = [_numeric_leaves(r["result"].get("data")) for r in results]
    keys = list(dict.fromkeys(k for lv in leaves for k in lv))
    table = [{"metric": k, **{r["label"]: lv.get(k) for r, lv in zip(results, leaves)}} for k in keys]
    return {"scenarios": results, "comparison": {"columns": ["metric", *[r["label"] for r in results]], "rows": table,
                                                 "note": "numeric fields of each scenario's result data, unchanged"}}
