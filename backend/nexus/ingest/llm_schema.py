"""AI-assisted table + column mapping for sources the deterministic mapper does not recognise.

Unseen files (other languages, SAP field codes, camelCase abbreviations) often score below the table threshold
because table scoring needs header evidence. For such tables only, one call to a cheap model proposes a canonical
table and column pairs from the headers, inferred types and a few example values. The proposal is evidence, never
the decision on its own:

* every proposed pair is checked against the column profile (timestamps must parse as timestamps, measures must be
  numeric, booleans must be two-valued, ...) and dropped otherwise;
* the table is applied automatically only when the model is confident AND enough pairs (including a key or time
  column of that table) survived the checks; otherwise it is stored as a ``needs_review`` proposal and stays
  raw-only until a person confirms it (see ``pipeline._held_for_review``);
* results are cached per table fingerprint, so rebuilds cost nothing and stay deterministic.
"""
from __future__ import annotations

import hashlib
import json
import logging
import threading
from pathlib import Path
from typing import Any, Callable

from nexus.ingest.schema_mapping import AUTO, TABLE_AUTO, ColumnMapping, TableMapping

log = logging.getLogger(__name__)
_LOCK = threading.Lock()

TableAI = Callable[[Any, dict[str, Any], Any, TableMapping], "TableMapping | None"]


def _compatible(ctype: str, prof: Any) -> bool:
    t = getattr(prof, "inferred_type", "")
    if t == "empty":
        return False
    if ctype in ("ts", "timestamp", "datetime"):
        return t in ("ts", "date") or getattr(prof, "ts_rate", 0) >= 0.8
    if ctype == "date":
        return t in ("date", "ts") or getattr(prof, "ts_rate", 0) >= 0.8
    if ctype in ("float", "int", "number", "decimal"):
        return t in ("int", "float") or getattr(prof, "numeric_rate", 0) >= 0.8
    if ctype == "bool":
        return t == "bool" or (t in ("category", "int", "text") and getattr(prof, "distinct", 99) <= 3)
    return True   # id / text / category accept any non-empty column


def _catalog(schema: Any) -> list[dict[str, Any]]:
    out = []
    for t in schema.tables.values():
        out.append({"table": t.name, "description": t.description[:160], "key": list(t.primary_key),
                    "time": t.time_column,
                    "columns": [f"{c.name}:{c.type}" + (f"->{c.references[0]}" if c.references else "")
                                for c in t.columns.values()]})
    return out


def make_table_ai(llm: Any, cache_path: Path | str | None = None, *, model_role: str = "fast") -> TableAI:
    cache_file = Path(cache_path) if cache_path else None
    cache: dict[str, Any] = {}
    if cache_file and cache_file.is_file():
        try:
            cache = json.loads(cache_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            cache = {}

    def _save() -> None:
        if cache_file is None:
            return
        try:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = cache_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
            tmp.replace(cache_file)
        except OSError:
            pass

    def ask(table: Any, profiles: dict[str, Any], schema: Any) -> dict[str, Any] | None:
        cols = [{"name": c, "type": getattr(profiles.get(c), "inferred_type", "?"),
                 "examples": [str(x)[:40] for x in (getattr(profiles.get(c), "examples", None) or [])[:4]]}
                for c in table.columns if c in profiles]
        catalog = _catalog(schema)
        key = hashlib.sha256(json.dumps([table.source_file, table.sheet, cols, catalog], ensure_ascii=False,
                                        sort_keys=True).encode()).hexdigest()[:24]
        with _LOCK:
            if key in cache:
                return cache[key]
        from nexus.agent.llm.base import Message  # noqa: PLC0415

        schema_json = {
            "type": "object", "additionalProperties": False,
            "required": ["canonical_table", "confidence", "reason", "columns"],
            "properties": {
                "canonical_table": {"type": ["string", "null"]},
                "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
                "reason": {"type": "string"},
                "columns": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                                                       "required": ["source_column", "canonical_column"],
                                                       "properties": {"source_column": {"type": "string"},
                                                                      "canonical_column": {"type": "string"}}}},
            },
        }
        prompt = (
            "You map one table from an industrial source file (any language: German, Turkish, Russian, Azerbaijani, "
            "SAP field codes, camelCase) onto a canonical manufacturing data model.\n"
            "Pick the ONE canonical table this source table holds, or null if none fits. Then map source columns to "
            "columns of that table only. Use the example values, not just the header text. Never invent table or "
            "column names; leave a column out if unsure. confidence=high only if the table choice is unambiguous.\n\n"
            f"Source: file={table.source_file!r} sheet={table.sheet!r} rows={len(table.rows)}\n"
            f"Columns: {json.dumps(cols, ensure_ascii=False)}\n\n"
            f"Canonical model: {json.dumps(catalog, ensure_ascii=False)}")
        try:
            resp = llm.complete([Message(role="user", content=prompt)], response_schema=schema_json, role=model_role,
                                max_output_tokens=1200)
            out = resp.parsed or {}
            out["_usage"] = {"model": getattr(resp, "model", ""), "cost_usd": getattr(resp, "cost_usd", None)}
        except Exception as e:  # noqa: BLE001 — optional evidence; never break ingestion
            log.info("table AI mapping failed for %s/%s: %s", table.source_id, table.sheet, e)
            return None
        with _LOCK:
            cache[key] = out
            _save()
        return out

    def apply(table: Any, profiles: dict[str, Any], schema: Any, det: TableMapping,
              peer_values: set[str] | None = None) -> TableMapping | None:
        prop = ask(table, profiles, schema)
        if not prop or not prop.get("canonical_table") or prop["canonical_table"] not in schema.tables:
            return None
        t = schema.tables[prop["canonical_table"]]
        pairs: list[ColumnMapping] = []
        taken: set[str] = set()
        dropped = 0
        for p in prop.get("columns") or []:
            src, col = p.get("source_column"), p.get("canonical_column")
            if src not in table.columns or col not in t.columns or col in taken or src in {m.source_column for m in pairs}:
                dropped += 1
                continue
            if not _compatible(t.columns[col].type, profiles.get(src)):
                dropped += 1   # the data contradicts the proposal
                continue
            pairs.append(ColumnMapping(src, col, 0.0, "llm+profile", "needs_review"))
            taken.add(col)
        alias_cols: list[str] = []
        _fix_key_choice(table, profiles, t, pairs, peer_values or set(), alias_cols)
        taken = {m.canonical_column for m in pairs if m.canonical_column}
        anchors = set(t.primary_key) | ({t.time_column} if t.time_column else set())
        non_empty = [c for c in table.columns if getattr(profiles.get(c), "inferred_type", "empty") != "empty"]
        enough = len(pairs) >= max(2, int(0.4 * len(non_empty))) and bool(anchors & taken)
        auto = prop.get("confidence") == "high" and enough
        score = (TABLE_AUTO + 0.08) if auto else min(TABLE_AUTO - 0.02, max(det.score, 0.5))
        for m in pairs:
            m.status = "auto" if auto else "needs_review"
            m.score = AUTO if auto else AUTO - 0.05
        mapped = {m.source_column for m in pairs}
        tm = TableMapping(table.source_id, table.sheet, t.name, round(score, 4), "auto" if auto else "needs_review", "llm+profile",
                          alternatives=det.alternatives,
                          explanation=(f"AI proposal ({prop.get('confidence')} confidence: {str(prop.get('reason'))[:160]}); "
                                       f"{len(pairs)} column pairs passed the data checks, {dropped} rejected; "
                                       + ("applied: confident and validated" if auto else "held for review")))
        tm.columns = pairs + [ColumnMapping(c, None, 0.0, "none", "unmapped") for c in table.columns if c not in mapped]
        tm.alias_columns = alias_cols
        return tm

    return apply


def _column_values(table: Any, col: str) -> set[str]:
    i = table.columns.index(col)
    return {str(r[i]).strip() for r in table.rows if i < len(r) and r[i] not in (None, "")}


def _fix_key_choice(table: Any, profiles: dict[str, Any], t: Any, pairs: list[ColumnMapping], peer: set[str],
                    extra_alias: list[str] | None = None) -> None:
    """A master table often carries several identifiers (e.g. an ERP number and a functional location). The one
    that OTHER files use to refer to its rows is the key; the other becomes an alias. Decided from value overlap,
    not from the proposal."""
    if extra_alias is None:
        extra_alias = []
    if len(t.primary_key) != 1 or not peer:
        return
    pk = t.primary_key[0]
    cur = next((m for m in pairs if m.canonical_column == pk), None)
    cands = [c for c in table.columns
             if getattr(profiles.get(c), "inferred_type", "") in ("id", "text", "int", "category")
             and getattr(profiles.get(c), "distinct", 0) >= 0.9 * max(1, getattr(profiles.get(c), "non_null", 1))]
    if not cands:
        return

    def overlap(c: str) -> float:
        v = _column_values(table, c)
        return len(v & peer) / len(v) if v else 0.0

    best = max(cands, key=overlap)
    cur_ov = overlap(cur.source_column) if cur else 0.0
    # only fill a MISSING key from overlap; an existing key choice is kept (swapping proved less accurate)
    if cur is None and overlap(best) >= 0.3:
        old = cur.source_column if cur else None
        for m in list(pairs):
            if m.source_column == best:
                pairs.remove(m)
        if cur is not None:
            cur.source_column = best
        else:
            pairs.append(ColumnMapping(best, pk, 0.0, "llm+profile", "needs_review"))
        if old and "aliases" in t.columns and not any(m.canonical_column == "aliases" for m in pairs):
            pairs.append(ColumnMapping(old, "aliases", 0.0, "llm+profile", "needs_review"))
    # a second identifier that other files also use is kept as an alias, so references by either id resolve
    key = next((m.source_column for m in pairs if m.canonical_column == pk), None)
    if "aliases" in t.columns:
        mapped = {m.source_column for m in pairs}
        others = [c for c in cands if c != key and c not in mapped and overlap(c) >= 0.3]
        extra_alias.extend(others[:2])
