"""Readers: turn any supported file into :class:`SourceTable` objects (or document chunks).

Design rules
* Never lose a row and never lose where it came from: every data row keeps its
  **physical 1-based row number** in the original file/sheet (Excel row number as
  shown by Excel; text line number where the CSV record starts; 1-based record
  ordinal for JSON arrays / Parquet; line number for JSONL).
* Values are kept as read (native types for Excel/JSON/Parquet, strings for CSV);
  interpretation (numbers, dates, units) happens later in :mod:`normalize`.
* Messy layouts are expected: title rows above the header, blank and merged rows,
  duplicate/blank headers, summary ("Total"/"Cəmi") rows, ``;``-delimited CSV,
  legacy encodings, nested JSON with record arrays at arbitrary paths.
* Documents (pdf/md/txt/docx) are delegated to ``nexus.documents.parser.parse_document``
  (imported lazily; reading degrades gracefully when it is unavailable).
"""
from __future__ import annotations

import csv
import io
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from .normalize import is_missing, parse_number, timestamp_parse_rate
from .text import norm_key

MAX_HEADER_SCAN = 30
MAX_JSON_BYTES = 300 * 1024 * 1024
_SUMMARY_WORDS = {"total", "totals", "grand_total", "sum", "subtotal", "cemi", "yekun", "umumi", "cem", "toplam",
                  "itogo", "vsego"}  # last two: Russian "итого" / "всего" after transliteration


class ReaderError(RuntimeError):
    pass


@dataclass
class SourceTable:
    """One rectangular table extracted from a source file (a CSV, a sheet, a JSON record array...)."""

    source_id: str
    source_file: str
    sheet: str                                  # sheet name, JSON path, or "-"
    columns: list[str]                          # cleaned, unique header names (original spelling)
    rows: list[list[Any]]                       # data rows aligned with ``columns``
    row_numbers: list[int]                      # physical 1-based row number per data row
    header_row: int | None = None               # physical row of the header (None: no header line, e.g. JSON)
    original_headers: list[str] = field(default_factory=list)
    summary_rows: set[int] = field(default_factory=set)   # row numbers detected as totals/footers
    notes: list[str] = field(default_factory=list)
    fmt: str = ""

    def to_frame(self) -> pd.DataFrame:
        df = pd.DataFrame(self.rows, columns=self.columns, dtype=object) if self.rows else pd.DataFrame(
            {c: pd.Series([], dtype=object) for c in self.columns})
        return df

    @property
    def n_rows(self) -> int:
        return len(self.rows)


@dataclass
class ReadResult:
    tables: list[SourceTable] = field(default_factory=list)
    chunks: list[Any] = field(default_factory=list)        # nexus.documents Chunk objects
    kind: str = "tabular"
    warnings: list[str] = field(default_factory=list)


# =============================================================================
# shared grid helpers
# =============================================================================
def _cell_is_texty(v: Any) -> bool:
    if is_missing(v):
        return False
    if isinstance(v, (int, float, datetime, date)) and not isinstance(v, bool):
        return False
    s = str(v).strip()
    if parse_number(s) is not None:
        return False
    if re.match(r"^\d{1,4}[./-]\d{1,2}[./-]\d{1,4}", s):
        return False
    return bool(re.search(r"[^\W\d_]", s))


def _nonempty(row: list[Any]) -> int:
    return sum(0 if is_missing(v) else 1 for v in row)


def detect_header_row(grid: list[list[Any]], max_scan: int = MAX_HEADER_SCAN) -> tuple[int | None, str]:
    """Index (0-based within ``grid``) of the most plausible header row, with an explanation.

    Score per candidate row r: (non-empty share of the table width) x (share of text-like
    cells) x (share of unique values), plus a bonus when the rows below look like data
    (they fill similar width and contain non-text cells). Title rows (one merged cell),
    blank rows and notes above the header lose on width; data rows lose on text share.
    """
    rows = grid[:max_scan]
    if not rows:
        return None, "empty"
    width = max((len(r) for r in grid[: max_scan * 4]), default=0)
    # effective width: columns that are non-empty in at least one scanned row
    if width == 0:
        return None, "empty"
    filled_cols = sum(1 for j in range(width) if any(j < len(r) and not is_missing(r[j]) for r in grid[: max_scan * 4]))
    eff = max(filled_cols, 1)
    best: tuple[float, int] | None = None
    for i, r in enumerate(rows):
        ne = _nonempty(r)
        if ne < min(2, eff):
            continue
        vals = [str(v).strip() for v in r if not is_missing(v)]
        text_share = sum(1 for v in r if _cell_is_texty(v)) / ne
        uniq = len(set(v.lower() for v in vals)) / len(vals)
        fill = ne / eff
        score = fill * text_share * uniq
        below = [b for b in grid[i + 1: i + 6] if _nonempty(b) > 0]
        if below:
            below_fill = sum(_nonempty(b) for b in below) / (len(below) * eff)
            below_text = sum(sum(1 for v in b if _cell_is_texty(v)) / max(_nonempty(b), 1) for b in below) / len(below)
            score += 0.35 * min(below_fill / max(fill, 1e-9), 1.0) * (1.0 - below_text * 0.5)
        else:
            score *= 0.5
        score -= 0.005 * i  # prefer the earliest of equally plausible rows
        if best is None or score > best[0] + 1e-9:
            best = (score, i)
    if best is None:
        return None, "no row with >= 2 filled cells"
    return best[1], f"header detected at scanned row {best[1] + 1} (score {best[0]:.2f})"


def _clean_headers(raw: list[Any]) -> list[str]:
    out: list[str] = []
    seen: dict[str, int] = {}
    for j, h in enumerate(raw):
        name = "" if is_missing(h) else re.sub(r"\s+", " ", str(h).replace("\n", " ")).strip()
        if isinstance(h, float) and h.is_integer():
            name = str(int(h))
        if not name:
            name = f"column_{j + 1}"
        key = name.lower()
        if key in seen:
            seen[key] += 1
            name = f"{name}_{seen[key]}"
        else:
            seen[key] = 1
        out.append(name)
    return out


def _is_summary_row(row: list[Any]) -> bool:
    """A total/footer row: one of the first cells is (or starts with) a summary word ("Total", "Итого позиций:")."""
    for v in row[:3]:
        if isinstance(v, str):
            k = norm_key(v)
            # a phrase starting with a summary word ("Итого позиций:", "Total rows"), never a code ("SUM-LN01")
            first = k.split("_")[0]
            if k in _SUMMARY_WORDS or (len(v) <= 40 and " " in v.strip() and len(first) >= 4
                                       and first in _SUMMARY_WORDS and k.count("_") <= 2):
                return True
    return False


def grid_to_table(grid: list[list[Any]], row_numbers: list[int], *, source_id: str, source_file: str, sheet: str,
                  fmt: str, has_header: bool = True) -> SourceTable | None:
    """Detect header, build a clean :class:`SourceTable` from a cell grid (rows of cells)."""
    notes: list[str] = []
    if not grid:
        return None
    if has_header:
        h, why = detect_header_row(grid)
        if h is None:
            return None
        if h > 0:
            notes.append(f"{h} row(s) above the header skipped (title/notes); {why}")
        header_raw = grid[h]
        header_row = row_numbers[h]
        body = list(zip(grid[h + 1:], row_numbers[h + 1:]))
    else:
        width = max(len(r) for r in grid)
        header_raw = [f"column_{j + 1}" for j in range(width)]
        header_row = None
        body = list(zip(grid, row_numbers))
    width = max([len(header_raw)] + [len(r) for r, _ in body]) if body else len(header_raw)
    header_raw = list(header_raw) + [None] * (width - len(header_raw))
    # drop columns that are empty both in header and in every data row
    keep = [j for j in range(width)
            if not is_missing(header_raw[j]) or any(j < len(r) and not is_missing(r[j]) for r, _ in body)]
    dropped = width - len(keep)
    if dropped:
        notes.append(f"{dropped} empty column(s) dropped")
    headers = _clean_headers([header_raw[j] for j in keep])
    rows: list[list[Any]] = []
    nums: list[int] = []
    summary: set[int] = set()
    blank = 0
    for r, n in body:
        vals = [r[j] if j < len(r) else None for j in keep]
        if all(is_missing(v) for v in vals):
            blank += 1
            continue
        # repeated header line inside the data (common in concatenated exports)
        if [str(v).strip() if not is_missing(v) else "" for v in vals] == [
                str(header_raw[j]).strip() if not is_missing(header_raw[j]) else "" for j in keep]:
            notes.append(f"repeated header at row {n} skipped")
            continue
        if _is_summary_row(vals):
            summary.add(n)
        rows.append(vals)
        nums.append(n)
    if blank:
        notes.append(f"{blank} blank row(s) skipped")
    if summary:
        notes.append(f"{len(summary)} summary/total row(s) detected: {sorted(summary)[:10]}")
    if not headers:
        return None
    return SourceTable(source_id=source_id, source_file=source_file, sheet=sheet, columns=headers, rows=rows,
                       row_numbers=nums, header_row=header_row,
                       original_headers=[("" if is_missing(header_raw[j]) else str(header_raw[j])) for j in keep],
                       summary_rows=summary, notes=notes, fmt=fmt)


# =============================================================================
# CSV / TSV
# =============================================================================


_TURKIC = set("şŞğĞıİçÇöÖüÜ")
_SUSPICIOUS = set("þÞðÐýÝ¦¤")
_WORD = re.compile(r"[^\W\d_]+")


def _plausibility(text: str) -> int:
    """Heuristic score of a single-byte decoding: mixed-script words and rare symbols are penalized."""
    score = 0
    for w in _WORD.findall(text[:100_000]):
        lat = any("a" <= ch.lower() <= "z" or ch in _TURKIC for ch in w)
        cyr = any("\u0400" <= ch <= "\u04ff" for ch in w)
        if lat and cyr:
            score -= 2
        elif cyr:
            score += 1
        else:
            non_ascii = sum(1 for ch in w if ord(ch) > 127)
            if len(w) > 2 and non_ascii / len(w) > 0.5:
                score -= 2          # "Ïğèâåò": Cyrillic bytes read through a Latin code page
            else:
                score += 1 + sum(1 for ch in w if ch in _TURKIC)
    score -= sum(1 for ch in text[:100_000] if ch in _SUSPICIOUS)
    return score


def decode_bytes(data: bytes) -> tuple[str, str]:
    """Decode with BOM detection, strict UTF-8, then the most plausible legacy code page.

    Legacy candidates (cp1254 Turkish/Azerbaijani-Latin, cp1251 Cyrillic, cp1252 Western) are
    compared with a small script-consistency heuristic; latin-1 is the never-failing fallback.
    """
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16"), "utf-16"
    for enc in ("utf-8-sig", "utf-8"):
        try:
            return data.decode(enc), enc
        except UnicodeDecodeError:
            continue
    best: tuple[int, int, str, str] | None = None
    for rank, enc in enumerate(("cp1254", "cp1251", "cp1252")):
        try:
            txt = data.decode(enc)
        except UnicodeDecodeError:
            continue
        cand = (_plausibility(txt), -rank, enc, txt)
        if best is None or cand[:2] > best[:2]:
            best = cand
    if best is not None:
        return best[3], best[2]
    return data.decode("latin-1", errors="replace"), "latin-1"


def sniff_delimiter(text: str, prefer: str | None = None) -> str:
    """Pick the delimiter whose field count is most consistent (and > 1) over the first lines."""
    lines = [ln for ln in text.splitlines()[:200] if ln.strip()]
    if not lines:
        return prefer or ","
    best: tuple[float, str] | None = None
    _allow_large_csv_fields()
    for d in ([prefer] if prefer else []) + [",", ";", "\t", "|"]:
        if d is None:
            continue
        try:
            counts = [len(r) for r in csv.reader(io.StringIO("\n".join(lines)), delimiter=d)]
        except csv.Error:
            continue
        if not counts:
            continue
        mode = max(set(counts), key=counts.count)
        if mode <= 1:
            continue
        consistency = counts.count(mode) / len(counts)
        score = consistency + 0.01 * min(mode, 50) + (0.05 if d == prefer else 0)
        if best is None or score > best[0]:
            best = (score, d)
    return best[1] if best else (prefer or ",")


#: Python's csv default field limit (131 072 chars) would make ONE long free-text cell fail the whole
#: file; the file is already in memory, so cells are bounded by the upload size limit instead.
CSV_FIELD_LIMIT = min(sys.maxsize, 2**31 - 1)


def _allow_large_csv_fields() -> None:
    if csv.field_size_limit() < CSV_FIELD_LIMIT:
        csv.field_size_limit(CSV_FIELD_LIMIT)


def read_csv(path: Path, source_id: str, source_file: str | None = None) -> list[SourceTable]:
    _allow_large_csv_fields()
    data = path.read_bytes()
    text, enc = decode_bytes(data)
    delim = sniff_delimiter(text, prefer="\t" if path.suffix.lower() == ".tsv" else None)
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delim)
    grid: list[list[Any]] = []
    nums: list[int] = []
    prev_line = 0
    for rec in reader:
        start = prev_line + 1             # physical line where this record starts
        prev_line = reader.line_num
        grid.append([c if c.strip() != "" else None for c in rec])
        nums.append(start)
    t = grid_to_table(grid, nums, source_id=source_id, source_file=source_file or path.name, sheet="-", fmt="csv")
    if t is None:
        return []
    t.notes.insert(0, f"encoding={enc}, delimiter={'TAB' if delim == chr(9) else delim!r}")
    return [t]


# =============================================================================
# Excel
# =============================================================================
def read_excel(path: Path, source_id: str, source_file: str | None = None, *, max_merge_mb: float = 25.0) -> list[SourceTable]:
    import openpyxl

    if path.suffix.lower() == ".xls":
        try:
            import xlrd  # noqa: F401
        except ImportError as e:
            raise ReaderError("legacy .xls requires the 'xlrd' package; save the file as .xlsx") from e
        return _read_xls(path, source_id, source_file)
    small = path.stat().st_size <= max_merge_mb * 1024 * 1024
    # read_only mode cannot see merged ranges; use full mode for normal-sized files
    wb = openpyxl.load_workbook(path, read_only=not small, data_only=True)
    out: list[SourceTable] = []
    try:
        for ws in wb.worksheets:
            if getattr(ws, "sheet_state", "visible") != "visible":
                pass  # hidden sheets are still data; keep them (noted)
            grid: list[list[Any]] = []
            nums: list[int] = []
            for r_idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
                grid.append(list(row))
                nums.append(r_idx)
            merged_note = None
            if small and getattr(ws, "merged_cells", None) is not None and ws.merged_cells.ranges:
                n = 0
                for rng in ws.merged_cells.ranges:
                    v = ws.cell(rng.min_row, rng.min_col).value
                    for rr in range(rng.min_row, rng.max_row + 1):
                        for cc in range(rng.min_col, rng.max_col + 1):
                            if rr - 1 < len(grid):
                                row = grid[rr - 1]
                                if cc - 1 >= len(row):
                                    row.extend([None] * (cc - len(row)))
                                if rng.max_row > rng.min_row:   # vertical merge: fill down the value
                                    row[cc - 1] = v
                                elif rr == rng.min_row and cc == rng.min_col:
                                    row[cc - 1] = v
                    n += 1
                merged_note = f"{n} merged range(s) expanded (vertical merges filled down)"
            # trim trailing all-empty rows
            while grid and all(is_missing(v) for v in grid[-1]):
                grid.pop()
                nums.pop()
            if not grid:
                continue
            t = grid_to_table(grid, nums, source_id=source_id, source_file=source_file or path.name,
                              sheet=ws.title, fmt="xlsx")
            if t is None:
                continue
            if merged_note:
                t.notes.append(merged_note)
            if getattr(ws, "sheet_state", "visible") != "visible":
                t.notes.append(f"sheet is {ws.sheet_state}")
            out.append(t)
    finally:
        wb.close()
    return out


def _read_xls(path: Path, source_id: str, source_file: str | None) -> list[SourceTable]:  # pragma: no cover - optional dep
    import xlrd

    book = xlrd.open_workbook(str(path))
    out = []
    for sh in book.sheets():
        grid = [sh.row_values(i) for i in range(sh.nrows)]
        t = grid_to_table(grid, list(range(1, sh.nrows + 1)), source_id=source_id,
                          source_file=source_file or path.name, sheet=sh.name, fmt="xls")
        if t:
            out.append(t)
    return out


# =============================================================================
# JSON / JSONL
# =============================================================================
def _flatten(obj: Any, prefix: str, out: dict[str, Any], children: dict[str, list[dict]], depth: int = 0) -> None:
    if isinstance(obj, dict):
        if depth > 8:
            out[prefix or "value"] = json.dumps(obj, ensure_ascii=False, default=str)
            return
        for k, v in obj.items():
            key = f"{prefix}.{k}" if prefix else str(k)
            _flatten(v, key, out, children, depth + 1)
    elif isinstance(obj, list):
        if obj and all(isinstance(x, dict) for x in obj):
            children.setdefault(prefix, []).extend(obj)
            out[prefix + "._count"] = len(obj)
        elif all(not isinstance(x, (dict, list)) for x in obj):
            out[prefix] = "|".join("" if x is None else str(x) for x in obj)
        else:
            out[prefix] = json.dumps(obj, ensure_ascii=False, default=str)
    else:
        out[prefix or "value"] = obj


def _records_to_table(records: list[Any], *, source_id: str, source_file: str, path: str,
                      row_numbers: list[int] | None = None, parent_rows: list[int] | None = None,
                      child_index: list[int] | None = None) -> list[SourceTable]:
    """Flatten a record array to a table (+ child tables for nested record arrays).

    Lineage of a child table (sheet ``<parent path>[*].<child>``): ``_source_row`` = N is the N-th
    element of the flattened JSONPath ``<sheet>[*]`` in document order (unique within the table);
    the data columns ``_parent_row`` (parent record ordinal, i.e. the parent table's
    ``_source_row``) and ``_child_index`` (1-based position inside that parent's array) locate the
    same element as ``<parent path>[_parent_row].<child>[_child_index]``.
    """
    flat_rows: list[dict[str, Any]] = []
    child_records: dict[str, list[tuple[int, dict]]] = {}
    child_pos: dict[str, list[int]] = {}      # 1-based position of each child inside its parent's array
    nums = row_numbers or list(range(1, len(records) + 1))
    for rec, n in zip(records, nums):
        out: dict[str, Any] = {}
        children: dict[str, list[dict]] = {}
        _flatten(rec if isinstance(rec, dict) else {"value": rec}, "", out, children)
        flat_rows.append(out)
        for cpath, items in children.items():
            child_records.setdefault(cpath, []).extend((n, it) for it in items)
            child_pos.setdefault(cpath, []).extend(range(1, len(items) + 1))
    cols: list[str] = []
    seen: set[str] = set()
    for r in flat_rows:
        for k in r:
            if k not in seen:
                seen.add(k)
                cols.append(k)
    lead = (["_parent_row"] if parent_rows is not None else []) + (["_child_index"] if child_index is not None else [])
    cols = lead + cols
    rows = []
    for i, r in enumerate(flat_rows):
        vals = [r.get(c) for c in cols]
        if parent_rows is not None:
            vals[0] = parent_rows[i]
        if child_index is not None:
            vals[len(lead) - 1] = child_index[i]
        rows.append(vals)
    notes = [f"JSON record array at {path}; nested objects flattened to dotted columns"]
    if parent_rows is not None:
        notes.append(f"child records: row N = element N of {path}[*] in document order; _parent_row / _child_index "
                     "give the parent record ordinal and the position inside its array")
    tables = [SourceTable(source_id=source_id, source_file=source_file, sheet=path, columns=cols, rows=rows,
                          row_numbers=list(nums), header_row=None, original_headers=list(cols),
                          notes=notes, fmt="json")]
    for cpath, items in sorted(child_records.items()):
        parents = [p for p, _ in items]
        tables += _records_to_table([it for _, it in items], source_id=source_id, source_file=source_file,
                                    path=f"{path}[*].{cpath}", parent_rows=parents, child_index=child_pos[cpath])
    return tables


def find_record_arrays(doc: Any, path: str = "$", depth: int = 0) -> list[tuple[str, list[Any]]]:
    """Locate record collections anywhere in a JSON document.

    * a list whose items are mostly objects -> records at that path;
    * an object whose values are all objects with overlapping keys (``{"M-1": {...}, ...}``)
      -> records keyed by the object key (the key becomes column ``_key``).
    Nested arrays inside records are handled by flattening (child tables), not here.
    """
    found: list[tuple[str, list[Any]]] = []
    if depth > 6:
        return found
    if isinstance(doc, list):
        dicts = [x for x in doc if isinstance(x, dict)]
        if doc and len(dicts) >= 0.8 * len(doc):
            found.append((path, doc))
        elif doc and all(not isinstance(x, (dict, list)) for x in doc) and depth == 0:
            found.append((path, [{"value": x} for x in doc]))
        return found
    if isinstance(doc, dict):
        vals = list(doc.values())
        if len(vals) >= 3 and all(isinstance(v, dict) for v in vals):
            keysets = [set(v) for v in vals]
            common = set.intersection(*keysets)
            if common and len(common) >= 0.5 * max(len(k) for k in keysets) and not any(
                    isinstance(x, (dict, list)) and len(x) > 20 for v in vals for x in v.values()):
                found.append((path, [{"_key": k, **v} for k, v in doc.items()]))
                return found
        for k, v in doc.items():
            if isinstance(v, (list, dict)):
                found += find_record_arrays(v, f"{path}.{k}", depth + 1)
        if not found and depth == 0 and doc:
            # an export envelope whose record arrays are all empty ({"items": []}) holds zero records;
            # any other object (it has top-level values of its own) is a single record
            if not (_has_empty_array(doc) and not any(not isinstance(v, (dict, list)) and v is not None
                                                       for v in doc.values())):
                found.append((path, [doc]))
    return found


def _has_empty_array(doc: Any, depth: int = 0) -> bool:
    if isinstance(doc, list):
        return not doc
    if isinstance(doc, dict) and depth <= 6:
        return any(_has_empty_array(v, depth + 1) for v in doc.values())
    return False


def read_json(path: Path, source_id: str, source_file: str | None = None) -> list[SourceTable]:
    if path.stat().st_size > MAX_JSON_BYTES:
        raise ReaderError("JSON file too large for in-memory parsing")
    text, _enc = decode_bytes(path.read_bytes())
    name = source_file or path.name
    if path.suffix.lower() == ".jsonl" or _looks_like_jsonl(text):
        recs, nums = [], []
        for i, line in enumerate(text.splitlines(), start=1):
            if not line.strip():
                continue
            try:
                recs.append(json.loads(line))
                nums.append(i)
            except json.JSONDecodeError as e:
                raise ReaderError(f"invalid JSON on line {i}: {e.msg}") from e
        return _records_to_table(recs, source_id=source_id, source_file=name, path="$", row_numbers=nums)
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as e:
        raise ReaderError(f"invalid JSON: {e.msg} at line {e.lineno}") from e
    out: list[SourceTable] = []
    for p, recs in find_record_arrays(doc):
        out += _records_to_table(recs, source_id=source_id, source_file=name, path=p)
    return out


def _looks_like_jsonl(text: str) -> bool:
    lines = [ln for ln in text.splitlines()[:5] if ln.strip()]
    if len(lines) < 2:
        return False
    try:
        return all(isinstance(json.loads(ln), dict) for ln in lines)
    except json.JSONDecodeError:
        return False


# =============================================================================
# Parquet
# =============================================================================
def read_parquet(path: Path, source_id: str, source_file: str | None = None) -> list[SourceTable]:
    import pyarrow.parquet as pq

    tbl = pq.read_table(path)
    notes = []
    meta = tbl.schema.metadata or {}
    if meta:
        notes.append("parquet key-value metadata keys: " + ", ".join(sorted(k.decode(errors="replace") for k in meta)[:10]))
    cols = _clean_headers([f.name for f in tbl.schema])
    for f in tbl.schema:
        if str(f.type).startswith("timestamp") and "tz=" in str(f.type):
            notes.append(f"column {f.name!r} is tz-aware ({f.type})")
    pylists = [tbl.column(i).to_pylist() for i in range(tbl.num_columns)]
    rows = [list(r) for r in zip(*pylists)] if pylists else []
    return [SourceTable(source_id=source_id, source_file=source_file or path.name, sheet="-", columns=cols, rows=rows,
                        row_numbers=list(range(1, len(rows) + 1)), header_row=None,
                        original_headers=[f.name for f in tbl.schema], notes=notes, fmt="parquet")]


# =============================================================================
# documents
# =============================================================================
DOCUMENT_EXT = {".pdf", ".md", ".markdown", ".txt", ".docx"}
TABULAR_READERS = {".csv": read_csv, ".tsv": read_csv, ".xlsx": read_excel, ".xlsm": read_excel, ".xls": read_excel,
                   ".json": read_json, ".jsonl": read_json, ".parquet": read_parquet}


def read_document(path: Path, source_id: str, source_file: str | None = None) -> tuple[list[Any], list[str]]:
    try:
        from nexus.documents.parser import parse_document
    except ImportError as e:
        return [], [f"document parser unavailable ({e}); document not indexed"]
    try:
        return list(parse_document(path, source_id, source_file=source_file or path.name)), []
    except TypeError:
        return list(parse_document(path, source_id)), []


def read_source(path: str | Path, source_id: str, source_file: str | None = None) -> ReadResult:
    p = Path(path)
    ext = p.suffix.lower()
    if ext in DOCUMENT_EXT:
        chunks, warns = read_document(p, source_id, source_file)
        if not chunks and not warns:
            warns = ["no text could be extracted from the document: nothing indexed"]
        return ReadResult(chunks=chunks, kind="document", warnings=warns)
    fn = TABULAR_READERS.get(ext)
    if fn is None:
        raise ReaderError(f"unsupported file type {ext}")
    tables = [t for t in fn(p, source_id, source_file) if t.columns]
    return ReadResult(tables=tables, kind="tabular", warnings=empty_input_warnings(p, tables))


def empty_input_warnings(path: Path, tables: list[SourceTable]) -> list[str]:
    """Warnings for inputs that carry no data rows (they used to be reported as a silent 'ok')."""
    if not tables:
        if path.stat().st_size == 0:
            return ["empty file (0 bytes): no data ingested"]
        kind = {".json": "no records found (empty or no record array)", ".jsonl": "no records found",
                ".xlsx": "workbook has no non-empty sheet", ".xlsm": "workbook has no non-empty sheet",
                ".xls": "workbook has no non-empty sheet"}.get(path.suffix.lower(), "no header or data rows found")
        return [f"{kind}: no data ingested"]
    return [f"{'sheet ' + repr(t.sheet) if t.sheet not in ('-', '$') else 'table'}: header only, no data rows"
            for t in tables if t.n_rows == 0]


def looks_temporal(values: list[Any]) -> bool:
    return timestamp_parse_rate(values) >= 0.8
