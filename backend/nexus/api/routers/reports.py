"""Reporting Center: investigation / KPI / data-quality reports as PDF or Excel downloads."""
from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from pydantic import ValidationError

from nexus.core.audit import audit_event
from nexus.reports import MEDIA_TYPES, render_report
from nexus.reports.builder import data_quality_report, investigation_report, kpi_report, warehouse_info

from ..deps import AppState, get_actor, get_state
from ..errors import ApiError, not_found
from ..schemas import ReportRequest

router = APIRouter(tags=["reports"])


def build_doc(state: AppState, req: ReportRequest) -> Any:
    if req.kind == "investigation":
        doc = state.answers.get(req.answer_id or "")
        if doc is None:
            raise not_found("answer", req.answer_id)
        ans = doc["answer"]
        info: dict[str, Any] = {}
        v = ans.get("warehouse_version")
        if v and v in state.warehouse.list_versions():
            ctx = state.context(v)
            assert ctx is not None
            con = ctx.connect()
            try:
                info = warehouse_info(con)
            finally:
                con.close()
        return investigation_report(ans, answer_id=req.answer_id, synthetic=bool(info.get("synthetic")),
                                    as_of=str(info.get("as_of") or "") or None)
    ctx = state.context()
    assert ctx is not None
    if req.kind == "kpi":
        try:
            return kpi_report(ctx, req.params)
        except ValidationError as e:
            raise ApiError(422, "invalid_params", "invalid KPI report parameters",
                           detail=[{"loc": list(x["loc"]), "msg": x["msg"]} for x in e.errors()[:10]]) from e
    return data_quality_report(ctx, req.params)


@router.post("/reports")
def create_report(req: ReportRequest, state: AppState = Depends(get_state), actor: str = Depends(get_actor)) -> Response:
    """Generate and download a report (``Content-Disposition: attachment``)."""
    t0 = time.perf_counter()
    doc = build_doc(state, req)
    data = render_report(doc, req.format)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    fname = f"nexus-{req.kind}-{doc.warehouse_version or 'na'}-{stamp}.{req.format}"
    audit_event("report.generate", actor=actor, target=req.answer_id or req.kind, settings=state.settings,
                details={"kind": req.kind, "format": req.format, "bytes": len(data), "params": req.params,
                         "warehouse_version": doc.warehouse_version,
                         "duration_ms": round((time.perf_counter() - t0) * 1000, 1)})
    return Response(data, media_type=MEDIA_TYPES[req.format],
                    headers={"Content-Disposition": f'attachment; filename="{fname}"',
                             "X-Content-Type-Options": "nosniff"})
