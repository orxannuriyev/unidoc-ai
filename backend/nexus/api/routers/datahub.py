"""Data Hub: sources, uploads, builds (background jobs), profiles, mappings, data quality,
entity review queue, relationships and paged canonical / raw tables with lineage."""
from __future__ import annotations

import hashlib
import json
import logging
import threading
from pathlib import Path as FsPath
from typing import Any

from fastapi import APIRouter, Depends, File, Form, Path, Query, UploadFile
from fastapi.responses import JSONResponse

from nexus.core.audit import audit_event
from nexus.storage.sources import get_registry, store_upload
from nexus.storage.uploads import UploadRejected

from ..deps import SAFE_ID, AppState, get_actor, get_state
from ..errors import ApiError, not_found
from ..jobs import Job
from ..schemas import AliasDecisionRequest, BuildRequest, DemoRequest, MappingOverrideRequest
from ..services import build_info, fetch_dicts, qi, table_columns, table_names, try_fetch

router = APIRouter(tags=["data-hub"])
log = logging.getLogger("nexus.api.datahub")
MAX_FILES_PER_UPLOAD = 20
_JSON_COLS = {"examples", "stats_json", "evidence", "notes"}


def _parse_json_cols(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    for r in rows:
        for k in _JSON_COLS & set(r):
            v = r[k]
            if isinstance(v, str) and v[:1] in "[{":
                try:
                    r[k] = json.loads(v)
                except ValueError:
                    pass
    return rows


def _public_source(rec: Any) -> dict[str, Any]:
    d = rec.model_dump()
    d.pop("path", None)  # server paths are never exposed
    return d


# ============================================================================ sources
@router.get("/sources")
def list_sources(state: AppState = Depends(get_state)) -> dict[str, Any]:
    """Registered sources merged with what the CURRENT warehouse version ingested from them."""
    reg = get_registry(state.settings)
    ctx = state.context(required=False)
    ingested: dict[str, dict[str, Any]] = {}
    tables: dict[str, dict[str, Any]] = {}
    issues: dict[str, int] = {}
    if ctx is not None:
        con = ctx.connect()
        try:
            ingested = {r["source_id"]: r for r in try_fetch(
                con, "SELECT source_id, file_name, kind, sha256, rows, sheets, synthetic FROM meta.sources")}
            tables = {r["source_id"]: r for r in try_fetch(con, """
                SELECT source_id, count(*) AS tables, count(canonical_table) AS mapped_tables,
                       round(sum(quality_score * rows) / nullif(sum(rows), 0), 1) AS quality_score
                FROM meta.source_tables GROUP BY source_id""")}
            issues = {r["source_id"]: r["n"] for r in try_fetch(
                con, "SELECT source_id, count(*) AS n FROM meta.quality_issues GROUP BY source_id")}
            chunks = {r["source_id"]: r["n"] for r in try_fetch(
                con, "SELECT source_id, count(*) AS n FROM meta.document_chunks GROUP BY source_id")}
        finally:
            con.close()
    else:
        chunks = {}
    out = []
    registered = reg.list()
    for rec in registered:
        d = _public_source(rec)
        ing = ingested.get(rec.source_id)
        d["warehouse"] = None if ing is None else {
            "rows": ing.get("rows"), "sheets": ing.get("sheets"),
            "tables": (tables.get(rec.source_id) or {}).get("tables"),
            "mapped_tables": (tables.get(rec.source_id) or {}).get("mapped_tables"),
            "quality_score": (tables.get(rec.source_id) or {}).get("quality_score"),
            "quality_issues": issues.get(rec.source_id, 0), "document_chunks": chunks.get(rec.source_id, 0),
            "same_file": ing.get("sha256") == rec.sha256}
        d["needs_rebuild"] = ing is None or ing.get("sha256") != rec.sha256
        out.append(d)
    reg_ids = {r.source_id for r in registered}
    removed = [{"source_id": k, "file_name": v.get("file_name")} for k, v in ingested.items() if k not in reg_ids]
    return {"sources": out, "warehouse_version": ctx.version if ctx else None,
            "removed_since_build": removed, "rebuild_suggested": bool(removed) or any(d["needs_rebuild"] for d in out)}


@router.post("/sources/upload", status_code=201)
def upload_sources(files: list[UploadFile] = File(..., description="one or more data files / documents"),
                   synthetic: bool = Form(False), state: AppState = Depends(get_state),
                   actor: str = Depends(get_actor)) -> Any:
    """Validate (extension allowlist, size, content sniffing, zip-bomb checks) and register uploads."""
    if len(files) > MAX_FILES_PER_UPLOAD:
        raise ApiError(400, "too_many_files", f"at most {MAX_FILES_PER_UPLOAD} files per request")
    results: list[dict[str, Any]] = []
    for f in files:
        name = f.filename or ""
        try:
            rec = store_upload(name, f.file, settings=state.settings, actor=actor, synthetic=synthetic)
            results.append({"file_name": name, "status": "accepted", "source": _public_source(rec)})
        except UploadRejected as e:
            audit_event("upload.rejected", actor=actor, target=name[:200], details={"reason": str(e)},
                        settings=state.settings)
            results.append({"file_name": name, "status": "rejected", "error": str(e)})
        finally:
            f.file.close()
    accepted = [r for r in results if r["status"] == "accepted"]
    if not accepted:
        if len(results) == 1:
            raise UploadRejected(results[0]["error"])
        raise ApiError(400, "upload_rejected", "no file was accepted", detail=results)
    return {"results": results, "accepted": len(accepted), "rejected": len(results) - len(accepted),
            "rebuild_required": True, "next": "POST /api/build to ingest the new sources"}


@router.post("/sources/{source_id}/{action}")
def exclude_source(source_id: str = Path(pattern=SAFE_ID.pattern), action: str = Path(pattern="^(exclude|include)$"),
                   reason: str | None = Query(None, max_length=200), state: AppState = Depends(get_state),
                   actor: str = Depends(get_actor)) -> dict[str, Any]:
    """Leave a file out of the industrial dataset (or bring it back) without deleting it; takes effect on rebuild."""
    rec = get_registry(state.settings).set_excluded(source_id, action == "exclude", reason)
    if rec is None:
        raise not_found("source", source_id)
    audit_event(f"source.{action}", actor=actor, target=source_id, details={"file_name": rec.file_name, "reason": reason},
                settings=state.settings)
    return {"source_id": source_id, "excluded": rec.excluded, "rebuild_required": True}


@router.delete("/sources/{source_id}")
def delete_source(source_id: str = Path(pattern=SAFE_ID.pattern), state: AppState = Depends(get_state),
                  actor: str = Depends(get_actor)) -> dict[str, Any]:
    """Unregister a source (uploaded files are deleted from the upload directory; demo/local files are kept)."""
    reg = get_registry(state.settings)
    rec = reg.get(source_id)
    if rec is None:
        raise not_found("source", source_id)
    ok = reg.unregister(source_id, delete_file=True, uploads_dir=state.settings.uploads_dir)
    audit_event("source.delete", actor=actor, target=source_id,
                details={"file_name": rec.file_name, "origin": rec.origin, "sha256": rec.sha256}, settings=state.settings)
    return {"deleted": ok, "source_id": source_id, "file_deleted": rec.origin == "upload", "rebuild_required": True}


@router.post("/sources/demo")
def register_demo(req: DemoRequest | None = None, state: AppState = Depends(get_state),
                  actor: str = Depends(get_actor)) -> dict[str, Any]:
    """Register the bundled (synthetic) demo dataset directory; optionally start a build."""
    d = state.settings.demo_data_dir
    if not d.is_dir():
        raise ApiError(404, "demo_data_missing", "the demo dataset directory is not available on this server")
    recs = get_registry(state.settings).register_directory(d, origin="demo", actor=actor)
    audit_event("source.register_demo", actor=actor, target="demo",
                details={"sources": [r.source_id for r in recs], "synthetic": sum(r.synthetic for r in recs)},
                settings=state.settings)
    out: dict[str, Any] = {"registered": [_public_source(r) for r in recs], "count": len(recs)}
    if req is not None and req.build:
        job, created = _start_build(state, actor, BuildRequest())
        out["job"] = job.model_dump()
        out["job_created"] = created
    else:
        out["rebuild_required"] = True
    return out


# ============================================================================ builds / jobs
def _build_summary(report: Any) -> dict[str, Any]:
    return {
        "version": report.version, "published": report.published, "built_at": report.built_at, "as_of": report.as_of,
        "duration_ms": report.duration_ms, "canonical_counts": report.canonical_counts,
        "pending_aliases": report.pending_aliases, "quality_issue_counts": report.quality_issue_counts,
        "relationships": report.relationships, "document_chunks": report.document_chunks, "hooks": report.hooks,
        "warnings": report.warnings[:50],
        "sources": [{"source_id": s.source_id, "file_name": s.file_name, "status": s.status, "error": s.error,
                     "tables": len(s.tables), "chunks": s.chunks, "warnings": s.warnings[:10]} for s in report.sources],
    }


def _warm_caches(state: AppState) -> None:
    """Best effort: precompute the default Command Center overview for the new version."""
    try:
        from .overview import cached_overview

        ctx = state.context(required=False)
        if ctx is not None:
            ov = cached_overview(state, ctx)
            # proactive cross-source findings of the new version (shown on Overview), computed once in the background
            from nexus.analytics.proactive import discover  # noqa: PLC0415

            state.cache.get_or_compute(("findings", ctx.version), lambda: discover(ctx, ov))
    except Exception as e:  # noqa: BLE001 - warming must never affect the build result
        log.info("overview warm-up skipped: %s", e)


def _start_build(state: AppState, actor: str, req: BuildRequest) -> tuple[Job, bool]:
    if not get_registry(state.settings).list():
        raise ApiError(409, "no_sources", "no sources are registered: upload files or register the demo dataset first")

    def run(job: Job) -> dict[str, Any]:
        from nexus.ingest.pipeline import build_warehouse

        table_ai = None
        llm = state.llm()
        if llm is not None and getattr(state.settings, "llm_schema_mapping", True):
            from nexus.ingest.llm_schema import make_table_ai  # noqa: PLC0415

            table_ai = make_table_ai(llm, FsPath(state.settings.data_dir) / "llm_schema_cache.json")
        report = build_warehouse(settings=state.settings, actor=actor, as_of=req.as_of,
                                 naive_timezone=req.naive_timezone, table_ai=table_ai)
        state.on_new_version()
        if report.published:
            threading.Thread(target=_warm_caches, args=(state,), name="nexus-warm", daemon=True).start()
        return _build_summary(report)

    job, created = state.jobs.submit("build", run, actor=actor, params=req.model_dump(exclude_none=True))
    if created:
        audit_event("build.requested", actor=actor, target=job.job_id, details=req.model_dump(exclude_none=True),
                    settings=state.settings)
    return job, created


@router.post("/build", status_code=202)
def start_build(req: BuildRequest | None = None, state: AppState = Depends(get_state),
                actor: str = Depends(get_actor)) -> Any:
    """Rebuild + publish a new warehouse version from all registered sources (background job)."""
    job, created = _start_build(state, actor, req or BuildRequest())
    if not created:
        raise ApiError(409, "build_in_progress", "a build is already queued or running", detail={"job_id": job.job_id})
    return JSONResponse(job.model_dump(), status_code=202, headers={"Location": f"/api/jobs/{job.job_id}"})


@router.get("/jobs")
def list_jobs(limit: int = Query(20, ge=1, le=200), state: AppState = Depends(get_state)) -> dict[str, Any]:
    return {"jobs": [j.model_dump() for j in state.jobs.list(limit)]}


@router.get("/jobs/{job_id}")
def get_job(job_id: str = Path(pattern=r"^job_[0-9a-f]{12}$"), state: AppState = Depends(get_state)) -> dict[str, Any]:
    job = state.jobs.get(job_id)
    if job is None:
        raise not_found("job", job_id)
    return job.model_dump()


# ============================================================================ profiles & mappings
@router.get("/sources/{source_id}/profile")
def source_profile(source_id: str = Path(pattern=SAFE_ID.pattern), state: AppState = Depends(get_state)) -> dict[str, Any]:
    """Per-sheet table mapping + DQ scores, column profiles and column mappings of one source."""
    rec = get_registry(state.settings).get(source_id)
    ctx = state.context(required=False)
    if ctx is None:
        if rec is None:
            raise not_found("source", source_id)
        return {"source": _public_source(rec), "ingested": False, "tables": [], "columns": [],
                "message": "not ingested yet: run a build"}
    con = ctx.connect()
    try:
        meta = try_fetch(con, "SELECT * FROM meta.sources WHERE source_id = ?", [source_id])
        if rec is None and not meta:
            raise not_found("source", source_id)
        tables = _parse_json_cols(try_fetch(con, "SELECT * FROM meta.source_tables WHERE source_id = ? "
                                                 "ORDER BY sheet", [source_id]))
        profiles = _parse_json_cols(try_fetch(con, 'SELECT * FROM meta.column_profiles WHERE source_id = ? '
                                                   'ORDER BY sheet', [source_id]))
        mappings = try_fetch(con, "SELECT * FROM meta.column_mappings WHERE source_id = ?", [source_id])
        issues = try_fetch(con, "SELECT sheet, issue_type, severity, count(*) AS n FROM meta.quality_issues "
                                "WHERE source_id = ? GROUP BY ALL ORDER BY n DESC", [source_id])
        chunks = try_fetch(con, "SELECT doc_id, doc_title, doc_type, count(*) AS chunks, max(page) AS pages, "
                                "bool_or(suspicious) AS suspicious FROM meta.document_chunks WHERE source_id = ? "
                                "GROUP BY ALL", [source_id])
    finally:
        con.close()
    mp = {(m["sheet"], m["source_column"]): m for m in mappings}
    for p in profiles:
        p["mapping"] = mp.get((p["sheet"], p["column"]))
    return {"source": _public_source(rec) if rec else None, "ingested": bool(meta), "warehouse_version": ctx.version,
            "meta": meta[0] if meta else None, "tables": tables, "columns": profiles, "issues_summary": issues,
            "documents": chunks}


@router.get("/mappings")
def list_mappings(source_id: str | None = Query(None, pattern=SAFE_ID.pattern),
                  status: str | None = Query(None, pattern=r"^(auto|confirmed|rejected|unmapped|pending)$"),
                  state: AppState = Depends(get_state)) -> dict[str, Any]:
    """Table and column mappings of the CURRENT version plus the stored human overrides."""
    from nexus.storage.overrides import get_override_store

    ov = get_override_store(state.settings).load()
    ctx = state.context(required=False)
    cols: list[dict[str, Any]] = []
    tabs: list[dict[str, Any]] = []
    if ctx is not None:
        con = ctx.connect()
        try:
            w, a = ["1=1"], []
            if source_id:
                w.append("source_id = ?"); a.append(source_id)
            if status:
                w.append("status = ?"); a.append(status)
            cols = try_fetch(con, f"SELECT * FROM meta.column_mappings WHERE {' AND '.join(w)} "
                                  "ORDER BY source_id, sheet, source_column", a)
            tabs = _parse_json_cols(try_fetch(
                con, "SELECT source_id, sheet, raw_table, canonical_table, table_score, mapping_status, layout, notes "
                     "FROM meta.source_tables" + (" WHERE source_id = ?" if source_id else "") + " ORDER BY 1, 2",
                [source_id] if source_id else []))
        finally:
            con.close()
    from nexus.ingest.canonical import load_schema

    schema = load_schema()
    return {"warehouse_version": ctx.version if ctx else None, "tables": tabs, "columns": cols,
            "overrides": {"column_mappings": [o.model_dump() for o in ov.column_mappings],
                          "table_mappings": [o.model_dump() for o in ov.table_mappings]},
            "canonical": {n: list(t.columns) for n, t in schema.tables.items()}}


@router.post("/mappings/override")
def override_mapping(req: MappingOverrideRequest, state: AppState = Depends(get_state),
                     actor: str = Depends(get_actor)) -> dict[str, Any]:
    """Record a human mapping decision (wins on every rebuild). A rebuild is needed to apply it."""
    from nexus.ingest.canonical import load_schema
    from nexus.storage.overrides import ColumnMappingOverride, TableMappingOverride, get_override_store

    schema = load_schema()
    if req.canonical_table is not None and req.canonical_table not in schema.tables:
        raise ApiError(422, "unknown_canonical_table", f"unknown canonical table {req.canonical_table!r}",
                       detail={"known": sorted(schema.tables)})
    if req.canonical_column is not None:
        t = schema.tables.get(req.canonical_table or "")
        if t is None or req.canonical_column not in t.columns:
            raise ApiError(422, "unknown_canonical_column",
                           f"{req.canonical_table}.{req.canonical_column} is not a canonical column")
    if get_registry(state.settings).get(req.source_id) is None:
        raise not_found("source", req.source_id)
    store = get_override_store(state.settings)
    if req.kind == "column":
        item: Any = ColumnMappingOverride(source_id=req.source_id, sheet=req.sheet, source_column=req.source_column or "",
                                          canonical_table=req.canonical_table if req.status == "confirmed" else None,
                                          canonical_column=req.canonical_column if req.status == "confirmed" else None,
                                          status=req.status, by=actor)
        store.update("column_mappings", item)
    else:
        item = TableMappingOverride(source_id=req.source_id, sheet=req.sheet,
                                    canonical_table=req.canonical_table if req.status == "confirmed" else None, by=actor)
        store.update("table_mappings", item)
    audit_event("mapping.override", actor=actor, target=f"{req.source_id}:{req.sheet}:{req.source_column or '*'}",
                details={**item.model_dump(), "note": req.note}, settings=state.settings)
    return {"override": item.model_dump(), "rebuild_required": True,
            "message": "decision stored; it is applied on the next build (POST /api/build)"}


# ============================================================================ data quality
@router.get("/quality")
def quality(source_id: str | None = Query(None, pattern=SAFE_ID.pattern),
            severity: str | None = Query(None, pattern=r"^(low|medium|high|critical)$"),
            issue_type: str | None = Query(None, max_length=64),
            limit: int = Query(200, ge=1, le=2000), offset: int = Query(0, ge=0),
            state: AppState = Depends(get_state)) -> dict[str, Any]:
    """Quality issues (paged) plus per-source and per-table DQ scores with the score formula."""
    ctx = state.context()
    assert ctx is not None
    con = ctx.connect()
    try:
        w, a = ["1=1"], []
        for col, val in (("source_id", source_id), ("severity", severity), ("issue_type", issue_type)):
            if val:
                w.append(f"{col} = ?"); a.append(val)
        where = " AND ".join(w)
        total = fetch_dicts(con, f"SELECT count(*) AS n FROM meta.quality_issues WHERE {where}", a)[0]["n"]
        issues = fetch_dicts(con, f'SELECT source_id, sheet, "row", "column", issue_type, detail, severity '
                                  f"FROM meta.quality_issues WHERE {where} ORDER BY CASE severity WHEN 'critical' THEN 0 "
                                  "WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END, source_id, sheet, \"row\" "
                                  "LIMIT ? OFFSET ?", [*a, limit, offset])
        by_type = fetch_dicts(con, f"SELECT issue_type, severity, count(*) AS n FROM meta.quality_issues WHERE {where} "
                                   "GROUP BY ALL ORDER BY n DESC", a)
        per_source = fetch_dicts(con, """
            SELECT s.source_id, s.file_name, s.kind, s.synthetic,
                   round(sum(t.quality_score * t.rows) / nullif(sum(t.rows), 0), 1) AS quality_score,
                   round(sum(t.completeness * t.rows) / nullif(sum(t.rows), 0), 4) AS completeness,
                   round(sum(t.validity * t.rows) / nullif(sum(t.rows), 0), 4) AS validity,
                   round(sum(t.uniqueness * t.rows) / nullif(sum(t.rows), 0), 4) AS uniqueness,
                   round(sum(t.consistency * t.rows) / nullif(sum(t.rows), 0), 4) AS consistency,
                   (SELECT count(*) FROM meta.quality_issues q WHERE q.source_id = s.source_id) AS issues
            FROM meta.sources s LEFT JOIN meta.source_tables t USING (source_id) GROUP BY ALL ORDER BY s.source_id""")
        per_table = fetch_dicts(con, "SELECT source_id, sheet, canonical_table, rows, completeness, validity, uniqueness, "
                                     "consistency, quality_score FROM meta.source_tables ORDER BY source_id, sheet")
        info = build_info(con)
    finally:
        con.close()
    return {"warehouse_version": ctx.version, "total": total, "offset": offset, "limit": limit, "issues": issues,
            "by_type": by_type, "sources": per_source, "tables": per_table,
            "score_formula": info.get("quality_formula"),
            "score_note": "per-source scores are row-weighted means of the per-table scores (0-100)"}


# ============================================================================ entity review
def _review_id(entity_type: str, alias: str) -> str:
    return hashlib.sha1(f"{entity_type}\x1f{alias}".encode("utf-8")).hexdigest()[:16]


def _pending_items(state: AppState) -> tuple[Any, list[dict[str, Any]]]:
    from nexus.ingest.entity_resolution import list_pending
    from nexus.storage.overrides import get_override_store

    ctx = state.context()
    assert ctx is not None
    con = ctx.connect()
    try:
        rows = list_pending(con, limit=5000)
    finally:
        con.close()
    decisions = get_override_store(state.settings).load().alias_decisions()
    items: dict[str, dict[str, Any]] = {}
    for r in rows:
        rid = _review_id(r["entity_type"], r["alias"])
        it = items.setdefault(rid, {"review_id": rid, "entity_type": r["entity_type"], "alias": r["alias"],
                                    "candidates": [], "decision": None})
        it["candidates"].append({"canonical_id": r["canonical_id"], "method": r["method"], "score": r["score"],
                                 "evidence": r["evidence"]})
        d = decisions.get((r["entity_type"], r["alias"]))
        if d:
            it["decision"] = [{"canonical_id": k, "status": v} for k, v in d.items()]
    return ctx, list(items.values())


@router.get("/entities/review")
def entity_review(entity_type: str | None = Query(None, max_length=64), include_decided: bool = Query(True),
                  state: AppState = Depends(get_state)) -> dict[str, Any]:
    """Ambiguous entity aliases waiting for a human (never auto-merged), grouped per alias with candidates."""
    ctx, items = _pending_items(state)
    if entity_type:
        items = [i for i in items if i["entity_type"] == entity_type]
    if not include_decided:
        items = [i for i in items if not i["decision"]]
    return {"warehouse_version": ctx.version, "items": items, "count": len(items),
            "undecided": sum(1 for i in items if not i["decision"])}


@router.post("/entities/review/{review_id}")
def decide_alias(req: AliasDecisionRequest, review_id: str = Path(pattern=r"^[0-9a-f]{16}$"),
                 state: AppState = Depends(get_state), actor: str = Depends(get_actor)) -> dict[str, Any]:
    """Confirm or reject an alias -> canonical id pair; stored as an override (audited), applied on rebuild."""
    from nexus.ingest.entity_resolution import confirm_alias, reject_alias

    ctx, items = _pending_items(state)
    item = next((i for i in items if i["review_id"] == review_id), None)
    if item is None:
        raise not_found("review item", review_id)
    try:
        if req.action == "confirm":
            con = ctx.connect()
            try:
                o = confirm_alias(item["entity_type"], item["alias"], req.canonical_id, actor=actor, con=con,
                                  settings=state.settings, note=req.note)
            finally:
                con.close()
        else:
            if req.canonical_id not in {c["canonical_id"] for c in item["candidates"]}:
                raise ApiError(422, "not_a_candidate", "reject one of the proposed candidates",
                               detail={"candidates": [c["canonical_id"] for c in item["candidates"]]})
            o = reject_alias(item["entity_type"], item["alias"], req.canonical_id, actor=actor,
                             settings=state.settings, note=req.note)
    except ValueError as e:
        raise ApiError(422, "invalid_decision", str(e)) from e
    return {"review_id": review_id, "decision": o.model_dump(), "rebuild_suggested": True,
            "message": "decision stored; rebuild (POST /api/build) to apply it to the warehouse and graph"}


# ============================================================================ relationships / tables
@router.get("/relationships")
def relationships(state: AppState = Depends(get_state)) -> dict[str, Any]:
    ctx = state.context()
    assert ctx is not None
    con = ctx.connect()
    try:
        rels = try_fetch(con, "SELECT * FROM meta.relationships ORDER BY from_table, from_column")
    finally:
        con.close()
    g = ctx.graph
    graph = None
    if g is not None:
        st = g.stats()
        graph = {"edges_by_rel": st.get("edges_by_rel"), "nodes_by_class": st.get("nodes_by_class"),
                 "derived_edges": st.get("derived_edges"), "unverified_edges": st.get("unverified_edges")}
    return {"warehouse_version": ctx.version, "relationships": rels, "graph": graph}


@router.get("/tables")
def list_tables(schema: str = Query("main", pattern=r"^(main|raw)$"), version: str | None = Query(None),
                state: AppState = Depends(get_state)) -> dict[str, Any]:
    """Canonical (``main``) or verbatim source (``raw``) tables with row counts and columns."""
    ctx = state.context(version)
    assert ctx is not None
    con = ctx.connect()
    try:
        out = []
        raw_map = {r["raw_table"].split(".", 1)[-1]: r for r in try_fetch(
            con, "SELECT raw_table, source_id, sheet, canonical_table FROM meta.source_tables")}
        for t in table_names(con, schema):
            cols = table_columns(con, schema, t)
            names = {c["name"] for c in cols}
            dup = "count(*) FILTER (WHERE _is_duplicate)" if "_is_duplicate" in names else "0"
            n, nd = con.execute(f"SELECT count(*), {dup} FROM {schema}.{qi(t)}").fetchone()
            item: dict[str, Any] = {"name": t, "schema": schema, "rows": int(n), "duplicates": int(nd or 0),
                                    "columns": cols}
            if schema == "raw" and t in raw_map:
                item.update({k: raw_map[t][k] for k in ("source_id", "sheet", "canonical_table")})
            out.append(item)
    finally:
        con.close()
    return {"warehouse_version": ctx.version, "schema": schema, "tables": out}


@router.get("/tables/{name}/rows")
def table_rows(name: str = Path(pattern=r"^[A-Za-z0-9_]{1,128}$"),
               schema: str = Query("main", pattern=r"^(main|raw)$"),
               offset: int = Query(0, ge=0, le=10_000_000), limit: int = Query(50, ge=1, le=500),
               record_id: str | None = Query(None, max_length=300),
               column: str | None = Query(None, max_length=128), value: str | None = Query(None, max_length=500),
               order_by: str | None = Query(None, max_length=128), desc: bool = Query(False),
               include_duplicates: bool = Query(True), version: str | None = Query(None),
               state: AppState = Depends(get_state)) -> dict[str, Any]:
    """Paged rows of one table. Canonical rows carry their lineage (_record_id, source file/sheet/row)."""
    ctx = state.context(version)
    assert ctx is not None
    con = ctx.connect()
    try:
        if name not in table_names(con, schema):
            raise not_found("table", f"{schema}.{name}")
        cols = table_columns(con, schema, name)
        names = [c["name"] for c in cols]
        w, a = ["1=1"], []
        if record_id is not None:
            if "_record_id" not in names:
                raise ApiError(400, "no_lineage", "this table has no _record_id column")
            w.append("_record_id = ?"); a.append(record_id)
        if column is not None:
            if column not in names:
                raise ApiError(400, "unknown_column", f"unknown column {column!r}", detail={"columns": names})
            if value is None:
                w.append(f"{qi(column)} IS NULL")
            else:
                w.append(f"CAST({qi(column)} AS VARCHAR) = ?"); a.append(value)
        if not include_duplicates and "_is_duplicate" in names:
            w.append("NOT coalesce(_is_duplicate, false)")
        if order_by is not None and order_by not in names:
            raise ApiError(400, "unknown_column", f"cannot order by unknown column {order_by!r}")
        default_order = [c for c in ("_source_id", "_source_sheet", "_source_row") if c in names] or names[:1]
        order = f"{qi(order_by)} {'DESC' if desc else 'ASC'}" if order_by else ", ".join(qi(c) for c in default_order)
        where = " AND ".join(w)
        total = con.execute(f"SELECT count(*) FROM {schema}.{qi(name)} WHERE {where}", a).fetchone()[0]
        rows = fetch_dicts(con, f"SELECT * FROM {schema}.{qi(name)} WHERE {where} ORDER BY {order} NULLS LAST "
                                "LIMIT ? OFFSET ?", [*a, limit, offset])
    finally:
        con.close()
    from nexus.core.rules import load_rules, redact_row  # noqa: PLC0415

    rules = load_rules()
    rows = [redact_row(r, name if schema == "main" else None, rules) for r in rows]   # personal data masked
    return {"warehouse_version": ctx.version, "table": name, "schema": schema, "columns": cols, "total": int(total),
            "offset": offset, "limit": limit, "rows": rows}
