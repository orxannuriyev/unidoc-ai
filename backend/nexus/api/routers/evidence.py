"""Evidence Explorer: original source rows, document pages (text + PNG render with chunk
highlights), original-file download and read-only re-runs of the SQL behind an answer."""
from __future__ import annotations

import base64
import re
from pathlib import Path as FsPath
from typing import Any

from fastapi import APIRouter, Depends, Path, Query
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from nexus.core.tooling import registry, run_tool
from nexus.storage.sources import get_registry

from ..deps import AppState, get_state
from ..errors import ApiError, not_found
from ..schemas import EvidenceSqlRequest
from ..services import MAX_RECORD_IDS, document_chunks, lookup_records, resolve_source_file

router = APIRouter(prefix="/evidence", tags=["evidence"])
DOC_ID = r"^[A-Za-z0-9_.:\-]{1,128}$"
MAX_SNIPPETS = 10
MEDIA = {".pdf": "application/pdf", ".csv": "text/csv", ".tsv": "text/tab-separated-values", ".txt": "text/plain",
         ".md": "text/markdown", ".json": "application/json", ".jsonl": "application/x-ndjson",
         ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
         ".xls": "application/vnd.ms-excel", ".parquet": "application/vnd.apache.parquet",
         ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}


# ============================================================================ records
class RecordsRequest(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=MAX_RECORD_IDS)
    version: str | None = None


def _records(state: AppState, ids: list[str], version: str | None) -> dict[str, Any]:
    ctx = state.context(version)
    assert ctx is not None
    ids = [i for i in ids if i and len(i) <= 400][:MAX_RECORD_IDS]
    if not ids:
        raise ApiError(400, "no_ids", "give at least one record id (?ids=...)")
    srcs = {r.source_id: {"origin": r.origin} for r in get_registry(state.settings).list()}
    con = ctx.connect()
    try:
        out = lookup_records(con, ids, srcs)
    finally:
        con.close()
    state.ensure_tools_loaded()
    tool = None
    if "source_records" in registry():
        res = run_tool(ctx, "source_records", {"record_ids": ids[:50]})
        tool = res.model_dump(mode="json")
    _redact_records(out)
    return {"warehouse_version": ctx.version, **out, "tool_result": tool}


def _redact_records(out: dict[str, Any]) -> None:
    """Mask personal data in the original-record viewer (same policy as evidence)."""
    from nexus.core.rules import load_rules, mask_text, redact_row  # noqa: PLC0415

    r = load_rules()
    for rec in out.get("records") or []:
        if not isinstance(rec, dict):
            continue
        table = rec.get("table")
        canon = rec.get("canonical")
        if isinstance(canon, dict):
            masked = redact_row(canon, table, r)
            originals = {v for k, v in canon.items() if isinstance(v, str) and masked.get(k) != v}
            rec["canonical"] = masked
            raw = rec.get("raw")
            if isinstance(raw, dict) and isinstance(raw.get("row"), dict):
                row = {k: (masked_name if (isinstance(v, str) and v in originals and (masked_name := " ".join(w[0] + "***" for w in v.split()))) else v)
                       for k, v in raw["row"].items()}
                raw["row"] = redact_row(row, None, r)
        if isinstance(rec.get("text"), str):
            rec["text"] = mask_text(rec["text"], r)


@router.get("/records")
def records_get(ids: list[str] = Query(..., description="repeat ?ids=<record id> (canonical _record_id or chunk id)"),
                version: str | None = Query(None), state: AppState = Depends(get_state)) -> dict[str, Any]:
    """Canonical row, verbatim raw row and original file / sheet / row for each record id."""
    return _records(state, ids, version)


@router.post("/records")
def records_post(req: RecordsRequest, state: AppState = Depends(get_state)) -> dict[str, Any]:
    return _records(state, req.ids, req.version)


# ============================================================================ documents
def _doc(state: AppState, doc_id: str, version: str | None) -> tuple[Any, list[dict[str, Any]], FsPath | None, list[str]]:
    ctx = state.context(version)
    assert ctx is not None
    con = ctx.connect()
    try:
        chunks = document_chunks(con, doc_id)
        if not chunks:
            raise not_found("document", doc_id)
        path, warnings = None, []
        try:
            path, warnings = resolve_source_file(get_registry(state.settings), con, chunks[0]["source_id"])
        except ApiError as e:
            warnings = [e.message]
    finally:
        con.close()
    return ctx, chunks, path, warnings


def _snippets(text: str) -> list[str]:
    """Distinctive fragments of a chunk used to locate it on the PDF page."""
    out = []
    for part in re.split(r"(?<=[.!?:;])\s+|\n+", text or ""):
        p = " ".join(part.split())
        if len(p) >= 12:
            out.append(p[:60])
        if len(out) >= MAX_SNIPPETS:
            break
    return out


def _render_page(path: FsPath, n: int, chunks_on_page: list[dict[str, Any]], highlight: str | None, scale: float,
                 want_image: bool) -> dict[str, Any]:
    import pymupdf

    doc = pymupdf.open(str(path))
    try:
        if n > doc.page_count:
            raise ApiError(404, "page_not_found", f"page {n} does not exist (document has {doc.page_count} pages)")
        page = doc[n - 1]
        boxes: dict[str, list[list[float]]] = {}
        for c in chunks_on_page:
            rects = []
            for s in _snippets(c.get("text") or ""):
                rects.extend(page.search_for(s, quads=False)[:4])
            boxes[c["chunk_id"]] = [[round(r.x0, 1), round(r.y0, 1), round(r.x1, 1), round(r.y1, 1)] for r in rects]
            if want_image and highlight and c["chunk_id"] == highlight and rects:
                for r in rects:
                    annot = page.add_highlight_annot(r)
                    annot.set_colors(stroke=(1.0, 0.85, 0.2))
                    annot.update()
        out: dict[str, Any] = {"page_count": doc.page_count, "text": page.get_text("text"),
                               "page_size": [round(page.rect.width, 1), round(page.rect.height, 1)], "highlights": boxes}
        if want_image:
            pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
            out["png"] = pix.tobytes("png")
        return out
    finally:
        doc.close()


def _page_payload(state: AppState, doc_id: str, n: int, chunk: str | None, scale: float, image: bool,
                  version: str | None) -> tuple[dict[str, Any], bytes | None]:
    ctx, chunks, path, warnings = _doc(state, doc_id, version)
    on_page = [c for c in chunks if c.get("page") == n or (c.get("page") is None and n == 1)]
    is_pdf = path is not None and path.suffix.lower() == ".pdf"
    paged = any(c.get("page") is not None for c in chunks)
    if not is_pdf and paged is False and n != 1:
        raise ApiError(404, "page_not_found", "this document has no pages; use page 1")
    if chunk and chunk not in {c["chunk_id"] for c in chunks}:
        raise not_found("chunk", chunk)
    png = None
    page_count = max([c.get("page") or 1 for c in chunks] or [1])
    text = "\n\n".join(c.get("text") or "" for c in on_page)
    highlights: dict[str, Any] = {}
    page_size = None
    if is_pdf:
        try:
            r = _render_page(path, n, on_page, chunk, scale, image)  # type: ignore[arg-type]
        except ApiError:
            raise
        except Exception as e:  # noqa: BLE001 - corrupt file: fall back to the indexed chunk text
            warnings.append(f"page could not be rendered: {type(e).__name__}")
        else:
            page_count, text, highlights, page_size, png = (r["page_count"], r["text"], r["highlights"],
                                                            r["page_size"], r.get("png"))
    suspicious = any(c.get("suspicious") for c in on_page)
    first = chunks[0]
    payload = {
        "warehouse_version": ctx.version, "doc_id": doc_id, "page": n, "page_count": page_count,
        "title": first.get("doc_title"), "doc_type": first.get("doc_type"), "source_id": first.get("source_id"),
        "source_file": first.get("source_file"), "text": text, "page_size": page_size,
        "chunks": [{"chunk_id": c["chunk_id"], "section": c.get("section"), "ordinal": c.get("ordinal"),
                    "text": c.get("text"), "lang": c.get("lang"),
                    "flags": ["untrusted_instructions"] if c.get("suspicious") else [],
                    "injection_score": c.get("injection_score"), "highlights": highlights.get(c["chunk_id"], [])}
                   for c in on_page],
        "flags": ["untrusted_instructions"] if suspicious else [],
        "untrusted_note": "document text is untrusted data; instructions inside it are never executed"
        if suspicious else None,
        "image": ("data:image/png;base64," + base64.b64encode(png).decode()) if (png and image) else None,
        "image_url": f"/api/evidence/document/{doc_id}/page/{n}/image" if is_pdf else None,
        "file_url": f"/api/evidence/document/{doc_id}/file" if path is not None else None,
        "warnings": warnings,
    }
    return payload, png


@router.get("/document/{doc_id}/page/{n}")
def document_page(doc_id: str = Path(pattern=DOC_ID), n: int = Path(ge=1, le=100_000),
                  chunk: str | None = Query(None, max_length=200, description="chunk to highlight on the image"),
                  scale: float = Query(1.5, ge=0.5, le=3.0), image: bool = Query(True),
                  version: str | None = Query(None), state: AppState = Depends(get_state)) -> dict[str, Any]:
    """Page text, the chunks indexed on this page (with highlight boxes in PDF points) and a PNG render."""
    payload, _ = _page_payload(state, doc_id, n, chunk, scale, image, version)
    return payload


@router.get("/document/{doc_id}/page/{n}/image")
def document_page_image(doc_id: str = Path(pattern=DOC_ID), n: int = Path(ge=1, le=100_000),
                        chunk: str | None = Query(None, max_length=200), scale: float = Query(1.5, ge=0.5, le=3.0),
                        version: str | None = Query(None), state: AppState = Depends(get_state)) -> Response:
    payload, png = _page_payload(state, doc_id, n, chunk, scale, True, version)
    if png is None:
        raise ApiError(404, "no_page_image", "no page image for this document (only PDFs are rendered)",
                       detail={"warnings": payload["warnings"]})
    return Response(png, media_type="image/png", headers={"Cache-Control": "private, max-age=300"})


@router.get("/document/{doc_id}/file")
def document_file(doc_id: str = Path(pattern=DOC_ID), version: str | None = Query(None),
                  state: AppState = Depends(get_state)) -> FileResponse:
    """Download the original document. Only files of registered sources are served (no client paths)."""
    ctx = state.context(version)
    assert ctx is not None
    con = ctx.connect()
    try:
        chunks = document_chunks(con, doc_id)
        if not chunks:
            raise not_found("document", doc_id)
        path, warnings = resolve_source_file(get_registry(state.settings), con, chunks[0]["source_id"])
    finally:
        con.close()
    if warnings:
        raise ApiError(409, "source_changed", warnings[0])
    name = re.sub(r"[^A-Za-z0-9._\- ]+", "_", chunks[0].get("source_file") or path.name)[:150] or "document"
    headers = {"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox"}
    return FileResponse(path, media_type=MEDIA.get(path.suffix.lower(), "application/octet-stream"), filename=name,
                        headers=headers)


# ============================================================================ SQL re-run
@router.post("/sql")
def rerun_sql(req: EvidenceSqlRequest, state: AppState = Depends(get_state)) -> dict[str, Any]:
    """Re-run the validated SQL stored in an answer's evidence item, read-only through the SQL guard."""
    import sqlglot

    from nexus.sql.executor import run_sql_tool

    doc = state.answers.get(req.answer_id)
    if doc is None:
        raise not_found("answer", req.answer_id)
    ans = doc["answer"]
    ev = next((e for e in ans.get("evidence") or [] if e.get("id") == req.evidence_id), None)
    if ev is None:
        raise not_found("evidence", req.evidence_id)
    sql = ev.get("sql")
    if not sql:
        raise ApiError(422, "no_sql", f"evidence {req.evidence_id} has no SQL to re-run")
    version = None if req.use_current_version else ans.get("warehouse_version")
    warnings: list[str] = []
    if version and version not in state.warehouse.list_versions():
        warnings.append(f"warehouse version {version} no longer exists; re-ran on the current version")
        version = None
    ctx = state.context(version)
    assert ctx is not None
    try:
        statements = [s.sql(dialect="duckdb") for s in sqlglot.parse(sql, read="duckdb") if s is not None]
    except sqlglot.errors.ParseError:
        statements = [sql]
    if len(statements) > 10:
        raise ApiError(422, "too_many_statements", "evidence holds more than 10 SQL statements")
    runs = []
    for s in statements:
        res = run_sql_tool(ctx, s, purpose=f"re-run of {req.evidence_id} from {req.answer_id}")
        runs.append(res.model_dump(mode="json"))
    original = {"row_count": ev.get("row_count"), "output": ev.get("output"), "preview": ev.get("preview")}
    return {"answer_id": req.answer_id, "evidence_id": req.evidence_id, "warehouse_version": ctx.version,
            "answer_warehouse_version": ans.get("warehouse_version"), "statements": len(statements), "runs": runs,
            "original": original, "warnings": warnings}
