"""Read-only helpers shared by the routers (DB access, record lookup, source files, overview).

All SQL here is fixed text with bound parameters; identifiers that come from requests
(table / column names) are only used after being matched against the catalog.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import duckdb

from nexus.sql.executor import to_jsonable as db_jsonable

from .errors import ApiError

log = logging.getLogger("nexus.api")

LINEAGE_COLS = ("_record_id", "_source_id", "_source_file", "_source_sheet", "_source_row", "_is_duplicate")
MAX_RECORD_IDS = 200


# ============================================================================ generic
def fetch_dicts(con: duckdb.DuckDBPyConnection, sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
    cur = con.execute(sql, params or [])
    cols = [d[0] for d in cur.description]
    return [{c: db_jsonable(v) for c, v in zip(cols, r)} for r in cur.fetchall()]


def try_fetch(con: duckdb.DuckDBPyConnection, sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
    """Like :func:`fetch_dicts` but returns ``[]`` when a (meta) table does not exist."""
    try:
        return fetch_dicts(con, sql, params)
    except duckdb.CatalogException:
        return []


def table_names(con: duckdb.DuckDBPyConnection, schema: str) -> list[str]:
    return [r[0] for r in con.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = ? ORDER BY table_name", [schema]).fetchall()]


def table_columns(con: duckdb.DuckDBPyConnection, schema: str, table: str) -> list[dict[str, str]]:
    return [{"name": r[0], "type": r[1]} for r in con.execute(
        "SELECT column_name, data_type FROM information_schema.columns WHERE table_schema = ? AND table_name = ? "
        "ORDER BY ordinal_position", [schema, table]).fetchall()]


def qi(name: str) -> str:
    """Quote an identifier that has already been validated against the catalog."""
    return '"' + name.replace('"', '""') + '"'


def build_info(con: duckdb.DuckDBPyConnection) -> dict[str, Any]:
    import json

    out: dict[str, Any] = {}
    for r in try_fetch(con, "SELECT key, value FROM meta.build_info"):
        v = r["value"]
        if isinstance(v, str) and v[:1] in "[{":
            try:
                v = json.loads(v)
            except ValueError:
                pass
        out[r["key"]] = v
    return out


def locator(row: dict[str, Any]) -> dict[str, Any]:
    return {"record_id": row.get("_record_id"), "source_id": row.get("_source_id"),
            "source_file": row.get("_source_file"), "sheet": row.get("_source_sheet"), "row": row.get("_source_row")}


# ============================================================================ records
def lookup_records(con: duckdb.DuckDBPyConnection, ids: list[str], sources: dict[str, Any] | None = None
                   ) -> dict[str, Any]:
    """Canonical row + verbatim raw source row + original locator for each ``_record_id``.

    Also resolves document chunk ids (``meta.document_chunks.chunk_id``) to their file/page.
    """
    ids = [i for i in dict.fromkeys(str(x).strip() for x in ids) if i][:MAX_RECORD_IDS]
    found: dict[str, dict[str, Any]] = {}
    if not ids:
        return {"records": [], "missing": []}
    for t in table_names(con, "main"):
        cols = {c["name"] for c in table_columns(con, "main", t)}
        if "_record_id" not in cols:
            continue
        for row in fetch_dicts(con, f"SELECT * FROM main.{qi(t)} WHERE _record_id IN (SELECT unnest(?))", [ids]):
            rid = row["_record_id"]
            if rid in found:
                continue
            canonical = {k: v for k, v in row.items() if k not in LINEAGE_COLS}
            found[rid] = {"record_id": rid, "kind": "record", "table": t, "canonical": canonical,
                          "is_duplicate": bool(row.get("_is_duplicate")), "locator": locator(row), "raw": None}
    # raw source rows (verbatim) via meta.source_tables
    raw_tables = {(r["source_id"], r["sheet"]): r["raw_table"] for r in try_fetch(
        con, "SELECT source_id, sheet, raw_table FROM meta.source_tables")}
    raw_names = set(table_names(con, "raw"))
    for rec in found.values():
        loc = rec["locator"]
        rt = raw_tables.get((loc["source_id"], loc["sheet"]))
        if not rt or loc.get("row") is None:
            continue
        name = rt.split(".", 1)[-1]
        if name not in raw_names:
            continue
        rows = fetch_dicts(con, f"SELECT * FROM raw.{qi(name)} WHERE _source_row = ? LIMIT 1", [loc["row"]])
        if rows:
            rec["raw"] = {"table": f"raw.{name}", "row": {k: v for k, v in rows[0].items() if k != "_source_row"}}
    # document chunks
    rest = [i for i in ids if i not in found]
    if rest:
        for r in try_fetch(con, "SELECT chunk_id, doc_id, source_id, source_file, page, section, doc_title, text, "
                                "suspicious FROM meta.document_chunks WHERE chunk_id IN (SELECT unnest(?))", [rest]):
            found[r["chunk_id"]] = {
                "record_id": r["chunk_id"], "kind": "document_chunk", "table": "meta.document_chunks",
                "canonical": {"doc_id": r["doc_id"], "doc_title": r["doc_title"], "section": r["section"],
                              "text": r["text"]},
                "flags": ["untrusted_instructions"] if r.get("suspicious") else [],
                "locator": {"record_id": r["chunk_id"], "source_id": r["source_id"], "source_file": r["source_file"],
                            "page": r["page"], "section": r["section"]}, "raw": None}
    src_meta = {r["source_id"]: r for r in try_fetch(
        con, "SELECT source_id, file_name, kind, sha256, synthetic FROM meta.sources")}
    for rec in found.values():
        sid = rec["locator"].get("source_id")
        m = src_meta.get(sid) or {}
        rec["source"] = {"source_id": sid, "file_name": m.get("file_name"), "kind": m.get("kind"),
                         "synthetic": m.get("synthetic"), "sha256": m.get("sha256"),
                         "origin": (sources or {}).get(sid, {}).get("origin") if sources else None}
    return {"records": [found[i] for i in ids if i in found], "missing": [i for i in ids if i not in found]}


# ============================================================================ source files
def resolve_source_file(registry: Any, con: duckdb.DuckDBPyConnection, source_id: str) -> tuple[Path, list[str]]:
    """Path of the original file of ``source_id`` (registry entries only: the registry is the allowlist).

    Raises 404 when the source is unknown / the file is gone; returns warnings when the file on
    disk no longer matches the sha256 ingested into this warehouse version.
    """
    rec = registry.get(source_id)
    if rec is None:
        raise ApiError(404, "source_not_registered", f"source {source_id!r} is not registered any more")
    p = Path(rec.path).resolve()
    if not p.is_file():
        raise ApiError(404, "source_file_missing", f"the original file of {source_id!r} is not available")
    if p.suffix.lower() != (rec.ext or p.suffix).lower():
        raise ApiError(400, "source_file_invalid", "registered path does not match the recorded file type")
    warnings: list[str] = []
    m = try_fetch(con, "SELECT sha256 FROM meta.sources WHERE source_id = ?", [source_id])
    if m and m[0].get("sha256") and m[0]["sha256"] != rec.sha256:
        warnings.append("the registered file changed after this warehouse version was built; "
                        "content may differ from the cited evidence")
    return p, warnings


def document_chunks(con: duckdb.DuckDBPyConnection, doc_id: str) -> list[dict[str, Any]]:
    return try_fetch(con, "SELECT chunk_id, doc_id, source_id, source_file, page, section, lang, text, doc_title, "
                          "doc_type, ordinal, kind, suspicious, injection_score FROM meta.document_chunks "
                          "WHERE doc_id = ? OR (source_id = ? AND NOT EXISTS (SELECT 1 FROM meta.document_chunks "
                          "WHERE doc_id = ?)) ORDER BY ordinal", [doc_id, doc_id, doc_id])  # evidence carries source_id
