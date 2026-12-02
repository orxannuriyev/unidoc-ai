"""Dynamic measures: what can be calculated from the loaded data — not a fixed KPI list.

The governed KPIs (``kpi.py``) cover formulas that need domain logic (OEE, MTBF, ...). Every other quantitative
question is answered from what the canonical schema *says about the data*:

* **catalog** — measures are derived from column types and units: a count of records for every fact table; sums of
  additive columns (``units``, ``min``, ``h``, ``currency``); averages / min / max of intensive columns (prices,
  rates, readings — never summed); and value products whose units compose (``units`` × ``currency/units`` →
  ``currency``, on the same table or one reference hop away, e.g. order quantity × order price, scrap quantity ×
  product standard cost). Margins exist only where a price and a cost of the same quantity exist.
* **semantics** — the temporal roles of a table decide the basis: a table with a completion column (``done`` /
  ``end``) can be measured by when records were created (ordered, opened) or when they were completed (shipped,
  closed); snapshot tables (stock) are read at the latest snapshot, never summed over time; cancelled records
  (status values meaning cancelled) are excluded and counted; currencies are never added together; rows with
  missing inputs are excluded and counted.
* **resolution** — a question is matched to a fact table and measure through the schema vocabulary (table names,
  AZ labels, column names and synonyms, glossary), with inflection-aware matching.
* **execution** — SQL is generated from the catalog and always runs through the guarded, read-only executor with
  record lineage. Comparisons use an automatically chosen comparison period with like-for-like coverage.

Nothing here is specific to one dataset: new tables and columns of the canonical model are measurable as soon as
they carry a time column and typed / unit-annotated columns.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field

from nexus.core.evidence import (EvidenceKind, EvidenceRef, Finding, FindingStatus, ToolResult)

ADDITIVE_UNITS = {"units", "min", "h", "currency", "orders", "kg", "t", "l", "m3", "kwh", "pcs"}
_AZ_CHARS = re.compile(r"[əıöüğşçƏİÖÜĞŞÇ]")
# reference values (targets, limits, nominal rates) are not actuals: never the default measure of a table
_REFERENCE_PREFIX = ("planned", "plan_", "target", "safety", "normal", "nominal", "min_", "max_", "late_penalty")
_CANCELLED = re.compile(r"cancel|void|annul|l[əe]ğv|legv|отмен|аннул|storn|deleted", re.I)
_WORD_AZ = {"qty": "miqdar", "quantity": "miqdar", "price": "qiymət", "cost": "xərc", "value": "dəyər",
            "duration": "müddət", "count": "say", "hours": "saat", "min": "dəqiqə"}
_EN_MONTHS = ["", "January", "February", "March", "April", "May", "June", "July", "August", "September",
              "October", "November", "December"]


def _lit(v: Any) -> str:
    return "'" + str(v).replace("'", "''") + "'"


def _human(name: str) -> str:
    return name.replace("_", " ").strip()


def _az_word(sem: Any, table: str, col: str) -> str:
    c = sem.canonical.tables[table].columns[col]
    for s in c.synonyms or []:
        if _AZ_CHARS.search(s) or s in _WORD_AZ.values():
            return s.replace("_", " ")
    for k, v in _WORD_AZ.items():
        if k in col.split("_"):
            return v
    return _human(col)


def _lower(s: str) -> str:
    return s.replace("İ", "i").replace("I", "ı").lower() if (_AZ_CHARS.search(s) or "İ" in s) else s.lower()


def _table_label(sem: Any, table: str, lang: str) -> str:
    info = sem.entities.get(table) if getattr(sem, "entities", None) else None
    if lang == "az" and info is not None and info.label_az:
        return info.label_az
    return _human(table)


# ===================================================================================================== catalog
@dataclass
class Measure:
    key: str
    table: str
    kind: Literal["count", "column", "product", "margin"]
    expr: str | None
    unit: str
    additive: bool
    role: str                       # count | quantity | value | cost | margin | duration | price | rate | reading
    inputs: list[str]
    joins: list[str] = field(default_factory=list)
    currency: str | None = None     # SQL expression giving the currency of the value
    currency_check: str | None = None
    label_en: str = ""
    label_az: str = ""
    formula: str = ""

    def label(self, lang: str) -> str:
        return self.label_az if lang == "az" else self.label_en


def _ref(col: Any) -> tuple[str, str] | None:
    r = getattr(col, "references", None)
    if not r:
        return None
    if isinstance(r, (list, tuple)) and len(r) == 2 and all(isinstance(x, str) for x in r):
        return r[0], r[1]
    s = str(r[0] if isinstance(r, (list, tuple)) else r)
    a, _, b = s.partition(".")
    return a, b or f"{a}_id"


def fact_tables(sem: Any) -> list[str]:
    out = []
    for name, t in sem.canonical.tables.items():
        if name in getattr(sem, "temporal", {}) or t.time_column:
            out.append(name)
    return out


def _role(sem: Any, table: str, col: str) -> tuple[str, str, bool] | None:
    c = sem.canonical.tables[table].columns[col]
    if c.type not in ("float", "int"):
        return None
    unit = (getattr(c, "unit", None) or "").strip()
    words = " ".join([col, *(c.synonyms or [])]).lower()
    if col.endswith("_id") or col in ("process_step", "shifts_per_day"):
        return None
    if not unit:
        return ("reading", "", False)
    if "/" in unit:
        if unit.startswith("currency/"):
            return ("cost" if re.search(r"cost|xərc|maya", words) else "price", unit, False)
        return ("rate", unit, False)
    if unit == "currency":
        return ("cost" if re.search(r"cost|xərc|maya|expense", words) else "value", unit, True)
    if unit in ("min", "h"):
        return ("duration", unit, True)
    return ("quantity", unit, unit in ADDITIVE_UNITS)


def _norm_unit(u: str) -> str:
    u = u.strip().lower()
    return {"unit": "units", "pc": "units", "pcs": "units", "piece": "units", "pieces": "units", "ea": "units"}.get(u, u)


def _per(unit: str) -> tuple[str, str] | None:
    """'currency/unit' -> ('currency', 'units')"""
    if "/" not in unit:
        return None
    a, b = unit.split("/", 1)
    return _norm_unit(a), _norm_unit(b)


def catalog(sem: Any) -> dict[str, list[Measure]]:
    key = id(sem)
    hit = _CATALOG_CACHE.get(key)
    if hit is not None:
        return hit
    out: dict[str, list[Measure]] = {}
    for table in fact_tables(sem):
        t = sem.canonical.tables[table]
        tl_en, tl_az = _table_label(sem, table, "en"), _table_label(sem, table, "az")
        ms: list[Measure] = [Measure(f"{table}.count", table, "count", None, "records", True, "count", [],
                                     label_en=f"number of {tl_en} records", label_az=f"{tl_az} qeydlərinin sayı",
                                     formula=f"count of {table} records")]
        own_cur = "t.currency" if "currency" in t.columns else None
        quantities: list[str] = []
        for col in t.columns:
            r = _role(sem, table, col)
            if not r:
                continue
            role, unit, additive = r
            ms.append(Measure(f"{table}.{col}", table, "column", f"t.{col}", unit or "value", additive, role,
                              [f"{table}.{col}"], currency=own_cur if unit.startswith("currency") else None,
                              label_en=_human(col), label_az=_az_word(sem, table, col), formula=f"{table}.{col}"))
            if role == "quantity" and additive and _norm_unit(unit) == "units" and not col.startswith(_REFERENCE_PREFIX):
                quantities.append(col)
        # value products: quantity (units) x per-unit money column, here or one reference hop away
        per_unit: list[tuple[str, str, str, str | None, list[str]]] = []   # (table, col, role, currency, joins)
        for col in t.columns:
            r = _role(sem, table, col)
            if r and _per(r[1]) == ("currency", "units"):
                per_unit.append((table, col, r[0], own_cur, []))
        own_roles = {p[2] for p in per_unit}
        for col, c in t.columns.items():
            ref = _ref(c)
            if not ref or ref[0] not in sem.canonical.tables or ref[0] == table:
                continue
            rt = sem.canonical.tables[ref[0]]
            alias = f"j_{ref[0]}"
            join = f"LEFT JOIN main.{ref[0]} {alias} ON {alias}.{ref[1]} = t.{col}"
            for rc in rt.columns:
                r = _role(sem, ref[0], rc)
                if r and _per(r[1]) == ("currency", "units") and r[0] not in own_roles:   # the transaction's own price wins
                    per_unit.append((ref[0], rc, r[0], f"{alias}.currency" if "currency" in rt.columns else None, [join]))
        for q in quantities:
            q_az = _az_word(sem, table, q)
            for (pt, pc, prole, pcur, joins) in per_unit:
                alias = "t" if pt == table else f"j_{pt}"
                src_en = "" if pt == table else f"{_human(pt)} "
                src_az = "" if pt == table else f"{_table_label(sem, pt, 'az').lower()} "
                role = "value" if prole == "price" else "cost"
                ms.append(Measure(
                    f"{table}.{q}*{pt}.{pc}", table, "product", f"t.{q} * {alias}.{pc}", "currency", True, role,
                    [f"{table}.{q}", f"{pt}.{pc}"], joins=list(joins), currency=pcur,
                    label_en=f"{_human(q)} × {src_en}{_human(pc)}", label_az=f"{q_az} × {src_az}{_az_word(sem, pt, pc)}",
                    formula=f"Σ {table}.{q} × {pt}.{pc}"))
            prices = [p for p in per_unit if p[2] == "price"]
            costs = [p for p in per_unit if p[2] == "cost"]
            for (pt, pc, _, pcur, pj) in prices[:1]:
                for (ct, cc, _, ccur, cj) in costs[:1]:
                    pa = "t" if pt == table else f"j_{pt}"
                    ca = "t" if ct == table else f"j_{ct}"
                    check = f"coalesce({pcur}, '') = coalesce({ccur}, '')" if pcur and ccur and pcur != ccur else None
                    ms.append(Measure(
                        f"{table}.{q}*({pt}.{pc}-{ct}.{cc})", table, "margin", f"t.{q} * ({pa}.{pc} - {ca}.{cc})",
                        "currency", True, "margin", [f"{table}.{q}", f"{pt}.{pc}", f"{ct}.{cc}"],
                        joins=list(dict.fromkeys(pj + cj)), currency=pcur, currency_check=check,
                        label_en=f"gross margin ({_human(q)} × ({_human(pc)} − {_human(cc)}))",
                        label_az=f"ümumi marja ({q_az} × ({_az_word(sem, pt, pc)} − {_az_word(sem, ct, cc)}))",
                        formula=f"Σ {table}.{q} × ({pt}.{pc} − {ct}.{cc})"))
        out[table] = ms
    _CATALOG_CACHE[key] = out
    return out


_CATALOG_CACHE: dict[int, dict[str, list[Measure]]] = {}


def find_measure(sem: Any, key: str) -> Measure | None:
    for ms in catalog(sem).values():
        for m in ms:
            if m.key == key:
                return m
    return None


# ================================================================================================ periods
def _dt(v: Any) -> datetime | None:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.replace(tzinfo=None)
    try:
        return datetime.fromisoformat(str(v).replace("Z", "")).replace(tzinfo=None)
    except ValueError:
        return None


def _shift_months(d: datetime, n: int) -> datetime:
    m = d.month - 1 + n
    y = d.year + m // 12
    m = m % 12 + 1
    import calendar
    return d.replace(year=y, month=m, day=min(d.day, calendar.monthrange(y, m)[1]))


def _to_utc(local: datetime, tz: str | None) -> datetime:
    if not tz or tz == "UTC":
        return local
    try:
        from zoneinfo import ZoneInfo
        return local.replace(tzinfo=ZoneInfo(tz)).astimezone(timezone.utc).replace(tzinfo=None)
    except Exception:  # noqa: BLE001
        return local


def _period_label(s: datetime, e: datetime) -> str:
    if s.day == 1 and s.hour == 0 and _shift_months(s, 1) == e:
        return f"{_EN_MONTHS[s.month]} {s.year}"
    last = e - timedelta(days=1)
    return s.strftime("%Y-%m-%d") if last.date() == s.date() else f"{s:%Y-%m-%d}..{last:%Y-%m-%d}"


def make_window(ls: datetime, le: datetime, tz: str | None, label: str | None = None, grain: str | None = None) -> dict[str, Any]:
    return {"start": _to_utc(ls, tz).isoformat(), "end": _to_utc(le, tz).isoformat(), "local_start": ls.isoformat(),
            "local_end": le.isoformat(), "timezone": tz or "UTC", "label": label or _period_label(ls, le), "grain": grain}


def local_bounds(w: dict[str, Any]) -> tuple[datetime, datetime]:
    return _dt(w.get("local_start") or w.get("start")), _dt(w.get("local_end") or w.get("end"))  # type: ignore[return-value]


def comparison_window(w: dict[str, Any], kind: str = "previous") -> dict[str, Any]:
    """The period a change is measured against: the previous period of the same kind (previous calendar month /
    quarter / year, previous week, previous day, or the same length immediately before), or the same period one
    year earlier (``kind='yoy'``)."""
    ls, le = local_bounds(w)
    tz = w.get("timezone")
    grain = w.get("grain")
    month_aligned = ls.day == 1 and ls.hour == 0 and le.day == 1 and le.hour == 0
    if kind == "yoy":
        ps, pe = _shift_months(ls, -12), _shift_months(le, -12)
    elif month_aligned and grain in ("month", "quarter", "year", None, "custom"):
        n = (le.year - ls.year) * 12 + le.month - ls.month
        ps, pe = _shift_months(ls, -n), ls
    else:
        d = le - ls
        ps, pe = ls - d, ls
    return make_window(ps, pe, tz, grain=grain)


def latest_period(as_of: Any, tz: str | None = None) -> dict[str, Any]:
    """No period asked: the calendar month that contains the data's as-of time."""
    a = (_dt(as_of) or datetime.utcnow()) - timedelta(seconds=1)
    if tz and tz != "UTC":
        try:
            from zoneinfo import ZoneInfo
            a = a.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(tz)).replace(tzinfo=None)
        except Exception:  # noqa: BLE001
            pass
    s = a.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return make_window(s, _shift_months(s, 1), tz, label=f"{_EN_MONTHS[s.month]} {s.year}", grain="month")


def align(cur: dict[str, Any], cmp: dict[str, Any] | None, data_end: date | None) -> tuple[dict[str, Any], dict[str, Any] | None, int | None]:
    """Like-for-like: when the data ends inside the current period, compare the same number of days of both
    periods. Returns (current, comparison, covered_days or None when nothing was cut)."""
    if data_end is None:
        return cur, cmp, None
    ls, le = local_bounds(cur)
    last = datetime.combine(data_end, datetime.min.time()) + timedelta(days=1)
    if last >= le or last <= ls:
        return cur, cmp, None
    days = (last - ls).days
    tz = cur.get("timezone")
    cur2 = make_window(ls, last, tz, label=f"{cur.get('label') or _period_label(ls, le)} (1–{days})", grain=cur.get("grain"))
    cur2["full_label"] = cur.get("label")
    if cmp is None:
        return cur2, None, days
    ps, pe = local_bounds(cmp)
    cmp2 = make_window(ps, min(pe, ps + timedelta(days=days)), tz,
                       label=f"{cmp.get('label') or _period_label(ps, pe)} (1–{days})", grain=cmp.get("grain"))
    cmp2["full_label"] = cmp.get("label")
    return cur2, cmp2, days


# ============================================================================================= resolution
_CUES: dict[str, list[str]] = {
    # aggregation
    "count": ["sayi", "sayı", "how many", "number of", "count"],
    "avg": ["orta", "ortalama", "average", "avg", "mean", "per order", "hər biri"],
    "sum": ["cemi", "cəmi", "umumi", "ümumi", "total", "sum", "toplam", "overall"],
    "max": ["maksimum", "maximum", "max", "en boyuk", "ən böyük", "largest single"],
    "min": ["minimum", "min", "en kicik", "ən kiçik", "smallest"],
    "share": ["payi", "payı", "share", "proportion", "percentage of", "nisbeti", "nisbəti", "hissesi", "hissəsi", "neçə faizi", "nece faizi"],
    # roles
    "value": ["deyer", "dəyər", "value", "mebleg", "məbləğ", "amount", "manat", "azn", "usd", "eur", "pul"],
    "revenue": ["gelir", "gəlir", "revenue", "dovriyye", "dövriyyə", "turnover", "hasilat", "hasilat", "realized", "reallasmis", "reallaşmış"],
    "margin": ["menfeet", "mənfəət", "marja", "margin", "profit", "gelirlilik", "gəlirlilik", "rentabel", "profitability", "qazanc"],
    "cost": ["xerc", "xərc", "cost", "maya", "expense", "spend"],
    "quantity": ["miqdar", "quantity", "qty", "hecm", "həcm", "volume", "eded", "ədəd", "units", "vahid"],
    "duration": ["muddet", "müddət", "duration", "saat", "hours", "minutes", "deqiqe", "dəqiqə"],
    "done": ["gonderil", "göndəril", "shipped", "delivered", "catdiril", "çatdırıl", "tamamlan", "completed", "closed",
             "baglan", "bağlan", "realized", "reallas", "reallaş", "finished"],
    # change / comparison
    "change": ["dusd", "düşd", "dusub", "düşüb", "dusur", "düşür", "dusus", "düşüş", "dusme", "düşmə", "dusmu", "düşmü",
               "azal", "artd", "artib", "artıb", "artir", "artır", "artim", "artım", "artma", "yuksel", "yüksəl", "geril",
               "enib", "deyisd", "dəyişd", "deyisib", "dəyişib", "deyism", "dəyişm", "decline", "drop", "fell", "fall",
               "decreas", "increas", "grow", "grew", "rise", "rose", "change", "compared", "compare", "versus", "vs",
               "muqayise", "müqayisə", "nisbeten", "nisbətən", "evvelki", "əvvəlki", "previous", "mom", "inkisaf", "inkişaf",
               "veziyyet", "vəziyyət", "performance", "how are", "nece gedir", "necə gedir", "better", "worse",
               "yaxsilas", "yaxşılaş", "pisles", "pisləş"],
    "yoy": ["yoy", "year over year", "year-over-year", "same period last year", "otan ilin eyni", "ötən ilin eyni",
            "kecen ilin eyni", "keçən ilin eyni", "illik muqayise", "illik müqayisə"],
    "rank": ["en cox", "ən çox", "en az", "ən az", "top", "most", "least", "highest", "lowest", "biggest", "reytinq",
             "sirala", "sırala", "ranking", "leading"],
    "by": ["uzre", "üzrə", "gore", "görə", "by", "per", "each", "her", "hər", "breakdown", "bolgu", "bölgü", "hansi", "hansı", "which"],
    "how_much": ["ne qeder", "nə qədər", "how much", "neçəyə", "neceye"],
}


def _fold(s: str) -> str:
    from nexus.semantic.layer import fold
    return fold(s).lower()


class _Text:
    def __init__(self, question: str):
        from nexus.semantic.layer import az_stem_candidates, tokenize
        self.raw = question
        self.norm = " " + re.sub(r"\s+", " ", _fold(question)) + " "
        self.tokens = [w for w, _, _ in tokenize(question)]
        self.stems = [az_stem_candidates(w) if len(w) > 3 else {w} for w in self.tokens]
        self.all_stems = set().union(*self.stems) if self.stems else set()

    def has(self, cue: str) -> bool:
        c = _fold(cue)
        if " " in c or "-" in c:
            return f" {c} " in self.norm or f" {c}" in self.norm
        if len(c) <= 3:
            return c in self.tokens or c in self.all_stems
        return any(tok.startswith(c) for tok in self.tokens) or c in self.all_stems

    def any(self, kind: str) -> bool:
        if kind == "count" and self.count_noun() is not None:
            return True
        return any(self.has(c) for c in _CUES[kind])

    _VERBISH = ("deyis", "ged", "olub", "oldu", "olur", "art", "azal", "dus", "ed", "yuksel", "geril", "en", "isle")

    def count_noun(self) -> int | None:
        """Index of the noun counted by "neçə / nece / how many" ("neçə müştəri" -> müştəri); None when
        "nece" means "how" ("necə dəyişib")."""
        for i, tok in enumerate(self.tokens[:-1]):
            if tok == "nece" or (tok == "many" and i and self.tokens[i - 1] == "how"):
                nxt = self.tokens[i + 1]
                if nxt == "dene" and i + 2 < len(self.tokens):
                    return i + 2
                if tok == "nece" and nxt.startswith(self._VERBISH):
                    continue
                return i + 1
            if tok == "number" and self.tokens[i + 1] == "of" and i + 2 < len(self.tokens):
                return i + 2
        return None

    def token_word(self, i: int, w: str) -> bool:
        w = _fold(w)
        return len(w) >= 3 and (w in self.stems[i] or (len(w) >= 5 and self.tokens[i].startswith(w)))

    def word(self, w: str) -> bool:
        """``w`` (a schema word) occurs as a word or inflected word."""
        w = _fold(w)
        if len(w) < 3:
            return False
        if " " in w:
            return f" {w} " in self.norm
        return w in self.all_stems or (len(w) >= 5 and any(tok.startswith(w) for tok in self.tokens))


def _table_words(sem: Any, table: str) -> list[str]:
    """Words naming a table: its name parts and its AZ label (a compound's possessive ending removed)."""
    words = [w for w in table.split("_") if len(w) >= 3]
    info = sem.entities.get(table) if getattr(sem, "entities", None) else None
    if info is not None and info.label_az:
        for w in info.label_az.lower().split():
            # compound possessive ending: "yoxlaması" -> "yoxlama", "sifarişi" -> "sifariş", "xətti" -> "xətt"
            if len(w) >= 6 and w[-2:] in ("sı", "si", "su", "sü") and w[-3] in "aıoueəiöü":
                w = w[:-2]
            elif len(w) >= 5 and w[-1] in "iıuü" and w[-2] not in "aıoueəiöü":
                w = w[:-1]
            words.append(_fold(w))
    return list(dict.fromkeys(words))


def _column_words(sem: Any, table: str, col: str) -> list[str]:
    c = sem.canonical.tables[table].columns[col]
    out = [col] + [s for s in (c.synonyms or []) if len(s) >= 4]
    out += [_WORD_AZ[k] for k in col.split("_") if k in _WORD_AZ]
    return list(dict.fromkeys(w.replace("_", " ") for w in out))


_VOCAB_CACHE: dict[int, tuple[dict[str, int], dict[str, int]]] = {}


def _vocab_df(sem: Any) -> tuple[dict[str, int], dict[str, int]]:
    """In how many fact tables each table word / column word occurs (shared words weigh less)."""
    k = id(sem)
    if k not in _VOCAB_CACHE:
        tw: dict[str, int] = {}
        cw: dict[str, int] = {}
        for t in fact_tables(sem):
            for w in _table_words(sem, t):
                tw[w] = tw.get(w, 0) + 1
            seen: set[str] = set()
            for col in sem.canonical.tables[t].columns:
                if not col.endswith("_id"):
                    seen |= set(_column_words(sem, t, col))
            for w in seen:
                cw[w] = cw.get(w, 0) + 1
        _VOCAB_CACHE[k] = (tw, cw)
    return _VOCAB_CACHE[k]


class MeasureParams(BaseModel):
    table: str | None = Field(default=None, description="canonical fact table")
    measure: str | None = Field(default=None, description="catalog measure key, e.g. 'sales_order.qty*sales_order.unit_price'")
    metric: str | None = Field(default=None, description="governed KPI name (comparison of a governed KPI)")
    agg: Literal["sum", "avg", "count", "count_distinct", "min", "max", "share", "ratio"] = "sum"
    distinct_column: str | None = None
    denominator: str | None = Field(default=None, description="measure key of the denominator for agg='ratio'")
    basis: Literal["start", "done"] = "start"
    filters: list[str] = Field(default_factory=list, description="SQL predicates on alias t (glossary value terms)")
    share_filters: list[str] = Field(default_factory=list, description="numerator-only predicates for agg='share'")
    filter_labels: list[str] = Field(default_factory=list, description="business names of the filters (glossary terms)")
    entity_filters: list[str] = Field(default_factory=list, description="graph node ids restricting the scope")
    window: dict[str, Any] | None = None
    compare: dict[str, Any] | None = None
    group_by: list[str] = Field(default_factory=list, description="dimension tables (customer, product, line, site ...)")
    time_grain: Literal["day", "week", "month"] | None = None
    secondary: list[str] = Field(default_factory=list)
    semantic_note: str | None = None
    lang: Literal["az", "en", "ru"] = "en"


def _class_table(sem: Any, cls: str) -> str | None:
    for name, t in sem.canonical.tables.items():
        if getattr(t, "ontology_class", None) == cls:
            return name
    return {"ProductionLine": "line", "Site": "site", "Equipment": "equipment", "Product": "product"}.get(cls)


def _path(sem: Any, table: str, target: str, depth: int = 2) -> list[tuple[str, str, str]] | None:
    """Reference path table -> target as [(from_table, fk_column, to_table)], shortest first (≤ depth hops)."""
    if table == target:
        return []
    frontier: list[tuple[str, list[tuple[str, str, str]]]] = [(table, [])]
    seen = {table}
    for _ in range(depth):
        nxt = []
        for cur, p in frontier:
            for col, c in sem.canonical.tables[cur].columns.items():
                ref = _ref(c)
                if not ref or ref[0] not in sem.canonical.tables or ref[0] in seen:
                    continue
                q = p + [(cur, col, ref[0])]
                if ref[0] == target:
                    return q
                seen.add(ref[0])
                nxt.append((ref[0], q))
        frontier = nxt
    return None


def _path_expr(sem: Any, path: list[tuple[str, str, str]], tag: str) -> tuple[list[str], str]:
    """Joins + the SQL expression of the target's key reached through ``path``."""
    joins: list[str] = []
    prev = "t"
    for i, (_frm, col, to) in enumerate(path[:-1]):
        alias = f"{tag}{i}"
        pk = sem.canonical.tables[to].primary_key
        pk = pk[0] if isinstance(pk, (list, tuple)) else pk
        joins.append(f"LEFT JOIN main.{to} {alias} ON {alias}.{pk} = {prev}.{col}")
        prev = alias
    return joins, f"{prev}.{path[-1][1]}"


def _table_for_role(cat: dict[str, list[Measure]], roles: list[str]) -> str | None:
    want = {"revenue": "value"}.get(roles[0], roles[0])
    best: tuple[int, str] | None = None
    for table, ms in cat.items():
        for m in ms:
            if m.role != want:
                continue
            own_money = any(i.split(".")[0] == table for i in m.inputs[1:]) or (m.kind == "column")
            score = (2 if own_money else 0) + (1 if not m.joins else 0)
            if best is None or score > best[0]:
                best = (score, table)
    return best[1] if best and best[0] >= 2 else None


def understand(sem: Any, question: str, u: Any) -> dict[str, Any] | None:
    """Measure + comparison intent of a question (None when it is not a quantitative question about a fact
    table). Returns ``{"params": MeasureParams-dict, "compare_kind": ..., "quantitative": bool, "why": [...]}``."""
    tx = _Text(question)
    out: dict[str, Any] = {"compare_kind": None, "quantitative": False, "why": []}
    if tx.any("yoy"):
        out["compare_kind"] = "yoy"
    elif tx.any("change"):
        out["compare_kind"] = "previous"
    roles = [r for r in ("margin", "revenue", "cost", "value", "quantity", "duration") if tx.any(r)]
    aggs = [a for a in ("share", "count", "avg", "max", "min", "sum") if tx.any(a)]
    quantitative = bool(roles or aggs or out["compare_kind"] or tx.any("rank") or tx.any("how_much")
                        or getattr(u, "time_grain", None))
    out["quantitative"] = quantitative
    cat = catalog(sem)
    # ---- table: glossary tables, table words, column words
    scores: dict[str, float] = {}
    col_hits: dict[str, list[str]] = {}
    tw_df, cw_df = _vocab_df(sem)
    for table in cat:
        s = 3.0 if table in (getattr(u, "tables", None) or []) else 0.0
        s += sum(2.0 if tw_df.get(w, 1) == 1 else 1.0 for w in _table_words(sem, table) if tx.word(w))
        hits: list[tuple[str, float]] = []
        matched: set[str] = set()
        cols = [c for c in sem.canonical.tables[table].columns if not c.endswith("_id")]
        words_of = {c: _column_words(sem, table, c) for c in cols}
        for col in cols:
            ws = [w for w in words_of[col] if tx.word(w)]
            if ws:
                # specificity inside the table: a word naming one column ("brak") beats one naming many ("miqdar")
                spec = max(1.0 / sum(1 for c2 in cols if w in words_of[c2]) for w in ws)
                hits.append((col, spec))
                matched |= set(ws)
        s += min(sum(1.0 if cw_df.get(w, 1) == 1 else 0.5 for w in matched), 3.0)
        if s:
            scores[table] = s
            col_hits[table] = [c for c, _ in sorted(hits, key=lambda h: -h[1])]
    ci = tx.count_noun()
    if ci is not None:
        named_fact = [t for t in cat if any(tx.token_word(ci, w) for w in _table_words(sem, t))]
        if len(named_fact) == 1:
            scores[named_fact[0]] = scores.get(named_fact[0], 0) + 4.0
            col_hits.setdefault(named_fact[0], [])
    best = max(scores, key=lambda k: (scores[k], k in (getattr(u, "tables", None) or []), len(col_hits.get(k, [])))) if scores else None
    if best is None or scores[best] < 2.0:
        # no table named, but a business quantity was ("profit", "revenue", "costs"): the table whose own records
        # carry it (a transaction's own price / cost column beats master-data prices joined in)
        best = _table_for_role(cat, roles) if roles else None
        if best is None:
            return out if out["compare_kind"] else None
        scores[best] = 2.0
        col_hits.setdefault(best, [])
    table = best
    ms = cat[table]
    tdef = sem.canonical.tables[table]
    temporal = sem.temporal.get(table)
    has_done = bool(temporal and (temporal.done or (temporal.end and temporal.kind == "interval")))
    basis = "done" if has_done and tx.any("done") else "start"
    by_key = {m.key: m for m in ms}
    numeric_hits = [f"{table}.{c}" for c in col_hits.get(table, []) if f"{table}.{c}" in by_key]

    def rank(m: Measure) -> int:
        return min((numeric_hits.index(i) for i in m.inputs if i in numeric_hits), default=99)

    def pick(role: str) -> Measure | None:
        cands = [m for m in ms if m.role == role]
        if not cands:
            return None
        named = sorted([m for m in cands if any(i in m.inputs for i in numeric_hits)], key=rank)
        own = [m for m in (named or cands) if not m.joins]
        pool = own or named or cands
        pool = [m for m in pool if not m.inputs or not any(i.split(".")[1].startswith(_REFERENCE_PREFIX) for i in m.inputs)] or pool
        return pool[0]

    params: dict[str, Any] = {"table": table, "basis": basis, "lang": getattr(u, "language", "en")}
    note = None
    agg = aggs[0] if aggs else None
    primary: Measure | None = None
    secondary: list[Measure] = []
    # "how many <noun>": records of the table, or distinct values of a referenced entity ("how many customers")
    ci = tx.count_noun()
    compound = ci is not None and ci + 1 < len(tx.tokens) and any(tx.token_word(ci + 1, w) for w in _table_words(sem, table))
    # "neçə müştəri sifarişi" = how many customer ORDERS (compound head), not how many customers
    if agg == "count" and ci is not None and not compound and not any(tx.token_word(ci, w) for w in _table_words(sem, table)):
        for col, c in tdef.columns.items():
            ref = _ref(c)
            if ref and ref[0] != table and any(tx.token_word(ci, w) for w in _table_words(sem, ref[0])):
                params.update(agg="count_distinct", distinct_column=col)
                primary = by_key[f"{table}.count"]
                break
    if primary is None:
        role_pref = roles[0] if roles else None
        if role_pref == "revenue":
            primary = pick("value")
            if primary is not None:
                if has_done:
                    params["basis"] = "done"
                note = "revenue"
        elif role_pref in ("margin", "cost", "value", "quantity", "duration"):
            primary = pick(role_pref)
            if primary is None and role_pref == "value" and numeric_hits:
                primary = by_key.get(numeric_hits[0])
            if role_pref == "margin" and primary is None:
                note = "margin_unavailable"
        if primary is None and numeric_hits:
            primary = by_key[numeric_hits[0]]
        if primary is None and agg in ("count", "share", None) and not role_pref:
            primary = None
        if agg == "count":
            primary = by_key[f"{table}.count"]
        if primary is None:
            # nothing named: the table's main measure — its value when it has one, else duration, else count
            primary = pick("value") or pick("duration") or by_key[f"{table}.count"]
            if primary.role == "value":
                secondary = [m for m in (pick("quantity"), by_key[f"{table}.count"]) if m is not None]
            elif primary.role == "duration":
                secondary = [by_key[f"{table}.count"]]
        if agg in ("avg", "max", "min") and primary.kind == "count":
            return out          # "average of what?" — no column named; do not guess
        if agg in ("avg", "max", "min"):
            params["agg"] = agg
        elif agg == "share":
            params["agg"] = "share"
        elif agg == "count" or primary.kind == "count":
            params["agg"] = "count"
        elif not primary.additive:
            params["agg"] = "avg"       # prices, rates and readings are averaged, never summed
        else:
            params["agg"] = "sum"
    params["measure"] = primary.key
    params["secondary"] = [m.key for m in secondary if m.key != primary.key][:2]
    params["semantic_note"] = note
    # ---- group by referenced entities named with a grouping / ranking cue
    if tx.any("rank") or tx.any("by"):
        for col, c in tdef.columns.items():
            ref = _ref(c)
            if not ref or ref[0] == table:
                continue
            if any(tx.word(w) for w in _table_words(sem, ref[0])) and not any(
                    (n.split(":", 1)[0] and _class_table(sem, n.split(":", 1)[0]) == ref[0]) for n in getattr(u, "resolved", [])):
                params["group_by"] = [ref[0]]
                break
        if not params.get("group_by"):
            for dim in getattr(u, "group_by", None) or []:
                if _path(sem, table, dim) is not None:
                    params["group_by"] = [dim]
                    break
    out["params"] = params
    out["why"].append(f"table {table} (score {scores[table]:g}); measure {primary.key}; agg {params['agg']}")
    return out


# ================================================================================================ execution
def _time_col(sem: Any, table: str, basis: str) -> str:
    tmp = sem.temporal.get(table)
    if basis == "done" and tmp is not None:
        return tmp.done or tmp.end or tmp.start
    return tmp.start if tmp else sem.canonical.tables[table].time_column


def _col_type(sem: Any, table: str, col: str) -> str:
    return sem.canonical.tables[table].columns[col].type


def _time_preds(sem: Any, table: str, col: str, w: dict[str, Any] | None, alias: str = "t") -> list[str]:
    if not w:
        return []
    if _col_type(sem, table, col) == "date":
        ls, le = local_bounds(w)
        return [f"{alias}.{col} >= DATE {_lit(ls.date().isoformat())}", f"{alias}.{col} < DATE {_lit(le.date().isoformat())}"]
    return [f"{alias}.{col} >= TIMESTAMP {_lit(_dt(w['start']).isoformat(sep=' '))}",
            f"{alias}.{col} < TIMESTAMP {_lit(_dt(w['end']).isoformat(sep=' '))}"]


@dataclass
class _Q:
    sql: str
    purpose: str


class _Run:
    def __init__(self, ctx: Any, sem: Any, p: MeasureParams):
        from nexus.sql.executor import _executor_from_ctx
        self.ctx, self.sem, self.p = ctx, sem, p
        self.ex = _executor_from_ctx(ctx)
        self.evidence: list[EvidenceRef] = []
        self.warnings: list[str] = []
        self.assumptions: list[str] = []
        self.excluded: list[str] = []

    def run(self, sql: str, purpose: str, lineage: bool = False, keep: bool = True) -> list[dict[str, Any]] | None:
        res = self.ex.execute(sql, purpose=purpose, with_lineage=lineage and keep, evidence_id=f"E{len(self.evidence) + 1}")
        if not res.ok:
            msg = res.guard.feedback() if res.guard is not None and not res.guard.ok else (res.error.message if res.error else "failed")
            self.warnings.append(f"query rejected/failed ({purpose}): {msg}"[:300])
            return None
        if not keep:
            return res.records()
        if res.evidence is not None:
            ev = res.evidence
            ev.id = f"E{len(self.evidence) + 1}"
            ev.tool = "measure_calculate"
            self.evidence.append(ev)
        lin = res.lineage
        if lineage and lin is not None and lin.supported:
            for t in lin.tables:
                if not t.record_ids:
                    continue
                self.evidence.append(EvidenceRef(
                    id=f"E{len(self.evidence) + 1}", kind=EvidenceKind.record, table=t.table, tool="measure_calculate",
                    title=f"{t.table} records used" + (f" (first {len(t.record_ids)} of {t.total_records})" if t.truncated else ""),
                    record_ids=t.record_ids, locators=t.locators, row_count=t.total_records, sql=res.sql,
                    warehouse_version=self.ex.warehouse_version, inputs={"lineage_exact": lin.exact}))
        return res.records()


def _num(v: Any) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return None if x != x else x


def measure_tool(ctx: Any, p: MeasureParams) -> ToolResult:
    from nexus.agent.tools import _semantic
    sem = _semantic(ctx)
    if p.metric:
        return _governed_compare(ctx, sem, p)
    m = find_measure(sem, p.measure or "") if p.measure else None
    table = p.table or (m.table if m else None)
    if m is None or table is None or table not in sem.canonical.tables:
        return ToolResult(tool="measure_calculate", status="error", summary=f"unknown measure {p.measure!r}")
    return _Engine(ctx, sem, p, m).execute()


class _Engine:
    def __init__(self, ctx: Any, sem: Any, p: MeasureParams, m: Measure):
        self.ctx, self.sem, self.p, self.m = ctx, sem, p, m
        self.az = p.lang == "az"
        self.table = m.table
        self.tdef = sem.canonical.tables[m.table]
        self.temporal = sem.temporal.get(m.table)
        self.snapshot = bool(self.temporal and self.temporal.kind == "snapshot")
        self.tcol = _time_col(sem, m.table, p.basis)
        self.r = _Run(ctx, sem, p)
        self.joins: list[str] = list(m.joins)
        self.preds: list[str] = ["coalesce(t._is_duplicate, false) = false"]
        self.filter_text: list[str] = []
        self.group_expr: str | None = None
        self.group_name: str | None = None
        self.secondary = [x for x in (find_measure(sem, k) for k in p.secondary) if x is not None and x.table == m.table]

    # ------------------------------------------------------------------ helpers
    def tx(self, en: str, az: str) -> str:
        return az if self.az else en

    def label(self) -> str:
        base = self._label()
        return f"{base} — {', '.join(self.p.filter_labels)}" if self.p.filter_labels else base

    def _label(self) -> str:
        lab = self.m.label(self.p.lang)
        tl = _table_label(self.sem, self.table, self.p.lang)
        if self.m.kind == "count":
            if self.p.agg == "count_distinct" and self.p.distinct_column:
                ref = _ref(self.tdef.columns[self.p.distinct_column])
                rl = _table_label(self.sem, ref[0], self.p.lang) if ref else self.p.distinct_column
                return self.tx(f"number of distinct {rl} in {tl} records", f"{tl} qeydlərində fərqli {_lower(rl)} sayı")
            return lab
        if self.m.kind == "product" and self.p.agg in ("sum", "share", "ratio"):
            word = {"value": ("value", "dəyəri"), "cost": ("cost", "xərci")}.get(self.m.role, ("", ""))
            return self.tx(f"{tl} {word[0]} ({lab})", f"{tl} {word[1]} ({lab})")
        aggw = {"sum": ("", ""), "avg": ("average ", "orta "), "max": ("maximum ", "maksimum "), "min": ("minimum ", "minimum "),
                "share": ("share of ", "payı: "), "ratio": ("", "")}[self.p.agg if self.p.agg in ("sum", "avg", "max", "min", "share", "ratio") else "sum"]
        return f"{tl}: {self.tx(aggw[0], aggw[1])}{lab}"

    def basis_text(self) -> str:
        col = self.tcol
        return self.tx(f"by {_human(col)}", f"{_az_word(self.sem, self.table, col)} üzrə")

    def agg_sql(self, m: Measure, alias: str, agg: str | None = None) -> list[str]:
        agg = agg or ("sum" if m.additive else "avg")
        if m.kind == "count":
            if self.p.agg == "count_distinct" and self.p.distinct_column and m is self.m:
                return [f"count(DISTINCT t.{self.p.distinct_column}) AS {alias}"]
            return [f"count(*) AS {alias}"]
        expr = m.expr
        if m.currency_check:
            expr = f"CASE WHEN {m.currency_check} THEN {expr} END"
        fn = {"sum": "sum", "avg": "avg", "max": "max", "min": "min", "share": "sum", "ratio": "sum", "count": "sum",
              "count_distinct": "sum"}[agg]
        cols = [f"{fn}({expr}) AS {alias}"]
        cols.append(f"sum(CASE WHEN ({expr}) IS NULL THEN 1 ELSE 0 END) AS {alias}_missing")
        return cols

    # ------------------------------------------------------------------ scope
    def build_scope(self) -> None:
        sem, p = self.sem, self.p
        # cancelled records: status values that mean cancelled are excluded
        for col, c in self.tdef.columns.items():
            if c.type == "category" and col in ("status", "state"):
                rows = self.r.run(f"SELECT DISTINCT t.{col} AS v FROM main.{self.table} t WHERE t.{col} IS NOT NULL LIMIT 200",
                                  f"{self.table}.{col} values", keep=False)
                bad = [str(r["v"]) for r in rows or [] if _CANCELLED.search(str(r["v"]))]
                if bad:
                    lst = ", ".join(_lit(b) for b in bad)
                    self.preds.append(f"coalesce(t.{col}, '') NOT IN ({lst})")
                    self.r.excluded.append(self.tx(f"{col} = {', '.join(bad)} (cancelled) excluded", f"{col} = {', '.join(bad)} (ləğv edilmiş) çıxarılıb"))
        if p.basis == "done" and self.tcol:
            self.preds.append(f"t.{self.tcol} IS NOT NULL")
        for f in p.filters:
            self.preds.append(f"({f})")
            self.filter_text.append(f)
        for i, nid in enumerate(p.entity_filters):
            cls, _, raw = nid.partition(":")
            target = _class_table(sem, cls)
            if not target:
                continue
            path = _path(sem, self.table, target)
            if path is None:
                self.r.warnings.append(f"{nid}: no reference path from {self.table}; filter not applied")
                continue
            joins, key = _path_expr(sem, path, f"f{i}_") if path else ([], None)
            if not path:
                pk = self.tdef.primary_key
                key = f"t.{pk[0] if isinstance(pk, (list, tuple)) else pk}"
            self.joins += [j for j in joins if j not in self.joins]
            self.preds.append(f"{key} = {_lit(raw)}")
            self.filter_text.append(f"{target} = {raw}")
        if p.group_by:
            g = p.group_by[0]
            path = _path(sem, self.table, g)
            if path:
                joins, key = _path_expr(sem, path, "g")
                self.joins += [j for j in joins if j not in self.joins]
                self.group_expr = key
                gt = sem.canonical.tables[g]
                pk = gt.primary_key[0] if isinstance(gt.primary_key, (list, tuple)) else gt.primary_key
                from nexus.core.rules import sensitive_columns
                if "name" in gt.columns and "name" not in sensitive_columns(g):
                    self.joins.append(f"LEFT JOIN main.{g} gn ON gn.{pk} = {key}")
                    self.group_name = "gn.name"

    def where(self, w: dict[str, Any] | None, extra: list[str] | None = None) -> str:
        preds = self.preds + _time_preds(self.sem, self.table, self.tcol, w) + list(extra or [])
        if self.snapshot and w:
            sub = " AND ".join(["coalesce(s._is_duplicate, false) = false"] + _time_preds(self.sem, self.table, self.tcol, w, "s"))
            preds.append(f"t.{self.tcol} = (SELECT max(s.{self.tcol}) FROM main.{self.table} s WHERE {sub})")
        elif self.snapshot:
            preds.append(f"t.{self.tcol} = (SELECT max(s.{self.tcol}) FROM main.{self.table} s WHERE coalesce(s._is_duplicate, false) = false)")
        return " AND ".join(preds)

    def frm(self) -> str:
        return f"FROM main.{self.table} t " + " ".join(dict.fromkeys(self.joins))

    # ------------------------------------------------------------------ one period
    def period(self, w: dict[str, Any] | None, purpose: str, lineage: bool = False) -> dict[str, Any] | None:
        p, m = self.p, self.m
        sel: list[str] = []
        cur = m.currency if m.unit == "currency" else None
        if cur:
            sel.append(f"{cur} AS currency")
        if p.agg == "share":
            num_preds = " AND ".join(f"({x})" for x in p.share_filters) or "TRUE"
            if m.kind == "count":
                sel += [f"sum(CASE WHEN {num_preds} THEN 1 ELSE 0 END) AS numerator", "count(*) AS denominator"]
            else:
                sel += [f"sum(CASE WHEN {num_preds} THEN {m.expr} END) AS numerator", f"sum({m.expr}) AS denominator"]
        elif p.agg == "ratio" and p.denominator:
            den = find_measure(self.sem, p.denominator)
            sel += self.agg_sql(m, "numerator", "sum") + (self.agg_sql(den, "denominator", "sum") if den else [])
        else:
            sel += self.agg_sql(m, "value", p.agg if p.agg in ("sum", "avg", "max", "min") else None)
        for i, s in enumerate(self.secondary):
            sel += self.agg_sql(s, f"s{i}")[:1]
        sel += ["count(*) AS n_rows", f"min(t.{self.tcol}) AS first_ts", f"max(t.{self.tcol}) AS last_ts",
                f"count(DISTINCT CAST(t.{self.tcol} AS DATE)) AS days_with_data"]
        sql = f"SELECT {', '.join(sel)} {self.frm()} WHERE {self.where(w)}" + (" GROUP BY 1" if cur else "")
        rows = self.r.run(sql, purpose, lineage=lineage)
        if rows is None:
            return None
        return self._reduce(rows)

    def _reduce(self, rows: list[dict[str, Any]]) -> dict[str, Any]:
        p = self.p
        out: dict[str, Any] = {"rows": sum(int(r.get("n_rows") or 0) for r in rows), "by_currency": [], "evidence_id": self.r.evidence[-1].id if self.r.evidence else None}
        out["first_ts"] = min((r["first_ts"] for r in rows if r.get("first_ts") is not None), default=None)
        out["last_ts"] = max((r["last_ts"] for r in rows if r.get("last_ts") is not None), default=None)
        out["days_with_data"] = sum(int(r.get("days_with_data") or 0) for r in rows) if len(rows) == 1 else max((int(r.get("days_with_data") or 0) for r in rows), default=0)
        out["missing"] = sum(int(r.get("value_missing") or 0) for r in rows)
        currs = [r.get("currency") for r in rows if "currency" in r]
        real = [c for c in currs if c not in (None, "")]
        if "currency" in (rows[0] if rows else {}):
            out["by_currency"] = [{"currency": r.get("currency"), "value": _num(r.get("value") if "value" in r else None),
                                   "rows": r.get("n_rows")} for r in rows]
            nulls = sum(int(r.get("n_rows") or 0) for r in rows if r.get("currency") in (None, ""))
            if nulls and real:
                out["no_currency_rows"] = nulls
            usable = [r for r in rows if r.get("currency") not in (None, "")] or rows
            if len({r.get("currency") for r in usable}) > 1:
                out["value"] = None
                out["multi_currency"] = True
                out["unit"] = "currency"
                return out
            rows = usable
            out["unit"] = str(rows[0].get("currency") or "currency")
        else:
            out["unit"] = "records" if self.m.kind == "count" else self.m.unit
        r0 = rows[0] if rows else {}
        if p.agg in ("share", "ratio"):
            num, den = _num(r0.get("numerator")), _num(r0.get("denominator"))
            out["numerator"], out["denominator"] = num, den
            out["value"] = (num / den) if (num is not None and den) else None
            out["unit"] = "ratio" if p.agg == "share" else f"{out.get('unit')}"
        else:
            out["value"] = _num(r0.get("value"))
            if self.m.kind == "count" and out["value"] is None:
                out["value"] = 0.0
        for i, _s in enumerate(self.secondary):
            out[f"s{i}"] = _num(r0.get(f"s{i}"))
        return out

    # ------------------------------------------------------------------ data extent
    def extent(self) -> tuple[date | None, date | None]:
        rows = self.r.run(f"SELECT min(t.{self.tcol}) AS a, max(t.{self.tcol}) AS b {self.frm()} WHERE {' AND '.join(self.preds)}",
                          f"{self.table} data extent", keep=False)
        if not rows:
            return None, None
        a, b = _dt(rows[0].get("a")), _dt(rows[0].get("b"))
        tz = (self.p.window or {}).get("timezone")
        if b is not None and _col_type(self.sem, self.table, self.tcol) != "date" and tz and tz != "UTC":
            try:
                from zoneinfo import ZoneInfo
                b = b.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(tz)).replace(tzinfo=None)
                a = a.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(tz)).replace(tzinfo=None) if a else None
            except Exception:  # noqa: BLE001
                pass
        return (a.date() if a else None), (b.date() if b else None)

    # ------------------------------------------------------------------ main
    def execute(self) -> ToolResult:
        p, m = self.p, self.m
        self.build_scope()
        first, last = self.extent()
        cur_w = p.window
        cmp_w = p.compare
        covered = None
        if cur_w and last is not None:
            ls, _le = local_bounds(cur_w)
            if ls.date() > last:
                msg = self.tx(f"{self.label()}: no data for {cur_w.get('label')} — the {self.table} data ends on {last}",
                              f"{self.label()}: {self._disp(cur_w.get('label'))} üçün data yoxdur — {_lower(_table_label(self.sem, self.table, 'az'))} datası {last} tarixində bitir")
                return ToolResult(tool="measure_calculate", status="insufficient", summary=msg,
                                  findings=[Finding(claim=msg, status=FindingStatus.insufficient)],
                                  data={"methodology": self.methodology(cur_w, cmp_w, None, None, None, first, last)})
            cur_w, cmp_w, covered = align(cur_w, cmp_w, last)
        cur = self.period(cur_w, f"{self.label()} — {(cur_w or {}).get('label') or 'all data'}", lineage=True)
        if cur is None:
            return ToolResult(tool="measure_calculate", status="error", summary="; ".join(self.r.warnings) or "query failed",
                              warnings=self.r.warnings)
        prev = self.period(cmp_w, f"{self.label()} — {cmp_w.get('label')} (comparison)") if cmp_w else None
        findings: list[Finding] = []
        charts: list[dict[str, Any]] = []
        uncertainty: list[str] = []
        cur_ev = [e.id for e in self.r.evidence if e.kind in (EvidenceKind.sql, EvidenceKind.record)][:2]
        lab = self.label()
        cur_lab = self._disp((cur_w or {}).get("label")) or self.tx("all data", "bütün data")
        if cur.get("multi_currency"):
            parts = "; ".join(f"{x['currency']}: {self.fmt(x['value'])}" for x in cur["by_currency"])
            findings.append(Finding(claim=self.tx(f"{lab} ({cur_lab}) is in several currencies and is not added up: {parts}",
                                                  f"{lab} ({cur_lab}) bir neçə valyutadadır, toplanmır: {parts}"),
                                    status=FindingStatus.verified, evidence_ids=cur_ev))
        elif cur.get("rows", 0) == 0 and m.kind != "count":
            findings.append(Finding(claim=self.tx(f"{lab}: no matching records in {cur_lab}", f"{lab}: {cur_lab} dövründə uyğun qeyd yoxdur"),
                                    status=FindingStatus.insufficient, evidence_ids=cur_ev))
        else:
            change = self._change(cur, prev, cur_w, cmp_w, cur_lab) if prev is not None else None
            main = self.tx(f"{lab} = {self.fmt(cur['value'], cur.get('unit'))} ({cur_lab}; {self.basis_text()})",
                           f"{lab} = {self.fmt(cur['value'], cur.get('unit'))} ({cur_lab}; {self.basis_text()})")
            if change is not None:
                findings.append(change)
            findings.append(Finding(claim=main, status=FindingStatus.verified if cur.get("value") is not None else FindingStatus.insufficient,
                                    evidence_ids=cur_ev))
            for i, s in enumerate(self.secondary):
                v = cur.get(f"s{i}")
                if v is None:
                    continue
                sl = s.label(p.lang)
                unit = "records" if s.kind == "count" else s.unit
                pv = prev.get(f"s{i}") if prev else None
                tail = ""
                if pv not in (None, 0) and cmp_w:
                    pct = (v - pv) / abs(pv) * 100
                    tail = self.tx(f"; {self._disp(cmp_w.get('label'))}: {self.fmt(pv, unit)} ({pct:+.1f}%)",
                                   f"; {self._disp(cmp_w.get('label'))}: {self.fmt(pv, unit)} ({self.pct(pct)})")
                    self.r.evidence.append(self._change_ev(sl, v, pv, cur_w, cmp_w))
                    ev = [cur_ev[0], prev.get("evidence_id"), self.r.evidence[-1].id]
                else:
                    ev = cur_ev[:1]
                findings.append(Finding(claim=f"{sl} = {self.fmt(v, unit)} ({cur_lab}){tail}", status=FindingStatus.verified,
                                        evidence_ids=[e for e in ev if e]))
            if prev is not None and change is not None and prev.get("value") is not None:
                charts.append({"type": "bar", "title": lab, "x": "period", "y": ["value"], "unit": cur.get("unit"),
                               "data": [{"period": self._disp((cmp_w or {}).get("label")), "value": prev.get("value")},
                                        {"period": cur_lab, "value": cur.get("value")}],
                               "evidence_ids": [e for e in (prev.get("evidence_id"), cur.get("evidence_id")) if e]})
            if prev is not None and change is not None and self.p.group_by == [] and self.m.kind != "count" and not cur.get("multi_currency"):
                findings += self._drivers(cur_w, cmp_w, cur.get("unit"))
        # grouped breakdown / time series
        if p.group_by and self.group_expr:
            findings += self._grouped(cur_w, charts, cur_lab)
        if p.time_grain:
            self._series(cur_w, charts)
        # notes
        if covered:
            uncertainty.append(self.tx(
                f"The current period is incomplete (data ends on {last}); both periods are compared over their first {covered} days.",
                f"Cari dövr natamamdır (data {last} tarixində bitir); hər iki dövr ilk {covered} gün üzrə müqayisə olunur."))
        if prev is not None and prev.get("rows", 0) and cur.get("rows", 0):
            if prev.get("days_with_data", 0) < 0.5 * max(1, cur.get("days_with_data", 0)):
                uncertainty.append(self.tx(
                    f"The comparison period has data on only {prev['days_with_data']} days (current: {cur['days_with_data']}); the change is not like-for-like.",
                    f"Müqayisə dövründə data yalnız {prev['days_with_data']} gün üçün var (cari: {cur['days_with_data']}); dəyişiklik bərabər şərtlərdə deyil."))
        if cur.get("missing"):
            uncertainty.append(self.tx(f"{cur['missing']} record(s) without the needed values were left out.",
                                       f"Lazımi dəyəri olmayan {cur['missing']} qeyd hesablamaya daxil edilmədi."))
        if cur.get("no_currency_rows"):
            uncertainty.append(self.tx(f"{cur['no_currency_rows']} record(s) without a currency were left out.",
                                       f"Valyutası göstərilməyən {cur['no_currency_rows']} qeyd daxil edilmədi."))
        if cur.get("unit") == "currency":
            uncertainty.append(self.tx("The data does not record the currency of these amounts.", "Bu məbləğlərin valyutası datada qeyd olunmayıb."))
        meth = self.methodology(cur_w, cmp_w, cur, prev, covered, first, last)
        uncertainty += [a for a in meth["assumptions"] if a.startswith(("Not invoiced", "Fakturalı", "Gross margin", "Standart məhsul"))]
        summary = findings[0].claim if findings else lab
        return ToolResult(tool="measure_calculate", status="ok", summary=summary,
                          data={"methodology": meth, "current": cur, "previous": prev, "uncertainty": uncertainty,
                                "label": lab, "unit": cur.get("unit")},
                          evidence=self.r.evidence, findings=findings, charts=charts,
                          warnings=self.r.warnings, coverage={"tables": [self.table], "rows": cur.get("rows")})

    # ------------------------------------------------------------------ change, drivers, breakdowns
    def fmt(self, v: Any, unit: str | None = None) -> str:
        from nexus.agent.narrate import fmt_num
        if v is None:
            return "?"
        unit = unit or self.m.unit
        if unit == "ratio":
            return fmt_num(float(v) * 100, self.p.lang, 1) + "%"
        dec = 0 if unit == "records" or abs(float(v) - round(float(v))) < 1e-9 else (1 if abs(float(v)) >= 100 else 2)
        if unit == "records" and self.p.agg == "count_distinct":
            unit = ""
        u = {"currency": self.tx("money units", "pul vahidi"), "records": self.tx("records", "qeyd"), "units": self.tx("units", "vahid"), "min": self.tx("min", "dəq"),
             "h": self.tx("h", "saat")}.get(unit, unit)
        return f"{fmt_num(v, self.p.lang, dec)} {u}".strip()

    def pct(self, x: float) -> str:
        from nexus.agent.narrate import fmt_num
        return ("+" if x > 0 else "") + fmt_num(x, self.p.lang, 1) + "%"

    def _disp(self, label: str | None) -> str | None:
        from nexus.semantic.timeparse import display_label
        return display_label(label, self.p.lang)

    def _change_ev(self, label: str, cur: float, prev: float, cw: dict[str, Any] | None, pw: dict[str, Any] | None) -> EvidenceRef:
        d = cur - prev
        pct = (d / abs(prev) * 100) if prev else None
        return EvidenceRef(id=f"E{len(self.r.evidence) + 1}", kind=EvidenceKind.computation, tool="measure_calculate",
                           title=f"Change of {label}: {(cw or {}).get('label')} vs {(pw or {}).get('label')}",
                           formula="change = current − previous; change % = change / |previous| × 100",
                           inputs={"current": cur, "previous": prev, "current_period": (cw or {}).get("label"),
                                   "comparison_period": (pw or {}).get("label")},
                           output={"change": round(d, 6), "change_pct": None if pct is None else round(pct, 4)},
                           warehouse_version=self.r.ex.warehouse_version)

    def _change(self, cur: dict[str, Any], prev: dict[str, Any], cw: dict[str, Any] | None, pw: dict[str, Any] | None,
                cur_lab: str) -> Finding | None:
        lab = self.label()
        plab = self._disp((pw or {}).get("label")) or "?"
        if prev.get("multi_currency") or cur.get("value") is None:
            return None
        if not prev.get("rows"):
            return Finding(claim=self.tx(f"{lab}: no data for the comparison period {plab}, so no change can be measured",
                                         f"{lab}: müqayisə dövrü ({plab}) üçün data yoxdur, dəyişiklik ölçülə bilməz"),
                           status=FindingStatus.insufficient, evidence_ids=[prev.get("evidence_id")] if prev.get("evidence_id") else [])
        c, pv = float(cur["value"]), _num(prev.get("value"))
        if pv is None:
            return None
        self.r.evidence.append(self._change_ev(lab, c, pv, cw, pw))
        ev = [e for e in (cur.get("evidence_id"), prev.get("evidence_id"), self.r.evidence[-1].id) if e]
        unit = cur.get("unit")
        d = c - pv
        if pv == 0:
            claim = self.tx(f"{lab}: {self.fmt(c, unit)} in {cur_lab} vs {self.fmt(pv, unit)} in {plab}",
                            f"{lab}: {cur_lab} — {self.fmt(c, unit)}, {plab} — {self.fmt(pv, unit)}")
            return Finding(claim=claim, status=FindingStatus.verified, evidence_ids=ev)
        pct = d / abs(pv) * 100
        if unit == "ratio":
            delta = self.tx(f"{d * 100:+.1f} percentage points", f"{self.pct(d * 100)[:-1]} faiz bəndi")
        else:
            delta = f"{'+' if d > 0 else ''}{self.fmt(d, unit)} ({self.pct(pct)})"
        if abs(pct) < 0.5:
            verdict = self.tx("practically unchanged", "praktiki dəyişməyib")
        elif d > 0:
            verdict = self.tx("increased", "artıb")
        else:
            verdict = self.tx("decreased", "azalıb")
        claim = self.tx(f"{lab} {verdict} in {cur_lab} compared with {plab}: {self.fmt(c, unit)} vs {self.fmt(pv, unit)}, change {delta}",
                        f"{lab} {cur_lab} dövründə {plab} ilə müqayisədə {verdict}: {self.fmt(c, unit)} və {self.fmt(pv, unit)}, dəyişiklik {delta}")
        return Finding(claim=claim, status=FindingStatus.verified, evidence_ids=ev)

    def _dim_for_drivers(self) -> str | None:
        prefs = ["product", "customer", "line", "equipment", "site"]
        for d in prefs:
            if d in self.sem.canonical.tables and _path(self.sem, self.table, d) is not None and d != self.table:
                return d
        return None

    def _drivers(self, cw: dict[str, Any] | None, pw: dict[str, Any] | None, unit: str | None) -> list[Finding]:
        """Where the change came from: per-entity contribution (a decomposition, not a cause)."""
        dim = self._dim_for_drivers()
        if not dim or not cw or not pw or self.p.agg not in ("sum",):
            return []
        path = _path(self.sem, self.table, dim)
        joins, key = _path_expr(self.sem, path, "d") if path else ([], None)
        if key is None:
            return []
        jj = " ".join(dict.fromkeys(self.joins + joins))
        cur_p = " AND ".join(_time_preds(self.sem, self.table, self.tcol, cw))
        prev_p = " AND ".join(_time_preds(self.sem, self.table, self.tcol, pw))
        expr = self.m.expr if self.m.kind != "count" else "1"
        sql = (f"SELECT {key} AS k, sum(CASE WHEN {cur_p} THEN {expr} END) AS cur, sum(CASE WHEN {prev_p} THEN {expr} END) AS prev "
               f"FROM main.{self.table} t {jj} WHERE {' AND '.join(self.preds)} AND (({cur_p}) OR ({prev_p})) "
               f"GROUP BY 1 ORDER BY abs(coalesce(sum(CASE WHEN {cur_p} THEN {expr} END), 0) - coalesce(sum(CASE WHEN {prev_p} THEN {expr} END), 0)) DESC LIMIT 5")
        rows = self.r.run(sql, f"contribution to the change by {dim}")
        if not rows:
            return []
        parts = []
        changes: dict[str, float] = {}
        for r in rows[:3]:
            c, pv = _num(r.get("cur")) or 0.0, _num(r.get("prev")) or 0.0
            if abs(c - pv) < 1e-9:
                continue
            changes[str(r.get("k"))] = round(c - pv, 6)
            parts.append(f"{r.get('k')} {'+' if c - pv > 0 else ''}{self.fmt(c - pv, unit)}")
        if not parts:
            return []
        sql_ev = self.r.evidence[-1].id
        self.r.evidence.append(EvidenceRef(
            id=f"E{len(self.r.evidence) + 1}", kind=EvidenceKind.computation, tool="measure_calculate",
            title=f"Change by {dim}: {(cw or {}).get('label')} vs {(pw or {}).get('label')}",
            formula="change = current − previous, per entity", inputs={"rows": rows[:5]}, output=changes,
            warehouse_version=self.r.ex.warehouse_version))
        ev = [sql_ev, self.r.evidence[-1].id]
        dl = _lower(_table_label(self.sem, dim, self.p.lang))
        return [Finding(claim=self.tx(f"Largest contributions to the change by {dl} (a breakdown, not a cause): " + "; ".join(parts),
                                      f"Dəyişikliyə ən çox təsir edən {dl} (bölgüdür, səbəb deyil): " + "; ".join(parts)),
                        status=FindingStatus.verified, evidence_ids=ev)]

    def _grouped(self, w: dict[str, Any] | None, charts: list[dict[str, Any]], cur_lab: str) -> list[Finding]:
        m, p = self.m, self.p
        name = f", any_value({self.group_name}) AS name" if self.group_name else ""
        if m.kind == "count":
            agg = f"count(DISTINCT t.{p.distinct_column})" if p.agg == "count_distinct" and p.distinct_column else "count(*)"
        else:
            fn = {"avg": "avg", "max": "max", "min": "min"}.get(p.agg, "sum" if m.additive else "avg")
            agg = f"{fn}({m.expr})"
        cur = f", {m.currency} AS currency" if m.unit == "currency" and m.currency else ""
        grp = "1, 3" if cur else "1"
        sql = (f"SELECT {self.group_expr} AS k, {agg} AS value{cur}{name} {self.frm()} WHERE {self.where(w)} AND {self.group_expr} IS NOT NULL "
               f"GROUP BY {grp} ORDER BY value DESC NULLS LAST LIMIT 20")
        rows = self.r.run(sql, f"{self.label()} by {p.group_by[0]}")
        if not rows:
            return []
        ev = self.r.evidence[-1].id
        unit = (rows[0].get("currency") if cur else None) or ("records" if m.kind == "count" else m.unit)
        gl = _table_label(self.sem, p.group_by[0], p.lang)
        out = []
        for r in rows[:5]:
            nm = f" ({r['name']})" if r.get("name") and str(r["name"]) != str(r["k"]) else ""
            out.append(Finding(claim=f"{self.label()} — {gl} {r['k']}{nm}: {self.fmt(r.get('value'), unit)} ({cur_lab})",
                               status=FindingStatus.verified, evidence_ids=[ev]))
        charts.append({"type": "bar", "title": f"{self.label()} — {gl}", "x": "k", "y": ["value"],
                       "data": [{"k": r["k"], "value": _num(r.get("value"))} for r in rows], "unit": unit, "evidence_ids": [ev]})
        return out

    def _series(self, w: dict[str, Any] | None, charts: list[dict[str, Any]]) -> None:
        m, p = self.m, self.p
        if self.snapshot:
            agg = f"sum({m.expr})" if m.kind != "count" else "count(*)"
            per = f"t.{self.tcol}"
        else:
            agg = "count(*)" if m.kind == "count" else f"{'sum' if m.additive and p.agg == 'sum' else (p.agg if p.agg in ('avg', 'max', 'min') else 'avg')}({m.expr})"
            per = f"date_trunc('{p.time_grain}', t.{self.tcol})"
        where = " AND ".join(self.preds + _time_preds(self.sem, self.table, self.tcol, w))
        sql = f"SELECT {per} AS period, {agg} AS value {self.frm()} WHERE {where} GROUP BY 1 ORDER BY 1 LIMIT 400"
        rows = self.r.run(sql, f"{self.label()} by {p.time_grain}")
        if not rows:
            return
        if self.snapshot:   # stock: the last snapshot of each bucket, never a sum over days
            buckets: dict[str, dict[str, Any]] = {}
            for r in rows:
                d = _dt(r["period"])
                if d is None:
                    continue
                k = (d.replace(day=1) if p.time_grain == "month" else d - timedelta(days=d.weekday()) if p.time_grain == "week" else d).date().isoformat()
                buckets[k] = {"period": k, "value": _num(r.get("value"))}
            data = list(buckets.values())
        else:
            data = [{"period": str(r["period"])[:10], "value": _num(r.get("value"))} for r in rows]
        charts.append({"type": "line", "title": f"{self.label()} — {p.time_grain}", "x": "period", "y": ["value"], "data": data,
                       "unit": "records" if m.kind == "count" else m.unit, "evidence_ids": [self.r.evidence[-1].id]})

    # ------------------------------------------------------------------ methodology
    def methodology(self, cw: dict[str, Any] | None, pw: dict[str, Any] | None, cur: dict[str, Any] | None,
                    prev: dict[str, Any] | None, covered: int | None, first: date | None, last: date | None) -> dict[str, Any]:
        m, p = self.m, self.p
        assumptions: list[str] = []
        if m.kind == "count":
            formula = (f"count(DISTINCT {self.table}.{p.distinct_column})" if p.agg == "count_distinct" and p.distinct_column
                       else f"count({self.table} records)")
        elif p.agg == "share":
            formula = f"Σ {m.formula.replace('Σ ', '')} [{' AND '.join(p.share_filters)}] / Σ {m.formula.replace('Σ ', '')}"
        else:
            formula = (m.formula if m.formula.startswith("Σ") else f"{p.agg if p.agg != 'sum' else 'Σ'}({m.formula})")
            if p.agg in ("avg", "max", "min") and m.formula.startswith("Σ"):
                formula = f"{p.agg}({m.formula[2:]})"
        if not m.additive and m.kind == "column":
            assumptions.append(self.tx(f"{_human(m.inputs[0].split('.')[1])} is a per-unit / rate value: it is averaged, never added up.",
                                       f"{_az_word(self.sem, self.table, m.inputs[0].split('.')[1])} vahid başına / sürət göstəricisidir: toplanmır, orta götürülür."))
        if self.snapshot:
            assumptions.append(self.tx("Stock levels are read at the latest snapshot in the period (never summed over days).",
                                       "Qalıqlar dövrün son snapshot tarixi üzrə götürülür (günlər üzrə toplanmır)."))
        elif self.temporal and self.temporal.kind == "interval":
            assumptions.append(self.tx(f"Records are counted in the period of their {_human(self.tcol)} (not prorated).",
                                       f"Qeydlər {_az_word(self.sem, self.table, self.tcol)} tarixinin düşdüyü dövrə aid edilir (bölüşdürülmür)."))
        if m.role in ("value", "margin") or p.semantic_note in ("revenue",):
            has_invoice = any("invoice" in t for t in self.sem.canonical.tables)
            if not has_invoice:
                assumptions.append(self.tx(
                    "Not invoiced or recognised revenue: the data has no invoice records. "
                    + ("This is the value of orders by the date they were placed (order intake)." if p.basis == "start" and self.temporal and self.temporal.done
                       else "This is the value of completed / shipped records at their own price." if p.basis == "done" else ""),
                    "Fakturalı və ya tanınmış gəlir deyil: datada faktura qeydləri yoxdur. "
                    + ("Bu, sifarişlərin verildiyi tarixə görə dəyəridir (sifariş axını)." if p.basis == "start" and self.temporal and self.temporal.done
                       else "Bu, tamamlanmış / göndərilmiş qeydlərin öz qiyməti ilə dəyəridir." if p.basis == "done" else "")).strip())
        if m.role == "margin":
            assumptions.append(self.tx("Gross margin at standard product cost: discounts, freight and overheads are not in the data.",
                                       "Standart məhsul maya dəyəri ilə ümumi marja: endirim, daşınma və əlavə xərclər datada yoxdur."))
        if m.joins and m.kind == "product":
            assumptions.append(self.tx("The per-unit amount comes from master data (current value), not from the transaction.",
                                       "Vahid məbləği əsas məlumatdan (cari dəyər) götürülür, əməliyyatın özündən deyil."))
        return {
            "kind": "derived", "table": self.table, "metric": self.label(), "measure": m.key,
            "formula": formula, "aggregation": p.agg, "unit": (cur or {}).get("unit") or m.unit,
            "basis": self.basis_text(),
            "period": {"label": self._disp((cw or {}).get("label")), "start": (cw or {}).get("local_start") or (cw or {}).get("start"),
                       "end": (cw or {}).get("local_end") or (cw or {}).get("end"), "timezone": (cw or {}).get("timezone")} if cw else None,
            "comparison": {"label": self._disp((pw or {}).get("label")), "start": (pw or {}).get("local_start") or (pw or {}).get("start"),
                           "end": (pw or {}).get("local_end") or (pw or {}).get("end"),
                           "aligned_days": covered} if pw else None,
            "filters": self.filter_text + self.r.excluded + ([self.tx(f"{_human(self.tcol)} is set", f"{_az_word(self.sem, self.table, self.tcol)} doldurulub")]
                                                             if p.basis == "done" else []),
            "grouping": list(p.group_by) + ([p.time_grain] if p.time_grain else []),
            "assumptions": assumptions,
            "coverage": {"rows": (cur or {}).get("rows"), "rows_previous": (prev or {}).get("rows"),
                         "missing_inputs": (cur or {}).get("missing"), "data_extent": [str(first) if first else None, str(last) if last else None],
                         "days_with_data": (cur or {}).get("days_with_data")},
            "sql": [e.sql for e in self.r.evidence if e.kind == EvidenceKind.sql and e.sql][:4],
        }


# ============================================================================ governed KPI comparison
def _governed_compare(ctx: Any, sem: Any, p: MeasureParams) -> ToolResult:
    """Current vs comparison period of a governed KPI (both computed by the KPI engine)."""
    from nexus.analytics.kpi import KpiParams, kpi_tool
    az = p.lang == "az"
    md = sem.metrics.get(p.metric)
    label = (md.label.get("az") if (az and md) else None) or (md.label.get("en") if md else None) or p.metric

    def kp(w: dict[str, Any] | None) -> KpiParams:
        kw: dict[str, Any] = {"metric": p.metric}
        dims: dict[str, list[str]] = {}
        for nid in p.entity_filters:
            cls, _, raw = nid.partition(":")
            d = {"Site": "site", "ProductionLine": "line", "Equipment": "equipment", "Product": "product"}.get(cls)
            if d:
                dims.setdefault(d, []).append(raw)
        kw.update(dims)
        if w:   # UTC bounds of the (localised) window, like the planner's KPI steps
            kw["start"], kw["end"], kw["timezone"] = _dt(w["start"]), _dt(w["end"]), "UTC"
        return KpiParams(**kw)

    cur_w, cmp_w = p.window, p.compare
    as_of = None
    try:
        from nexus.agent.tools import data_as_of
        as_of = _dt(data_as_of(ctx))
    except Exception:  # noqa: BLE001
        pass
    covered = None
    if cur_w and as_of is not None:
        tz = cur_w.get("timezone")
        a = as_of
        if tz and tz != "UTC":
            try:
                from zoneinfo import ZoneInfo
                a = as_of.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(tz)).replace(tzinfo=None)
            except Exception:  # noqa: BLE001
                pass
        last_full = (a + timedelta(seconds=1)).date() - timedelta(days=1) if a.time() < datetime.min.time().replace(hour=23) else a.date()
        cur_w, cmp_w, covered = align(cur_w, cmp_w, last_full)
    res_c = kpi_tool(ctx, kp(cur_w))
    res_p = kpi_tool(ctx, kp(cmp_w)) if cmp_w else None
    ev: list[EvidenceRef] = []
    for r in (res_c, res_p):
        if r is None:
            continue
        for e in r.evidence:
            e.id = f"E{len(ev) + 1}"
            ev.append(e)
    cur_ev = res_c.evidence[0].id if res_c.evidence else None
    prev_ev = res_p.evidence[0].id if (res_p and res_p.evidence) else None
    dc = res_c.data if isinstance(res_c.data, dict) else {}
    dp = res_p.data if (res_p and isinstance(res_p.data, dict)) else {}
    findings: list[Finding] = []
    from nexus.agent.narrate import _fmt_kpi, fmt_num
    from nexus.semantic.timeparse import display_label
    cl = display_label((cur_w or {}).get("label"), p.lang)
    pl = display_label((cmp_w or {}).get("label"), p.lang)
    unit = dc.get("unit") or ""
    vc, vp = dc.get("value"), dp.get("value")
    if res_c.status == "ok" and vc is not None and vp is not None:
        d = float(vc) - float(vp)
        pct = d / abs(float(vp)) * 100 if vp else None
        ev.append(EvidenceRef(id=f"E{len(ev) + 1}", kind=EvidenceKind.computation, tool="measure_calculate",
                              title=f"Change of {label}: {(cur_w or {}).get('label')} vs {(cmp_w or {}).get('label')}",
                              formula="change = current − previous; change % = change / |previous| × 100",
                              inputs={"current": vc, "previous": vp}, output={"change": round(d, 8), "change_pct": None if pct is None else round(pct, 4),
                                                                               "change_pp": round(d * 100, 4) if unit == "ratio" else None}))
        better = (md.direction == "lower_is_better") == (d < 0) if md is not None and md.direction else None
        if unit == "ratio":
            delta = (f"{'+' if d > 0 else ''}{fmt_num(d * 100, p.lang, 1)} " + ("faiz bəndi" if az else "percentage points"))
        else:
            delta = f"{'+' if d > 0 else ''}{_fmt_kpi(d, unit, p.lang)}" + (f" ({'+' if pct > 0 else ''}{fmt_num(pct, p.lang, 1)}%)" if pct is not None else "")
        if abs(d) < 1e-9 or (pct is not None and abs(pct) < 0.5):
            verdict = "praktiki dəyişməyib" if az else "practically unchanged"
        else:
            verdict = ("artıb" if d > 0 else "azalıb") if az else ("increased" if d > 0 else "decreased")
        q = "" if better is None or abs(d) < 1e-9 else ((" — yaxşılaşma" if better else " — pisləşmə") if az else (" — an improvement" if better else " — a deterioration"))
        claim = (f"{label} {cl} dövründə {pl} ilə müqayisədə {verdict}: {_fmt_kpi(vc, unit, p.lang)} və {_fmt_kpi(vp, unit, p.lang)}, dəyişiklik {delta}{q}"
                 if az else f"{label} {verdict} in {cl} compared with {pl}: {_fmt_kpi(vc, unit, p.lang)} vs {_fmt_kpi(vp, unit, p.lang)}, change {delta}{q}")
        findings.append(Finding(claim=claim, status=FindingStatus.verified, evidence_ids=[e for e in (cur_ev, prev_ev, ev[-1].id) if e]))
    for r, lab, eid in ((res_c, cl, cur_ev), (res_p, pl, prev_ev)):
        if r is None:
            continue
        d = r.data if isinstance(r.data, dict) else {}
        if r.status == "ok" and d.get("value") is not None:
            findings.append(Finding(claim=f"{label} = {_fmt_kpi(d['value'], unit, p.lang)} ({lab})", status=FindingStatus.verified,
                                    evidence_ids=[e for e in (eid,) if e]))
        else:
            findings.append(Finding(claim=(f"{label}: {lab} üçün hesablana bilmədi" if az else f"{label}: cannot be computed for {lab}"),
                                    status=FindingStatus.insufficient))
    unc = []
    if covered:
        unc.append(f"Cari dövr natamamdır; hər iki dövr ilk {covered} gün üzrə müqayisə olunur." if az
                   else f"The current period is incomplete; both periods are compared over their first {covered} days.")
    meth = {"kind": "governed", "metric": label, "measure": p.metric, "formula": dc.get("formula"), "aggregation": "kpi",
            "unit": unit, "basis": None,
            "period": {"label": cl, "start": (cur_w or {}).get("local_start"), "end": (cur_w or {}).get("local_end"), "timezone": (cur_w or {}).get("timezone")} if cur_w else None,
            "comparison": {"label": pl, "start": (cmp_w or {}).get("local_start"), "end": (cmp_w or {}).get("local_end"), "aligned_days": covered} if cmp_w else None,
            "filters": [f"{k} = {', '.join(v)}" for k, v in (dc.get("filters") or {}).items() if v],
            "grouping": list(dc.get("group_by") or []), "assumptions": list(dc.get("assumptions") or []),
            "coverage": {"rows": sum((dc.get("record_totals") or {}).values()) or None,
                         "rows_previous": sum((dp.get("record_totals") or {}).values()) or None},
            "sql": list(dc.get("sql") or [])[:3]}
    return ToolResult(tool="measure_calculate", status="ok" if findings and findings[0].status == FindingStatus.verified else "insufficient",
                      summary=findings[0].claim if findings else label, evidence=ev, findings=findings,
                      charts=list(res_c.charts), data={"methodology": meth, "uncertainty": unc, "label": label, "unit": unit},
                      warnings=list(res_c.warnings) + (list(res_p.warnings) if res_p else []))
