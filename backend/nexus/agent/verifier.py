"""Claim-level verification of an answer against the investigation's evidence ledger.

Checks (all deterministic):

1. **Citations** — every ``[E#]`` cited in the narrative exists in the ledger.
2. **Numbers** — every number in a claim (``1,234.5`` / ``1 234,5`` / ``1.234,5`` / ``85.3%`` /
   values with units, rounded) matches a value present in the cited evidence (record rows,
   SQL previews, KPI computations, computation outputs, document excerpts), within the
   displayed precision or 0.5 % relative tolerance; ratio<->percent and min<->h conversions
   are accepted. Dates, times, identifiers (``WO-26-00128``, ``BKU-L1``), years and citation
   ids are not treated as quantities.
3. **Causal language** — "caused / because / due to / led to / səbəb oldu / görə / из-за ..."
   is only allowed when the claim is backed by a documented finding (``basis=documented``)
   or a recorded causal / dependency edge (CAUSED_DOWNTIME, FEEDS, SUPPLIES_UTILITY), or when
   the sentence itself is hedged ("not proof of cause"). Otherwise the claim is downgraded.
4. **Contradictions** — the same quantity reported with different values by different sources
   (document-stated downtime duration vs the downtime record of the same asset; the same
   computation title with different outputs). Contradicting evidence is cross-linked through
   ``EvidenceRef.conflicts_with``.

Unsupported claims are stripped from the narrative (and listed), unsupported findings are
downgraded; when nothing can be verified the caller abstains.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable

from nexus.core.evidence import CauseBasis, EvidenceKind, EvidenceRef, Finding, FindingStatus

__all__ = ["VerifyResult", "parse_numbers", "evidence_numbers", "verify_text", "verify_answer",
           "find_contradictions", "CAUSAL_RE"]

# ----------------------------------------------------------------------------- patterns

_CITE_RE = re.compile(r"\[(E\d+(?:\s*[,;]\s*E\d+)*)\]")
_CAUSAL_PATTERNS = [
    r"\bcaus(?:ed|es|ing)\b", r"\bbecause\b", r"\bdue to\b", r"\bresult(?:ed|s)? in\b", r"\bled to\b",
    r"\bleads to\b", r"\broot cause\b", r"\btriggered\b", r"\bresponsible for\b",
    r"səbəb oldu", r"səbəb olub", r"səbəbi\b", r"\bgörə\b", r"nəticəsində", r"\bucbatından\b", r"üzündən",
    r"из-за", r"причиной", r"вызвал", r"привел",
]
CAUSAL_RE = re.compile("|".join(_CAUSAL_PATTERNS), re.I)
_HEDGE_RE = re.compile(r"not (?:a )?proof|not proven|not causation|is not causation|association|correlat|hypothes|"
                       r"temporal precedence|səbəbin sübutu deyil|sübut deyil|ehtimal|fərziyyə|не доказ", re.I)
_NEGATED_CAUSAL_RE = re.compile(r"(?:does|do|did|can)\s?not\s(?:establish|prove|show|confirm|mean)|not\s(?:established|proven)|"
                                r"sübut etmir|təsdiq etmir|göstərmir ki|не доказывает|не подтверждает", re.I)
_DOCUMENTED_MARK_RE = re.compile(r"documented|sənədləşdirilmiş|sənədləşdirilib|recorded|qeyd", re.I)

_STRIP_PATTERNS = [
    _CITE_RE,
    re.compile(r"\bF\d+\b"),
    re.compile(r"\b\d{4}-\d{2}-\d{2}(?:[ T]\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?)?"),
    re.compile(r"\b\d{1,2}\.\d{1,2}\.\d{4}\b"),
    re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\b"),
    re.compile(r"[A-Za-zÀ-ÿƏəĞğİıŞşÇçÖöÜü_]+[\w]*(?:[-_/:.][\w]+)+"),     # ids: BKU-L1, WO-26-00128, p.1, file.pdf
    re.compile(r"\b\d+(?:[-_/][\w]+)*[-_/][A-Za-z][\w-]*"),                # 26-Nov, 6316-C3
    re.compile(r"\b[A-Za-z]+\d+[A-Za-z\d]*\b"),                            # E5, Q3, L1, IR2026
    re.compile(r"\b\d+[A-Za-z]{1,3}\d*\b(?!/)"),                           # 3rd, 2b (not 7mm/s handled below)
    re.compile(r"^\s*\d+[.)]\s", re.M),                                    # list numbering
    re.compile(r"\b(?:19|20)\d{2}\b"),                                     # years
    # day-of-month dates: "29 November", "29 noyabr", "November 29"
    re.compile(r"\b\d{1,2}\s(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec|yanvar|fevral|mart|aprel|iyun|iyul|"
               r"avqust|sentyabr|oktyabr|noyabr|dekabr|январ|феврал|март|апрел|ма[йя]|июн|июл|август|сентябр|октябр|"
               r"ноябр|декабр)\w*", re.I),
    re.compile(r"\b(?:january|february|march|april|may|june|july|august|september|october|november|december)\s\d{1,2}\b",
               re.I),
    # ordinal entity labels ("Baku Line 2", "Shift 3", "Xətt 1"): names, not quantities
    re.compile(r"\b(?:[Ll]ine|[Ss]ite|[Pp]lant|[Ss]hift|[Hh]all|[Aa]rea|[Cc]ell|[Ss]tation|[Zz]one|[Bb]ay|[Ww]arehouse|"
               r"[Xx]ətt(?:i)?|[Nn]övbə|[Ss]ex|[Zz]avod|[Ll]iniya|[Ss]mena)\s(?:No\.?\s?|№\s?)?\d{1,2}\b(?![\d.,]|\s?%)"),
    re.compile(r"(?:^|\s)#{1,6}\s.*$", re.M),                              # headings
]

_NUM_RE = re.compile(
    r"(?<![\w.,])"
    r"(?P<num>[-+]?(?:\d{1,3}(?:[  ]\d{3})+(?:,\d+)?"          # 1 234,5 (nbsp groups)
    r"|\d{1,3}(?: \d{3})+,\d+"                                            # 1 234,5 (space groups, decimal comma)
    r"|\d{1,3}(?: \d{3})+(?!\d|[.,]\d)"                                    # 6 846, 10 000 (AZ/RU thousands, integer; a following ", " is punctuation)
    r"|\d{1,3}(?:,\d{3})+(?:\.\d+)?"                                      # 1,234.5
    r"|\d{1,3}(?:\.\d{3})+,\d+"                                           # 1.234,5
    r"|\d+(?:[.,]\d+)?))"
    r"(?P<pct>\s?%)?"
    r"(?P<unit>\s?(?:min(?:utes?)?|dəq(?:iqə)?|h(?:ours?|rs?)?|saat|days?|gün|s(?:ec)?)\b)?"
)


def _variants(num: str) -> tuple[list[float], int]:
    """All plausible float readings of a formatted number and the displayed decimals."""
    s = num.replace(" ", " ").replace(" ", " ")
    out: list[float] = []
    dec = 0
    if " " in s:
        s2 = s.replace(" ", "")
        if "," in s2:
            ip, fp = s2.split(",", 1)
            out.append(float(ip + "." + fp))
            dec = len(fp)
        else:
            out.append(float(s2))
        return out, dec
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):     # 1.234,5
            ip, fp = s.replace(".", "").split(",", 1)
        else:                               # 1,234.5
            ip, fp = s.replace(",", "").split(".", 1)
        return [float(ip + "." + fp)], len(fp)
    if "," in s:
        parts = s.split(",")
        if len(parts) > 2:                  # 1,234,567
            return [float(s.replace(",", ""))], 0
        ip, fp = parts
        if len(fp) == 3:                    # 1,234 (EN thousands) or 1,234 (AZ decimal)
            return [float(ip + fp), float(ip + "." + fp)], 0
        return [float(ip + "." + fp)], len(fp)
    if "." in s:
        parts = s.split(".")
        if len(parts) > 2:                  # 1.234.567
            return [float(s.replace(".", ""))], 0
        ip, fp = parts
        if len(fp) == 3 and ip.lstrip("-+") and len(ip.lstrip("-+")) <= 3:
            return [float(s), float(ip + fp)], 3
        return [float(s)], len(fp)
    return [float(s)], 0


@dataclass
class _Num:
    raw: str
    values: list[float]
    decimals: int
    percent: bool
    unit: str | None


_LIST_NUM = _STRIP_PATTERNS[9]


def _scrub(text: str, keep_list_numbers: bool = False) -> str:
    t = text
    for rx in _STRIP_PATTERNS:
        if keep_list_numbers and rx is _LIST_NUM:
            continue
        t = rx.sub(" ", t)
    return t


def parse_numbers(text: str, *, scrub: bool = True, evidence: bool = False) -> list[_Num]:
    """Quantities in ``text`` (identifiers, dates, times, years and citations removed).

    ``evidence=True`` keeps list numbering ("3. Root cause"): a quoted passage may cite it mid-line."""
    t = _scrub(text, keep_list_numbers=evidence) if scrub else text
    out: list[_Num] = []
    for m in _NUM_RE.finditer(t):
        raw = m.group("num")
        try:
            vals, dec = _variants(raw)
        except ValueError:
            continue
        unit = (m.group("unit") or "").strip().lower() or None
        out.append(_Num(raw=raw, values=vals, decimals=dec, percent=bool(m.group("pct")), unit=unit))
    return out


def _walk_numbers(obj: Any, out: list[float], depth: int = 0) -> None:
    if depth > 6 or len(out) > 20000:
        return
    if isinstance(obj, bool) or obj is None:
        return
    if isinstance(obj, (int, float)):
        if obj == obj:  # not NaN
            out.append(float(obj))
        return
    if isinstance(obj, str):
        if len(obj) > 5000:
            obj = obj[:5000]
        for n in parse_numbers(obj, scrub=True, evidence=True):
            out.extend(n.values)
        return
    if isinstance(obj, dict):
        for v in obj.values():
            _walk_numbers(v, out, depth + 1)
        return
    if isinstance(obj, (list, tuple, set)):
        for v in list(obj)[:500]:
            _walk_numbers(v, out, depth + 1)


def evidence_numbers(ev: EvidenceRef) -> list[float]:
    """Every numeric value an evidence item exposes (preview rows, outputs, inputs, excerpt, title)."""
    out: list[float] = []
    _walk_numbers(ev.preview, out)
    _walk_numbers(ev.output, out)
    _walk_numbers(ev.inputs, out)
    if ev.row_count is not None:
        out.append(float(ev.row_count))
    if ev.excerpt:
        _walk_numbers(ev.excerpt, out)
    _walk_numbers(ev.title, out)
    return out


def _matches(n: _Num, values: Iterable[float]) -> bool:
    vals = list(values)
    for x in n.values:
        abs_tol = 0.5 * 10 ** (-n.decimals) + 1e-9
        for v in vals:
            cands = [v]
            if n.percent:
                cands.append(v * 100)
            elif n.unit:  # a duration written in another unit (455 min = 7.58 h)
                cands += [v * 60, v / 60, v * 1440, v / 1440, v * 24, v / 24]
            for c in cands:
                tol = max(abs_tol, 0.005 * abs(c))
                if abs(x - c) <= tol:
                    return True
                if abs(abs(x) - abs(c)) <= tol:  # sign written as words ("decreased by 0.7 pp", "azalma 0,7")
                    return True
    return False


# ----------------------------------------------------------------------------- results


@dataclass
class VerifyResult:
    text: str
    report: dict[str, Any]
    unsupported: list[dict[str, Any]] = field(default_factory=list)
    findings: list[Finding] | None = None


def _causal_ok(claim: str, cites: list[str], items: dict[str, EvidenceRef], findings: list[Finding] | None) -> bool:
    if _HEDGE_RE.search(claim):
        return True
    for f in findings or []:
        if f.basis == CauseBasis.documented and set(f.evidence_ids) & set(cites) and f.status != FindingStatus.insufficient:
            return True
    for e in cites:
        ev = items.get(e)
        if ev is None:
            continue
        for edge in ev.graph_edges or []:
            if edge.get("rel") in ("CAUSED_DOWNTIME", "FEEDS", "SUPPLIES_UTILITY") and edge.get("verified", True) is not False:
                return True
    return False


def _claims(text: str) -> list[tuple[int, str, bool]]:
    """(line index, claim text, skip) — bullets are claims, paragraphs are split into sentences."""
    out: list[tuple[int, str, bool]] = []
    skip_section = False
    for i, line in enumerate(text.splitlines()):
        s = line.strip()
        if not s:
            continue
        if s.startswith("#"):
            skip_section = bool(re.search(r"uncertainty|data gaps|qeyri-müəyyənlik|boşluq|неопредел", s, re.I))
            continue
        if re.match(r"^\s*(?:[-*]|\d+[.)])\s+", line) or _CITE_RE.search(s):
            # bullets, and lines whose citations close the line, are one claim (quoted text may contain periods)
            out.append((i, s, skip_section))
        else:
            for sent in re.split(r"(?<=[.!?])\s+(?=[A-ZƏÜÖĞIŞÇА-Я*\[])", s):
                if sent.strip():
                    out.append((i, sent.strip(), skip_section))
    return out


def verify_text(text: str, items: dict[str, EvidenceRef], *, findings: list[Finding] | None = None,
                strip: bool = True) -> VerifyResult:
    """Verify a markdown narrative against ledger ``items`` (id -> EvidenceRef)."""
    rep: dict[str, Any] = {"claims_total": 0, "supported": 0, "unsupported": 0, "numbers_checked": 0,
                           "numbers_matched": 0, "citations_checked": 0, "citations_valid": 0,
                           "causal_claims": 0, "causal_downgraded": 0, "contradictions": []}
    unsupported: list[dict[str, Any]] = []
    num_cache: dict[str, list[float]] = {}
    lines = text.splitlines()
    drop_lines: set[int] = set()
    line_edits: dict[int, str] = {}
    for idx, claim, skip in _claims(text):
        cites: list[str] = []
        for grp in _CITE_RE.findall(claim):
            cites += [c.strip() for c in re.split(r"[,;]", grp) if c.strip()]
        nums = parse_numbers(claim)
        # a hedged / negated causal sentence ("does not establish that X caused Y") is not a causal claim
        causal = bool(CAUSAL_RE.search(claim)) and not _NEGATED_CAUSAL_RE.search(claim)
        if skip or (not cites and not nums and not causal):
            continue
        rep["claims_total"] += 1
        reasons: list[str] = []
        valid = [c for c in cites if c in items]
        rep["citations_checked"] += len(cites)
        rep["citations_valid"] += len(valid)
        bad = [c for c in cites if c not in items]
        if bad:
            reasons.append(f"unknown evidence id(s) {bad}")
        values: list[float] = []
        for c in valid:
            if c not in num_cache:
                num_cache[c] = evidence_numbers(items[c])
            values += num_cache[c]
        for n in nums:
            rep["numbers_checked"] += 1
            if valid and _matches(n, values):
                rep["numbers_matched"] += 1
            else:
                reasons.append(f"number {n.raw}{'%' if n.percent else ''} not found in the cited evidence"
                               if valid else f"number {n.raw} has no citation")
        if (cites or nums) and not valid:
            reasons.append("no valid citation")
        if causal:
            rep["causal_claims"] += 1
            if not _causal_ok(claim, valid, items, findings):
                rep["causal_downgraded"] += 1
                note = " _(causal wording not backed by a documented cause — treat as hypothesis)_"
                line_edits[idx] = (line_edits.get(idx) or lines[idx]) + note
        if reasons:
            rep["unsupported"] += 1
            unsupported.append({"claim": claim, "reasons": reasons})
            if strip:
                if re.match(r"^\s*(?:[-*]|\d+[.)])\s+", lines[idx]) or lines[idx].strip() == claim:
                    drop_lines.add(idx)
                else:
                    line_edits[idx] = (line_edits.get(idx) or lines[idx]).replace(claim, "").strip()
        else:
            rep["supported"] += 1
    new_lines = []
    for i, line in enumerate(lines):
        if i in drop_lines:
            continue
        new_lines.append(line_edits.get(i, line))
    cleaned = "\n".join(new_lines)
    cleaned = re.sub(r"(###[^\n]*\n)(?=\s*(?:###|\Z))", "", cleaned)   # drop headings left empty
    rep["contradictions"] = find_contradictions(items)
    return VerifyResult(text=cleaned.strip(), report=rep, unsupported=unsupported)


def verify_findings(findings: list[Finding], items: dict[str, EvidenceRef]) -> tuple[list[Finding], dict[str, int]]:
    """Downgrade findings whose evidence is missing, whose numbers are not in their evidence, or whose
    causal wording is not documented."""
    stats = {"findings_total": len(findings), "findings_downgraded": 0}
    out: list[Finding] = []
    for f in findings:
        f = f.model_copy(deep=True)
        valid = [e for e in f.evidence_ids if e in items]
        reasons = []
        if len(valid) != len(f.evidence_ids):
            reasons.append("unknown evidence ids removed")
            f.evidence_ids = valid
        values: list[float] = []
        for e in valid:
            values += evidence_numbers(items[e])
        bad_nums = [n.raw for n in parse_numbers(f.claim) if not _matches(n, values)]
        if bad_nums:
            reasons.append(f"numbers not in evidence: {bad_nums[:5]}")
        if f.status != FindingStatus.insufficient and (not valid or bad_nums):
            f.status = FindingStatus.insufficient
            stats["findings_downgraded"] += 1
        elif (CAUSAL_RE.search(f.claim) and f.basis != CauseBasis.documented
              and not _HEDGE_RE.search(f.claim) and not _causal_ok(f.claim, valid, items, None)):
            if f.status == FindingStatus.verified:
                f.status = FindingStatus.inferred
                stats["findings_downgraded"] += 1
            f.basis = f.basis or CauseBasis.hypothesis
            reasons.append("causal wording without a documented cause")
        if reasons:
            f.notes = ((f.notes + "; ") if f.notes else "") + "verifier: " + "; ".join(reasons)
        out.append(f)
    return out, stats


def verify_answer(markdown: str, findings: list[Finding], items: dict[str, EvidenceRef], *,
                  strip: bool = True) -> tuple[str, list[Finding], dict[str, Any], list[dict[str, Any]]]:
    """Full answer verification: findings first (so documented bases are known), then the narrative."""
    vf, fstats = verify_findings(findings, items)
    res = verify_text(markdown, items, findings=vf, strip=strip)
    rep = {**res.report, **fstats,
           "findings_verified": sum(1 for f in vf if f.status == FindingStatus.verified),
           "findings_inferred": sum(1 for f in vf if f.status == FindingStatus.inferred)}
    return res.text, vf, rep, res.unsupported


# ----------------------------------------------------------------------------- contradictions

_DOWN_CUE = re.compile(r"down|stop|outage|halt|standstill|dayan|duru|простой|останов", re.I)
_DUR_RE = re.compile(r"(?<![\w.])(\d+(?:[.,]\d+)?)\s*(hours?|hrs?|h|saat|minutes?|mins?|min|dəq(?:iqə)?|ч(?:ас)?|мин)\b", re.I)


def _to_minutes(v: float, unit: str) -> float:
    u = unit.lower()
    return v * 60 if u.startswith(("h", "saat", "ч")) else v


def find_contradictions(items: dict[str, EvidenceRef]) -> list[dict[str, Any]]:
    """Same quantity, different sources, different values (bounded, conservative)."""
    out: list[dict[str, Any]] = []
    # (1) document-stated downtime durations vs downtime records of the same asset / line
    rec_rows: list[tuple[str, dict[str, Any]]] = []
    for eid, ev in items.items():
        if ev.kind in (EvidenceKind.record, EvidenceKind.sql):
            for r in ev.preview[:50]:
                if isinstance(r, dict) and r.get("duration_min") is not None and (r.get("equipment_id") or r.get("line_id")):
                    rec_rows.append((eid, r))
    pairs: set[tuple[str, str]] = set()
    seen_text: set[str] = set()
    if rec_rows:
        for eid, ev in items.items():
            if ev.kind == EvidenceKind.document and ev.excerpt:
                if ev.excerpt in seen_text:   # the same passage returned by two tools
                    continue
                seen_text.add(ev.excerpt)
            if ev.kind != EvidenceKind.document or not ev.excerpt:
                continue
            text = ev.excerpt
            for sent in re.split(r"(?<=[.!?\n])\s+", text):
                if not _DOWN_CUE.search(sent):
                    continue
                for m in _DUR_RE.finditer(sent):
                    try:
                        val = float(m.group(1).replace(",", "."))
                    except ValueError:
                        continue
                    doc_min = _to_minutes(val, m.group(2))
                    for rid, row in rec_rows:
                        keys = [str(row.get(k)) for k in ("equipment_id", "line_id") if row.get(k)]
                        if not any(k.lower() in text.lower() for k in keys):
                            continue
                        if not _mentions_date(text, row.get("start_ts")):
                            continue  # same asset, but nothing ties the passage to THIS event
                        row_key = row.get("_record_id") or (row.get("equipment_id"), row.get("line_id"),
                                                            str(row.get("start_ts")), row.get("duration_min"))
                        if (eid, str(row_key)) in pairs:
                            continue
                        rec_min = float(row["duration_min"])
                        if abs(doc_min - rec_min) > max(15.0, 0.1 * rec_min) and doc_min > 0.25 * rec_min and doc_min < 4 * rec_min:
                            item = {"quantity": "downtime duration (min)", "entity": keys[0],
                                    "values": [{"evidence_id": eid, "value": round(doc_min, 1), "source": "document",
                                                "text": m.group(0)},
                                               {"evidence_id": rid, "value": rec_min, "source": "record"}]}
                            if item not in out:
                                out.append(item)
                                pairs.add((eid, str(row_key)))
                                _link(items, eid, rid)
                            break
    # (2) the same computation (same title / formula) with different outputs
    seen: dict[tuple[str, str], tuple[str, Any]] = {}
    for eid, ev in items.items():
        if ev.kind != EvidenceKind.computation or not isinstance(ev.output, (int, float)) or "derived" in (ev.flags or []):
            continue
        key = (ev.title, ev.formula or "")
        if key in seen:
            oid, oval = seen[key]
            if oval is not None and abs(float(oval) - float(ev.output)) > max(1e-6, 0.005 * abs(float(oval))):
                out.append({"quantity": ev.title, "values": [{"evidence_id": oid, "value": oval},
                                                             {"evidence_id": eid, "value": ev.output}]})
                _link(items, oid, eid)
        else:
            seen[key] = (eid, ev.output)
    return out[:20]


def _mentions_date(text: str, ts: Any) -> bool:
    """True when ``text`` names the calendar day of ``ts`` (ISO, dd.mm.yyyy or dd/mm/yyyy)."""
    if ts is None:
        return False
    s = str(ts)
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
    if not m:
        return False
    y, mo, d = m.groups()
    forms = [f"{y}-{mo}-{d}", f"{d}.{mo}.{y}", f"{d}/{mo}/{y}", f"{int(d)}.{int(mo)}.{y}"]
    return any(f in text for f in forms)


def _link(items: dict[str, EvidenceRef], a: str, b: str) -> None:
    for x, y in ((a, b), (b, a)):
        ev = items.get(x)
        if ev is not None and y not in ev.conflicts_with:
            ev.conflicts_with.append(y)
