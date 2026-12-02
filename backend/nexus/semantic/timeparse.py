"""Resolve English and Azerbaijani time expressions to half-open ``[start, end)`` intervals.

All relative expressions are anchored to an explicit ``as_of`` datetime (the warehouse's
latest event time by default, see the semantic layer's temporal section), never to the
wall clock, so answers are reproducible.

Supported (EN / AZ, case- and diacritic-insensitive, AZ case suffixes tolerated)::

    today / bu gün, bugün          yesterday / dünən          day before yesterday / srağagün
    this|last week / bu|ötən|keçən həftə       past week / son həftə (rolling 7 days)
    this|last month / bu|ötən|keçən ay         this|last year / bu|ötən|keçən il
    this|last quarter / bu|ötən rüb            Q3 2026, 2026 Q3, 3rd quarter, 3-cü rüb, III rüb
    last N days|weeks|months|hours / son N gün|həftə|ay|saat (rolling, incl. as_of's day)
    N days ago / N gün əvvəl                   week 47 / 47-ci həftə (ISO week)
    November, noyabrda, oktyabr ayında, November 2026, 2026 noyabr
    2026-11-29, 29.11.2026, 29 November (2026), November 29, 29 noyabr(da), 1-5 noyabr
    in 2025 / 2025-ci ildə        Monday / bazar ertəsi (most recent on or before as_of)
    ranges: "from X to Y", "X - Y", "between X and Y", "X-dən Y-dək", "X ilə Y arasında"
    since X / X-dən bəri

Conventions (documented, deterministic):
* weeks start on Monday; "last week" is the previous calendar week, "past week" /
  "son həftə" and "last N days" are rolling windows that INCLUDE as_of's day;
* a month or day without a year is the most recent occurrence not after as_of;
* bare "may" is treated as the month only with date context (a day, a year, "ayı",
  an AZ suffix, or a preposition like "in"/"during"), because it is also an English verb;
* numeric dates with dots or slashes are day-first (29.11.2026), ISO is year-first.
"""
from __future__ import annotations

import re
from calendar import monthrange
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any, Callable, Iterator

from nexus.documents.textnorm import fold

__all__ = ["TimeRange", "parse_time_expressions", "resolve_time", "normalize_as_of"]


@dataclass(frozen=True)
class TimeRange:
    """Half-open interval ``[start, end)``. Unpacks as ``start, end, label = tr``."""

    start: datetime
    end: datetime
    label: str
    grain: str = "custom"          # day | week | month | quarter | year | rolling | hours | custom
    text: str = ""                 # matched text in the original input
    span: tuple[int, int] = (0, 0)

    def __iter__(self) -> Iterator[Any]:
        return iter((self.start, self.end, self.label))

    def contains(self, ts: datetime) -> bool:
        return self.start <= ts < self.end

    def to_dict(self) -> dict[str, Any]:
        return {"start": self.start.isoformat(), "end": self.end.isoformat(), "label": self.label,
                "grain": self.grain, "text": self.text}


# --------------------------------------------------------------------------- vocab

_MONTHS: dict[str, int] = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6, "july": 7, "august": 8,
    "september": 9, "october": 10, "november": 11, "december": 12,
    "yanvar": 1, "fevral": 2, "mart": 3, "aprel": 4, "iyun": 6, "iyul": 7, "avqust": 8,
    "sentyabr": 9, "oktyabr": 10, "noyabr": 11, "dekabr": 12,
}
_MONTH_ABBR: dict[str, int] = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "jun": 6, "jul": 7, "aug": 8, "sep": 9, "sept": 9,
    "oct": 10, "nov": 11, "dec": 12,
}
_MONTH_NAMES_EN = ["", "January", "February", "March", "April", "May", "June", "July", "August",
                   "September", "October", "November", "December"]
_NUM_WORDS: dict[str, int] = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
    "ten": 10, "eleven": 11, "twelve": 12, "fourteen": 14, "thirty": 30,
    "bir": 1, "iki": 2, "uc": 3, "dord": 4, "bes": 5, "alti": 6, "yeddi": 7, "sekkiz": 8, "doqquz": 9, "on": 10,
}
_ORD_Q: dict[str, int] = {"first": 1, "second": 2, "third": 3, "fourth": 4, "birinci": 1, "ikinci": 2,
                          "ucuncu": 3, "dorduncu": 4, "i": 1, "ii": 2, "iii": 3, "iv": 4}
_WEEKDAYS: dict[str, int] = {
    "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3, "friday": 4, "saturday": 5, "sunday": 6,
    "bazar ertesi": 0, "cersenbe axsami": 1, "cersenbe": 2, "cume axsami": 3, "cume": 4, "senbe": 5,
    "bazar gunu": 6,
}

_alt = lambda words: "|".join(sorted(words, key=len, reverse=True))  # noqa: E731
_MON_FULL = f"(?P<mon>{_alt(_MONTHS)})"
_MON_ANY = f"(?P<mon>{_alt(list(_MONTHS) + list(_MONTH_ABBR))})\\.?"
_AZ_SUF = r"(?P<suf>'?(?:yadek|yedek|adek|edek|ndan|nden|dan|den|nda|nde|da|de|dek|nin|nun|yin|yun|in|un|ya|ye|a|e|i|u))?"
_AY = r"(?P<ay>\s+ay(?:indan|inda|inin|dan|da|in|i|a)?)?"
_ORD = r"(?:-?(?:nci|ncu|ci|cu|st|nd|rd|th))?"
_NUM = rf"(?P<n>\d{{1,4}}|{_alt(_NUM_WORDS)})"
_ABL = re.compile(r"(?:ndan|nden|dan|den)$")


# --------------------------------------------------------------------------- calendar helpers

def normalize_as_of(as_of: Any = None) -> datetime:
    """``datetime`` as-is, ``date`` -> end of that day, ISO string parsed, ``None`` -> now()."""
    if as_of is None:
        return datetime.now().replace(microsecond=0)
    if isinstance(as_of, datetime):
        return as_of
    if isinstance(as_of, date):
        return datetime.combine(as_of, time(23, 59, 59))
    s = str(as_of).strip()
    try:
        dt = datetime.fromisoformat(s)
    except ValueError as e:
        raise ValueError(f"invalid as_of {as_of!r}") from e
    if len(s) <= 10:
        dt = datetime.combine(dt.date(), time(23, 59, 59))
    return dt


def _d(d: date) -> datetime:
    return datetime(d.year, d.month, d.day)


def _day(d: date) -> tuple[datetime, datetime]:
    return _d(d), _d(d) + timedelta(days=1)


def _week(d: date) -> tuple[datetime, datetime]:
    mon = d - timedelta(days=d.weekday())
    return _d(mon), _d(mon) + timedelta(days=7)


def _month(y: int, m: int) -> tuple[datetime, datetime]:
    s = datetime(y, m, 1)
    return s, (datetime(y + 1, 1, 1) if m == 12 else datetime(y, m + 1, 1))


def _quarter(y: int, q: int) -> tuple[datetime, datetime]:
    s = datetime(y, 3 * (q - 1) + 1, 1)
    return s, (datetime(y + 1, 1, 1) if q == 4 else datetime(y, 3 * q + 1, 1))


def _add_months(d: date, n: int) -> date:
    m0 = d.month - 1 + n
    y, m = d.year + m0 // 12, m0 % 12 + 1
    return date(y, m, min(d.day, monthrange(y, m)[1]))


def _safe_date(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def _num(s: str) -> int:
    return int(s) if s.isdigit() else _NUM_WORDS[s]


def _fmt_day(d: datetime) -> str:
    return d.strftime("%Y-%m-%d")


def _span_label(prefix: str, s: datetime, e: datetime) -> str:
    last = e - timedelta(days=1)
    if last.date() == s.date():
        return f"{prefix} ({_fmt_day(s)})"
    return f"{prefix} ({_fmt_day(s)}..{_fmt_day(last)})"


def _month_num(name: str) -> int:
    return _MONTHS.get(name) or _MONTH_ABBR[name.rstrip(".")]


def _infer_year_month(m: int, today: date) -> int:
    return today.year if m <= today.month else today.year - 1


def _infer_year_day(m: int, d: int, today: date) -> int:
    cand = _safe_date(today.year, m, d)
    return today.year if (cand is None or cand <= today) else today.year - 1


# --------------------------------------------------------------------------- patterns

Result = tuple[datetime, datetime, str, str] | None   # (start, end, label, grain)
Handler = Callable[[re.Match[str], datetime, str], Result]
_PATTERNS: list[tuple[re.Pattern[str], Handler]] = []


def _pat(regex: str) -> Callable[[Handler], Handler]:
    def deco(fn: Handler) -> Handler:
        _PATTERNS.append((re.compile(regex), fn))
        return fn
    return deco


@_pat(r"\b(?P<y>\d{4})[-/.](?P<m>\d{1,2})[-/.](?P<d>\d{1,2})\b")
def _iso(m: re.Match[str], now: datetime, text: str) -> Result:
    d = _safe_date(int(m["y"]), int(m["m"]), int(m["d"]))
    return (*_day(d), _fmt_day(_d(d)), "day") if d else None


@_pat(r"\b(?P<d>\d{1,2})[./](?P<m>\d{1,2})[./](?P<y>\d{4})\b")
def _dmy(m: re.Match[str], now: datetime, text: str) -> Result:
    d = _safe_date(int(m["y"]), int(m["m"]), int(m["d"]))
    return (*_day(d), _fmt_day(_d(d)), "day") if d else None


@_pat(rf"\b(?P<d1>\d{{1,2}}){_ORD}\s*(?:-|to|until|till|and|ile|ve)\s*(?P<d2>\d{{1,2}}){_ORD}\s+(?:of\s+)?{_MON_ANY}{_AZ_SUF}{_AY}(?:\s*,?\s*(?P<y>\d{{4}}))?\b")
def _day_range(m: re.Match[str], now: datetime, text: str) -> Result:
    mon = _month_num(m["mon"])
    y_txt = m.groupdict().get("y")
    y = int(y_txt) if y_txt else _infer_year_day(mon, int(m["d1"]), now.date())
    a, b = _safe_date(y, mon, int(m["d1"])), _safe_date(y, mon, int(m["d2"]))
    if not a or not b or b < a:
        return None
    return _d(a), _d(b) + timedelta(days=1), f"{_fmt_day(_d(a))}..{_fmt_day(_d(b))}", "custom"


@_pat(rf"\b(?P<d>\d{{1,2}}){_ORD}\s+(?:of\s+)?{_MON_ANY}{_AZ_SUF}(?:\s*,?\s*(?P<y>\d{{4}}))?\b")
def _day_month(m: re.Match[str], now: datetime, text: str) -> Result:
    mon = _month_num(m["mon"])
    y = int(m["y"]) if m["y"] else _infer_year_day(mon, int(m["d"]), now.date())
    d = _safe_date(y, mon, int(m["d"]))
    return (*_day(d), _fmt_day(_d(d)), "day") if d else None


@_pat(rf"\b{_MON_ANY}(?:in|un|nin|nun)?\s+(?P<d>\d{{1,2}})(?:st|nd|rd|th|-?[a-z]{{1,4}})?(?:\s*,?\s*(?P<y>\d{{4}}))?\b")
def _month_day(m: re.Match[str], now: datetime, text: str) -> Result:
    mon = _month_num(m["mon"])
    y = int(m["y"]) if m["y"] else _infer_year_day(mon, int(m["d"]), now.date())
    d = _safe_date(y, mon, int(m["d"]))
    return (*_day(d), _fmt_day(_d(d)), "day") if d else None


@_pat(rf"\b{_MON_ANY}(?:in|un|nin|nun)?\s+(?P<d1>\d{{1,2}})-?'?(?:ndan|nden|dan|den)\s+(?P<d2>\d{{1,2}})-?'?(?:[a-z]{{1,5}})?(?:\s+qeder)?\b")
def _month_day_range_az(m: re.Match[str], now: datetime, text: str) -> Result:
    return _day_range(m, now, text)


@_pat(rf"\b{_MON_ANY}{_AZ_SUF}{_AY}\s*,?\s*(?P<y>\d{{4}})\b")
def _month_year(m: re.Match[str], now: datetime, text: str) -> Result:
    mon, y = _month_num(m["mon"]), int(m["y"])
    return (*_month(y, mon), f"{_MONTH_NAMES_EN[mon]} {y}", "month")


@_pat(r"(?<![\d.])\b(?P<y>20\d{2}|19\d{2})[-/.](?P<m>0[1-9]|1[0-2])\b(?![-/.]\d)")
def _iso_month(m: re.Match[str], now: datetime, text: str) -> Result:
    """ISO month: "2026-10", "2026/10" (a full date 2026-10-14 is matched by the day patterns)."""
    mon, y = int(m["m"]), int(m["y"])
    return (*_month(y, mon), f"{_MONTH_NAMES_EN[mon]} {y}", "month")


@_pat(rf"\b(?P<y>\d{{4}})(?:-?(?:ci|cu)\s+il(?:in)?)?\s+{_MON_ANY}{_AZ_SUF}{_AY}\b")
def _year_month(m: re.Match[str], now: datetime, text: str) -> Result:
    mon, y = _month_num(m["mon"]), int(m["y"])
    return (*_month(y, mon), f"{_MONTH_NAMES_EN[mon]} {y}", "month")


@_pat(rf"\b{_MON_FULL}{_AZ_SUF}{_AY}\b")
def _month_only(m: re.Match[str], now: datetime, text: str) -> Result:
    name = m["mon"]
    if name == "may" and not m["suf"] and not m["ay"]:
        before = text[: m.start()][-12:]
        if not re.search(r"\b(?:in|during|since|of|for|until|through|from|by)\s+$", before):
            return None
    mon = _MONTHS[name]
    y = _infer_year_month(mon, now.date())
    return (*_month(y, mon), f"{_MONTH_NAMES_EN[mon]} {y}", "month")


# ---- quarters
def _q_result(y: int, q: int) -> Result:
    return (*_quarter(y, q), f"Q{q} {y}", "quarter")


def _infer_year_q(q: int, today: date) -> int:
    return today.year if q <= (today.month - 1) // 3 + 1 else today.year - 1


@_pat(r"\bq(?P<q>[1-4])(?:\s*[-/]?\s*(?P<y>\d{4}))?\b")
def _q1(m: re.Match[str], now: datetime, text: str) -> Result:
    q = int(m["q"])
    return _q_result(int(m["y"]) if m["y"] else _infer_year_q(q, now.date()), q)


@_pat(r"\b(?P<y>\d{4})\s*[-/]?\s*q(?P<q>[1-4])\b")
def _q2(m: re.Match[str], now: datetime, text: str) -> Result:
    return _q_result(int(m["y"]), int(m["q"]))


@_pat(r"\b(?P<q>[1-4]|first|second|third|fourth)(?:st|nd|rd|th)?\s+quarter(?:\s+(?:of\s+)?(?P<y>\d{4}))?\b")
def _q3(m: re.Match[str], now: datetime, text: str) -> Result:
    q = int(m["q"]) if m["q"].isdigit() else _ORD_Q[m["q"]]
    return _q_result(int(m["y"]) if m["y"] else _infer_year_q(q, now.date()), q)


@_pat(r"\b(?:(?P<y>\d{4})(?:-?(?:ci|cu))?\s+il\w{0,3}\s+)?(?P<q>[1-4]|iv|iii|ii|i|birinci|ikinci|ucuncu|dorduncu)(?:\s*-?\s*(?:nci|ncu|ci|cu))?\s+rub\w*\b")
def _q_az(m: re.Match[str], now: datetime, text: str) -> Result:
    q = int(m["q"]) if m["q"].isdigit() else _ORD_Q[m["q"]]
    return _q_result(int(m["y"]) if m["y"] else _infer_year_q(q, now.date()), q)


# ---- relative named periods
@_pat(r"\b(?:the\s+)?day\s+before\s+yesterday\b|\bs(?:i)?raga\s?gun\w*\b")
def _dby(m: re.Match[str], now: datetime, text: str) -> Result:
    s, e = _day(now.date() - timedelta(days=2))
    return s, e, _span_label("day before yesterday", s, e), "day"


@_pat(r"\byesterday\b|\bdunen\w*\b")
def _yesterday(m: re.Match[str], now: datetime, text: str) -> Result:
    s, e = _day(now.date() - timedelta(days=1))
    return s, e, _span_label("yesterday", s, e), "day"


@_pat(r"\btoday\b|\bbu\s?gun\w*\b")
def _today(m: re.Match[str], now: datetime, text: str) -> Result:
    s, e = _day(now.date())
    return s, e, _span_label("today", s, e), "day"


@_pat(r"\b(?:this|current)\s+week\b|\bbu\s+hefte\w*\b")
def _this_week(m: re.Match[str], now: datetime, text: str) -> Result:
    s, e = _week(now.date())
    return s, e, _span_label("this week", s, e), "week"


@_pat(r"\b(?:last|previous|prior)\s+week\b|\b(?:oten|kecen|evvelki)\s+hefte\w*\b")
def _last_week(m: re.Match[str], now: datetime, text: str) -> Result:
    s, e = _week(now.date() - timedelta(days=7))
    return s, e, _span_label("last week", s, e), "week"


@_pat(r"\b(?:the\s+)?past\s+week\b|\bson\s+hefte\w*\b")
def _past_week(m: re.Match[str], now: datetime, text: str) -> Result:
    e = _d(now.date()) + timedelta(days=1)
    s = e - timedelta(days=7)
    return s, e, _span_label("past 7 days", s, e), "rolling"


@_pat(r"\b(?:this|current)\s+month\b|\bbu\s+ay(?:in|da|dan|i)?\b")
def _this_month(m: re.Match[str], now: datetime, text: str) -> Result:
    s, e = _month(now.year, now.month)
    return s, e, f"this month ({_MONTH_NAMES_EN[now.month]} {now.year})", "month"


@_pat(r"\b(?:last|previous|prior)\s+month\b|\b(?:oten|kecen|evvelki)\s+ay(?:in|da|dan|i)?\b")
def _last_month(m: re.Match[str], now: datetime, text: str) -> Result:
    d = _add_months(now.date().replace(day=1), -1)
    s, e = _month(d.year, d.month)
    return s, e, f"last month ({_MONTH_NAMES_EN[d.month]} {d.year})", "month"


@_pat(r"\b(?:this|current)\s+quarter\b|\bbu\s+rub\w*\b")
def _this_q(m: re.Match[str], now: datetime, text: str) -> Result:
    q = (now.month - 1) // 3 + 1
    s, e, _, g = _q_result(now.year, q)  # type: ignore[misc]
    return s, e, f"this quarter (Q{q} {now.year})", g


@_pat(r"\b(?:last|previous|prior)\s+quarter\b|\b(?:oten|kecen|evvelki)\s+rub\w*\b")
def _last_q(m: re.Match[str], now: datetime, text: str) -> Result:
    q = (now.month - 1) // 3 + 1
    y, q = (now.year - 1, 4) if q == 1 else (now.year, q - 1)
    s, e, _, g = _q_result(y, q)  # type: ignore[misc]
    return s, e, f"last quarter (Q{q} {y})", g


@_pat(r"\b(?:this|current)\s+year\b|\bbu\s+il(?:in|de|den|i)?\b")
def _this_year(m: re.Match[str], now: datetime, text: str) -> Result:
    return datetime(now.year, 1, 1), datetime(now.year + 1, 1, 1), f"this year ({now.year})", "year"


@_pat(r"\b(?:last|previous|prior)\s+year\b|\b(?:oten|kecen|evvelki)\s+il(?:in|de|den|i)?\b")
def _last_year(m: re.Match[str], now: datetime, text: str) -> Result:
    y = now.year - 1
    return datetime(y, 1, 1), datetime(y + 1, 1, 1), f"last year ({y})", "year"


_UNIT_RE = r"(?P<u>hours?|days?|weeks?|months?|years?|saat\w*|gun\w*|hefte\w*|ay(?:da|dan|in|i|liq)?|il(?:de|den|in|i)?)"


def _unit(u: str) -> str:
    for key, unit in (("hour", "hour"), ("saat", "hour"), ("day", "day"), ("gun", "day"), ("week", "week"),
                      ("hefte", "week"), ("month", "month"), ("year", "year")):
        if u.startswith(key):
            return unit
    return "month" if u.startswith("ay") else "year"


@_pat(rf"\b(?:the\s+)?(?:last|past|previous|son|oten|kecen)\s+{_NUM}\s+{_UNIT_RE}\b")
def _last_n(m: re.Match[str], now: datetime, text: str) -> Result:
    n, unit = _num(m["n"]), _unit(m["u"])
    if n <= 0:
        return None
    if unit == "hour":
        return now - timedelta(hours=n), now, f"last {n} hours (until {now:%Y-%m-%d %H:%M})", "hours"
    e = _d(now.date()) + timedelta(days=1)
    if unit == "day":
        s = e - timedelta(days=n)
    elif unit == "week":
        s = e - timedelta(days=7 * n)
    elif unit == "month":
        s = _d(_add_months(e.date(), -n))
    else:
        s = _d(_add_months(e.date(), -12 * n))
    return s, e, _span_label(f"last {n} {unit}s", s, e), "rolling"


@_pat(rf"\b{_NUM}\s+(?P<u>days?|weeks?|months?|gun|hefte|ay)\s+(?:ago|evvel|once)\b")
def _ago(m: re.Match[str], now: datetime, text: str) -> Result:
    n, unit = _num(m["n"]), _unit(m["u"])
    today = now.date()
    if unit == "day":
        s, e = _day(today - timedelta(days=n))
        return s, e, _span_label(f"{n} days ago", s, e), "day"
    if unit == "week":
        s, e = _week(today - timedelta(days=7 * n))
        return s, e, _span_label(f"{n} weeks ago", s, e), "week"
    d = _add_months(today.replace(day=1), -n)
    s, e = _month(d.year, d.month)
    return s, e, f"{n} months ago ({_MONTH_NAMES_EN[d.month]} {d.year})", "month"


@_pat(r"\bweek\s+(?P<w>\d{1,2})(?:\s+(?:of\s+)?(?P<y>\d{4}))?\b|\b(?P<w2>\d{1,2})-?(?:nci|ncu|ci|cu)\s+hefte\w*\b")
def _iso_week(m: re.Match[str], now: datetime, text: str) -> Result:
    w = int(m["w"] or m["w2"])
    y = int(m["y"]) if m["y"] else now.isocalendar()[0]
    try:
        mon = date.fromisocalendar(y, w, 1)
    except ValueError:
        return None
    s, e = _week(mon)
    return s, e, _span_label(f"ISO week {w} {y}", s, e), "week"


@_pat(r"\b(?:in|during|for|year|since|of|from)\s+(?P<core>(?P<y>(?:19|20)\d{2}))\b|\b(?P<core2>(?P<y2>(?:19|20)\d{2})(?:-?(?:ci|cu))?\s+il\w{0,4})\b")
def _year(m: re.Match[str], now: datetime, text: str) -> Result:
    y = int(m["y"] or m["y2"])
    return datetime(y, 1, 1), datetime(y + 1, 1, 1), str(y), "year"


@_pat(rf"\b(?:(?P<mod>last|previous|this|on|oten|kecen|bu)\s+)?(?P<wd>{_alt(_WEEKDAYS)})\w{{0,4}}\b")
def _weekday(m: re.Match[str], now: datetime, text: str) -> Result:
    wd = _WEEKDAYS[re.sub(r"\s+", " ", m["wd"])]
    today = now.date()
    back = (today.weekday() - wd) % 7
    if back == 0 and m["mod"] in ("last", "previous", "oten", "kecen"):
        back = 7
    s, e = _day(today - timedelta(days=back))
    names = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
    return s, e, _span_label(names[wd], s, e), "day"


# --------------------------------------------------------------------------- driver

_RANGE_SEP = re.compile(r"\s*(?:-|to|till|until|through|thru|\.\.)\s*")
_AND_SEP = re.compile(r"\s*(?:and|ile|ve)\s*")
_ABL_SEP = re.compile(r"\s*-?'?(?:ndan|nden|dan|den)\s+")  # "2026-11-01-dən 2026-11-15-dək"


def _raw_matches(text: str, folded: str, now: datetime) -> list[TimeRange]:
    found: list[TimeRange] = []
    for rx, fn in _PATTERNS:
        for m in rx.finditer(folded):
            res = fn(m, now, folded)
            if res is None:
                continue
            s, e, label, grain = res
            core = next((g for g in ("core", "core2") if rx.groupindex.get(g) and m.group(g)), None)
            a, b = m.span(core) if core else m.span()
            found.append(TimeRange(start=s, end=e, label=label, grain=grain, text=text[a:b], span=(a, b)))
    # greedy: longest spans first, then earliest; drop overlaps
    found.sort(key=lambda r: (-(r.span[1] - r.span[0]), r.span[0]))
    accepted: list[TimeRange] = []
    for r in found:
        if all(r.span[1] <= x.span[0] or r.span[0] >= x.span[1] for x in accepted):
            accepted.append(r)
    accepted.sort(key=lambda r: r.span[0])
    return accepted


def parse_time_expressions(text: str, as_of: Any = None) -> list[TimeRange]:
    """All time expressions in ``text`` (ranges and "since" already combined), in text order."""
    now = normalize_as_of(as_of)
    if not text:
        return []
    folded = fold(text)
    singles = _raw_matches(text, folded, now)
    out: list[TimeRange] = []
    i = 0
    while i < len(singles):
        a = singles[i]
        before = folded[: a.span[0]][-20:]
        if i + 1 < len(singles):
            b = singles[i + 1]
            between = folded[a.span[1]: b.span[0]]
            after = folded[b.span[1]: b.span[1] + 25]
            is_range = bool(_RANGE_SEP.fullmatch(between)) or (
                bool(_AND_SEP.fullmatch(between))
                and (re.search(r"\bbetween\s*$", before) is not None or re.match(r"\s*arasind", after) is not None)
            ) or (between.strip() == "" and _ABL.search(fold(a.text)) is not None) or bool(
                _ABL_SEP.fullmatch(between))
            if is_range and b.end > a.start:
                lab = f"{a.label} – {b.label}"
                out.append(TimeRange(start=a.start, end=b.end, label=lab, grain="custom",
                                     text=text[a.span[0]: b.span[1]], span=(a.span[0], b.span[1])))
                i += 2
                continue
        after_a = folded[a.span[1]: a.span[1] + 15]
        if re.search(r"\b(?:since|from)\s*$", before) or re.match(
                r"\s*(?:-?'?(?:ndan|nden|dan|den))?\s*(?:beri|bu\s+yana)\b", after_a):
            end = _d(now.date()) + timedelta(days=1)
            if end > a.start:
                out.append(TimeRange(start=a.start, end=end, label=f"since {a.label}", grain="custom",
                                     text=a.text, span=a.span))
                i += 1
                continue
        out.append(a)
        i += 1
    return out


def resolve_time(text: str, as_of: Any = None) -> TimeRange | None:
    """The first time expression in ``text`` (after range combination), or ``None``."""
    found = parse_time_expressions(text, as_of)
    return found[0] if found else None


# ------------------------------------------------------------------------------------------ display (AZ)
_AZ_MONTHS = ["", "Yanvar", "Fevral", "Mart", "Aprel", "May", "İyun", "İyul", "Avqust", "Sentyabr", "Oktyabr",
              "Noyabr", "Dekabr"]
_AZ_PHRASES = [
    (r"\bday before yesterday\b", "srağagün"), (r"\byesterday\b", "dünən"), (r"\btoday\b", "bu gün"),
    (r"\bthis week\b", "bu həftə"), (r"\blast week\b", "ötən həftə"), (r"\bpast 7 days\b", "son 7 gün"),
    (r"\bthis month\b", "bu ay"), (r"\blast month\b", "ötən ay"), (r"\bthis quarter\b", "bu rüb"),
    (r"\blast quarter\b", "ötən rüb"), (r"\bthis year\b", "bu il"), (r"\blast year\b", "ötən il"),
    (r"\blast (\d+) hours \(until ([^)]+)\)", r"son \1 saat (\2 tarixinədək)"),
    (r"\blast (\d+) days?\b", r"son \1 gün"), (r"\blast (\d+) weeks?\b", r"son \1 həftə"),
    (r"\blast (\d+) months?\b", r"son \1 ay"), (r"\b(\d+) days ago\b", r"\1 gün əvvəl"),
    (r"\b(\d+) weeks ago\b", r"\1 həftə əvvəl"), (r"\b(\d+) months ago\b", r"\1 ay əvvəl"),
    (r"\bISO week\b", "ISO həftə"), (r"^since (.+)$", r"\1 tarixindən bəri"),
    (r"\bMonday\b", "Bazar ertəsi"), (r"\bTuesday\b", "Çərşənbə axşamı"), (r"\bWednesday\b", "Çərşənbə"),
    (r"\bThursday\b", "Cümə axşamı"), (r"\bFriday\b", "Cümə"), (r"\bSaturday\b", "Şənbə"), (r"\bSunday\b", "Bazar"),
]


def display_label(label: str | None, lang: str = "en") -> str | None:
    """A window label for people. Labels are built in English (stable for logs/tests); AZ answers show them in AZ.
    Only words change — dates and numbers are kept exactly."""
    if not label or lang != "az":
        return label
    out = label
    for pat, rep in _AZ_PHRASES:
        out = re.sub(pat, rep, out)
    for i, name in enumerate(_MONTH_NAMES_EN[1:], 1):
        out = re.sub(rf"\b{name}\b", _AZ_MONTHS[i], out)
    return out
