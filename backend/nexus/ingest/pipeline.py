"""Build (and publish) a warehouse version from all registered sources.

``build_warehouse(sources)`` is deterministic and idempotent for the same inputs and
human decisions: it re-reads every source, writes

* ``raw.<source_slug>__<sheet_slug>`` — verbatim rows as text + ``_source_row``;
* ``main.<canonical_table>`` — ALL tables of ``canonical_schema.yaml`` (empty when nothing
  maps to them) with exact column names/types, ``<ref>_raw`` columns keeping original
  reference values, and lineage ``_record_id, _source_id, _source_file, _source_sheet,
  _source_row, _is_duplicate``;
* ``meta.*`` — sources, source_tables, column_profiles, column_mappings, entity_aliases,
  quality_issues, relationships, document_chunks, document_mentions, build_info;

then runs post-build hooks (knowledge graph, document index) against the staged DB and
atomically publishes the version.

Row numbering (``_source_row``): the **physical 1-based row** in the original file/sheet —
the Excel row number shown by Excel, the text line on which a CSV record starts, the
1-based record ordinal of a JSON array / Parquet file, the line number of a JSONL record.
``_record_id = "<source_id>:<sheet or '-'>:<row>"`` (``#<column>`` suffix for rows unpivoted
from wide sensor tables, ``#sensor:<measure>`` for sensors derived from them).
"""
from __future__ import annotations

import json
import os
import re
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

import duckdb
import numpy as np
import pandas as pd
from pydantic import BaseModel, Field

from nexus.storage.overrides import OverrideStore, Overrides
from nexus.storage.sources import SourceRecord, SourceRegistry
from nexus.storage.warehouse import READONLY_CONFIG, WarehouseManager

from .canonical import RAW_SUFFIX, CanonicalSchema, CanonicalTable, DeriveRule, load_schema
from .entity_resolution import AliasRecord, EntityResolver, Resolution
from .normalize import (
    UNIT_DIMENSION,
    canonical_unit,
    can_convert,
    convert,
    detect_decimal_comma,
    detect_measure,
    format_id,
    format_text,
    is_missing,
    normalize_category,
    parse_bool,
    parse_number,
    parse_timestamps,
    parse_tz,
    strip_unit_tokens,
    target_unit_for_column,
    timezone_from_header,
    tz_name,
)
from .profiling import ColumnProfile, profile_table
from .quality import (
    QUALITY_FORMULA,
    SENTINEL_MAGNITUDES,
    IssueCollector,
    QualityIssue,
    check_canonical_frame,
    exact_duplicate_rows,
    missing_value_issues,
    null_sentinels,
    quality_score,
)
from .readers import SourceTable, read_source
from .relationships import discover_relationships
from .schema_mapping import (
    REVIEW,
    ColumnMapping,
    EmbedFn,
    LLMMapper,
    TableMapping,
    header_key,
    is_synthetic_column,
    known_id_keys,
    map_projection,
    map_table,
)
from .text import norm_key, quote_ident, slugify

#: canonical unit per physical dimension (sensor values are stored in these)
DIMENSION_CANONICAL = {"temperature": "degC", "velocity": "mm/s", "pressure": "bar", "current": "A",
                       "rotation": "rpm", "flow": "m3/h", "ratio": "%"}
_UNIT_COLUMN_KEYS = {"unit", "units", "uom", "vahid", "olcu_vahidi", "unit_of_measure", "eng_unit", "engineering_unit"}


# =============================================================================
# report models
# =============================================================================
class TableSummary(BaseModel):
    sheet: str
    raw_table: str
    rows: int
    header_row: int | None = None
    canonical_table: str | None = None
    table_score: float = 0.0
    mapping_status: str = "unmapped"
    layout: str = "long"
    alternatives: list[tuple[str, float]] = Field(default_factory=list)
    mapped_columns: dict[str, str] = Field(default_factory=dict)       # source column -> canonical column
    needs_review: list[str] = Field(default_factory=list)
    unmapped_columns: list[str] = Field(default_factory=list)
    canonical_rows: int = 0
    duplicates: int = 0
    quality: dict[str, float] = Field(default_factory=dict)
    issues_by_type: dict[str, int] = Field(default_factory=dict)
    entities: dict[str, dict[str, int]] = Field(default_factory=dict)  # column -> {auto, pending, ...}
    notes: list[str] = Field(default_factory=list)


class SourceSummary(BaseModel):
    source_id: str
    file_name: str
    kind: str
    synthetic: bool
    sha256: str
    status: str = "ok"                    # ok | error
    error: str | None = None
    tables: list[TableSummary] = Field(default_factory=list)
    chunks: int = 0
    warnings: list[str] = Field(default_factory=list)


class BuildReport(BaseModel):
    version: str | None = None
    published: bool = False
    built_at: str
    as_of: str
    duration_ms: float = 0.0
    timings_ms: dict[str, float] = Field(default_factory=dict)
    sources: list[SourceSummary] = Field(default_factory=list)
    canonical_counts: dict[str, int] = Field(default_factory=dict)
    entity_summary: dict[str, dict[str, int]] = Field(default_factory=dict)
    pending_aliases: int = 0
    quality_issue_counts: dict[str, int] = Field(default_factory=dict)
    relationships: int = 0
    document_chunks: int = 0
    hooks: dict[str, dict[str, Any]] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    quality_formula: str = QUALITY_FORMULA


# =============================================================================
# hooks
# =============================================================================
@dataclass
class HookContext:
    version: str
    staging_dir: Path
    db_path: Path
    chunks: list[Any]
    mentions: list[dict[str, Any]]
    schema: CanonicalSchema
    settings: Any

    def connect_readonly(self) -> duckdb.DuckDBPyConnection:
        return duckdb.connect(str(self.db_path), read_only=True, config=dict(READONLY_CONFIG))


BuildHook = Callable[[HookContext], "dict[str, Any] | None"]


class HookUnavailable(RuntimeError):
    """Raised by a hook whose implementing module is not available (reported as 'skipped')."""



def _held_for_review(tm: Any) -> bool:
    """Table mappings too uncertain to load without a person's confirmation."""
    from nexus.ingest.schema_mapping import TABLE_AUTO  # noqa: PLC0415

    return tm.status == "needs_review" and tm.score < TABLE_AUTO

def _graph_hook(h: HookContext) -> dict[str, Any]:
    try:
        from nexus.graph.builder import build_graph
    except ImportError as e:
        raise HookUnavailable(str(e)) from e
    con = h.connect_readonly()
    try:
        g = build_graph(con, h.mentions, warehouse_version=h.version)
    finally:
        con.close()
    g.save(h.staging_dir)
    stats = g.stats() if hasattr(g, "stats") else {}
    return {"nodes": stats.get("nodes"), "edges": stats.get("edges")}


def _doc_index_hook(h: HookContext) -> dict[str, Any]:
    try:
        from nexus.documents.index import build_index
    except ImportError as e:
        raise HookUnavailable(str(e)) from e
    out_dir = h.staging_dir / "doc_index"
    out_dir.mkdir(parents=True, exist_ok=True)
    # attach linked entities ('Class:id', same ids as the graph) so searches can filter by entity
    by_chunk: dict[str, list[str]] = defaultdict(list)
    for m in h.mentions:
        t = h.schema.tables.get(m["entity_type"])
        node = f"{t.ontology_class if t else m['entity_type']}:{m['entity_id']}"
        if node not in by_chunk[m["chunk_id"]]:
            by_chunk[m["chunk_id"]].append(node)
    chunks = [c.model_copy(update={"mentions": by_chunk.get(c.chunk_id, [])}) if hasattr(c, "model_copy") else c
              for c in h.chunks]
    res = build_index(chunks, out_dir, settings=h.settings)
    return {"chunks": len(chunks), "chunks_with_entities": len(by_chunk), "dense": bool(getattr(res, "has_dense", False))}


_HOOKS: dict[str, BuildHook] = {"graph": _graph_hook, "doc_index": _doc_index_hook}


def register_build_hook(name: str, fn: BuildHook | None) -> None:
    """Add/replace (or with ``None`` remove) a post-build hook. Hooks run in registration order."""
    if fn is None:
        _HOOKS.pop(name, None)
    else:
        _HOOKS[name] = fn


def build_hooks() -> dict[str, BuildHook]:
    return dict(_HOOKS)


# =============================================================================
# internal state
# =============================================================================
@dataclass
class _TableState:
    src: SourceRecord
    table: SourceTable
    raw_table: str
    profiles: dict[str, ColumnProfile]
    mapping: TableMapping | None = None
    summary: TableSummary | None = None
    dup_rows: dict[int, int] = field(default_factory=dict)
    frame: pd.DataFrame | None = None
    ref_stats: dict[str, Counter] = field(default_factory=dict)
    missing_cells: int = 0
    cells: int = 0
    checked_cells: int = 0
    invalid_cells: int = 0
    key_dups: int = 0
    #: column mappings of ``derive_from`` projections: (derived table, mapping)
    extra_mappings: list[tuple[str, ColumnMapping]] = field(default_factory=list)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _sheet_key(sheet: str) -> str:
    return sheet if sheet else "-"


def record_id(source_id: str, sheet: str, row: int, suffix: str = "") -> str:
    return f"{source_id}:{_sheet_key(sheet)}:{row}{suffix}"


# =============================================================================
# normalization of one mapped table into a canonical frame
# =============================================================================
class _Normalizer:
    def __init__(self, schema: CanonicalSchema, overrides: Overrides, issues: IssueCollector, default_tz: Any):
        self.schema = schema
        self.overrides = overrides
        self.issues = issues
        self.default_tz = default_tz
        self.sensor_source_unit: dict[str, str] = {}      # sensor id -> unit of its readings in sources
        self.sensor_measure: dict[str, str] = {}

    def tz_for(self, source_id: str) -> Any:
        o = self.overrides.timezone_override(source_id)
        return parse_tz(o) if o else self.default_tz

    def _issue(self, st: _TableState, row: int | None, col: str | None, itype: str, detail: str, sev: str = "low") -> None:
        self.issues.add(QualityIssue(st.src.source_id, _sheet_key(st.table.sheet), row, col, itype, detail, sev))

    def _unit_column(self, st: _TableState) -> int | None:
        for i, c in enumerate(st.table.columns):
            if norm_key(c) in _UNIT_COLUMN_KEYS:
                return i
        return None

    def build(self, st: _TableState) -> pd.DataFrame:
        tm = st.mapping
        assert tm is not None and tm.canonical_table
        t = self.schema.tables[tm.canonical_table]
        if tm.layout == "wide_sensor":
            return self._build_wide(st, t)
        tbl = st.table
        keep = [k for k, n in enumerate(tbl.row_numbers) if n not in tbl.summary_rows]
        for n in sorted(tbl.summary_rows):
            self._issue(st, n, None, "summary_row", "total/summary row excluded from canonical data", "info")
        rows = [tbl.rows[k] for k in keep]
        nums = [tbl.row_numbers[k] for k in keep]
        col_idx = {c: i for i, c in enumerate(tbl.columns)}
        mapped = tm.mapped()
        out: dict[str, list[Any]] = {}
        tz = self.tz_for(st.src.source_id)
        parsed_ts: dict[str, list[Any]] = {}
        # timestamps first (duration-unit detection uses them)
        for cname, m in mapped.items():
            c = t.columns[cname]
            if c.type not in ("ts", "date"):
                continue
            vals = [r[col_idx[m.source_column]] for r in rows]
            numeric_src = st.profiles[m.source_column].inferred_type in ("int", "float")
            col_tz = timezone_from_header(m.source_column) or tz     # a timezone stated in the header wins
            res = parse_timestamps(vals, naive_tz=(col_tz if c.type == "ts" else timezone.utc),
                                   allow_excel_serial=(tbl.fmt in ("xlsx", "xls") and numeric_src))
            for i in res.failures:
                self._issue(st, nums[i], m.source_column, "unparseable_value",
                            f"cannot parse {format_text(vals[i])!r} as {c.type} for {cname}", "medium")
            st.invalid_cells += len(res.failures)
            st.checked_cells += res.n_values
            if c.type == "date":
                res.tz_assumed = None   # calendar dates carry no time zone
            vs = res.values if c.type == "ts" else [d.date() if d is not None else None for d in res.values]
            out[cname] = vs
            parsed_ts[cname] = res.values
            note = "; ".join(res.notes())
            if note:
                st.summary.notes.append(f"{m.source_column} -> {cname}: {note}")  # type: ignore[union-attr]
        unit_col = self._unit_column(st)
        for cname, m in mapped.items():
            c = t.columns[cname]
            if c.type in ("ts", "date"):
                continue
            vals = [r[col_idx[m.source_column]] for r in rows]
            if c.type in ("float", "int"):
                out[cname] = self._numbers(st, t, cname, m, vals, nums, rows, unit_col, parsed_ts, out)
            elif c.type == "bool":
                bs = [parse_bool(v) for v in vals]
                for i, (v, b) in enumerate(zip(vals, bs)):
                    if b is None and not is_missing(v):
                        self._issue(st, nums[i], m.source_column, "unparseable_value", f"not a boolean: {format_text(v)!r}")
                        st.invalid_cells += 1
                st.checked_cells += sum(1 for v in vals if not is_missing(v))
                out[cname] = bs
            elif c.type == "category":
                res_c = []
                for i, v in enumerate(vals):
                    nv, ok = normalize_category(v, c.allowed)
                    if not ok:
                        self._issue(st, nums[i], m.source_column, "unrecognized_category",
                                    f"{format_text(v)!r} is not one of {list(c.allowed)} (kept as is)")
                        st.invalid_cells += 1
                    res_c.append(nv)
                if c.allowed:
                    st.checked_cells += sum(1 for v in vals if not is_missing(v))
                out[cname] = res_c
            elif c.type == "id":
                out[cname] = [format_id(v) for v in vals]
            else:
                out[cname] = [format_text(v) for v in vals]
        # evidence-only columns (never written to canonical tables): alias lists, names next to codes
        for hidden, src in _evidence_columns(st, t, mapped, self.schema).items():
            out[hidden] = [format_text(r[col_idx[src]]) for r in rows]
            role = ("alias list" if hidden == "__aliases" else
                    "location context for " + hidden[7:] if hidden.startswith("__ctx__") else
                    "name evidence for " + hidden[8:])
            st.summary.notes.append(f"{src}: used as {role} for entity resolution (kept in raw)")  # type: ignore[union-attr]
        # sensor unit bookkeeping: canonical sensor rows store the canonical unit of their measure
        if t.name == "sensor":
            self._sensor_units(st, out, mapped, nums)
        df = pd.DataFrame({k: pd.Series(v, dtype=object) for k, v in out.items()}) if out else pd.DataFrame(index=range(len(rows)))
        if df.empty and len(rows):
            df = pd.DataFrame(index=range(len(rows)))
        sid = st.src.source_id
        sheet = _sheet_key(tbl.sheet)
        df["_record_id"] = [record_id(sid, sheet, n) for n in nums]
        df["_source_id"] = sid
        df["_source_file"] = st.src.file_name
        df["_source_sheet"] = sheet
        df["_source_row"] = nums
        df["_is_duplicate"] = [n in st.dup_rows for n in nums]
        # completeness over mapped columns
        st.cells = len(rows) * max(len(mapped), 1)
        st.missing_cells = sum(int(pd.isna(df[c]).sum()) for c in mapped if c in df) if mapped else 0
        if unit_col is not None and t.name == "sensor_reading":
            df["__row_unit"] = [canonical_unit(r[unit_col]) for r in rows]
        return df

    def _numbers(self, st: _TableState, t: CanonicalTable, cname: str, m: Any, vals: list[Any], nums: list[int],
                 rows: list[list[Any]], unit_col: int | None, parsed_ts: dict[str, list[Any]],
                 out: dict[str, list[Any]]) -> list[Any]:
        c = t.columns[cname]
        dec = detect_decimal_comma(vals)
        xs: list[float | None] = []
        for i, v in enumerate(vals):
            x = parse_number(v, decimal_comma=dec)
            if x is None and not is_missing(v):
                self._issue(st, nums[i], m.source_column, "unparseable_value",
                            f"cannot parse {format_text(v)!r} as a number for {cname}", "medium")
                st.invalid_cells += 1
            xs.append(x)
        st.checked_cells += sum(1 for v in vals if not is_missing(v))
        if any(x is not None and abs(x) in SENTINEL_MAGNITUDES for x in xs):
            out[f"__pre__{cname}"] = list(xs)          # sentinel detection must see pre-conversion values
        ov_unit = self.overrides.unit_override(st.src.source_id, _sheet_key(st.table.sheet), m.source_column)
        src_unit = canonical_unit(ov_unit or m.unit) if (ov_unit or m.unit) else None
        target = target_unit_for_column(cname, c.unit)
        # value evidence for durations without a unit: compare with end - start
        if target == "min" and src_unit is None and "start_ts" in parsed_ts and "end_ts" in parsed_ts:
            src_unit = self._duration_unit_from_interval(st, cname, xs, parsed_ts["start_ts"], parsed_ts["end_ts"])
        if t.name in ("sensor", "sensor_reading") and cname in ("value", "normal_min", "normal_max"):
            return xs  # converted later, per sensor / per row
        if target and src_unit and src_unit != target:
            if can_convert(src_unit, target):
                xs = [convert(x, src_unit, target) if x is not None else None for x in xs]
                st.summary.notes.append(f"{m.source_column}: converted {src_unit} -> {target}")  # type: ignore[union-attr]
            else:
                self._issue(st, None, m.source_column, "unit_unknown",
                            f"unit {src_unit} cannot be converted to {target}; values set to NULL (kept in raw)", "medium")
                xs = [None] * len(xs)
        if c.type == "int":
            res: list[Any] = []
            for i, x in enumerate(xs):
                if x is None:
                    res.append(None)
                elif abs(x - round(x)) < 1e-9:
                    res.append(int(round(x)))
                else:
                    self._issue(st, nums[i], m.source_column, "unparseable_value", f"{x:g} is not an integer for {cname}")
                    st.invalid_cells += 1
                    res.append(None)
            return res
        return xs

    def _duration_unit_from_interval(self, st: _TableState, cname: str, xs: list[float | None],
                                     starts: list[Any], ends: list[Any]) -> str | None:
        ratios = []
        for x, a, b in zip(xs, starts, ends):
            if x is None or a is None or b is None or x <= 0:
                continue
            span = (b - a).total_seconds() / 60.0
            if span > 0:
                ratios.append(x / span)
        if len(ratios) < 3:
            return None
        r = float(np.median(ratios))
        for unit, expect in (("min", 1.0), ("h", 1 / 60), ("s", 60.0)):
            if 0.85 * expect <= r <= 1.15 * expect:
                if unit != "min":
                    st.summary.notes.append(  # type: ignore[union-attr]
                        f"{cname}: unit detected as {unit} from end-start intervals (median ratio {r:.3g})")
                return unit
        return None

    def _sensor_units(self, st: _TableState, out: dict[str, list[Any]], mapped: dict[str, Any], nums: list[int]) -> None:
        ids = out.get("sensor_id") or [None] * len(nums)
        units = out.get("unit") or [None] * len(nums)
        measures = out.get("measure") or [None] * len(nums)
        new_units: list[Any] = []
        for i in range(len(nums)):
            raw_u = units[i]
            u = canonical_unit(raw_u) if raw_u else None
            meas = measures[i] or (detect_measure(str(ids[i])) if ids[i] else None)
            dim_target = DIMENSION_CANONICAL.get(UNIT_DIMENSION.get(u or "", ""), None)
            if u and dim_target and u != dim_target and can_convert(u, dim_target):
                for col in ("normal_min", "normal_max"):
                    if col in out and out[col][i] is not None:
                        out[col][i] = convert(out[col][i], u, dim_target)
                new_units.append(dim_target)
            else:
                new_units.append(u or raw_u)
            if ids[i]:
                if u:
                    self.sensor_source_unit[str(ids[i])] = u
                if meas:
                    self.sensor_measure[str(ids[i])] = str(meas)
        if "unit" in out:
            out["unit"] = new_units

    # ------------------------------------------------------------------ wide sensor tables
    def _build_wide(self, st: _TableState, t: CanonicalTable) -> pd.DataFrame:
        tm = st.mapping
        wide = tm.wide  # type: ignore[union-attr]
        tbl = st.table
        col_idx = {c: i for i, c in enumerate(tbl.columns)}
        keep = [k for k, n in enumerate(tbl.row_numbers) if n not in tbl.summary_rows]
        rows = [tbl.rows[k] for k in keep]
        nums = [tbl.row_numbers[k] for k in keep]
        tz = self.tz_for(st.src.source_id)
        ts_vals = [r[col_idx[wide["ts"]]] for r in rows]
        res = parse_timestamps(ts_vals, naive_tz=timezone_from_header(wide["ts"]) or tz)
        for i in res.failures:
            self._issue(st, nums[i], wide["ts"], "unparseable_value", f"cannot parse {format_text(ts_vals[i])!r} as ts", "medium")
        st.invalid_cells += len(res.failures)
        if res.notes():
            st.summary.notes.append(f"{wide['ts']} -> ts: " + "; ".join(res.notes()))  # type: ignore[union-attr]
        ent = [format_id(r[col_idx[wide["entity"]]]) for r in rows] if wide.get("entity") else [None] * len(rows)
        frames = []
        sid, sheet = st.src.source_id, _sheet_key(tbl.sheet)
        total_cells = 0
        missing = 0
        for meas in wide["measures"]:
            col = meas["column"]
            mkey = strip_unit_tokens(header_key(col)) or slugify(col)
            vals = [r[col_idx[col]] for r in rows]
            dec = detect_decimal_comma(vals)
            xs = [parse_number(v, decimal_comma=dec) for v in vals]
            for i, (v, x) in enumerate(zip(vals, xs)):
                if x is None and not is_missing(v):
                    self._issue(st, nums[i], col, "unparseable_value", f"cannot parse {format_text(v)!r} as a number", "medium")
                    st.invalid_cells += 1
            pre = list(xs)
            u = canonical_unit(self.overrides.unit_override(sid, sheet, col) or meas.get("unit") or "") or None
            target = DIMENSION_CANONICAL.get(UNIT_DIMENSION.get(u or "", ""), None)
            if u and target and u != target and can_convert(u, target):
                xs = [convert(x, u, target) if x is not None else None for x in xs]
                st.summary.notes.append(f"{col}: converted {u} -> {target}")  # type: ignore[union-attr]
            total_cells += len(xs)
            missing += sum(1 for x in xs if x is None)
            frames.append(pd.DataFrame({
                "ts": pd.Series(res.values, dtype=object),
                "value": pd.Series(xs, dtype=object),
                "__pre__value": pd.Series(pre, dtype=object),
                "__entity": pd.Series(ent, dtype=object),
                "__measure_key": mkey,
                "__measure": meas["measure"],
                "__unit": target or u,
                "_record_id": [record_id(sid, sheet, n, f"#{slugify(col)}") for n in nums],
                "_source_id": sid, "_source_file": st.src.file_name, "_source_sheet": sheet,
                "_source_row": nums,
                "_is_duplicate": [n in st.dup_rows for n in nums],
            }))
        st.cells, st.missing_cells = total_cells, missing
        st.checked_cells += total_cells
        return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


#: header words (EN / AZ / transliterated RU) of evidence columns that have no canonical home
_ALIAS_WORDS = frozenset({"alias", "aliases", "aka", "alt", "alternative", "alternativ", "other", "legacy", "former",
                          "synonym", "synonyms", "known", "diger", "kohne",
                          "sinonim", "sinonimy", "drugie", "alternativnye", "psevdonim", "psevdonimy", "prochie",
                          "starye", "staryy", "byvshiy"})
_NAME_WORDS = frozenset({"name", "ad", "adi", "description", "desc", "label", "title", "tesvir", "text",
                         "naimenovanie", "nazvanie", "opisanie", "imya"})
#: header words of a free-text location column ("Baku / Baku Utilities") usable as row context
_LOCATION_WORDS = frozenset({"location", "loc", "area", "place", "plant", "site", "factory", "line", "yer", "mekan",
                             "sahe", "zavod", "xett", "position", "functional_location", "fl",
                             "ploshchadka", "liniya", "tsekh", "mesto", "raspolozhenie", "uchastok"})
#: entity types a location text may name (resolved only on exact id / alias / name matches)
_LOCATION_ENTITY_TYPES = ("line", "site")


def _evidence_columns(st: "_TableState", t: CanonicalTable, mapped: dict[str, Any],
                      schema: CanonicalSchema) -> dict[str, str]:
    """Unmapped source columns that carry entity-resolution evidence.

    * ``__aliases`` — an alias-list column of an entity master (e.g. "Other Codes") when the
      canonical table has no ``aliases`` column or it is not mapped;
    * ``__name__<ref column>`` — a name column next to a reference code (``asset.name`` next to
      ``asset.code``, ``Machine Name`` next to ``Machine``), used only as fallback evidence.
    """
    from .schema_mapping import _table_tokens, is_synthetic_column

    tm = st.mapping
    assert tm is not None
    free = [m.source_column for m in tm.columns
            if m.canonical_column is None and m.status != "rejected" and not is_synthetic_column(m.source_column)
            and st.profiles[m.source_column].non_null > 0]
    out: dict[str, str] = {}
    if t.single_pk and "aliases" not in mapped:
        for c in free:
            toks = set(header_key(c).split("_"))
            if toks & _ALIAS_WORDS and st.profiles[c].inferred_type in ("text", "id", "category"):
                out["__aliases"] = c
                break
    for col in t.reference_columns():
        m = mapped.get(col.name)
        if m is None or col.ref_table not in schema.tables:
            continue
        ent_tokens = set(_table_tokens(schema.tables[col.ref_table])) | {col.ref_table}
        prefix = m.source_column.rsplit(".", 1)[0] + "." if "." in m.source_column else None
        for c in free:
            if c in out.values():
                continue
            toks = set(header_key(c).split("_"))
            if toks & _NAME_WORDS and ((prefix and c.startswith(prefix)) or toks & ent_tokens):
                out[f"__name__{col.name}"] = c
                break
        # a location text next to the code ("asset.location") gives line/site context for the row
        for c in free:
            if c in out.values():
                continue
            toks = set(header_key(c).split("_"))
            if toks & _LOCATION_WORDS and prefix and c.startswith(prefix) \
                    and st.profiles[c].inferred_type in ("text", "id", "category"):
                out[f"__ctx__{col.name}"] = c
                break
    return out


def _location_context(resolver: EntityResolver, text: Any, cache: dict[Any, dict[str, str]]) -> dict[str, str]:
    """Line / site ids named by a free-text location ("Baku / Baku Utilities").

    The text is split on common path separators; a part counts only when it resolves to exactly
    one entity by id, master alias or exact name (score >= 0.95) — never by fuzzy similarity.
    """
    if text is None or is_missing(text):
        return {}
    if text in cache:
        return cache[text]
    out: dict[str, str] = {}
    parts = [p.strip() for p in re.split(r"\s*(?:/|>|\||;|,|\\|\s-\s)\s*", str(text)) if p.strip()]
    for et in _LOCATION_ENTITY_TYPES:
        if not resolver.has_master(et):
            continue
        hits = set()
        for part in [str(text).strip()] + parts:
            r = resolver.resolve(et, part, None, count_stats=False, record_alias=False)
            if r.status in ("auto", "confirmed") and r.canonical_id and r.score >= 0.95:
                hits.add(r.canonical_id)
        if len(hits) == 1:
            out[et] = hits.pop()
    cache[text] = out
    return out


# =============================================================================
# reference resolution on a frame
# =============================================================================
def _resolve_frame(df: pd.DataFrame, t: CanonicalTable, schema: CanonicalSchema, resolver: EntityResolver,
                   st: _TableState, issues: IssueCollector, rank: dict[str, int], *,
                   only: set[str] | None = None, pre_ctx: list[tuple[str, str]] | None = None) -> None:
    """Resolve the reference columns of ``df`` in place (``<ref>_raw`` keeps the original values).

    ``only`` restricts resolution to these columns; ``pre_ctx`` lists ``(column, entity type)``
    pairs of already-resolved columns that serve as row context.
    """
    refs = [c for c in t.reference_columns() if c.name in df.columns and (only is None or c.name in only)]
    refs.sort(key=lambda c: (rank.get(c.ref_table or "", 99), c.name))
    ctx_cols: list[tuple[str, str]] = list(pre_ctx or [])        # (column, entity type) already resolved
    sheet = _sheet_key(st.table.sheet)
    loc_cache: dict[Any, dict[str, str]] = {}
    for c in refs:
        et = c.ref_table
        assert et is not None
        raw_vals = df[c.name].tolist()
        df[c.name + RAW_SUFFIX] = raw_vals
        ctx_arrays = [(e, df[col].tolist()) for col, e in ctx_cols]
        name_col = f"__name__{c.name}"
        names = df[name_col].tolist() if name_col in df.columns else [None] * len(df)
        loc_col = f"__ctx__{c.name}"
        locs = df[loc_col].tolist() if loc_col in df.columns else None
        resolved: list[Any] = []
        stats: Counter = Counter()
        cache: dict[tuple, Any] = {}
        for i, v in enumerate(raw_vals):
            if v is None:
                resolved.append(None)
                continue
            ctx = {e: arr[i] for e, arr in ctx_arrays if arr[i] is not None and e != et}
            if locs is not None:
                for e, cid in _location_context(resolver, locs[i], loc_cache).items():
                    if e != et:
                        ctx.setdefault(e, cid)
            key = (v, tuple(sorted(ctx.items())), names[i])
            if key not in cache:
                cache[key] = resolver.resolve_with_fallback(et, v, ctx, names[i])
            r = cache[key]
            stats[r.status] += 1
            resolved.append(r.canonical_id)
            if r.status in ("pending", "unresolved"):
                cand = ", ".join(f"{x.canonical_id} ({x.score:.2f})" for x in r.candidates[:3]) or "none"
                issues.add(QualityIssue(st.src.source_id, sheet, int(df["_source_row"].iloc[i]), c.name,
                                        "ambiguous_reference" if r.status == "pending" else "unresolved_reference",
                                        f"{et} {v!r} not resolved automatically; candidates: {cand}",
                                        "medium"))
        for k, n in stats.items():
            resolver.stats[et][k] += n
        df[c.name] = resolved
        st.ref_stats[c.name] = stats
        ctx_cols.append((c.name, et))
    for c in t.polymorphic_columns():
        if c.name in df.columns and (only is None or c.name in only):
            _resolve_polymorphic(df, c, resolver, st, issues)


_WILDCARDS = frozenset({"*", "all", "any", "global", "hamisi", "hamısı", "все", "всe"})


def _resolve_polymorphic(df: pd.DataFrame, c: Any, resolver: EntityResolver, st: _TableState,
                         issues: IssueCollector) -> None:
    """Resolve a column that may name an entity of several types (e.g. a finance parameter scope).

    A value resolves only when exactly ONE entity type yields an automatic match; several types
    matching, or only pending candidates, leaves the canonical value NULL (the original is kept in
    ``<col>_raw``), queues it in the alias review queue and reports an ambiguous / unresolved
    reference. Wildcards (``*``) stay as they are.
    """
    raw = df[c.name].tolist()
    df[c.name + RAW_SUFFIX] = raw
    out: list[Any] = []
    stats: Counter = Counter()
    cache: dict[Any, tuple[Any, str]] = {}
    sheet = _sheet_key(st.table.sheet)
    for i, v in enumerate(raw):
        if is_missing(v) or str(v).strip().lower() in _WILDCARDS:
            out.append(None if is_missing(v) else "*")
            continue
        if v not in cache:
            hits, pend = [], []
            for et in c.references_any:
                if not resolver.has_master(et):
                    continue
                r = resolver.resolve(et, v, None, count_stats=False, record_alias=False)
                if r.status in ("auto", "confirmed"):
                    hits.append((et, r))
                elif r.status == "pending":
                    pend.append((et, r))
            exact = [(et, r) for et, r in hits if r.score >= 0.99]
            if len(exact) == 1:
                hits = exact
            if len(hits) > 1 or (hits and pend):
                # a bare value that matches an entity AND (no better) entities contained in it names
                # the container: "Baku" is the site, not "Baku Utilities" / "Baku Line 1" of that site
                def _inside(et: str, r: Any) -> bool:
                    cands = [cd for cd in r.candidates if cd.score >= r.score - 1e-9] or r.candidates
                    return bool(cands) and any(
                        het != et and hr.score >= r.score - 1e-9
                        and all(resolver.context_of(et, cd.canonical_id).get(het) == hr.canonical_id for cd in cands)
                        for het, hr in hits)
                parents = [(et, r) for et, r in hits if not _inside(et, r)]
                if len(parents) == 1:
                    hits = parents
                    pend = [(et, r) for et, r in pend if not _inside(et, r)]
            extra = {"column": c.name, "polymorphic": list(c.references_any)}
            if len(hits) == 1 and not (pend and hits[0][1].score < 0.95):
                et, r = hits[0]
                resolver.record_resolution(et, r, None, extra)
                cache[v] = (r.canonical_id, "auto")
            else:
                # like any other reference: the canonical column stays NULL (never raw text that could be
                # mistaken for an id), the original is in <col>_raw, and the value goes to the review queue
                status = "pending" if (hits or pend) else "unresolved"
                cands = [(et, r) for et, r in hits + pend]
                if cands:
                    et, r = max(cands, key=lambda er: er[1].score)
                    resolver.record_resolution(et, Resolution(r.value, None, r.method, r.score, "pending",
                                                              r.candidates), None,
                                               {**extra, "reason_detail": "several entity types / candidates match"})
                else:
                    et0 = next((et for et in c.references_any if resolver.has_master(et)), None)
                    if et0 is not None:
                        resolver.record_resolution(et0, Resolution(str(v), None, "none", 0.0, "unresolved"), None, extra)
                cache[v] = (None, status)
        val, status = cache[v]
        stats[status] += 1
        out.append(val)
        if status != "auto":
            issues.add(QualityIssue(st.src.source_id, sheet, int(df["_source_row"].iloc[i]), c.name,
                                    "ambiguous_reference" if status == "pending" else "unresolved_reference",
                                    f"{c.name} {v!r} does not name exactly one {'/'.join(c.references_any)} entity "
                                    f"(left NULL; original in {c.name + RAW_SUFFIX}; queued for review)", "medium"))
    df[c.name] = out
    st.ref_stats[c.name] = stats


# =============================================================================
# document mentions (entity ids / aliases appearing in document chunks)
# =============================================================================
def _mention_terms(resolver: EntityResolver, chunks: list[Any]) -> dict[str, list[tuple[str, str]]]:
    """Alias index (term -> [(entity_type, id)]) from every resolvable entity: ids, aliases, names.

    Terms must contain a digit or be >= 5 characters (short words like "Line" or "Baku" would
    match ordinary prose). Several entities sharing a term make it ambiguous (kept, flagged).
    Terms that cannot occur in the corpus (separator-insensitive substring test) are dropped
    before the regex automaton is compiled: with ~10^4 transactional ids that keeps linking
    linear in the corpus size instead of the number of entities.
    """
    from nexus.documents.linking import _norm_key, build_alias_index

    corpus = "\x00".join(_norm_key(getattr(c, "text", "") or "") for c in chunks)
    ents = []
    for et, idx in sorted(resolver.indexes.items()):
        for cid, rec in idx.records.items():
            terms = [t for t in [*rec.aliases, *rec.names] if t is not None]
            ents.append((et, cid, [str(t).strip() for t in terms
                                   if str(t).strip() and (re.search(r"\d", str(t)) or len(str(t).strip()) >= 5)]))
    index = build_alias_index(ents)
    return {a: c for a, c in index.items() if _norm_key(a) and _norm_key(a) in corpus}


_SCOPE_TYPES = frozenset({"site", "line"})


def extract_mentions(chunks: list[Any], resolver: EntityResolver) -> list[dict[str, Any]]:
    """Link entity mentions in document chunks (ids, master aliases, names) for MENTIONS edges.

    Matching is :func:`nexus.documents.linking.link_mentions` (word-anchored, case/diacritic-
    insensitive, separator-tolerant: ``BKU L1 CMP01`` == ``BKU-L1-CMP01``). A term naming
    several entities (e.g. "Compressor A" at two plants) is linked only when the SAME document
    unambiguously anchors exactly one site/line that one candidate belongs to — by an exact entity
    id or a site/line name, never by another name-only asset match (method
    ``alias_doc_context``); otherwise it is skipped — documents are untrusted, and ambiguous
    mappings are never merged automatically.
    """
    from nexus.documents.linking import _norm_key, link_mentions

    index = _mention_terms(resolver, chunks)
    if not index:
        return []
    links = link_mentions(chunks, index)
    by_chunk = {c.chunk_id: c for c in chunks}
    # document-level context: scope anchors linked unambiguously anywhere in the document. Only an
    # exact identifier or a site / line name anchors a document: a lone name match of an asset (e.g.
    # "Boiler 1" inside a generic manual covering a whole series) must not decide which plant the
    # document's other generic words ("Burner", "Feedwater pump") belong to.
    doc_ctx: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for ln in links:
        strong = ln["node_cls"] in _SCOPE_TYPES or _norm_key(ln["text"]) == _norm_key(str(ln["node_id"]))
        if not ln["ambiguous"] and strong:
            ch = by_chunk[ln["chunk_id"]]
            et, cid = ln["node_cls"], ln["node_id"]
            doc_ctx[ch.doc_id][et].add(cid)
            for k, v in resolver.context_of(et, cid).items():
                doc_ctx[ch.doc_id][k].add(v)
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    groups: dict[tuple[str, tuple[int, int]], list[dict[str, Any]]] = defaultdict(list)
    for ln in links:
        groups[(ln["chunk_id"], tuple(ln["span"]))].append(ln)
    for (chunk_id, _span), cands in sorted(groups.items(), key=lambda kv: (kv[0][0], kv[0][1])):
        ch = by_chunk[chunk_id]
        if len(cands) == 1:
            pick, method, score = cands[0], ("exact_surface" if cands[0]["text"] == cands[0]["node_id"] else "alias_surface"), 1.0
        else:
            ctx = doc_ctx.get(ch.doc_id, {})
            agree = []
            for c in cands:
                cctx = resolver.context_of(c["node_cls"], c["node_id"])
                # the document names exactly one site / line, and it is this candidate's
                if any(len(ctx.get(k, ())) == 1 and cctx.get(k) in ctx.get(k, ()) for k in ("line", "site")):
                    agree.append(c)
            if len(agree) != 1:
                continue
            pick, method, score = agree[0], "alias_doc_context", 0.9
        key = (chunk_id, pick["node_cls"], pick["node_id"])
        if key in seen:
            continue
        seen.add(key)
        out.append({"chunk_id": chunk_id, "doc_id": ch.doc_id, "source_file": ch.source_file, "page": ch.page,
                    "section": ch.section, "entity_type": pick["node_cls"], "entity_id": pick["node_id"],
                    "text": pick["text"], "method": method, "score": score})
    return out


# =============================================================================
# DDL / writing
# =============================================================================
META_DDL = {
    "sources": "source_id VARCHAR, file_name VARCHAR, kind VARCHAR, sha256 VARCHAR, rows BIGINT, sheets INTEGER, "
               "ingested_at TIMESTAMP, synthetic BOOLEAN",
    "source_tables": "source_id VARCHAR, sheet VARCHAR, raw_table VARCHAR, header_row INTEGER, rows BIGINT, "
                     "columns INTEGER, canonical_table VARCHAR, table_score DOUBLE, mapping_status VARCHAR, layout VARCHAR, "
                     "completeness DOUBLE, validity DOUBLE, uniqueness DOUBLE, consistency DOUBLE, quality_score DOUBLE, "
                     "notes VARCHAR",
    "column_profiles": 'source_id VARCHAR, sheet VARCHAR, "column" VARCHAR, inferred_type VARCHAR, null_pct DOUBLE, '
                       "\"distinct\" BIGINT, examples VARCHAR, stats_json VARCHAR",
    "column_mappings": "source_id VARCHAR, sheet VARCHAR, source_column VARCHAR, canonical_table VARCHAR, "
                       "canonical_column VARCHAR, method VARCHAR, score DOUBLE, status VARCHAR",
    "entity_aliases": "entity_type VARCHAR, alias VARCHAR, canonical_id VARCHAR, method VARCHAR, score DOUBLE, "
                      "status VARCHAR, evidence VARCHAR",
    "quality_issues": 'source_id VARCHAR, sheet VARCHAR, "row" INTEGER, "column" VARCHAR, issue_type VARCHAR, '
                      "detail VARCHAR, severity VARCHAR",
    "relationships": "from_table VARCHAR, from_column VARCHAR, to_table VARCHAR, to_column VARCHAR, coverage DOUBLE, "
                     "method VARCHAR",
    "document_chunks": "chunk_id VARCHAR, doc_id VARCHAR, source_file VARCHAR, page INTEGER, section VARCHAR, "
                       "lang VARCHAR, text VARCHAR, source_id VARCHAR, doc_title VARCHAR, doc_type VARCHAR, "
                       "ordinal INTEGER, kind VARCHAR, suspicious BOOLEAN, injection_score DOUBLE",
    "document_mentions": "chunk_id VARCHAR, doc_id VARCHAR, source_file VARCHAR, page INTEGER, section VARCHAR, "
                         "entity_type VARCHAR, entity_id VARCHAR, text VARCHAR, method VARCHAR, score DOUBLE",
    "build_info": "key VARCHAR, value VARCHAR",
}


def _insert_rows(con: duckdb.DuckDBPyConnection, table: str, rows: list[dict[str, Any]], ddl: str) -> None:
    con.execute(f"CREATE TABLE {table} ({ddl})")
    if not rows:
        return
    cols = list(rows[0].keys())
    df = pd.DataFrame({c: pd.Series([r.get(c) for r in rows], dtype=object) for c in cols})
    con.register("__ins", df)
    try:
        con.execute(f"INSERT INTO {table} ({', '.join(quote_ident(c) for c in cols)}) "
                    f"SELECT {', '.join(quote_ident(c) for c in cols)} FROM __ins")
    finally:
        con.unregister("__ins")


def _write_raw(con: duckdb.DuckDBPyConnection, name: str, t: SourceTable) -> None:
    cols = ["_source_row"] + t.columns
    ddl = ", ".join([f"{quote_ident('_source_row')} INTEGER"] + [f"{quote_ident(c)} VARCHAR" for c in t.columns])
    con.execute(f"CREATE TABLE raw.{quote_ident(name)} ({ddl})")
    if not t.rows:
        return
    data: dict[str, Any] = {"_source_row": pd.Series(t.row_numbers, dtype="int64")}
    for j, c in enumerate(t.columns):
        data[c] = pd.Series([format_text(r[j]) for r in t.rows], dtype=object)
    df = pd.DataFrame(data)
    con.register("__raw", df)
    try:
        con.execute(f"INSERT INTO raw.{quote_ident(name)} SELECT {', '.join(quote_ident(c) for c in cols)} FROM __raw")
    finally:
        con.unregister("__raw")


def _write_canonical(con: duckdb.DuckDBPyConnection, t: CanonicalTable, df: pd.DataFrame | None) -> int:
    ddl_cols = t.ddl_columns()
    con.execute(f"CREATE TABLE main.{quote_ident(t.name)} ("
                + ", ".join(f"{quote_ident(c)} {ty}" for c, ty in ddl_cols) + ")")
    if df is None or df.empty:
        return 0
    data = {}
    for c, ty in ddl_cols:
        s = df[c] if c in df.columns else pd.Series([None] * len(df), dtype=object)
        if ty in ("TIMESTAMP", "DATE"):
            s = pd.to_datetime(s, errors="coerce")
        elif ty == "DOUBLE":
            s = pd.to_numeric(s, errors="coerce").astype("float64")
        elif ty in ("BIGINT", "INTEGER"):
            s = pd.to_numeric(s, errors="coerce").astype("Int64")
        elif ty == "BOOLEAN":
            s = s.astype(object).where(pd.notna(s), None)
        else:
            s = s.astype(object).where(pd.notna(s), None)
        data[c] = s.reset_index(drop=True)
    tmp = pd.DataFrame(data)
    con.register("__canon", tmp)
    try:
        con.execute(f"INSERT INTO main.{quote_ident(t.name)} SELECT "
                    + ", ".join(f"CAST({quote_ident(c)} AS {ty})" for c, ty in ddl_cols) + " FROM __canon")
    finally:
        con.unregister("__canon")
    return len(tmp)


# =============================================================================
# build
# =============================================================================
def _default_naive_tz(explicit: str | None, site_frames: list[pd.DataFrame],
                      configured: str | None = None) -> tuple[Any, str]:
    if explicit:
        return parse_tz(explicit), f"naive timestamps interpreted as {explicit} (build parameter)"
    if configured:
        return parse_tz(configured), f"naive timestamps interpreted as {configured} (settings.naive_timezone)"
    env = os.environ.get("NEXUS_NAIVE_TIMEZONE")
    if env:
        return parse_tz(env), f"naive timestamps interpreted as {env} (NEXUS_NAIVE_TIMEZONE)"
    tzs = set()
    for f in site_frames:
        if "timezone" in f.columns:
            tzs |= {str(x).strip() for x in f["timezone"].tolist() if x is not None and str(x).strip()}
    if len(tzs) == 1:
        tz = next(iter(tzs))
        try:
            return parse_tz(tz), f"naive timestamps interpreted as {tz} (the single timezone declared in site master data)"
        except ValueError:
            pass
    return timezone.utc, ("naive timestamps interpreted as UTC (no single site timezone declared"
                          + (f"; sites declare {sorted(tzs)}" if tzs else "") + ")")


def _key_duplicates(t: CanonicalTable, df: pd.DataFrame, issues: IssueCollector) -> int:
    """Flag rows sharing a primary key with an earlier row (_is_duplicate). Returns count newly flagged."""
    pk = [c for c in t.primary_key if c in df.columns]
    if not pk or df.empty or len(pk) != len(t.primary_key):
        return 0
    cols = [df[c].tolist() for c in pk]
    dup_flags = df["_is_duplicate"].tolist()
    first_idx: dict[tuple, int] = {}
    dup_pairs: list[tuple[int, int, tuple]] = []
    for pos, key in enumerate(zip(*cols)):
        if any(k is None or (isinstance(k, float) and np.isnan(k)) for k in key):
            continue
        k2 = tuple(str(x) for x in key)
        if k2 in first_idx:
            if not dup_flags[pos]:
                dup_pairs.append((pos, first_idx[k2], k2))
        else:
            first_idx[k2] = pos
    if not dup_pairs:
        return 0
    content_cols = [c for c in t.columns if c in df.columns and c not in pk]
    content = {c: df[c].tolist() for c in content_cols}
    rid, sid, sh, srow = (df[c].tolist() for c in ("_record_id", "_source_id", "_source_sheet", "_source_row"))
    n = 0
    for pos, f, k in dup_pairs:
        diffs = []
        for c in content_cols:
            a, b = content[c][f], content[c][pos]
            if a is None or b is None or (isinstance(a, float) and np.isnan(a)) or (isinstance(b, float) and np.isnan(b)):
                continue
            if isinstance(a, float) or isinstance(b, float):
                try:
                    if abs(float(a) - float(b)) <= 1e-6 * max(1.0, abs(float(a))):
                        continue
                except (TypeError, ValueError):
                    pass
            if str(a) != str(b):
                diffs.append(c)
        dup_flags[pos] = True
        n += 1
        itype = "conflicting_duplicate" if diffs else "duplicate_key"
        detail = (f"{t.name} key {' / '.join(k)!r} already in {rid[f]}"
                  + (f"; differing columns: {diffs[:6]}" if diffs else "; identical content"))
        issues.add(QualityIssue(str(sid[pos]), str(sh[pos]), int(srow[pos]), ",".join(pk), itype, detail,
                                "high" if diffs else "low"))
    df["_is_duplicate"] = dup_flags
    return n


def build_warehouse(
    sources: list[SourceRecord] | None = None,
    *,
    settings: Any = None,
    actor: str = "system",
    as_of: datetime | str | None = None,
    naive_timezone: str | None = None,
    embed_fn: EmbedFn | None = None,
    llm_mapper: LLMMapper | None = None,
    table_ai: Any = None,
    hooks: dict[str, BuildHook] | None = None,
    strict_hooks: bool = False,
    publish: bool = True,
    schema: CanonicalSchema | None = None,
    keep_versions: int | None = None,
) -> BuildReport:
    """Build a new warehouse version from ``sources`` (default: every registered source) and publish it."""
    from nexus.core.audit import audit_event
    from nexus.core.config import REPO_ROOT, get_settings

    t_start = time.perf_counter()
    timings: dict[str, float] = {}

    def lap(name: str, t0: float) -> float:
        now = time.perf_counter()
        timings[name] = round(timings.get(name, 0.0) + (now - t0) * 1000, 1)
        return now

    s = settings or get_settings()
    schema = schema or load_schema()
    registry = SourceRegistry(Path(s.data_dir) / "sources.json")
    overrides = OverrideStore(Path(s.data_dir) / "overrides.json").load()
    srcs = sorted(sources if sources is not None else [r for r in registry.list() if not r.excluded], key=lambda r: r.source_id)
    as_of_dt = (pd.Timestamp(as_of).to_pydatetime() if as_of else
                (pd.Timestamp(s.as_of).to_pydatetime() if getattr(s, "as_of", None) else _utcnow()))
    if as_of_dt.tzinfo is not None:
        as_of_dt = as_of_dt.astimezone(timezone.utc).replace(tzinfo=None)
    as_of_explicit = bool(as_of or getattr(s, "as_of", None))
    as_of_source = ""
    built_at = _utcnow()
    report = BuildReport(built_at=built_at.isoformat(timespec="seconds"), as_of=as_of_dt.isoformat(timespec="seconds"))
    mgr = WarehouseManager(s.warehouse_dir)
    issues = IssueCollector()
    hook_map = hooks if hooks is not None else build_hooks()

    with mgr.build_lock():
        staging = mgr.create_staging()
        report.version = staging.version
        try:
            con = duckdb.connect(str(staging.db_path))
            con.execute("CREATE SCHEMA IF NOT EXISTS raw; CREATE SCHEMA IF NOT EXISTS meta;")
            # ---------------------------------------------------------- read
            t0 = time.perf_counter()
            states: list[_TableState] = []
            chunks: list[Any] = []
            raw_names: set[str] = set()
            src_rows: dict[str, tuple[int, int]] = {}
            path_roots = [x for x in (getattr(s, "data_dir", None), getattr(s, "uploads_dir", None), REPO_ROOT,
                                      Path.home()) if x]
            for src in srcs:
                ss = SourceSummary(source_id=src.source_id, file_name=src.file_name, kind=src.kind,
                                   synthetic=src.synthetic, sha256=src.sha256)
                report.sources.append(ss)
                p = Path(src.path)
                try:
                    if not p.exists():
                        raise FileNotFoundError(f"file missing: {src.file_name}")
                    res = read_source(p, src.source_id, src.file_name)
                except Exception as e:  # noqa: BLE001 - one bad file must not stop the build
                    # meta.quality_issues is readable through SQL: never store server paths, only file names
                    ss.status = "error"
                    ss.error = redact_paths(f"{type(e).__name__}: {e}", p, src.file_name, roots=path_roots)
                    report.warnings.append(f"{src.file_name}: {ss.error}")
                    issues.add(QualityIssue(src.source_id, "-", None, None, "read_error", ss.error, "high"))
                    src_rows[src.source_id] = (0, 0)
                    continue
                ss.warnings += [redact_paths(w, p, src.file_name, roots=path_roots) for w in res.warnings]
                if res.kind != "document" and (not res.tables or all(t.n_rows == 0 for t in res.tables)):
                    detail = "; ".join(ss.warnings[-len(res.warnings):]) if res.warnings else "no data rows"
                    report.warnings.append(f"{src.file_name}: {detail}")
                    issues.add(QualityIssue(src.source_id, "-", None, None, "empty_source", detail, "medium"))
                elif res.kind == "document" and not res.chunks:
                    report.warnings.append(f"{src.file_name}: " + "; ".join(ss.warnings[-len(res.warnings):]))
                    issues.add(QualityIssue(src.source_id, "-", None, None, "empty_source",
                                            "; ".join(ss.warnings[-len(res.warnings):]) or "no text", "medium"))
                if res.kind == "document":
                    chunks += res.chunks
                    ss.chunks = len(res.chunks)
                    src_rows[src.source_id] = (len(res.chunks), 0)
                    continue
                total = 0
                for tbl in res.tables:
                    if tbl.n_rows == 0 and any(t.n_rows for t in res.tables):
                        issues.add(QualityIssue(src.source_id, _sheet_key(tbl.sheet), None, None, "empty_table",
                                                "header only, no data rows", "low"))
                    base = f"{slugify(src.source_id, 40)}__{slugify(tbl.sheet if tbl.sheet not in ('-', '$') else 'data', 40)}"
                    name, k = base, 2
                    while name in raw_names:
                        name, k = f"{base}_{k}", k + 1
                    raw_names.add(name)
                    _write_raw(con, name, tbl)
                    profiles = profile_table(tbl)
                    st = _TableState(src=src, table=tbl, raw_table=name, profiles=profiles)
                    st.summary = TableSummary(sheet=_sheet_key(tbl.sheet), raw_table=f"raw.{name}", rows=tbl.n_rows,
                                              header_row=tbl.header_row, notes=list(tbl.notes))
                    ss.tables.append(st.summary)
                    for iss in missing_value_issues(src.source_id, _sheet_key(tbl.sheet), profiles):
                        issues.add(iss)
                    st.dup_rows = exact_duplicate_rows(tbl.rows, tbl.row_numbers)
                    for n, first in sorted(st.dup_rows.items()):
                        issues.add(QualityIssue(src.source_id, _sheet_key(tbl.sheet), n, None, "duplicate_row",
                                                f"identical to row {first}", "low"))
                    states.append(st)
                    total += tbl.n_rows
                src_rows[src.source_id] = (total, len(res.tables))
            t0 = lap("read_profile", t0)

            # ---------------------------------------------------------- pass 1: classify
            # identifier values per table (used to tell which id column other files actually reference)
            id_values: dict[int, set[str]] = {}
            if table_ai is not None:
                for k, st in enumerate(states):
                    vals: set[str] = set()
                    for ci, c in enumerate(st.table.columns):
                        if getattr(st.profiles.get(c), "inferred_type", "") in ("id", "int", "text", "category"):
                            vals |= {str(r[ci]).strip() for r in st.table.rows[:20000] if ci < len(r) and r[ci] not in (None, "")}
                    id_values[k] = vals
            for k_st, st in enumerate(states):
                st.mapping = map_table(st.table, st.profiles, schema, overrides=overrides,
                                       embed_fn=embed_fn, llm_mapper=llm_mapper)
                # unrecognised / uncertain tables: AI proposal validated against the data (optional, cached)
                if (table_ai is not None and st.mapping is not None and st.mapping.method != "override"
                        and st.mapping.status in ("unmapped", "needs_review") and st.mapping.layout == "long"):
                    try:
                        peer = set().union(*(v for k2, v in id_values.items() if k2 != k_st and states[k2].src.source_id != st.src.source_id)) \
                            if id_values else set()
                        ai = table_ai(st.table, st.profiles, schema, st.mapping, peer)
                    except Exception as e:  # noqa: BLE001 — optional evidence never breaks a build
                        ai = None
                        report.warnings.append(f"AI schema mapping skipped for {st.src.source_id}: {type(e).__name__}")
                    if ai is not None and (st.mapping.canonical_table is None or ai.score >= st.mapping.score):
                        st.mapping = ai
            t0 = lap("schema_mapping", t0)
            rank = schema.dependency_rank()
            # a low-confidence table guess (needs_review below the auto threshold) is a PROPOSAL: it stays raw-only and
            # waits in the review queue until a person confirms it, instead of filling a canonical table with
            # unrelated rows (e.g. an uploaded two-column CSV being read as 8 000 "sites")
            held = [st for st in states if st.mapping and st.mapping.canonical_table and _held_for_review(st.mapping)]
            for st in held:
                st.mapping.explanation = ((st.mapping.explanation or "") +
                                          "; held for review: not loaded into the canonical table until confirmed").lstrip("; ")
            mapped_states = [st for st in states if st.mapping and st.mapping.canonical_table and st not in held]
            mapped_states.sort(key=lambda st: (rank[st.mapping.canonical_table],  # type: ignore[union-attr,index]
                                               list(schema.tables).index(st.mapping.canonical_table),  # type: ignore[union-attr,arg-type]
                                               -st.mapping.score, -st.table.n_rows,  # type: ignore[union-attr]
                                               st.src.source_id, st.table.sheet))

            # ---------------------------------------------------------- resolver + pre-seeding
            resolver = EntityResolver(overrides)
            primary_of: dict[str, _TableState] = {}
            for st in mapped_states:
                tname = st.mapping.canonical_table  # type: ignore[union-attr]
                t = schema.tables[tname]  # type: ignore[index]
                if t.single_pk and t.columns[t.single_pk].type == "id" and st.mapping.layout == "long":  # type: ignore[union-attr]
                    pkm = st.mapping.mapped().get(t.single_pk)  # type: ignore[union-attr]
                    if pkm and tname not in primary_of:
                        primary_of[tname] = st  # type: ignore[index]
                        j = st.table.columns.index(pkm.source_column)
                        for r in st.table.rows:
                            v = format_id(r[j])
                            if v:
                                resolver.add_entity(tname, v)  # type: ignore[arg-type]

            # ---------------------------------------------------------- normalize + resolve (masters first)
            site_frames: list[pd.DataFrame] = []
            normalizer = _Normalizer(schema, overrides, issues, timezone.utc)
            tz_note = None
            buffers: dict[str, list[pd.DataFrame]] = defaultdict(list)
            derived_sensors: list[dict[str, Any]] = []
            derived_keys: dict[str, set[str]] = defaultdict(set)
            for st in mapped_states:
                tm = st.mapping
                assert tm is not None and tm.canonical_table
                t = schema.tables[tm.canonical_table]
                if tz_note is None and t.name != "site":
                    tz, tz_note = _default_naive_tz(naive_timezone, site_frames, getattr(s, "naive_timezone", None))
                    normalizer.default_tz = tz
                    report.warnings.append(tz_note)
                # pass 2: re-map columns with ids of already-loaded masters as value evidence
                if tm.layout == "long" and tm.status not in ("confirmed",) and not tm.method.startswith("llm") and resolver.indexes and any(
                        m.status in ("unmapped", "needs_review") for m in tm.columns):
                    known = {et: known_id_keys(list(idx.records) + [a for r in idx.records.values() for a in r.aliases])
                             for et, idx in resolver.indexes.items() if len(idx)}
                    tm2 = map_table(st.table, st.profiles, schema, known_ids=known, overrides=overrides,
                                    embed_fn=embed_fn, llm_mapper=llm_mapper, restrict_to=t.name)
                    tm.columns = tm2.columns
                df = normalizer.build(st)
                if tm.alias_columns and "aliases" in t.columns and "_source_row" in df.columns:
                    # a second identifier used by other files: keep it as an alias so references by either id resolve
                    for col in tm.alias_columns:
                        if col not in st.table.columns:
                            continue
                        ci = st.table.columns.index(col)
                        by_row = {rn: (str(r[ci]).strip() if ci < len(r) and r[ci] not in (None, "") else "")
                                  for rn, r in zip(st.table.row_numbers, st.table.rows)}
                        extra = df["_source_row"].map(lambda rn: by_row.get(int(rn), "") if rn == rn else "")
                        base = df["aliases"].fillna("").astype(str) if "aliases" in df.columns else ""
                        df["aliases"] = [("|".join(x for x in (a, b) if x) or None) for a, b in zip(
                            base if isinstance(base, pd.Series) else [""] * len(df), extra)]
                if tm.layout == "wide_sensor":
                    df = _finish_wide(df, st, resolver, issues, derived_sensors, normalizer)
                else:
                    # secondary master: its keys may denote entities already known under another id
                    if t.single_pk and t.single_pk in df.columns and primary_of.get(t.name) is not st \
                            and t.columns[t.single_pk].type == "id" and resolver.has_master(t.name):
                        _merge_secondary_master(df, t, resolver, issues, st)
                    _resolve_frame(df, t, schema, resolver, st, issues, rank)
                    _fill_from(df, t, schema, buffers, st)
                    _served_context(df, t, resolver)
                    if t.name == "sensor_reading":
                        _convert_readings(df, normalizer, st)
                    if t.single_pk and t.single_pk in df.columns and t.columns[t.single_pk].type == "id":
                        _register_entities(df, t, resolver, st)
                    for dt, rule in schema.derived_from(t.name):
                        dfd = _derive(st, df, dt, rule, schema, resolver, issues, rank, normalizer, overrides,
                                      embed_fn, derived_keys)
                        if dfd is not None and not dfd.empty:
                            buffers[dt.name].append(dfd)
                if t.name == "site":
                    site_frames.append(df)
                st.frame = df
                buffers[t.name].append(df)
            if tz_note is None:
                tz, tz_note = _default_naive_tz(naive_timezone, site_frames, getattr(s, "naive_timezone", None))
                report.warnings.append(tz_note)
            if derived_sensors:
                buffers["sensor"].append(pd.DataFrame(derived_sensors))
            t0 = lap("normalize_resolve", t0)

            # ---------------------------------------------------------- canonical tables + checks
            data_max: datetime | None = None
            data_max_date: datetime | None = None
            for tname in schema.ordered_tables():
                t = schema.tables[tname]
                frames = [f for f in buffers.get(tname, []) if not f.empty]
                df = pd.concat(frames, ignore_index=True) if frames else None
                if df is not None:
                    df["_is_duplicate"] = df["_is_duplicate"].astype(bool)
                    _key_duplicates(t, df, issues)
                    gcol = "sensor_id" if tname == "sensor_reading" else None
                    n_sent = null_sentinels(t, df, issues, group_col=gcol)
                    if n_sent:
                        report.warnings.append(f"{tname}: {n_sent} placeholder value(s) (e.g. 9999) set to NULL")
                    bad = check_canonical_frame(t, df, as_of=as_of_dt, collector=issues,
                                                group_col_for_outliers="sensor_id" if tname == "sensor_reading" else None)
                    for st in mapped_states:
                        if st.mapping.canonical_table == tname:  # type: ignore[union-attr]
                            st.invalid_cells += bad.get((st.src.source_id, _sheet_key(st.table.sheet)), 0)
                    # per-source canonical rows / duplicates
                    grp = df.groupby(["_source_id", "_source_sheet"])["_is_duplicate"].agg(["size", "sum"])
                    for st in mapped_states:
                        if st.mapping.canonical_table == tname:  # type: ignore[union-attr]
                            key = (st.src.source_id, _sheet_key(st.table.sheet))
                            if key in grp.index:
                                st.summary.canonical_rows = int(grp.loc[key, "size"])  # type: ignore[union-attr]
                                st.summary.duplicates = int(grp.loc[key, "sum"])  # type: ignore[union-attr]
                report.canonical_counts[tname] = _write_canonical(con, t, df)
                if df is not None and t.time_column in df.columns and t.columns[t.time_column].type in ("ts", "date"):
                    vals = pd.to_datetime(df.loc[~df["_is_duplicate"], t.time_column], errors="coerce").dropna()
                    vals = vals[vals <= pd.Timestamp(as_of_dt)]
                    if len(vals):
                        mx = vals.max().to_pydatetime()
                        if t.columns[t.time_column].type == "date":
                            # calendar dates carry no time zone: used only when no timestamped events exist
                            mx = mx.replace(hour=23, minute=59, second=59)
                            data_max_date = mx if data_max_date is None else max(data_max_date, mx)
                        else:
                            data_max = mx if data_max is None else max(data_max, mx)
            t0 = lap("canonical_write", t0)
            # as_of anchors relative questions ("yesterday"): explicit > settings > latest event in the data
            if as_of_explicit:
                as_of_source = "build parameter" if as_of else "settings.as_of"
            elif data_max is not None:
                as_of_dt, as_of_source = data_max, "latest event timestamp in the data (UTC)"
            elif data_max_date is not None:
                as_of_dt, as_of_source = data_max_date, "latest event date in the data"
            else:
                as_of_source = "build time (no dated events)"
            report.as_of = as_of_dt.isoformat(timespec="seconds")

            # ---------------------------------------------------------- relationships
            raw_cands = []
            for st in states:
                tm = st.mapping
                for cm in (tm.columns if tm else []):
                    p = st.profiles.get(cm.source_column)
                    if cm.status == "unmapped" and p is not None and p.inferred_type in ("id", "category", "int") \
                            and p.distinct >= 3:
                        raw_cands.append((st.raw_table, cm.source_column))
            rels = discover_relationships(con, schema, raw_cands)
            report.relationships = len(rels)
            t0 = lap("relationships", t0)

            # ---------------------------------------------------------- documents
            mentions = extract_mentions(chunks, resolver)
            report.document_chunks = len(chunks)
            t0 = lap("documents", t0)

            # ---------------------------------------------------------- summaries + meta tables
            final_issues = issues.finalize()
            by_src = issues.by_source()
            for st in states:
                sm = st.summary
                assert sm is not None
                tm = st.mapping
                if tm is not None:
                    sm.canonical_table = tm.canonical_table
                    sm.table_score = round(tm.score, 4)
                    sm.mapping_status = tm.status
                    sm.layout = tm.layout
                    sm.alternatives = tm.alternatives
                    sm.mapped_columns = {m.source_column: m.canonical_column for m in tm.columns
                                         if m.canonical_column and m.status in ("auto", "needs_review", "confirmed")}
                    for dtn, m in st.extra_mappings:
                        sm.mapped_columns[m.source_column] = f"{dtn}.{m.canonical_column}"
                    sm.needs_review = [m.source_column for m in tm.columns if m.status == "needs_review"]
                    extra = {m.source_column for _, m in st.extra_mappings}
                    sm.unmapped_columns = [m.source_column for m in tm.columns
                                           if not m.canonical_column and m.source_column not in extra]
                    if tm.explanation:
                        sm.notes.append(tm.explanation)
                sm.issues_by_type = dict(sorted(by_src.get((st.src.source_id, sm.sheet), Counter()).items()))
                sm.entities = {c: dict(v) for c, v in st.ref_stats.items()}
                ref_vals = sum(sum(v.values()) for v in st.ref_stats.values())
                ref_ok = sum(v.get("auto", 0) + v.get("confirmed", 0) + v.get("passthrough", 0)
                             for v in st.ref_stats.values())
                if tm is None or tm.canonical_table is None:
                    cells = sum(p.n for p in st.profiles.values())
                    missing = sum(p.null_count for p in st.profiles.values())
                else:
                    cells, missing = st.cells, st.missing_cells
                sm.quality = quality_score(cells=cells, missing=missing, checked_cells=st.checked_cells,
                                           invalid_cells=st.invalid_cells, rows=max(st.table.n_rows, 1),
                                           duplicate_rows=max(len(st.dup_rows), sm.duplicates),
                                           ref_values=ref_vals, ref_resolved=ref_ok)
            _insert_rows(con, "meta.sources", [{
                "source_id": r.source_id, "file_name": r.file_name, "kind": r.kind, "sha256": r.sha256,
                "rows": src_rows.get(r.source_id, (0, 0))[0], "sheets": src_rows.get(r.source_id, (0, 0))[1],
                "ingested_at": built_at, "synthetic": bool(r.synthetic)} for r in srcs], META_DDL["sources"])
            _insert_rows(con, "meta.source_tables", [{
                "source_id": st.src.source_id, "sheet": st.summary.sheet, "raw_table": st.summary.raw_table,  # type: ignore[union-attr]
                "header_row": st.table.header_row, "rows": st.table.n_rows, "columns": len(st.table.columns),
                "canonical_table": st.summary.canonical_table, "table_score": st.summary.table_score,  # type: ignore[union-attr]
                "mapping_status": st.summary.mapping_status, "layout": st.summary.layout,  # type: ignore[union-attr]
                "completeness": st.summary.quality.get("completeness"), "validity": st.summary.quality.get("validity"),  # type: ignore[union-attr]
                "uniqueness": st.summary.quality.get("uniqueness"), "consistency": st.summary.quality.get("consistency"),  # type: ignore[union-attr]
                "quality_score": st.summary.quality.get("score"),  # type: ignore[union-attr]
                "notes": json.dumps(st.summary.notes, ensure_ascii=False)} for st in states],  # type: ignore[union-attr]
                META_DDL["source_tables"])
            _insert_rows(con, "meta.column_profiles",
                         [p.to_row(st.src.source_id, _sheet_key(st.table.sheet)) for st in states for p in st.profiles.values()],
                         META_DDL["column_profiles"])
            _insert_rows(con, "meta.column_mappings",
                         [m.to_row(st.src.source_id, _sheet_key(st.table.sheet), st.mapping.canonical_table)
                          for st in states if st.mapping for m in st.mapping.columns]
                         + [m.to_row(st.src.source_id, _sheet_key(st.table.sheet), dtn)
                            for st in states for dtn, m in st.extra_mappings], META_DDL["column_mappings"])
            alias_rows = resolver.alias_rows()
            _insert_rows(con, "meta.entity_aliases", alias_rows, META_DDL["entity_aliases"])
            _insert_rows(con, "meta.quality_issues", [i.to_row() for i in final_issues], META_DDL["quality_issues"])
            _insert_rows(con, "meta.relationships", [r.to_row() for r in rels], META_DDL["relationships"])
            _insert_rows(con, "meta.document_chunks", [{
                "chunk_id": c.chunk_id, "doc_id": c.doc_id, "source_file": c.source_file, "page": c.page,
                "section": c.section, "lang": getattr(c, "lang", None), "text": c.text,
                "source_id": getattr(c, "source_id", None), "doc_title": getattr(c, "doc_title", None),
                "doc_type": getattr(c, "doc_type", None), "ordinal": getattr(c, "ordinal", None),
                "kind": getattr(c, "kind", None), "suspicious": bool(getattr(c, "suspicious", False)),
                "injection_score": float(getattr(c, "injection_score", 0.0) or 0.0)} for c in chunks],
                META_DDL["document_chunks"])
            _insert_rows(con, "meta.document_mentions",
                         [{k: m[k] for k in ("chunk_id", "doc_id", "source_file", "page", "section", "entity_type",
                                             "entity_id", "text", "method", "score")} for m in mentions],
                         META_DDL["document_mentions"])
            report.entity_summary = {et: dict(v) for et, v in sorted(resolver.stats.items())}
            report.pending_aliases = sum(1 for a in alias_rows if a["status"] == "pending")
            report.quality_issue_counts = dict(sorted(Counter(i.issue_type for i in final_issues).items()))
            info = {
                "version": staging.version, "built_at": report.built_at, "as_of": report.as_of,
                "as_of_source": as_of_source,
                "schema_version": str(schema.version), "row_numbering": "physical 1-based row in original file/sheet",
                "naive_timestamp_policy": tz_note or "", "quality_formula": QUALITY_FORMULA,
                "counts": json.dumps(report.canonical_counts), "sources": json.dumps([r.source_id for r in srcs]),
                "source_sha256": json.dumps({r.source_id: r.sha256 for r in srcs}),
                "synthetic_sources": json.dumps([r.source_id for r in srcs if r.synthetic]),
                "built_by": actor,
            }
            _insert_rows(con, "meta.build_info", [{"key": k, "value": v} for k, v in info.items()], META_DDL["build_info"])
            con.execute("CHECKPOINT")
            con.close()
            t0 = lap("meta_write", t0)

            # ---------------------------------------------------------- hooks
            hctx = HookContext(version=staging.version, staging_dir=staging.path, db_path=staging.db_path,
                               chunks=chunks, mentions=mentions, schema=schema, settings=s)
            for name, fn in hook_map.items():
                th = time.perf_counter()
                try:
                    out = fn(hctx) or {}
                    report.hooks[name] = {"status": "ok", **out}
                except HookUnavailable as e:
                    report.hooks[name] = {"status": "skipped", "reason": f"module unavailable: {e}"}
                except Exception as e:  # noqa: BLE001
                    report.hooks[name] = {"status": "failed", "error": f"{type(e).__name__}: {e}"}
                    report.warnings.append(f"post-build hook {name!r} failed: {type(e).__name__}: {e}")
                    if strict_hooks:
                        raise
                report.hooks[name]["elapsed_ms"] = round((time.perf_counter() - th) * 1000, 1)
            con = duckdb.connect(str(staging.db_path))
            try:
                con.execute("INSERT INTO meta.build_info VALUES ('hooks', ?)", [json.dumps(report.hooks, default=str)])
                con.execute("CHECKPOINT")
            finally:
                con.close()
            t0 = lap("hooks", t0)
            (staging.path / "build_report.json").write_text(report.model_dump_json(indent=2), encoding="utf-8")

            if publish:
                mgr.publish(staging)
                report.published = True
                if keep_versions:
                    mgr.prune(keep_versions)
            else:
                mgr.discard_staging(staging)
        except BaseException:
            try:
                con.close()  # type: ignore[possibly-undefined]
            except Exception:  # noqa: BLE001
                pass
            mgr.discard_staging(staging)
            raise
    report.timings_ms = timings
    report.duration_ms = round((time.perf_counter() - t_start) * 1000, 1)
    if report.published:
        vdir = mgr.version_dir(report.version)
        (vdir / "build_report.json").write_text(report.model_dump_json(indent=2), encoding="utf-8")
    audit_event("warehouse.build", actor=actor, target=report.version,
                details={"published": report.published, "sources": len(srcs), "counts": report.canonical_counts,
                         "pending_aliases": report.pending_aliases, "duration_ms": report.duration_ms}, settings=s)
    return report


_ABS_PATH = re.compile(r"(?<![\w.])(?:[A-Za-z]:\\[^\s'\"]+|(?:/[^/\s'\"]+){2,}/?)")


def redact_paths(text: str, path: Path | None = None, file_name: str | None = None, *,
                 roots: Iterable[Any] = ()) -> str:
    """Replace server file-system paths in a message by the bare file name.

    Messages of read errors and reader warnings end up in ``meta.quality_issues`` (readable through
    guarded SQL), the build report and the API. Exception texts from libraries routinely embed the
    absolute path of the uploaded file or of the data directory.
    """
    if not text:
        return text
    if path is not None:
        full = {str(path)}
        try:
            full.add(str(Path(path).resolve()))
        except OSError:
            pass
        for cand in sorted(full, key=len, reverse=True):
            text = text.replace(cand, file_name or Path(path).name)
    for r in sorted({str(x) for x in roots if x and str(x) not in ("/", ".")}, key=len, reverse=True):
        text = text.replace(r.rstrip("/") + "/", "").replace(r, "<data>")
    return _ABS_PATH.sub(lambda m: Path(m.group(0).rstrip("/\\").replace("\\", "/")).name or "<path>", text)


# =============================================================================
# helpers used by build_warehouse
# =============================================================================
def _register_entities(df: pd.DataFrame, t: CanonicalTable, resolver: EntityResolver, st: _TableState) -> None:
    pk = t.single_pk
    assert pk is not None
    ref_cols = [c for c in t.reference_columns() if c.name in df.columns]
    names = df["name"].tolist() if "name" in df.columns else None
    alias_lists = [df[c].tolist() for c in ("aliases", "__aliases") if c in df.columns]
    ids = df[pk].tolist()
    dup = df["_is_duplicate"].tolist()
    rids = df["_record_id"].tolist()
    ref_vals = [(c.ref_table, df[c.name].tolist()) for c in ref_cols]
    for i, cid in enumerate(ids):
        if cid is None or dup[i]:
            continue
        ctx = {et: vals[i] for et, vals in ref_vals if vals[i] is not None}
        aliases = [al[i] for al in alias_lists] if alias_lists else None
        resolver.add_entity(t.name, cid, names=[names[i]] if names else [], aliases=aliases or [],
                            context=ctx, record_id=rids[i], source=st.src.source_id)


def _fill_from(df: pd.DataFrame, t: CanonicalTable, schema: CanonicalSchema, buffers: dict[str, list[pd.DataFrame]],
               st: _TableState) -> None:
    """Fill empty columns declared with ``fill_from`` from the record the row references (recorded links)."""
    for c in t.columns.values():
        if not c.fill_from:
            continue
        via, src_col = c.fill_from
        vcol = t.columns.get(via)
        if vcol is None or via not in df.columns or not vcol.ref_table or vcol.ref_table not in schema.tables:
            continue
        rt = schema.tables[vcol.ref_table]
        pk = rt.single_pk
        lookup: dict[Any, Any] = {}
        for f in buffers.get(rt.name, []):
            if pk in f.columns and src_col in f.columns:
                for k, v, d in zip(f[pk].tolist(), f[src_col].tolist(), f["_is_duplicate"].tolist()):
                    if k is not None and v is not None and not d and not (isinstance(v, float) and np.isnan(v)):
                        lookup.setdefault(k, v)
        if not lookup:
            continue
        cur = df[c.name].tolist() if c.name in df.columns else [None] * len(df)
        n = 0
        for i, (v, ref) in enumerate(zip(cur, df[via].tolist())):
            if v is None and ref is not None and ref in lookup:
                cur[i] = lookup[ref]
                n += 1
        if n:
            df[c.name] = cur
            if c.name + RAW_SUFFIX not in df.columns:
                df[c.name + RAW_SUFFIX] = None
            st.summary.notes.append(  # type: ignore[union-attr]
                f"{c.name}: {n} value(s) taken from the referenced {rt.name} via {via} (recorded link)")


def _served_context(df: pd.DataFrame, t: CanonicalTable, resolver: EntityResolver) -> None:
    """Dependency tables (two references to the same entity type, e.g. supplier -> consumer asset):
    the supplier also serves the consumer's line/site, which counts as agreeing row context."""
    refs = [c for c in t.reference_columns() if c.name in df.columns]
    by_type: dict[str, list[str]] = defaultdict(list)
    for c in refs:
        by_type[c.ref_table or ""].append(c.name)  # type: ignore[index]
    for et, cols in by_type.items():
        if len(cols) != 2 or not resolver.has_master(et):
            continue
        a, b = cols
        for x, y, d in zip(df[a].tolist(), df[b].tolist(), df["_is_duplicate"].tolist()):
            if x is None or y is None or d:
                continue
            cy = resolver.context_of(et, y)
            if cy:
                resolver.add_alt_context(et, x, cy)


def _derive(st: _TableState, df: pd.DataFrame, dt: CanonicalTable, rule: DeriveRule, schema: CanonicalSchema,
            resolver: EntityResolver, issues: IssueCollector, rank: dict[str, int], normalizer: "_Normalizer",
            overrides: Overrides, embed_fn: EmbedFn | None, derived_keys: dict[str, set[str]]) -> pd.DataFrame | None:
    """Project rows of ``dt`` from a parent frame (``derive_from`` rule of the canonical schema).

    Lineage: a derived row keeps the parent row's source file/sheet/row; ``_record_id`` gets a
    ``#<table>`` suffix. Keys already described by a primary source of ``dt`` or by an earlier
    projection are skipped (derived rows never override). When the key is synthesized from
    another parent column (e.g. a failure identified by its corrective work order), the parent's
    key column is back-filled so both tables link.
    """
    pk = dt.single_pk
    if pk is None or df.empty:
        return None
    n = len(df)
    keys = df[rule.key].tolist() if rule.key in df.columns else [None] * n
    synth = [False] * n
    if rule.synthesize_key_from and rule.synthesize_key_from in df.columns:
        alt = df[rule.synthesize_key_from].tolist()
        for i in range(n):
            if keys[i] is None and alt[i] is not None:
                keys[i], synth[i] = alt[i], True
    if all(k is None for k in keys):
        return None
    mask = [k is not None for k in keys]
    for col, allowed in rule.when:
        vals = df[col].tolist() if col in df.columns else [None] * n
        allowed_l = {a.lower() for a in allowed}
        mask = [m and v is not None and str(v).strip().lower() in allowed_l for m, v in zip(mask, vals)]
    if not any(mask):
        return None
    # ---- own columns: mapped from the parent source's otherwise unmapped columns
    tm = st.mapping
    assert tm is not None
    copied = set(rule.column_map) | {pk}
    own_targets = [c for c in dt.columns if c not in copied]
    used = {m.source_column for m in tm.columns if m.canonical_column} | {m.source_column for _, m in st.extra_mappings}
    free = [m.source_column for m in tm.columns
            if m.source_column not in used and m.status != "rejected" and not is_synthetic_column(m.source_column)
            and st.profiles[m.source_column].non_null > 0]
    known = {et: known_id_keys(list(idx.records)) for et, idx in resolver.indexes.items() if len(idx)}
    own_maps = map_projection(st.table, st.profiles, dt, free_columns=free, target_columns=own_targets,
                              known_ids=known, overrides=overrides, embed_fn=embed_fn)
    out = pd.DataFrame(index=range(n))
    out[pk] = keys
    for dc, pc in rule.columns:
        if dc in dt.columns:
            out[dc] = df[pc].tolist() if pc in df.columns else [None] * n
            if dt.columns[dc].references:
                out[dc + RAW_SUFFIX] = (df[pc + RAW_SUFFIX].tolist() if pc + RAW_SUFFIX in df.columns
                                        else out[dc].tolist())
    sub = None
    if own_maps:
        sub_tm = TableMapping(tm.source_id, tm.sheet, dt.name, tm.score, "auto", "derived", columns=own_maps)
        sub = _TableState(src=st.src, table=st.table, raw_table=st.raw_table, profiles=st.profiles, mapping=sub_tm,
                          summary=TableSummary(sheet=_sheet_key(st.table.sheet), raw_table=f"raw.{st.raw_table}",
                                               rows=st.table.n_rows),
                          dup_rows=st.dup_rows)
        own = normalizer.build(sub)
        if len(own) != n or own["_source_row"].tolist() != df["_source_row"].tolist():
            st.summary.notes.append(f"{dt.name}: derivation skipped (row alignment failed)")  # type: ignore[union-attr]
            return None
        for c in own.columns:
            if c in dt.columns and c not in copied or c.startswith("__"):
                out[c] = own[c].tolist()
    for c in ("_source_id", "_source_file", "_source_sheet", "_source_row", "_is_duplicate"):
        out[c] = df[c].tolist()
    out["_record_id"] = [f"{r}#{dt.name}" for r in df["_record_id"].tolist()]
    for rq in rule.require:
        vals = out[rq].tolist() if rq in out.columns else [None] * n
        mask = [m and v is not None and not (isinstance(v, float) and np.isnan(v)) for m, v in zip(mask, vals)]
    dup = df["_is_duplicate"].tolist()
    mask = [m and not d for m, d in zip(mask, dup)]
    # ---- back-fill the parent's key column for synthesized keys
    if any(s and m for s, m in zip(synth, mask)):
        cur = df[rule.key].tolist() if rule.key in df.columns else [None] * n
        df[rule.key] = [k if (s and m) else c for k, s, m, c in zip(keys, synth, mask, cur)]
        if rule.key + RAW_SUFFIX not in df.columns and schema.tables[st.mapping.canonical_table].columns.get(  # type: ignore[index]
                rule.key) is not None:
            df[rule.key + RAW_SUFFIX] = None
    out = out[pd.Series(mask, index=out.index)].reset_index(drop=True)
    if out.empty:
        return None
    # ---- one row per key; keys of a primary source / earlier projection are not re-described
    known_keys = set(resolver.indexes[dt.name].records) if dt.name in resolver.indexes else set()
    out = out.groupby(pk, sort=False, dropna=True).first().reset_index()
    skip = out[pk].isin(known_keys | derived_keys[dt.name])
    n_skip = int(skip.sum())
    out = out[~skip].reset_index(drop=True)
    if out.empty:
        return None
    derived_keys[dt.name].update(out[pk].tolist())
    # ---- resolve own reference columns with the copied (already resolved) references as context
    own_refs = {c.name for c in dt.reference_columns() if c.name in out.columns and c.name not in copied}
    pre_ctx = [(c, dt.columns[c].ref_table) for c in rule.column_map if c in out.columns
               and dt.columns[c].ref_table]
    if own_refs:
        _resolve_frame(out, dt, schema, resolver, sub or st, issues, rank, only=own_refs,
                       pre_ctx=pre_ctx)  # type: ignore[arg-type]
        if sub is not None:
            for c, v in sub.ref_stats.items():
                st.ref_stats[f"{dt.name}.{c}"] = v
    out = out.drop(columns=[c for c in out.columns if c.startswith("__")])
    for c in out.columns:
        out[c] = out[c].astype(object).where(pd.notna(out[c]), None)
    out["_is_duplicate"] = out["_is_duplicate"].astype(bool)
    _register_entities(out, dt, resolver, st)
    st.extra_mappings += [(dt.name, m) for m in own_maps]
    st.summary.notes.append(  # type: ignore[union-attr]
        f"{len(out)} {dt.name} row(s) derived from {st.mapping.canonical_table} rows (derive_from rule, key "  # type: ignore[union-attr]
        f"{rule.key}{' synthesized from ' + rule.synthesize_key_from if any(synth) else ''})"
        + (f"; {n_skip} key(s) already known were not re-described" if n_skip else "")
        + (f"; own columns: {', '.join(m.source_column + '->' + m.canonical_column for m in own_maps)}"  # type: ignore[operator]
           if own_maps else ""))
    return out


def _merge_secondary_master(df: pd.DataFrame, t: CanonicalTable, resolver: EntityResolver, issues: IssueCollector,
                            st: _TableState) -> None:
    """Keys of a second master source that resolve to known entities are aligned, never silently merged.

    * auto/confirmed match with a different id -> the row's key becomes the canonical id, the
      original key is kept as an alias, and the row is flagged ``_is_duplicate`` (the entity is
      already described by the primary master; a ``duplicate_entity`` issue links both).
    * pending -> the row stays a separate entity under its own id; the pair goes to review.
    """
    pk = t.single_pk
    assert pk is not None
    names = df["name"].tolist() if "name" in df.columns else [None] * len(df)
    sheet = _sheet_key(st.table.sheet)
    new_ids = []
    for i, v in enumerate(df[pk].tolist()):
        if v is None:
            new_ids.append(None)
            continue
        r = resolver.resolve(t.name, v, None, count_stats=False, record_alias=False)
        if r.status in ("auto", "confirmed") and r.canonical_id is not None:
            if r.canonical_id != v:
                resolver._record(AliasRecord(t.name, v, r.canonical_id, r.method, r.score, r.status,
                                             {"rule": "key of a second master source", "source": st.src.source_id}))
            df.at[df.index[i], "_is_duplicate"] = True
            issues.add(QualityIssue(st.src.source_id, sheet, int(df["_source_row"].iat[i]), pk, "duplicate_entity",
                                    f"{t.name} {v!r} is the known entity {r.canonical_id!r} ({r.method}, {r.score:.2f}); "
                                    "row kept but flagged as duplicate", "info"))
            new_ids.append(r.canonical_id)
            continue
        if r.status == "pending":
            resolver._record(AliasRecord(t.name, v, r.candidates[0].canonical_id if r.candidates else None, r.method,
                                         r.score, "pending",
                                         {"reason": "key of a second master source is close to known entities",
                                          "candidates": [c.__dict__ for c in r.candidates[:5]]}))
        elif names[i]:
            rn = resolver.resolve(t.name, names[i], None, count_stats=False, record_alias=False)
            if rn.status == "auto" and rn.canonical_id != v:
                # the name agrees with a known entity but the code does not: a human decides
                resolver._record(AliasRecord(
                    t.name, v, rn.canonical_id, "secondary_master_name", round(rn.score * 0.8, 4), "pending",
                    {"reason": "row of a second master source whose name matches a known entity", "name": names[i]}))
        new_ids.append(v)          # a separate entity until a human confirms otherwise
    df[pk] = new_ids


def _convert_readings(df: pd.DataFrame, normalizer: _Normalizer, st: _TableState) -> None:
    """Long-format sensor readings: convert values to the canonical unit of their dimension.

    Source unit precedence: unit column in the same row > unit in the value column header >
    the unit recorded for the sensor in sensor master data.
    """
    if "value" not in df.columns:
        df.drop(columns=[c for c in df.columns if c.startswith("__")], inplace=True, errors="ignore")
        return
    vm = st.mapping.mapped().get("value") if st.mapping else None  # type: ignore[union-attr]
    header_unit = canonical_unit(vm.unit) if vm and vm.unit else None
    row_units = df["__row_unit"].tolist() if "__row_unit" in df.columns else [None] * len(df)
    sids = df["sensor_id"].tolist() if "sensor_id" in df.columns else [None] * len(df)
    vals = df["value"].tolist()
    out = []
    converted = Counter()
    for v, ru, sid in zip(vals, row_units, sids):
        u = ru or header_unit or (normalizer.sensor_source_unit.get(str(sid)) if sid else None)
        tgt = DIMENSION_CANONICAL.get(UNIT_DIMENSION.get(u or "", ""), None)
        if v is not None and u and tgt and u != tgt and can_convert(u, tgt):
            out.append(convert(v, u, tgt))
            converted[(u, tgt)] += 1
        else:
            out.append(v)
    if "__pre__value" not in df.columns and any(x is not None and abs(x) in SENTINEL_MAGNITUDES for x in vals):
        df["__pre__value"] = vals
    df["value"] = out
    for (u, tgt), n in sorted(converted.items()):
        st.summary.notes.append(f"value: {n} readings converted {u} -> {tgt}")  # type: ignore[union-attr]
    df.drop(columns=[c for c in df.columns if c.startswith("__") and not c.startswith("__pre__")],
            inplace=True, errors="ignore")


def _finish_wide(df: pd.DataFrame, st: _TableState, resolver: EntityResolver, issues: IssueCollector,
                 derived_sensors: list[dict[str, Any]], normalizer: _Normalizer) -> pd.DataFrame:
    """Resolve the entity column of a wide sensor table and derive sensor ids ``<entity>.<measure>``."""
    if df.empty:
        return df
    wide = st.mapping.wide  # type: ignore[union-attr]
    kind = wide.get("entity_kind") or "equipment"
    sheet = _sheet_key(st.table.sheet)
    ent_ids: list[Any] = []
    stats: Counter = Counter()
    cache: dict[Any, Any] = {}
    for i, v in enumerate(df["__entity"].tolist()):
        if v is None:
            ent_ids.append(None if wide.get("entity") else st.src.source_id)
            continue
        if v not in cache:
            cache[v] = resolver.resolve(kind, v, None, count_stats=False)
        r = cache[v]
        stats[r.status] += 1
        ent_ids.append(r.canonical_id)
        if r.status in ("pending", "unresolved"):
            issues.add(QualityIssue(st.src.source_id, sheet, int(df["_source_row"].iat[i]), wide.get("entity"),
                                    "ambiguous_reference" if r.status == "pending" else "unresolved_reference",
                                    f"{kind} {v!r} not resolved automatically", "medium"))
    for k, n in stats.items():
        resolver.stats[kind][k] += n
    st.ref_stats[wide.get("entity") or "-"] = stats
    if kind == "sensor":
        sensor_ids = [f"{e}" if e else None for e in ent_ids]
    else:
        sensor_ids = [f"{e}.{mk}" if e else None for e, mk in zip(ent_ids, df["__measure_key"].tolist())]
    raw = [f"{e}.{mk}" if e else None for e, mk in zip(df["__entity"].tolist(), df["__measure_key"].tolist())]
    out = pd.DataFrame({
        "sensor_id": sensor_ids, "ts": df["ts"], "value": df["value"], "__pre__value": df["__pre__value"],
        "sensor_id_raw": raw,
        "_record_id": df["_record_id"], "_source_id": df["_source_id"], "_source_file": df["_source_file"],
        "_source_sheet": df["_source_sheet"], "_source_row": df["_source_row"], "_is_duplicate": df["_is_duplicate"],
    })
    if kind != "sensor":
        seen: set[str] = set()
        for sid_, ent, ent_raw, meas, unit, rid_row in zip(sensor_ids, ent_ids, df["__entity"].tolist(),
                                                            df["__measure"].tolist(), df["__unit"].tolist(),
                                                            df["_source_row"].tolist()):
            if sid_ is None or sid_ in seen:
                continue
            seen.add(sid_)
            if resolver.has_master("sensor") and sid_ in resolver.indexes["sensor"].records:
                continue
            derived_sensors.append({
                "sensor_id": sid_, "equipment_id": ent, "measure": meas, "unit": unit,
                "equipment_id_raw": ent_raw, "_record_id": record_id(st.src.source_id, sheet, int(rid_row),
                                                                f"#sensor:{sid_.rsplit('.', 1)[-1]}"),
                "_source_id": st.src.source_id, "_source_file": st.src.file_name, "_source_sheet": sheet,
                "_source_row": int(rid_row), "_is_duplicate": False,
            })
        st.summary.notes.append(  # type: ignore[union-attr]
            f"{len(seen)} sensor id(s) derived as '<{kind}_id>.<measure column>' from the wide layout")
    return out
