"""Value normalization: numbers, booleans, timestamps, units and categories.

Everything is deterministic and table-driven; nothing is guessed silently:
every parser reports what it could not parse and which assumptions it made
(e.g. day-first date order, timezone of naive timestamps, detected unit) so the
pipeline can surface them as quality issues / build-report notes.

Canonical conventions (see ``semantic/canonical_schema.yaml``):

* timestamps -> **UTC-naive** (offsets converted to UTC; naive values are interpreted
  in an explicit source timezone, default UTC, and that assumption is recorded);
* measurement units -> ``degC, mm/s, bar, A, rpm, m3/h, %``; durations -> the unit
  named by the canonical column (``*_min`` minutes, ``labor_hours`` hours).
"""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from functools import lru_cache
from typing import Any, Callable, Iterable, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import numpy as np
import pandas as pd

from .text import bracket_contents, norm_key, strip_brackets as strip_brackets_text, transliterate

# =============================================================================
# missing values
# =============================================================================
#: textual null markers (compared after strip + lower)
NULL_TOKENS = frozenset({
    "", "na", "n/a", "n.a.", "nan", "none", "null", "nil", "-", "--", "—", "?", "#n/a", "#value!", "#ref!",
    "#div/0!", "missing", "unknown", "yoxdur", "boş", "bos", "məlum deyil", "melum deyil", "naməlum", "namelum",
})


def is_missing(v: Any) -> bool:
    if v is None:
        return True
    if isinstance(v, float) and math.isnan(v):
        return True
    if isinstance(v, str):
        return v.strip().lower() in NULL_TOKENS
    try:
        return bool(pd.isna(v))
    except (TypeError, ValueError):
        return False


# =============================================================================
# numbers & booleans
# =============================================================================
_NUM_RE = re.compile(r"^\(?\s*([+\-−]?)\s*[$€£₼¥]?\s*([0-9][0-9.,'   ]*)\s*\)?\s*([^\d]*)$")
_CURRENCY_WORDS = re.compile(r"^(azn|usd|eur|manat|man|\$|€|£|₼)\s*", re.I)


def detect_decimal_comma(values: Iterable[Any]) -> bool:
    """True when string numbers in the column use ``,`` as decimal separator (``12,5``)."""
    comma_dec = dot_dec = 0
    for v in values:
        if not isinstance(v, str):
            continue
        s = v.strip()
        if "," in s and "." not in s:
            frac = s.rsplit(",", 1)[1]
            frac_digits = re.match(r"\d*", frac).group(0)  # type: ignore[union-attr]
            if s.count(",") == 1 and len(frac_digits) != 3 and frac_digits:
                comma_dec += 1
        elif "." in s and "," in s:
            if s.rfind(",") > s.rfind("."):
                comma_dec += 1
            else:
                dot_dec += 1
        elif "." in s and s.count(".") == 1:
            dot_dec += 1
    return comma_dec > dot_dec


def _valid_grouping(body: str) -> bool:
    """Reject strings like ``15.03.2019`` (a date) that are not valid digit groupings."""
    seps = [c for c in body if c in ".,"]
    if len(seps) <= 1:
        return True
    if len(set(seps)) == 2:
        # mixed: the last separator is the decimal mark, the other one groups thousands
        dec = body[max(body.rfind("."), body.rfind(","))]
        grp = "," if dec == "." else "."
        if body.count(dec) != 1:
            return False
        parts = body[: body.rfind(dec)].split(grp)
    else:
        parts = body.split(seps[0])
    return 1 <= len(parts[0]) <= 3 and all(len(p) == 3 for p in parts[1:])


def parse_number(v: Any, *, decimal_comma: bool | None = None) -> float | None:
    """Parse ints/floats/strings (``'1.234,5'``, ``'12,5 °C'``, ``'€ 1,200.00'``, ``'45%'``) to float.

    Returns ``None`` for missing / unparseable values (never guesses).
    """
    if v is None or isinstance(v, (bool, np.bool_)):
        return None if v is None else float(v)
    if isinstance(v, (int, np.integer)):
        return float(v)
    if isinstance(v, (float, np.floating)):
        f = float(v)
        return None if math.isnan(f) or math.isinf(f) else f
    if not isinstance(v, str):
        return None
    s = v.strip()
    if not s or s.lower() in NULL_TOKENS:
        return None
    try:
        f = float(s)
        return None if math.isnan(f) or math.isinf(f) else f
    except ValueError:
        pass
    s = _CURRENCY_WORDS.sub("", s)
    m = _NUM_RE.match(s)
    if not m:
        return None
    sign, body, suffix = m.groups()
    suffix = suffix.strip()
    if suffix and (re.search(r"\d", suffix) or len(suffix) > 12):
        return None
    neg = sign in ("-", "−") or (s.startswith("(") and s.rstrip().endswith(")"))
    if not _valid_grouping(re.sub(r"[\s']", "", body)):
        return None
    body = body.replace(" ", "").replace(" ", "").replace("'", "").replace(" ", "")
    if "," in body and "." in body:
        if body.rfind(",") > body.rfind("."):
            body = body.replace(".", "").replace(",", ".")
        else:
            body = body.replace(",", "")
    elif "," in body:
        parts = body.split(",")
        if len(parts) > 2:
            body = body.replace(",", "")                       # 1,234,567
        elif decimal_comma is True or len(parts[1]) != 3 or decimal_comma is None and len(parts[0]) > 3:
            body = body.replace(",", ".")                      # 12,5
        else:
            body = body.replace(",", "")                       # 1,234 (thousands)
    elif body.count(".") > 1:
        body = body.replace(".", "")                           # 1.234.567
    elif decimal_comma is True and "." in body and len(body.split(".")[1]) == 3:
        body = body.replace(".", "")                           # 1.234 in a comma-decimal column
    try:
        f = float(body)
    except ValueError:
        return None
    if suffix == "%" or suffix.lower() in ("pct", "percent"):
        pass  # value already expressed in percent; unit handled by caller
    return -f if neg else f


_TRUE = frozenset({"true", "t", "yes", "y", "1", "bəli", "beli", "hə", "he", "var", "da", "on", "x"})
_FALSE = frozenset({"false", "f", "no", "n", "0", "xeyr", "yox", "off", "yoxdur"})


_TRUE_T = frozenset(transliterate(x) for x in _TRUE) | _TRUE
_FALSE_T = frozenset(transliterate(x) for x in _FALSE) | _FALSE


def parse_bool(v: Any) -> bool | None:
    if isinstance(v, (bool, np.bool_)):
        return bool(v)
    if isinstance(v, (int, float, np.integer, np.floating)) and not (isinstance(v, float) and math.isnan(v)):
        return bool(v) if v in (0, 1) else None
    if isinstance(v, str):
        t = v.strip()
        if len(t) > 6:
            return None
        s = transliterate(t)
        if s in _TRUE_T:
            return True
        if s in _FALSE_T:
            return False
    return None


# =============================================================================
# timezones
# =============================================================================
_OFFSET_RE = re.compile(r"^(?:utc|gmt)?\s*([+-])(\d{1,2})(?::?(\d{2}))?$", re.I)


def parse_tz(spec: str | tzinfo | None) -> tzinfo:
    """``'Asia/Baku'``, ``'+04:00'``, ``'UTC+4'``, ``'UTC'`` -> tzinfo (UTC on None)."""
    if spec is None or spec == "":
        return timezone.utc
    if isinstance(spec, tzinfo):
        return spec
    s = str(spec).strip()
    if s.upper() in ("UTC", "Z", "GMT"):
        return timezone.utc
    m = _OFFSET_RE.match(s.replace(" ", ""))
    if m:
        sign, hh, mm = m.groups()
        delta = timedelta(hours=int(hh), minutes=int(mm or 0))
        return timezone(-delta if sign == "-" else delta)
    try:
        return ZoneInfo(s)
    except (ZoneInfoNotFoundError, ValueError) as e:
        raise ValueError(f"unknown timezone {spec!r}") from e


_HEADER_TZ_RE = re.compile(r"(?<![a-z])(?:utc|gmt)\s*(?:([+\-−])\s*(\d{1,2})(?::?(\d{2}))?)?(?![a-z])", re.I)


def timezone_from_header(header: str) -> tzinfo | None:
    """Timezone stated in a column header: ``'Start (UTC)'`` -> UTC, ``'Başlama (UTC+4)'`` -> +04:00."""
    m = _HEADER_TZ_RE.search(str(header))
    if not m:
        return None
    sign, hh, mm = m.groups()
    if not hh:
        return timezone.utc
    delta = timedelta(hours=int(hh), minutes=int(mm or 0))
    return timezone(-delta if sign in ("-", "−") else delta)


def tz_name(tz: tzinfo) -> str:
    return getattr(tz, "key", None) or str(tz)


# =============================================================================
# timestamps
# =============================================================================
_ISO_RE = re.compile(
    r"^(\d{4})-(\d{1,2})-(\d{1,2})(?:[T ](\d{1,2}):(\d{2})(?::(\d{2})(?:[.,](\d{1,9}))?)?)?\s*(Z|UTC|GMT|[+-]\d{2}(?::?\d{2})?)?$",
    re.I,
)
_YMD_SLASH_RE = re.compile(r"^(\d{4})[/.](\d{1,2})[/.](\d{1,2})(?:[T ](\d{1,2}):(\d{2})(?::(\d{2}))?)?$")
_DMY_RE = re.compile(
    r"^(\d{1,2})([./-])(\d{1,2})\2(\d{2}|\d{4})(?:[ T,]+(\d{1,2}):(\d{2})(?::(\d{2}))?\s*([ap]\.?m\.?)?)?\s*(Z|[+-]\d{2}(?::?\d{2})?)?$",
    re.I,
)
_COMPACT_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})(?:[T ]?(\d{2})(\d{2})(\d{2})?)?$")
_NUMERIC_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?$")

TsKind = Literal["native", "iso", "ymd", "dmy", "mdy", "compact", "epoch_s", "epoch_ms", "epoch_us", "epoch_ns",
                 "excel_serial", "dateutil"]


@dataclass
class TsParseResult:
    """Outcome of parsing one column of timestamps."""

    values: list[datetime | None]
    n_values: int = 0                 # non-missing inputs
    n_ok: int = 0
    failures: list[int] = field(default_factory=list)   # positional indices that failed to parse
    kinds: Counter = field(default_factory=Counter)
    dayfirst: bool | None = None
    order_ambiguous: bool = False
    had_offsets: int = 0
    naive_count: int = 0
    tz_assumed: str | None = None

    @property
    def parse_rate(self) -> float:
        return self.n_ok / self.n_values if self.n_values else 0.0

    def notes(self) -> list[str]:
        out = []
        if self.kinds:
            out.append("formats: " + ", ".join(f"{k}={v}" for k, v in self.kinds.most_common()))
        if self.dayfirst is not None:
            out.append(("day-first" if self.dayfirst else "month-first") + " date order"
                       + (" (ambiguous: no day > 12 seen; separator convention used)" if self.order_ambiguous else " (detected from data)"))
        if self.had_offsets:
            out.append(f"{self.had_offsets} values carried UTC offsets and were converted to UTC")
        if self.naive_count and self.tz_assumed:
            out.append(f"{self.naive_count} naive values interpreted as {self.tz_assumed}")
        return out


def _epoch_kind(x: float) -> TsKind | None:
    a = abs(x)
    if 1e8 <= a < 1e11:
        return "epoch_s"
    if 1e11 <= a < 1e14:
        return "epoch_ms"
    if 1e14 <= a < 1e17:
        return "epoch_us"
    if 1e17 <= a < 1e20:
        return "epoch_ns"
    return None


_EPOCH_DIV = {"epoch_s": 1.0, "epoch_ms": 1e3, "epoch_us": 1e6, "epoch_ns": 1e9}
_EXCEL_EPOCH = datetime(1899, 12, 30)


def _offset_tz(s: str | None) -> tzinfo | None:
    if not s:
        return None
    s = s.upper()
    if s in ("Z", "UTC", "GMT"):
        return timezone.utc
    return parse_tz(s)


def _to_utc_naive(dt: datetime, naive_tz: tzinfo) -> tuple[datetime, bool]:
    """Return (utc-naive datetime, was_naive)."""
    if dt.tzinfo is None:
        if naive_tz is timezone.utc:
            return dt, True
        return dt.replace(tzinfo=naive_tz).astimezone(timezone.utc).replace(tzinfo=None), True
    return dt.astimezone(timezone.utc).replace(tzinfo=None), False


def _detect_order(strings: list[str]) -> tuple[bool | None, bool]:
    """Decide day-first vs month-first for ``a/b/yyyy`` style strings. Returns (dayfirst, ambiguous)."""
    first_gt = second_gt = 0
    seps: Counter = Counter()
    for s in strings:
        m = _DMY_RE.match(s)
        if not m:
            continue
        a, sep, b = int(m.group(1)), m.group(2), int(m.group(3))
        seps[sep] += 1
        if a > 12:
            first_gt += 1
        if b > 12:
            second_gt += 1
    if not seps:
        return None, False
    if first_gt and not second_gt:
        return True, False
    if second_gt and not first_gt:
        return False, False
    if first_gt and second_gt:
        return True, True  # inconsistent column: prefer day-first, flag ambiguity
    # no disambiguating value: European '.'/'-' => day-first, '/' => month-first (US convention)
    return seps.most_common(1)[0][0] != "/", True


def _mk(y: int, mo: int, d: int, hh: str | None = None, mi: str | None = None, ss: str | None = None,
        frac: str | None = None, ampm: str | None = None) -> datetime | None:
    if y < 100:
        y += 2000 if y < 70 else 1900
    h = int(hh) if hh else 0
    if ampm:
        a = ampm.lower().replace(".", "")
        if a == "pm" and h < 12:
            h += 12
        elif a == "am" and h == 12:
            h = 0
    us = int((frac or "0")[:6].ljust(6, "0")) if frac else 0
    try:
        return datetime(y, mo, d, h, int(mi) if mi else 0, int(ss) if ss else 0, us)
    except ValueError:
        return None


def parse_timestamp_value(v: Any, *, dayfirst: bool = True, allow_excel_serial: bool = False,
                          naive_tz: tzinfo = timezone.utc) -> tuple[datetime | None, TsKind | None, bool | None]:
    """Parse one value. Returns (utc-naive datetime | None, kind, was_naive)."""
    if is_missing(v):
        return None, None, None
    if isinstance(v, pd.Timestamp):
        v = v.to_pydatetime()
    if isinstance(v, np.datetime64):
        v = pd.Timestamp(v).to_pydatetime()
    if isinstance(v, datetime):
        dt, naive = _to_utc_naive(v, naive_tz)
        return dt, "native", naive
    if isinstance(v, date):
        return datetime.combine(v, time()), "native", True
    num: float | None = None
    if isinstance(v, (int, float, np.integer, np.floating)) and not isinstance(v, (bool, np.bool_)):
        num = float(v)
    elif isinstance(v, str) and _NUMERIC_RE.match(v.strip()):
        s = v.strip()
        m = _COMPACT_RE.match(s)
        if m and len(s) in (8, 12, 14):
            dt = _mk(int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4), m.group(5), m.group(6))
            if dt is not None and 1900 <= dt.year <= 2200:
                return dt, "compact", True
        num = float(s)
    if num is not None:
        if math.isnan(num):
            return None, None, None
        if 19000101 <= num <= 22001231 and float(num).is_integer():
            m = _COMPACT_RE.match(str(int(num)))
            dt = _mk(int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None
            if dt is not None:
                return dt, "compact", True
        k = _epoch_kind(num)
        if k:
            try:
                dt = datetime(1970, 1, 1) + timedelta(seconds=num / _EPOCH_DIV[k])
            except OverflowError:
                return None, None, None
            return dt, k, False  # epoch is UTC by definition
        if allow_excel_serial and 1000 <= num < 120000:
            return _EXCEL_EPOCH + timedelta(days=num), "excel_serial", True
        return None, None, None
    if not isinstance(v, str):
        return None, None, None
    s = v.strip()
    m = _ISO_RE.match(s)
    if m:
        y, mo, d, hh, mi, ss, frac, off = m.groups()
        dt = _mk(int(y), int(mo), int(d), hh, mi, ss, frac)
        if dt is None:
            return None, None, None
        tz = _offset_tz(off)
        if tz is not None:
            dt = dt.replace(tzinfo=tz)
        out, naive = _to_utc_naive(dt, naive_tz)
        return out, "iso", naive
    m = _YMD_SLASH_RE.match(s)
    if m:
        dt = _mk(int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4), m.group(5), m.group(6))
        if dt is None:
            return None, None, None
        out, naive = _to_utc_naive(dt, naive_tz)
        return out, "ymd", naive
    m = _DMY_RE.match(s)
    if m:
        a, _sep, b, y, hh, mi, ss, ampm, off = m.groups()
        d, mo = (int(a), int(b)) if dayfirst else (int(b), int(a))
        dt = _mk(int(y), mo, d, hh, mi, ss, None, ampm)
        if dt is None:
            return None, None, None
        tz = _offset_tz(off)
        if tz is not None:
            dt = dt.replace(tzinfo=tz)
        out, naive = _to_utc_naive(dt, naive_tz)
        return out, ("dmy" if dayfirst else "mdy"), naive
    # last resort: dateutil for month names ("15 Jan 2024 08:00", "Jan 15, 2024")
    if re.search(r"[A-Za-z]{3,}", s) and re.search(r"\d", s) and len(s) <= 40:
        try:
            from dateutil import parser as du

            dt = du.parse(s, dayfirst=dayfirst)
        except (ValueError, OverflowError):
            return None, None, None
        out, naive = _to_utc_naive(dt, naive_tz)
        return out, "dateutil", naive
    return None, None, None


def parse_timestamps(values: Iterable[Any], *, naive_tz: str | tzinfo | None = None,
                     allow_excel_serial: bool = False, dayfirst: bool | None = None) -> TsParseResult:
    """Parse a column. Day-first vs month-first is detected from the data unless given."""
    vals = list(values)
    tz = parse_tz(naive_tz) if not isinstance(naive_tz, tzinfo) else naive_tz
    strs = [v.strip() for v in vals if isinstance(v, str)]
    detected, ambiguous = _detect_order(strs) if dayfirst is None else (dayfirst, False)
    df = True if detected is None else detected
    res = TsParseResult(values=[None] * len(vals), dayfirst=detected, order_ambiguous=ambiguous)
    cache: dict[Any, tuple[datetime | None, TsKind | None, bool | None]] = {}
    for i, v in enumerate(vals):
        if is_missing(v):
            continue
        res.n_values += 1
        key = v if isinstance(v, (str, int, float)) else None
        if key is not None and key in cache:
            dt, kind, naive = cache[key]
        else:
            dt, kind, naive = parse_timestamp_value(v, dayfirst=df, allow_excel_serial=allow_excel_serial, naive_tz=tz)
            if key is not None and len(cache) < 200_000:
                cache[key] = (dt, kind, naive)
        if dt is None or not (1900 <= dt.year <= 2200):
            res.failures.append(i)
            continue
        res.values[i] = dt
        res.n_ok += 1
        res.kinds[kind] += 1
        if naive:
            res.naive_count += 1
        elif kind not in ("epoch_s", "epoch_ms", "epoch_us", "epoch_ns", "native"):
            res.had_offsets += 1
    if res.naive_count:
        res.tz_assumed = tz_name(tz)
    if "dmy" not in res.kinds and "mdy" not in res.kinds:
        res.dayfirst = None
        res.order_ambiguous = False
    return res


def timestamp_parse_rate(values: Iterable[Any], *, allow_excel_serial: bool = False, sample: int = 500) -> float:
    vals = [v for v in values if not is_missing(v)][:sample]
    if not vals:
        return 0.0
    r = parse_timestamps(vals, allow_excel_serial=allow_excel_serial)
    return r.parse_rate


# =============================================================================
# units
# =============================================================================
#: unit alias (after :func:`_unit_key`) -> canonical unit token
UNIT_ALIASES: dict[str, str] = {}
_UNIT_GROUPS: dict[str, list[str]] = {
    "degC": ["c", "°c", "degc", "deg c", "celsius", "℃", "dc", "°", "deg", "°с", "град", "градус с"],
    "degF": ["f", "°f", "degf", "deg f", "fahrenheit", "℉", "df"],
    "K": ["k", "kelvin", "°k", "degk"],
    "mm/s": ["mm/s", "mms", "mm_s", "mm/sec", "mmps", "mm s"],
    "in/s": ["in/s", "ips", "in_s", "inch/s", "in/sec", "inps"],
    "um": ["um", "µm", "micron", "microns", "mkm"],
    "g": ["g", "gforce", "g-force"],
    "bar": ["bar", "bars", "barg"],
    "mbar": ["mbar", "millibar"],
    "psi": ["psi", "psig", "lb/in2", "lbf/in2"],
    "kPa": ["kpa"],
    "MPa": ["mpa"],
    "Pa": ["pa", "pascal"],
    "atm": ["atm"],
    "A": ["a", "amp", "amps", "ampere", "amperes"],
    "mA": ["ma", "milliamp", "milliamps"],
    "rpm": ["rpm", "r/min", "1/min", "rev/min", "dövr/dəq", "dovr/deq", "об/мин"],
    "Hz": ["hz", "1/s"],
    "m3/h": ["m3/h", "m³/h", "m3h", "cmh", "m3/hr", "m3 h", "kubm/saat", "м3/ч", "м³/ч"],
    "l/min": ["l/min", "lpm", "lt/min", "l min", "л/мин"],
    "l/s": ["l/s", "lps"],
    "gpm": ["gpm", "gal/min"],
    "%": ["%", "pct", "percent", "%rh", "rh%", "faiz"],
    "min": ["min", "mins", "minute", "minutes", "dəq", "deq", "dəqiqə", "deqiqe", "dk", "minutlar", "мин", "минут"],
    "h": ["h", "hr", "hrs", "hour", "hours", "saat", "st", "ч", "час", "часы", "часов"],
    "s": ["s", "sec", "secs", "second", "seconds", "san", "saniyə", "saniye", "сек", "с"],
    "d": ["d", "day", "days", "gün", "gun", "сут", "дн", "дней"],
    "ms": ["ms", "msec", "millisecond", "milliseconds"],
}


def _unit_key(s: str) -> str:
    return re.sub(r"\s+", " ", str(s).strip().lower().replace("º", "°"))


for _canon, _aliases in _UNIT_GROUPS.items():
    for _a in _aliases:
        UNIT_ALIASES[_unit_key(_a)] = _canon
        UNIT_ALIASES[_unit_key(transliterate(_a))] = _canon
    UNIT_ALIASES[_unit_key(_canon)] = _canon

#: physical dimension of each canonical unit token
UNIT_DIMENSION: dict[str, str] = {
    "degC": "temperature", "degF": "temperature", "K": "temperature",
    "mm/s": "velocity", "in/s": "velocity", "um": "displacement", "g": "acceleration",
    "bar": "pressure", "mbar": "pressure", "psi": "pressure", "kPa": "pressure", "MPa": "pressure", "Pa": "pressure", "atm": "pressure",
    "A": "current", "mA": "current",
    "rpm": "rotation", "Hz": "frequency",
    "m3/h": "flow", "l/min": "flow", "l/s": "flow", "gpm": "flow",
    "%": "ratio",
    "min": "time", "h": "time", "s": "time", "d": "time", "ms": "time",
}

#: explicit conversion table: (from, to) -> f(x). Only these conversions are ever applied.
_LIN: dict[tuple[str, str], float] = {
    ("in/s", "mm/s"): 25.4,
    ("psi", "bar"): 0.0689475729, ("kPa", "bar"): 0.01, ("MPa", "bar"): 10.0, ("Pa", "bar"): 1e-5,
    ("mbar", "bar"): 1e-3, ("atm", "bar"): 1.01325,
    ("mA", "A"): 1e-3,
    ("l/min", "m3/h"): 0.06, ("l/s", "m3/h"): 3.6, ("gpm", "m3/h"): 0.227124707,
    ("h", "min"): 60.0, ("s", "min"): 1 / 60, ("d", "min"): 1440.0, ("ms", "min"): 1 / 60000,
    ("min", "h"): 1 / 60, ("s", "h"): 1 / 3600, ("d", "h"): 24.0, ("ms", "h"): 1 / 3.6e6,
    ("min", "s"): 60.0, ("h", "s"): 3600.0,
}
CONVERSIONS: dict[tuple[str, str], Callable[[float], float]] = {
    ("degF", "degC"): lambda x: (x - 32.0) * 5.0 / 9.0,
    ("K", "degC"): lambda x: x - 273.15,
    ("degC", "degF"): lambda x: x * 9.0 / 5.0 + 32.0,
}
for (_f, _t), _k in _LIN.items():
    CONVERSIONS[(_f, _t)] = (lambda k: (lambda x: x * k))(_k)

#: canonical unit per sensor ``measure`` category (canonical_schema sensor.unit note)
MEASURE_CANONICAL_UNIT: dict[str, str] = {
    "temperature": "degC", "vibration": "mm/s", "pressure": "bar", "current": "A",
    "speed": "rpm", "flow": "m3/h", "humidity": "%",
}
#: header keywords -> measure (EN + AZ, transliterated tokens)
MEASURE_KEYWORDS: dict[str, tuple[str, ...]] = {
    "temperature": ("temp", "temperature", "temperatur", "temperatura", "tmp", "istilik"),
    "vibration": ("vib", "vibr", "vibration", "vibrasiya", "titreme", "velocity", "vibratsiya"),
    "pressure": ("press", "pressure", "pres", "tezyiq", "davlenie"),
    "current": ("current", "amp", "amperage", "cereyan", "curr", "tok"),
    "speed": ("speed", "rpm", "rotation", "suret", "dovr", "skorost", "oboroty"),
    "flow": ("flow", "flowrate", "axin", "serf", "raskhod"),
    "humidity": ("humidity", "rh", "rutubet", "nem", "vlazhnost"),
}


def canonical_unit(u: Any) -> str | None:
    """Map a raw unit string to a canonical unit token (``'°F' -> 'degF'``), or None."""
    if u is None or (isinstance(u, float) and math.isnan(u)):
        return None
    k = _unit_key(str(u))
    if not k:
        return None
    if k in UNIT_ALIASES:
        return UNIT_ALIASES[k]
    k2 = _unit_key(transliterate(k))
    if k2 in UNIT_ALIASES:
        return UNIT_ALIASES[k2]
    k3 = k2.replace(" ", "").replace("_", "/")
    return UNIT_ALIASES.get(k3)


def convert(value: float | None, from_unit: str | None, to_unit: str | None) -> float | None:
    """Convert with the explicit table. Raises ``KeyError`` for unsupported conversions."""
    if value is None or from_unit is None or to_unit is None or from_unit == to_unit:
        return value
    return CONVERSIONS[(from_unit, to_unit)](value)


def can_convert(from_unit: str | None, to_unit: str | None) -> bool:
    return from_unit is None or to_unit is None or from_unit == to_unit or (from_unit, to_unit) in CONVERSIONS


def detect_measure(header: str) -> str | None:
    toks = set(norm_key(header).split("_"))
    joined = norm_key(header)
    for measure, kws in MEASURE_KEYWORDS.items():
        for kw in kws:
            if kw in toks or (len(kw) >= 5 and kw in joined):
                return measure
    return None


# trailing unit tokens in snake_case headers: (token sequence, canonical unit)
_SUFFIX_UNITS: list[tuple[tuple[str, ...], str]] = [
    (("deg", "f"), "degF"), (("deg", "c"), "degC"), (("degf",), "degF"), (("degc",), "degC"),
    (("fahrenheit",), "degF"), (("celsius",), "degC"), (("kelvin",), "K"),
    (("mm", "s"), "mm/s"), (("mms",), "mm/s"), (("in", "s"), "in/s"), (("ips",), "in/s"),
    (("psi",), "psi"), (("psig",), "psi"), (("bar",), "bar"), (("barg",), "bar"), (("kpa",), "kPa"), (("mpa",), "MPa"),
    (("mbar",), "mbar"),
    (("amps",), "A"), (("amp",), "A"), (("ma",), "mA"), (("rpm",), "rpm"), (("hz",), "Hz"),
    (("m3", "h"), "m3/h"), (("m3h",), "m3/h"), (("l", "min"), "l/min"), (("lpm",), "l/min"), (("gpm",), "gpm"),
    (("pct",), "%"), (("percent",), "%"),
    (("min",), "min"), (("mins",), "min"), (("minutes",), "min"), (("minute",), "min"), (("deq",), "min"), (("deqiqe",), "min"),
    (("h",), "h"), (("hr",), "h"), (("hrs",), "h"), (("hours",), "h"), (("hour",), "h"), (("saat",), "h"), (("chas",), "h"),
    (("sec",), "s"), (("secs",), "s"), (("seconds",), "s"), (("s",), "s"), (("saniye",), "s"),
    (("days",), "d"), (("day",), "d"), (("gun",), "d"),
]
_TEMP_LETTER = {"f": "degF", "c": "degC", "k": "K"}


def unit_from_header(header: str) -> str | None:
    """Detect a unit from a column header: ``'Temp (°F)'``, ``'pressure_psi'``, ``'vib [in/s]'``, ``'temp_f'``."""
    for content in bracket_contents(str(header)):
        u = canonical_unit(content)
        if u:
            return u
    toks = [t for t in norm_key(header).split("_") if t]
    if len(toks) < 2:
        return None
    if "per" in toks[-3:-1] or re.search(r"/\s*[^\W\d_]+\s*$", strip_brackets_text(str(header))):
        return None          # a rate ("Shifts/Day", "units per hour"), not a unit of the value itself
    for seq, unit in _SUFFIX_UNITS:
        n = len(seq)
        if len(toks) > n and tuple(toks[-n:]) == seq:
            # single-letter / time suffixes are only trusted with a supporting keyword
            if unit in ("s", "h") and not any(t in toks for t in ("duration", "time", "downtime", "runtime", "labor",
                                                                   "labour", "elapsed", "muddet", "vaxt", "stop", "repair",
                                                                   "dlitelnost", "vremya", "prostoy")):
                continue
            return unit
    last = toks[-1]
    if last in _TEMP_LETTER and detect_measure(header) == "temperature":
        return _TEMP_LETTER[last]
    return None


@lru_cache(maxsize=65536)
def strip_unit_tokens(key: str) -> str:
    """Remove trailing unit tokens from a normalized header key (``'temp_deg_f' -> 'temp'``)."""
    toks = [t for t in key.split("_") if t]
    changed = True
    while changed and len(toks) > 1:
        changed = False
        for seq, _unit in _SUFFIX_UNITS:
            n = len(seq)
            if len(toks) > n and tuple(toks[-n:]) == seq:
                toks = toks[:-n]
                changed = True
                break
        if not changed and len(toks) > 1 and toks[-1] in _TEMP_LETTER and detect_measure("_".join(toks[:-1])) == "temperature":
            toks = toks[:-1]
            changed = True
    return "_".join(toks)


def target_unit_for_column(column: str, declared_unit: str | None) -> str | None:
    """Canonical unit a canonical numeric column must be stored in (``duration_min -> 'min'``)."""
    if declared_unit in ("min", "h", "s", "d"):
        return declared_unit
    if column.endswith("_min"):
        return "min"
    if column.endswith("_hours") or column.endswith("_h"):
        return "h"
    return None


# =============================================================================
# categories
# =============================================================================
CATEGORY_SYNONYMS: dict[str, tuple[str, ...]] = {
    "planned": ("planned", "plan", "scheduled", "planli", "planlı", "planlaşdırılmış", "planlasdirilmis", "p", "pm",
                "planned stop", "changeover", "setup", "план", "плановый", "плановая", "плановый простой"),
    "unplanned": ("unplanned", "unscheduled", "breakdown", "failure", "plansiz", "plansız", "qəza", "qeza", "u", "emergency",
                  "unplanned stop", "gözlənilməz", "gozlenilmez", "nasazlıq", "nasazliq", "внеплан", "внеплановый",
                  "внеплановая", "аварийный", "авария"),
    "corrective": ("corrective", "repair", "breakdown", "cm", "reactive", "düzəldici", "duzeldici", "təmir", "temir",
                   "qəza təmiri", "emergency", "ремонт", "аварийный ремонт", "корректирующее", "внеплановый ремонт"),
    "preventive": ("preventive", "preventative", "pm", "scheduled", "planned maintenance", "profilaktik", "planlı təmir",
                   "planli temir", "planned", "ппр", "профилактика", "планово-предупредительный", "плановое то",
                   "техобслуживание"),
    "predictive": ("predictive", "pdm", "condition based", "condition-based", "cbm", "proqnozlaşdırıcı", "proqnozlasdirici"),
    "inspection": ("inspection", "check", "audit", "yoxlama", "baxış", "baxis", "insp", "осмотр", "инспекция", "проверка"),
    "open": ("open", "new", "created", "released", "requested", "pending", "açıq", "aciq", "yeni", "новый", "новая",
             "открыт", "открыта", "создан"),
    "in_progress": ("in_progress", "in progress", "in work", "in_work", "started", "ongoing", "wip", "active",
                    "icrada", "icra olunur", "в работе", "выполняется"),
    "completed": ("completed", "complete", "closed", "done", "finished", "tamamlanıb", "tamamlanib", "bağlı", "bagli",
                  "закрыт", "закрыта", "выполнен", "выполнена", "завершен", "завершена"),
    "cancelled": ("cancelled", "canceled", "void", "voided", "rejected", "ləğv", "legv", "ləğv edilib", "отменен",
                  "отменена", "аннулирован"),
    "low": ("low", "minor", "l", "aşağı", "asagi", "kiçik", "kicik", "1", "низкий", "низкая"),
    "medium": ("medium", "med", "moderate", "m", "orta", "2", "средний", "средняя"),
    "high": ("high", "major", "h", "yüksək", "yuksek", "böyük", "boyuk", "3", "высокий", "высокая"),
    "critical": ("critical", "crit", "severe", "kritik", "çox yüksək", "cox yuksek", "4", "критический", "критичный"),
    "pass": ("pass", "passed", "ok", "accept", "accepted", "conforming", "good", "keçdi", "kecdi", "uyğun", "uygun", "qəbul",
             "qebul", "p", "годен", "соответствует", "норма"),
    "fail": ("fail", "failed", "nok", "not ok", "n.ok", "reject", "rejected", "nonconforming", "non-conforming",
             "uyğunsuz", "uygunsuz", "rədd", "redd", "keçmədi", "kecmedi", "f", "не годен", "несоответствие",
             "брак"),
    "conditional": ("conditional", "hold", "on hold", "concession", "deviation", "şərti", "serti", "conditionally accepted",
                    "условно", "условно годен", "карантин"),
    "feeds": ("feeds", "feed", "material flow", "material", "upstream", "flow", "qidalandırır", "qidalandirir",
              "поток продукта", "поток материала", "подача"),
    "supplies_utility": ("supplies_utility", "utility", "supplies utility", "supplies", "supply", "təchizat", "techizat",
                         "энергоноситель", "энергоснабжение", "снабжение", "утилиты"),
    "backup_for": ("backup_for", "backup", "standby", "redundant", "ehtiyat", "резерв", "резервный"),
    "temperature": MEASURE_KEYWORDS["temperature"] + ("t",),
    "vibration": MEASURE_KEYWORDS["vibration"],
    "pressure": MEASURE_KEYWORDS["pressure"] + ("p",),
    "current": MEASURE_KEYWORDS["current"],
    "speed": MEASURE_KEYWORDS["speed"],
    "flow": MEASURE_KEYWORDS["flow"],
    "humidity": MEASURE_KEYWORDS["humidity"],
    "A": ("a", "high", "critical", "yüksək", "kritik", "1"),
    "B": ("b", "medium", "orta", "2"),
    "C": ("c", "low", "aşağı", "3"),
}


@lru_cache(maxsize=256)
def _category_lookup(allowed: tuple[str, ...]) -> dict[str, str]:
    """Normalized synonym -> allowed value, restricted to the column's allowed list.

    Exact allowed values win over synonyms; a synonym claimed by two allowed values
    (e.g. ``pm`` for planned/preventive in one list) is dropped as ambiguous.
    """
    out: dict[str, str] = {}
    claimed: Counter = Counter()
    for a in allowed:
        for k in {norm_key(syn) for syn in CATEGORY_SYNONYMS.get(a, ())}:
            claimed[k] += 1
    for a in allowed:
        for syn in CATEGORY_SYNONYMS.get(a, ()):
            k = norm_key(syn)
            if claimed[k] == 1:
                out.setdefault(k, a)
    for a in allowed:
        out[norm_key(a)] = a
    return out


def normalize_category(v: Any, allowed: tuple[str, ...] = ()) -> tuple[str | None, bool]:
    """Returns (normalized value, recognized). Unrecognized values are kept (stripped), never invented."""
    if is_missing(v):
        return None, True
    s = re.sub(r"\s+", " ", str(v).strip())
    if isinstance(v, float) and v.is_integer():
        s = str(int(v))
    if not allowed:
        return s, True
    lookup = _category_lookup(tuple(allowed))
    k = norm_key(s)
    if k in lookup:
        return lookup[k], True
    # prefix words like "Unplanned - bearing" / "Planned (PM)"
    first = k.split("_")[0] if k else ""
    if first in lookup and len(first) > 2:
        return lookup[first], True
    # unambiguous abbreviation: "COND" -> conditional, "PREV" -> preventive
    if len(k) >= 3:
        hits = {v for syn, v in lookup.items() if syn.startswith(k)}
        if len(hits) == 1:
            return hits.pop(), True
    from rapidfuzz import fuzz, process

    best = process.extractOne(k, list(lookup), scorer=fuzz.ratio, score_cutoff=88)
    if best and len(k) > 3:
        return lookup[best[0]], True
    return s, False


def format_text(v: Any) -> str | None:
    """Verbatim textual representation used for raw tables and text columns."""
    if is_missing(v):
        return None
    if isinstance(v, str):
        return v.strip()
    if isinstance(v, (bool, np.bool_)):
        return "true" if v else "false"
    if isinstance(v, (float, np.floating)):
        f = float(v)
        return str(int(f)) if f.is_integer() and abs(f) < 1e15 else repr(f)
    if isinstance(v, (int, np.integer)):
        return str(int(v))
    if isinstance(v, pd.Timestamp):
        v = v.to_pydatetime()
    if isinstance(v, datetime):
        return v.isoformat(sep=" ") if v.time() != time() or v.tzinfo else v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, (list, tuple)):
        return "|".join(x for x in (format_text(i) for i in v) if x is not None)
    return str(v)


def format_id(v: Any) -> str | None:
    """Identifier text: ``12.0 -> '12'``, whitespace collapsed."""
    t = format_text(v)
    return re.sub(r"\s+", " ", t) if t is not None else None
