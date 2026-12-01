"""Column profiling: type inference, completeness, cardinality, examples and statistics.

Profiles are computed on the source table (before mapping) and stored in
``meta.column_profiles(source_id, sheet, column, inferred_type, null_pct, distinct,
examples, stats_json)``. They also feed schema mapping as *value evidence*.
"""
from __future__ import annotations

import json
import math
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

import numpy as np

from .normalize import (
    detect_decimal_comma,
    format_text,
    is_missing,
    parse_bool,
    parse_number,
    parse_timestamps,
    unit_from_header,
)
from .readers import SourceTable
from .text import norm_key

PROFILE_SAMPLE = 20_000
_TIME_HINT = re.compile(r"(time|date|ts|timestamp|zaman|vaxt|tarix|epoch|created|updated|_at$|^at_|start|end|begin|finish)")


def shape_signature(v: str, max_len: int = 24) -> str:
    """``'BKU-L1-CMP01' -> 'A-A9-A9'`` (letters A, digits 9, runs collapsed)."""
    s = re.sub(r"[^\W\d_]+", "A", v[:64])
    s = re.sub(r"\d+", "9", s)
    s = re.sub(r"\s+", " ", s)
    return s[:max_len]


@dataclass
class ColumnProfile:
    column: str
    inferred_type: str                  # empty|bool|int|float|ts|date|id|category|text
    n: int
    null_count: int
    distinct: int
    examples: list[str] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)
    unit: str | None = None
    numeric_rate: float = 0.0
    ts_rate: float = 0.0
    decimal_comma: bool = False

    @property
    def null_pct(self) -> float:
        return round(100.0 * self.null_count / self.n, 2) if self.n else 0.0

    @property
    def non_null(self) -> int:
        return self.n - self.null_count

    @property
    def distinct_ratio(self) -> float:
        return self.distinct / self.non_null if self.non_null else 0.0

    def to_row(self, source_id: str, sheet: str) -> dict[str, Any]:
        return {
            "source_id": source_id, "sheet": sheet, "column": self.column, "inferred_type": self.inferred_type,
            "null_pct": self.null_pct, "distinct": self.distinct,
            "examples": json.dumps(self.examples, ensure_ascii=False),
            "stats_json": json.dumps(_json_safe({**self.stats, "unit": self.unit, "numeric_rate": round(self.numeric_rate, 3),
                                                 "ts_rate": round(self.ts_rate, 3), "decimal_comma": self.decimal_comma,
                                                 "n": self.n, "null_count": self.null_count}), ensure_ascii=False),
        }


def _json_safe(o: Any) -> Any:
    if isinstance(o, dict):
        return {str(k): _json_safe(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_json_safe(v) for v in o]
    if isinstance(o, float):
        return None if math.isnan(o) or math.isinf(o) else round(o, 6)
    if isinstance(o, (np.floating,)):
        return _json_safe(float(o))
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (datetime, date)):
        return o.isoformat()
    return o


def _epoch_like(nums: list[float]) -> bool:
    return bool(nums) and all(x.is_integer() and (1e8 <= abs(x) < 1e20) for x in nums)


def profile_values(column: str, values: list[Any]) -> ColumnProfile:
    n = len(values)
    present = [v for v in values if not is_missing(v)]
    sample = present[:PROFILE_SAMPLE]
    texts = [format_text(v) or "" for v in sample]
    distinct = len(set(format_text(v) for v in present))
    examples: list[str] = []
    for t in texts:
        if t not in examples:
            examples.append(t[:80])
        if len(examples) >= 5:
            break
    prof = ColumnProfile(column=column, inferred_type="empty", n=n, null_count=n - len(present), distinct=distinct,
                         examples=examples, unit=unit_from_header(column))
    if not sample:
        return prof
    dec_comma = detect_decimal_comma(sample)
    prof.decimal_comma = dec_comma
    native_dt = sum(1 for v in sample if isinstance(v, (datetime, date)))
    nums = [parse_number(v, decimal_comma=dec_comma) if not isinstance(v, (datetime, date)) else None for v in sample]
    num_ok = [x for x in nums if x is not None]
    prof.numeric_rate = len(num_ok) / len(sample)
    # timestamps: strings / natives always; pure numbers only if epoch-like and the header hints at time
    ts_candidates = [v for v, x in zip(sample, nums) if x is None]
    header_time = bool(_TIME_HINT.search(norm_key(column)))
    if header_time and _epoch_like(num_ok) and prof.numeric_rate > 0.95:
        ts_candidates = sample
    ts_sub = ts_candidates[:2000]
    ts_res = parse_timestamps(ts_sub) if ts_sub else None
    # rate over the sample = (share of candidates) x (parse rate within the parsed subset)
    prof.ts_rate = (ts_res.n_ok / len(ts_sub)) * (len(ts_candidates) / len(sample)) if ts_res else 0.0
    bools = 0
    if distinct <= 3:
        bools = sum(1 for v in sample if isinstance(v, bool) or (not isinstance(v, (int, float)) and parse_bool(v) is not None))
    stats: dict[str, Any] = {}
    if prof.ts_rate >= 0.9 or native_dt / len(sample) >= 0.9:
        res = ts_res if ts_res else parse_timestamps(sample[:2000])
        vals = [d for d in res.values if d is not None]
        all_midnight = all(d.hour == 0 and d.minute == 0 and d.second == 0 for d in vals)
        prof.inferred_type = "date" if all_midnight and not res.kinds.get("epoch_ms") else "ts"
        stats.update({"min": min(vals) if vals else None, "max": max(vals) if vals else None,
                      "formats": dict(res.kinds), "dayfirst": res.dayfirst, "order_ambiguous": res.order_ambiguous,
                      "had_offsets": res.had_offsets})
    elif bools / len(sample) >= 0.98 and distinct <= 3:
        prof.inferred_type = "bool"
    elif prof.numeric_rate >= 0.9:
        arr = np.array(num_ok, dtype=float)
        is_int = bool(np.all(np.mod(arr, 1) == 0))
        # integer codes with leading zeros or fixed width are identifiers, not quantities
        zero_padded = sum(1 for t in texts if re.fullmatch(r"0\d+", t)) / len(texts)
        prof.inferred_type = "id" if zero_padded > 0.2 else ("int" if is_int else "float")
        q = np.percentile(arr, [5, 25, 50, 75, 95])
        stats.update({"min": float(arr.min()), "max": float(arr.max()), "mean": float(arr.mean()),
                      "std": float(arr.std(ddof=1)) if len(arr) > 1 else 0.0, "p05": float(q[0]), "p25": float(q[1]),
                      "p50": float(q[2]), "p75": float(q[3]), "p95": float(q[4]),
                      "negatives": int((arr < 0).sum()), "zeros": int((arr == 0).sum())})
    else:
        lens = [len(t) for t in texts]
        avg_len = sum(lens) / len(lens)
        shapes = Counter(shape_signature(t) for t in texts)
        top_shape, top_n = shapes.most_common(1)[0]
        has_digit = sum(1 for t in texts if re.search(r"\d", t)) / len(texts)
        ratio = distinct / max(len(present), 1)
        if avg_len > 40 or (avg_len > 20 and ratio > 0.5 and " " in "".join(texts[:50])):
            prof.inferred_type = "text"
        elif has_digit > 0.8 and top_n / len(texts) > 0.6 and avg_len <= 32:
            prof.inferred_type = "id"
        elif distinct <= max(25, int(0.05 * len(present))) or ratio < 0.2:
            prof.inferred_type = "category"
        elif avg_len <= 32:
            prof.inferred_type = "id" if has_digit > 0.5 else "text"
        else:
            prof.inferred_type = "text"
        top = Counter(texts).most_common(5)
        stats.update({"avg_len": round(avg_len, 1), "top_values": [[k, c] for k, c in top],
                      "shapes": [[k, c] for k, c in shapes.most_common(3)]})
    prof.stats = stats
    return prof


def profile_table(table: SourceTable) -> dict[str, ColumnProfile]:
    out: dict[str, ColumnProfile] = {}
    for j, c in enumerate(table.columns):
        out[c] = profile_values(c, [r[j] for r in table.rows])
    return out
