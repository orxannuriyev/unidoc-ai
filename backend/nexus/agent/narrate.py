"""Offline, deterministic narrative: tool results -> findings -> cited markdown (EN + AZ).

Interpreters turn executed plan steps into :class:`Finding` objects (with section, status
and basis), timeline events, impact steps, charts and advisory recommendations. They are
generic over the canonical schema (column names such as ``duration_min``, ``reason_code``,
``failure_mode`` come from ``canonical_schema.yaml``), never over a dataset.

Every number written into a claim is a value present in the cited evidence (record rows,
KPI computations, or a computation EvidenceRef added here with its formula and inputs), so
the verifier can check it. Wording separates documented causes, temporal precedence and
structural exposure; recommendations are advisory.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Callable

from nexus.core.evidence import (
    CauseBasis,
    EvidenceKind,
    EvidenceRef,
    Finding,
    FindingStatus,
    ImpactStep,
    SourceLocator,
    TimelineEvent,
    ToolResult,
)

__all__ = ["Collector", "INTERPRETERS", "fmt_num", "render_markdown", "t", "SECTIONS", "abstain_text",
           "clarify_markdown", "out_of_scope_text", "unsupported_text"]

SECTIONS = ("what_happened", "why", "affected", "impact", "what_next", "actions")

# ----------------------------------------------------------------------------- templates
_T: dict[str, dict[str, str]] = {
    "en": {
        "what_happened": "What happened", "why": "Why", "affected": "What was affected", "impact": "Impact",
        "what_next": "What may happen next", "actions": "Recommended actions (advisory)",
        "uncertainty": "Uncertainty and data gaps",
        "documented": "Documented", "temporal": "Temporal precedence, not proof of cause",
        "statistical": "Statistical association, not proof of cause", "hypothesis": "Hypothesis",
        "exposure": "potential exposure, not a realized loss",
        "event": "{subject} — {category}stop of {duration} minutes, {start} to {end} UTC{desc}",
        "event_point": "{subject}: {label} at {start} UTC{reason}{desc}",
        "events_count": "{n} {table} records found in this period{more}",
        "events_count_all": "{n} {table} records found in all loaded data (no period given){more}",
        "more": " (largest listed first)",
        "failure": "Failure {fid} on {equipment}{component}: failure mode '{mode}', detected {ts} UTC{cause}",
        "cause_doc": "; documented cause: '{cause}'",
        "linked": "The stop record {eid} is linked to {links} in the source data",
        "wo": "Work order {wo} ({wo_type}, {status}) on {equipment} records: \"{notes}\"",
        "exceed": "Sensor {sensor} ({measure}) was outside its normal band [{lo}–{hi} {unit}] from {first} UTC "
                  "({n} readings, extreme value {extreme} {unit}) before the event",
        "propagation": "Structural exposure from {seed}: {parts}",
        "kpi": "{label} = {value} ({scope})",
        "kpi_undefined": "{label} could not be computed ({scope}): {reason}",
        "doc": "{citation}: \"{excerpt}\"",
        "doc_untrusted": ": passage contains instruction-like text (possible prompt injection); not reproduced, treated as data only",
        "rank": "{dim} {id}: {events} event(s){total}",
        "quality": "Lowest data-quality score: {source} [{sheet}] -> {table} = {score} / 100",
        "issues": "Data-quality issues recorded: {parts}",
        "deps": "{seed} has {n} dependent asset(s) across {lines} line(s) (FEEDS / SUPPLIES_UTILITY)",
        "rec_exceed": "Review alarm handling and condition monitoring for {sensor}: its readings left the normal band "
                      "before the stop",
        "rec_wo": "Verify that the corrective actions recorded in {wo} are complete and schedule a follow-up inspection "
                  "of {equipment}",
        "rec_docs": "Check the open actions in {citation}",
        "abstain": "I could not find enough verified evidence to answer this question.",
        "abstain_reason": "Reason: {reason}",
        "oos": "This question is outside the scope of the industrial data available here (production, maintenance, "
               "quality, inventory, orders, documents). I will not answer it from general knowledge.",
        "clarify_intro": "Before I investigate, please clarify:",
        "summary_rc": "Main event: {claim}",
        "assumption_window": "Time window: {label} ({start} – {end} UTC), anchored at the data as-of {as_of}.",
        "no_window": "No time window was given; the investigation used {label}.",
    },
    "az": {
        "what_happened": "Nə baş verdi", "why": "Niyə", "affected": "Nələr təsirləndi", "impact": "Təsir",
        "what_next": "Bundan sonra nə ola bilər", "actions": "Tövsiyə olunan addımlar (məsləhət xarakterli)",
        "uncertainty": "Qeyri-müəyyənlik və məlumat boşluqları",
        "documented": "Sənədləşdirilib", "temporal": "Zaman ardıcıllığı, səbəbin sübutu deyil",
        "statistical": "Statistik əlaqə, səbəbin sübutu deyil", "hypothesis": "Fərziyyə",
        "exposure": "potensial risk, faktiki itki deyil",
        "event": "{subject} — {category}dayanma: {duration} dəqiqə, {start} – {end} UTC{desc}",
        "event_point": "{subject}: {label}, {start} UTC{reason}{desc}",
        "events_count": "Bu dövrdə {n} {table} qeydi tapıldı{more}",
        "events_count_all": "Bütün yüklənmiş datada {n} {table} qeydi tapıldı (dövr göstərilməyib){more}",
        "more": " (ən böyükləri əvvəldə)",
        "failure": "{equipment} üzərində {fid} nasazlığı{component}: nasazlıq növü '{mode}', aşkarlanma {ts} UTC{cause}",
        "cause_doc": "; sənədləşdirilmiş səbəb: '{cause}'",
        "linked": "{eid} dayanma qeydi mənbə məlumatlarında {links} ilə əlaqələndirilib",
        "wo": "{equipment} üzrə {wo} iş sifarişi ({wo_type}, {status}) qeyd edir: \"{notes}\"",
        "exceed": "{sensor} sensoru ({measure}) hadisədən əvvəl, {first} UTC-dən etibarən normal diapazondan "
                  "[{lo}–{hi} {unit}] kənarda olub ({n} ölçmə, ekstremal dəyər {extreme} {unit})",
        "propagation": "{seed} üzrə struktur təsir zənciri: {parts}",
        "kpi": "{label} = {value} ({scope})",
        "kpi_undefined": "{label} hesablana bilmədi ({scope}): {reason}",
        "doc": "{citation}: \"{excerpt}\"",
        "doc_untrusted": ": mətndə təlimata bənzər ifadələr var (mümkün prompt injection); təkrarlanmır, yalnız məlumat kimi qəbul edilir",
        "rank": "{dim} {id}: {events} hadisə{total}",
        "quality": "Ən aşağı məlumat keyfiyyəti balı: {source} [{sheet}] -> {table} = {score} / 100",
        "issues": "Qeydə alınmış məlumat keyfiyyəti problemləri: {parts}",
        "deps": "{seed} üçün {lines} xətt üzrə {n} asılı avadanlıq var (FEEDS / SUPPLIES_UTILITY)",
        "rec_exceed": "{sensor} üçün siqnalizasiya və vəziyyət monitorinqini nəzərdən keçirin: ölçmələr dayanmadan "
                      "əvvəl normal diapazondan çıxıb",
        "rec_wo": "{wo} sifarişində qeyd olunan düzəldici tədbirlərin tamlığını yoxlayın və {equipment} üçün "
                  "təkrar baxış planlaşdırın",
        "rec_docs": "{citation} sənədindəki açıq tədbirləri yoxlayın",
        "abstain": "Bu suala cavab vermək üçün kifayət qədər təsdiqlənmiş sübut tapa bilmədim.",
        "abstain_reason": "Səbəb: {reason}",
        "oos": "Bu sual buradakı sənaye məlumatlarının (istehsal, texniki xidmət, keyfiyyət, anbar, sifarişlər, "
               "sənədlər) əhatə dairəsindən kənardır. Ümumi biliklərə əsaslanaraq cavab vermirəm.",
        "clarify_intro": "Araşdırmadan əvvəl zəhmət olmasa dəqiqləşdirin:",
        "summary_rc": "Əsas hadisə: {claim}",
        "assumption_window": "Zaman pəncərəsi: {label} ({start} – {end} UTC), məlumatların as-of tarixinə ({as_of}) görə.",
        "no_window": "Zaman pəncərəsi verilmədi; araşdırma {label} üzrə aparıldı.",
    },
}
_T["ru"] = _T["en"]  # Russian questions get English templates (documented limitation)

_LAYER_STAGE = {"source": "equipment", "dependent_equipment": "equipment", "production_lines": "line",
                "production_runs": "run", "products": "product", "inventory_positions": "inventory",
                "sales_orders": "order", "customers": "customer"}
_LAYER_LABEL = {
    "en": {"dependent_equipment": "dependent equipment", "production_lines": "production lines",
           "production_runs": "production runs in the window", "products": "products",
           "inventory_positions": "inventory positions", "sales_orders": "open sales orders", "customers": "customers"},
    "az": {"dependent_equipment": "asılı avadanlıq", "production_lines": "istehsal xətti",
           "production_runs": "pəncərədəki istehsal sifarişi", "products": "məhsul",
           "inventory_positions": "anbar mövqeyi", "sales_orders": "açıq satış sifarişi", "customers": "müştəri"},
}


def t(lang: str, key: str, **kw: Any) -> str:
    tpl = (_T.get(lang) or _T["en"]).get(key) or _T["en"].get(key, key)
    return tpl.format(**kw) if kw else tpl


def fmt_num(v: Any, lang: str = "en", decimals: int | None = None) -> str:
    """1,234.5 (EN) / 1 234,5 (AZ). Integers without decimals."""
    if v is None:
        return "?"
    try:
        x = float(v)
    except (TypeError, ValueError):
        return str(v)
    if math.isnan(x) or math.isinf(x):
        return "?"
    if decimals is None:
        decimals = 0 if abs(x - round(x)) < 1e-9 else (1 if abs(x) >= 100 else 2)
    s = f"{x:,.{decimals}f}"
    if lang == "az":
        s = s.replace(",", "\u00a0").replace(".", ",")
    return s


def _fmt_ts(v: Any) -> str:
    if v is None:
        return "?"
    s = v.isoformat() if hasattr(v, "isoformat") else str(v)
    s = s.replace("T", " ")
    return s[:16]


def _clip(s: Any, n: int = 220) -> str:
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def _fmt_kpi(value: Any, unit: str, lang: str) -> str:
    if value is None:
        return "?"
    if unit == "ratio":
        return fmt_num(float(value) * 100, lang, 1) + "%"
    if unit == "min":
        return f"{fmt_num(value, lang, 1)} min"
    counts = {"orders": ("orders", "sifariş"), "events": ("events", "hadisə"), "records": ("records", "qeyd")}
    if unit in counts and abs(float(value) - round(float(value))) < 1e-9:
        return f"{fmt_num(round(float(value)), lang, 0)} {counts[unit][1 if lang == 'az' else 0]}"
    return f"{fmt_num(value, lang, 2)} {unit}"


# ----------------------------------------------------------------------------- collector


@dataclass
class Collector:
    """Accumulates the answer while interpreters run."""

    ledger: Any
    lang: str = "en"
    findings: list[Finding] = field(default_factory=list)
    sections: dict[str, str] = field(default_factory=dict)        # finding id -> section
    timeline: list[TimelineEvent] = field(default_factory=list)
    impact: list[ImpactStep] = field(default_factory=list)
    charts: list[dict[str, Any]] = field(default_factory=list)
    recommendations: list[dict[str, Any]] = field(default_factory=list)
    uncertainty: list[str] = field(default_factory=list)
    focus: dict[str, Any] = field(default_factory=dict)            # binding variables for later steps
    methodology: list[dict[str, Any]] = field(default_factory=list)  # how each number was calculated
    version: str | None = None

    def add_finding(self, claim: str, status: FindingStatus, evidence_ids: list[str], section: str,
                    basis: CauseBasis | None = None, notes: str | None = None) -> Finding:
        ev = [e for e in dict.fromkeys(evidence_ids) if e and self.ledger.has(e)]
        f = Finding(id=f"F{len(self.findings) + 1}", claim=claim, status=status, evidence_ids=ev, basis=basis, notes=notes)
        if not ev and status != FindingStatus.insufficient:
            f.status = FindingStatus.insufficient
            f.notes = ((notes + "; ") if notes else "") + "no evidence attached"
        self.findings.append(f)
        self.sections[f.id or ""] = section if section in SECTIONS else "what_happened"
        return f

    def add_computation(self, title: str, formula: str, inputs: dict[str, Any], output: Any, tool: str,
                        record_ids: list[str] | None = None) -> str:
        return self.ledger.add(EvidenceRef(id="tmp", kind=EvidenceKind.computation, title=title, formula=formula,
                                           inputs=inputs, output=output, tool=tool, record_ids=record_ids or [],
                                           warehouse_version=self.version, flags=["derived"]))

    def add_row_evidence(self, row: dict[str, Any], table: str | None, from_ev: str | None, tool: str) -> str | None:
        rid = row.get("_record_id")
        if not rid:
            return None
        loc = SourceLocator(source_file=row.get("_source_file"), sheet=row.get("_source_sheet"),
                            row=row.get("_source_row"), record_id=rid, source_id=str(rid).split(":", 1)[0])
        sheet = f" [{loc.sheet}]" if loc.sheet not in (None, "-") else ""
        preview = {k: v for k, v in row.items() if not k.endswith("_raw") and v is not None}
        return self.ledger.add(EvidenceRef(
            id="tmp", kind=EvidenceKind.record, title=f"{loc.source_file}{sheet} row {loc.row}" + (f" (main.{table})" if table else ""),
            table=table, record_ids=[rid], locators=[loc], row_count=1, preview=[preview], tool=tool,
            warehouse_version=self.version, inputs={"from_evidence": from_ev} if from_ev else {}))


@dataclass
class Outcome:
    step: Any                 # PlanStep
    params: dict[str, Any]
    result: ToolResult        # evidence already renumbered into the ledger


Interpreter = Callable[[Outcome, Collector], None]


def _rows(res: ToolResult) -> tuple[list[str], list[dict[str, Any]]]:
    d = res.data if isinstance(res.data, dict) else {}
    cols = list(d.get("columns") or [])
    rows = []
    for r in d.get("rows") or []:
        if isinstance(r, dict):
            rows.append(r)
        elif isinstance(r, (list, tuple)):
            rows.append(dict(zip(cols, r)))
    return cols, rows


def _ev(res: ToolResult, kind: EvidenceKind | None = None) -> list[str]:
    return [e.id for e in res.evidence if kind is None or e.kind == kind]


def _table_of_sql(sql: str | None) -> str | None:
    m = re.search(r"FROM\s+main\.(\w+)", sql or "", re.I)
    return m.group(1) if m else None


# ----------------------------------------------------------------------------- interpreters


def _vs_target(c: Collector, d: dict[str, Any], label: str, section: str) -> None:
    """Compare a KPI with the organisation's own target (business_rules.json), cited as a business rule."""
    try:
        from nexus.core.rules import load_rules  # noqa: PLC0415

        rule = (load_rules().get("kpi_targets") or {}).get(d.get("metric") or "")
    except Exception:  # noqa: BLE001
        rule = None
    v = d.get("value")
    if not rule or not isinstance(v, (int, float)) or not isinstance(rule.get("target"), (int, float)):
        return
    target = float(rule["target"])
    lower_better = rule.get("direction") == "lower_is_better"
    ratio = (d.get("unit") or "") == "ratio"
    gap = (v - target) * (100 if ratio else 1)
    ok = (v <= target) if lower_better else (v >= target)
    ev = c.add_computation(f"Business rule: {label} target", "business_rules.json kpi_targets." + str(d.get("metric")),
                           {"target": target, "direction": rule.get("direction"), "actual": v},
                           {"target": target, "actual": v, "difference": round(abs(gap), 4)}, "business_rules")
    unit = (" faiz bəndi" if c.lang == "az" else " pp") if ratio else ""
    if c.lang == "az":
        claim = (f"Biznes qaydası üzrə hədəf: {_fmt_kpi(target, d.get('unit') or '', c.lang)} — "
                 + ("hədəfə çatılıb" if ok else f"hədəfdən {fmt_num(abs(gap), c.lang, 1)}{unit} {'yuxarı' if lower_better else 'aşağı'}"))
    else:
        claim = (f"Business-rule target: {_fmt_kpi(target, d.get('unit') or '', c.lang)} — "
                 + ("met" if ok else f"{fmt_num(abs(gap), c.lang, 1)}{unit} {'above' if lower_better else 'below'} target"))
    c.add_finding(claim, FindingStatus.verified, [ev], section)


def interpret_kpi(o: Outcome, c: Collector) -> None:
    res = o.result
    d = res.data if isinstance(res.data, dict) else {}
    label = d.get("label") or d.get("metric") or "KPI"
    if c.lang == "az":
        try:
            from nexus.semantic.layer import load_semantic_layer

            md = load_semantic_layer().metrics.get(d.get("metric"))
            label = (md.label.get("az") if md else None) or label
        except Exception:  # noqa: BLE001
            pass
    scope_parts = [f"{k}={','.join(map(str, v))}" for k, v in (d.get("filters") or {}).items() if v]
    tr = d.get("time_range") or {}
    if tr:
        from nexus.semantic.timeparse import display_label  # noqa: PLC0415

        scope_parts.append(display_label(tr.get("label"), c.lang) or f"{tr.get('start')}..{tr.get('end')}")
    scope = "; ".join(scope_parts) or ("bütün məlumatlar" if c.lang == "az" else "all data")
    section = o.step.section if o.step else "what_happened"
    # a period that starts after the data ends has NO data — never report it as 0
    as_of = (res.coverage or {}).get("as_of") if isinstance(res.coverage, dict) else None
    st_utc = tr.get("start_utc") or tr.get("start")
    if as_of and st_utc and str(st_utc)[:19] >= str(as_of)[:19]:
        msg = (f"{label}: bu dövr üçün data yoxdur — yüklənmiş data {str(as_of)[:10]} tarixində bitir ({scope})" if c.lang == "az"
               else f"{label}: no data for this period — the loaded data ends on {str(as_of)[:10]} ({scope})")
        c.add_finding(msg, FindingStatus.insufficient, _ev(res), section)
        c.uncertainty.append(msg)
        return
    if res.status != "ok" or d.get("value") is None:
        reason = "; ".join((d.get("missing_inputs") or []) + ([d["undefined_reason"]] if d.get("undefined_reason") else [])
                           + (d.get("warnings") or [])) or res.summary
        c.uncertainty.append(t(c.lang, "kpi_undefined", label=label, scope=scope, reason=_clip(reason, 200)))
        return
    claim = t(c.lang, "kpi", label=label, value=_fmt_kpi(d.get("value"), d.get("unit") or "", c.lang), scope=scope)
    notes = "; ".join(d.get("assumptions") or []) or None
    c.add_finding(claim, FindingStatus.verified, _ev(res), section, notes=_clip(notes, 400) if notes else None)
    _vs_target(c, d, label, section)
    rows = [r for r in d.get("breakdown") or [] if isinstance(r, dict) and r.get("value") is not None]
    if rows and len(rows) > 1:
        keys = [k for k in rows[0] if k not in ("value",) and not isinstance(rows[0][k], (int, float, dict, list))]
        ranked = rows if d.get("time_grain") else sorted(rows, key=lambda r: r["value"],
                                                          reverse=d.get("direction") != "lower_is_better")
        for i, r in enumerate(ranked[:8]):
            grp = ", ".join(str(r[k]) for k in keys[:2] if r.get(k) is not None) or "?"
            f = c.add_finding(f"{label} — {grp}: {_fmt_kpi(r['value'], d.get('unit') or '', c.lang)}",
                              FindingStatus.verified, _ev(res)[:1], section)
            if i == 0 and d.get("group_by") and not d.get("time_grain"):
                c.focus.setdefault("lead", f.id)   # "which line had the most ...": the top group leads
    for w in res.warnings[:2]:
        c.uncertainty.append(_clip(w, 200))
    c.charts.extend(res.charts)
    if section == "impact" and d.get("value") is not None:
        c.impact.append(ImpactStep(id=f"I{len(c.impact) + 1}", stage="finance" if (d.get("unit") or "") not in ("units", "min", "ratio") else "run",
                                   quantity=float(d["value"]), unit=d.get("unit"), realized=True,
                                   status=FindingStatus.verified, basis=d.get("formula"), evidence_ids=_ev(res)[:1]))


_TABLE_NOUN = {  # canonical tables -> plain nouns for narration
    "downtime_event": ("stop", "dayanma"), "failure": ("failure", "nasazlıq"),
    "maintenance_work_order": ("maintenance order", "təmir sifarişi"), "quality_inspection": ("quality check", "keyfiyyət yoxlaması"),
    "sales_order": ("customer order", "müştəri sifarişi"), "production_run": ("production run", "istehsal"),
    "sensor_reading": ("sensor reading", "sensor ölçüsü"), "inventory_snapshot": ("stock", "anbar"), "defect": ("defect", "qüsur"),
    "financial_parameter": ("business parameter", "biznes parametri"), "equipment": ("machine", "avadanlıq"),
    "product": ("product", "məhsul"), "customer": ("customer", "müştəri"), "line": ("production line", "istehsal xətti"),
    "operator": ("operator", "operator"), "component": ("component", "komponent"), "sensor": ("sensor", "sensor"),
}


def _table_noun(table: str | None, lang: str) -> str:
    pair = _TABLE_NOUN.get(table or "")
    return (pair[1] if lang == "az" else pair[0]) if pair else (table or "").replace("_", " ")


def _subject(row: dict[str, Any], lang: str = "en") -> str:
    parts = []
    names = {"en": {"line_id": "Line", "equipment_id": "machine"}, "az": {"line_id": "Xətt", "equipment_id": "avadanlıq"}}
    for k in ("line_id", "equipment_id"):
        if row.get(k):
            parts.append(f"{names.get(lang, names['en'])[k]} {row[k]}")
    if not parts:
        for k, v in row.items():
            if k.endswith("_id") and v and not k.startswith("_"):
                parts.append(str(v))
                break
    return ", ".join(parts) or "?"


def interpret_events(o: Outcome, c: Collector) -> None:
    res = o.result
    if res.status != "ok":
        c.uncertainty.append(_clip(res.summary, 200))
        return
    sql_ev = _ev(res, EvidenceKind.sql)
    table = _table_of_sql((res.data or {}).get("sql") if isinstance(res.data, dict) else None)
    _, rows = _rows(res)
    if not rows:
        return
    total = rows[0].get("_total") if isinstance(rows[0], dict) else None
    n = int(total) if isinstance(total, (int, float)) and total >= len(rows) else len(rows)
    more = t(c.lang, "more") if n > 1 else ""
    sql = ((res.data or {}).get("sql") or "") if isinstance(res.data, dict) else ""
    windowed = bool(c.focus.get("window")) or bool(re.search(r"\b(start_ts|end_ts|ts|order_date|snapshot_date|detected_ts|created_ts|inspection_ts|start_time)\s*(>=|<|<=|>)", sql))
    key = "events_count" if windowed else "events_count_all"
    c.add_finding(t(c.lang, key, n=n, table=_table_noun(table, c.lang), more=more), FindingStatus.verified, sql_ev,
                  o.step.section if o.step else "what_happened")
    top = rows[0]
    rid_ev = c.add_row_evidence(top, table, sql_ev[0] if sql_ev else None, res.tool)
    reason = f", {top['reason_code']}" if top.get("reason_code") else ""
    desc = f" — \"{_clip(top.get('description'), 160)}\"" if top.get("description") else ""
    if top.get("start_ts") is not None and top.get("duration_min") is not None:
        cat_raw = str(top.get("category") or "")
        cat_az = {"unplanned": "plansız", "planned": "planlı"}
        cat = (f"{cat_az.get(cat_raw.lower(), cat_raw)} " if c.lang == "az" else f"{cat_raw} ") if cat_raw else ""
        claim = t(c.lang, "event", subject=_subject(top, c.lang), category=cat, duration=fmt_num(top["duration_min"], c.lang),
                  start=_fmt_ts(top.get("start_ts")), end=_fmt_ts(top.get("end_ts")), reason=reason, desc=desc)
    elif "parameter" in top and "value" in top:
        # business parameters: state the value itself (as recorded), with its scope and unit
        unit = f" {top.get('unit')}" if top.get("unit") else ""
        scope = top.get("scope") or "*"
        scope_txt = ("bütün obyektlər" if c.lang == "az" else "all") if scope == "*" else scope
        claim = (f"{top['parameter']} ({scope_txt}) = {fmt_num(top['value'], c.lang)}{unit}"
                 + (f" — \"{_clip(top.get('note'), 120)}\"" if top.get("note") else ""))
    else:
        tcol = next((k for k in top if k.endswith("_ts") or k.endswith("_date")), None)
        label = next((str(top[k]) for k in ("failure_mode", "wo_type", "result", "status", "category") if top.get(k)), table or "")
        claim = t(c.lang, "event_point", subject=_subject(top), label=label, start=_fmt_ts(top.get(tcol)) if tcol else "?",
                  reason=reason, desc=desc)
    lead = c.add_finding(claim, FindingStatus.verified, [e for e in [rid_ev, *sql_ev] if e],
                         o.step.section if o.step else "what_happened")
    if not c.focus.get("list_mode"):
        c.focus.setdefault("lead", lead.id)
    # binding variables for the explanation steps
    if not c.focus.get("focus_event"):
        c.focus["focus_event"] = top
        c.focus["focus_table"] = table
        c.focus["focus_evidence"] = rid_ev
    for r in rows[1:4]:
        if o.step and o.step.interpret == "events" and c.focus.get("list_mode"):
            ev = c.add_row_evidence(r, table, sql_ev[0] if sql_ev else None, res.tool)
            c.add_finding(_row_brief(r, c.lang, table), FindingStatus.verified, [e for e in [ev, *sql_ev] if e], "what_happened")


_VALUE_AZ = {"preventive": "profilaktik", "corrective": "düzəldici", "predictive": "proqnozlaşdırıcı", "inspection": "baxış",
             "completed": "tamamlanıb", "open": "açıq", "in_progress": "icrada", "cancelled": "ləğv edilib",
             "planned": "planlı", "unplanned": "plansız", "pass": "keçib", "fail": "keçməyib", "conditional": "şərti",
             "low": "aşağı", "medium": "orta", "high": "yüksək", "critical": "kritik"}


def _row_brief(row: dict[str, Any], lang: str, table: str | None = None) -> str:
    """One record in plain language: "BKU-L1-FL01 — type: preventive · priority: P3 · created: 2026-11-26 04:00"."""
    keys = [k for k in row if not k.startswith("_") and not k.endswith("_raw") and row[k] not in (None, "")]
    az = lang == "az"
    subject_key = next((k for k in ("equipment_id", "line_id", "product_id", "customer_id", "site_id") if k in keys), None)
    own_id = next((k for k in keys if k.endswith("_id") and k != subject_key), None)

    common = {"wo_type": "növ", "priority": "prioritet", "failure_mode": "nasazlıq növü", "category": "növ",
              "reason_code": "səbəb kodu", "duration_min": "müddət (dəq)", "technician": "texnik", "severity": "ciddilik",
              "result": "nəticə", "status": "status", "description": "qeyd", "notes": "qeyd", "labor_hours": "iş saatı",
              "parts_cost": "ehtiyat hissə xərci", "start_ts": "başlama", "end_ts": "bitmə", "created_ts": "yaradılıb",
              "started_ts": "başlanıb", "completed_ts": "tamamlanıb", "qty": "miqdar", "order_date": "sifariş tarixi",
              "due_date": "təhvil tarixi", "ship_date": "göndərilib"}

    def label(k: str) -> str:
        if az and k in common:
            return common[k]
        if az and table:
            try:
                from nexus.analytics.measures import _az_word  # noqa: PLC0415
                from nexus.semantic.layer import load_semantic_layer  # noqa: PLC0415

                sem = load_semantic_layer()
                if table in sem.canonical.tables and k in sem.canonical.tables[table].columns:
                    return _az_word(sem, table, k)
            except Exception:  # noqa: BLE001
                pass
        return k.replace("_ts", "").replace("_id", "").replace("_", " ")

    parts = []
    for k in keys:
        if k in (subject_key, own_id) or k.endswith("_id"):
            continue
        v = row[k]
        if isinstance(v, float):
            v = fmt_num(v, lang)
        elif hasattr(v, "isoformat") or (isinstance(v, str) and re.match(r"^\d{4}-\d\d-\d\d[T ]\d\d:\d\d", v)):
            v = _fmt_ts(v)
        elif az and isinstance(v, str) and v.lower() in _VALUE_AZ:
            v = _VALUE_AZ[v.lower()]
        parts.append(f"{label(k)}: {_clip(v, 60)}")
        if len(parts) >= 5:
            break
    head = " · ".join(str(row[k]) for k in (subject_key, own_id) if k)
    return (f"{head} — " if head else "") + " · ".join(parts)


def interpret_linked_failure(o: Outcome, c: Collector) -> None:
    res = o.result
    if res.status != "ok":
        return
    sql_ev = _ev(res, EvidenceKind.sql)
    _, rows = _rows(res)
    ev_focus = c.focus.get("focus_evidence")
    fe = c.focus.get("focus_event") or {}
    for r in rows[:3]:
        rid_ev = c.add_row_evidence(r, "failure", sql_ev[0] if sql_ev else None, res.tool)
        cause = t(c.lang, "cause_doc", cause=_clip(r["documented_cause"], 200)) if r.get("documented_cause") else ""
        comp = f" ({r['component_id']})" if r.get("component_id") else ""
        claim = t(c.lang, "failure", fid=r.get("failure_id"), equipment=r.get("equipment_id"), component=comp,
                  mode=r.get("failure_mode") or "?", ts=_fmt_ts(r.get("detected_ts")), cause=cause)
        c.add_finding(claim, FindingStatus.verified, [e for e in [rid_ev, *sql_ev] if e], "why",
                      basis=CauseBasis.documented)
        if fe and (fe.get("failure_id") == r.get("failure_id")):
            eid = fe.get("downtime_id") or fe.get("_record_id")
            links = f"failure {r.get('failure_id')}" + (f" ({r.get('failure_mode')})" if r.get("failure_mode") else "")
            if c.lang == "az":
                links = f"{r.get('failure_id')} nasazlığı" + (f" ({r.get('failure_mode')})" if r.get("failure_mode") else "")
            c.add_finding(t(c.lang, "linked", eid=eid, links=links), FindingStatus.verified,
                          [e for e in [ev_focus, rid_ev] if e], "why", basis=CauseBasis.documented,
                          notes="recorded reference (downtime -> failure / work order) in the source system")


def interpret_linked_wo(o: Outcome, c: Collector) -> None:
    res = o.result
    if res.status != "ok":
        return
    sql_ev = _ev(res, EvidenceKind.sql)
    _, rows = _rows(res)
    for r in rows[:3]:
        rid_ev = c.add_row_evidence(r, "maintenance_work_order", sql_ev[0] if sql_ev else None, res.tool)
        notes = r.get("notes")
        if not notes:
            continue
        claim = t(c.lang, "wo", wo=r.get("wo_id"), wo_type=r.get("wo_type") or "?", status=r.get("status") or "?",
                  equipment=r.get("equipment_id") or "?", notes=_clip(notes, 260))
        c.add_finding(claim, FindingStatus.verified, [e for e in [rid_ev, *sql_ev] if e], "why",
                      basis=CauseBasis.documented, notes="free text of a maintenance record (quoted, not interpreted)")
        if r.get("wo_type") == "corrective" and len(c.recommendations) < 4:
            c.recommendations.append({"text": t(c.lang, "rec_wo", wo=r.get("wo_id"), equipment=r.get("equipment_id")),
                                      "evidence_ids": [rid_ev] if rid_ev else [], "advisory": True,
                                      "basis": "documented maintenance record"})


def interpret_exceedances(o: Outcome, c: Collector) -> None:
    res = o.result
    if res.status != "ok":
        return
    sql_ev = _ev(res, EvidenceKind.sql)
    _, rows = _rows(res)
    for r in rows[:4]:
        hi, lo = r.get("normal_max"), r.get("normal_min")
        extreme = r.get("max_value") if (hi is not None and r.get("max_value") is not None and r["max_value"] > hi) else r.get("min_value")
        claim = t(c.lang, "exceed", sensor=r.get("sensor_id"), measure=r.get("measure") or "?",
                  lo=fmt_num(lo, c.lang), hi=fmt_num(hi, c.lang), unit=r.get("unit") or "",
                  first=_fmt_ts(r.get("first_exceedance")), n=fmt_num(r.get("readings_outside_band"), c.lang),
                  extreme=fmt_num(extreme, c.lang))
        c.add_finding(claim, FindingStatus.inferred, _ev(res), "why", basis=CauseBasis.temporal,
                      notes="readings outside the documented normal band precede the event; precedence is not causation")
        c.timeline.append(TimelineEvent(id=f"T{len(c.timeline) + 1}", ts=str(r.get("first_exceedance")).replace(" ", "T"),
                                        end_ts=str(r.get("last_exceedance")).replace(" ", "T") if r.get("last_exceedance") else None,
                                        kind="sensor_exceedance", entity_id=f"Sensor:{r.get('sensor_id')}",
                                        label=f"{r.get('sensor_id')} {r.get('measure')} outside normal band",
                                        severity="medium", status=FindingStatus.inferred, evidence_ids=sql_ev[:1]))
        if len(c.recommendations) < 4:
            c.recommendations.append({"text": t(c.lang, "rec_exceed", sensor=r.get("sensor_id")),
                                      "evidence_ids": sql_ev[:1], "advisory": True, "basis": "temporal precedence"})


def interpret_timeline(o: Outcome, c: Collector) -> None:
    res = o.result
    if res.status != "ok":
        return
    d = res.data if isinstance(res.data, dict) else {}
    evs = _ev(res)
    sev = {"Failure": "high", "DowntimeEvent": "high", "MaintenanceWorkOrder": "medium"}
    dated = [e for e in d.get("events") or [] if e.get("ts")]
    standalone = bool(o.step and o.step.section == "what_happened" and not c.focus.get("focus_event"))
    if standalone and dated:
        # the timeline IS the answer (no event table step): summarise it as findings
        by_cls: dict[str, int] = {}
        for e in dated:
            by_cls[str(e.get("cls"))] = by_cls.get(str(e.get("cls")), 0) + 1
        ev_c = c.add_computation("Timeline event counts", "number of dated events per class in the window",
                                 {"seed": d.get("seed"), "window": d.get("window")}, by_cls, res.tool)
        parts = ", ".join(f"{fmt_num(v, c.lang)} {k}" for k, v in sorted(by_cls.items(), key=lambda kv: -kv[1]))
        head = (f"{d.get('seed')}: {parts}" + (" (pəncərədə)" if c.lang == "az" else " in the window"))
        lead = c.add_finding(head, FindingStatus.verified, [ev_c, *evs[:1]], "what_happened")
        c.focus.setdefault("lead", lead.id)
        key_cls = ("Failure", "DowntimeEvent", "MaintenanceWorkOrder")
        for e in [x for x in dated if x.get("cls") in key_cls][:8]:
            props = e.get("props") or {}
            what = props.get("failure_mode") or props.get("reason_code") or props.get("wo_type") or ""
            c.add_finding(f"{_fmt_ts(e.get('ts'))} UTC — {e.get('cls')} {e.get('id')}" + (f": {_clip(what, 80)}" if what else ""),
                          FindingStatus.verified, evs[:1], "what_happened")
    for e in (d.get("events") or [])[:60]:
        if not e.get("ts"):
            continue
        props = e.get("props") or {}
        label = f"{e.get('cls')} {e.get('id')}" + (f": {props.get('failure_mode') or props.get('reason_code') or props.get('wo_type') or ''}"
                                                   if (props.get('failure_mode') or props.get('reason_code') or props.get('wo_type')) else "")
        c.timeline.append(TimelineEvent(id=f"T{len(c.timeline) + 1}", ts=str(e["ts"]), end_ts=e.get("end_ts"),
                                        kind=str(e.get("cls") or e.get("kind") or "event"), entity_id=e.get("node_id"),
                                        label=_clip(label, 120), severity=sev.get(str(e.get("cls"))),  # type: ignore[arg-type]
                                        status=FindingStatus.verified, evidence_ids=evs[:1]))


def interpret_propagation(o: Outcome, c: Collector) -> None:
    res = o.result
    if res.status != "ok":
        return
    d = res.data if isinstance(res.data, dict) else {}
    chain = [x for x in (d.get("chain") or []) if x.get("name") != "source"]
    if not chain:
        return
    counts = {x["name"]: int(x.get("count") or 0) for x in chain}
    ev_comp = c.add_computation("Exposure chain layer counts", "number of distinct entities per propagation layer",
                                {"seed": d.get("seed"), "window": d.get("window")}, counts, res.tool)
    labels = _LAYER_LABEL.get(c.lang, _LAYER_LABEL["en"])
    parts = ", ".join(f"{fmt_num(v, c.lang)} {labels.get(k, k)}" for k, v in counts.items() if v)
    claim = t(c.lang, "propagation", seed=d.get("seed"), parts=parts) + f" — {t(c.lang, 'exposure')}"
    c.add_finding(claim, FindingStatus.verified, [ev_comp, *_ev(res)[:2]], "affected",
                  notes=d.get("interpretation"))
    ev_by_layer = {x["name"]: x.get("evidence_id") for x in d.get("chain") or []}
    id_map = _local_to_ledger(res)
    prev: str | None = None
    for x in d.get("chain") or []:
        name = x.get("name")
        sid = f"I{len(c.impact) + 1}"
        ev_local = ev_by_layer.get(name)
        ev_ids = [id_map.get(ev_local, ev_local)] if ev_local and c.ledger.has(id_map.get(ev_local, ev_local)) else []
        c.impact.append(ImpactStep(id=sid, stage=_LAYER_STAGE.get(name, "equipment"),
                                   entity_id=d.get("seed") if name == "source" else None,
                                   quantity=float(x.get("count") or 0), unit="entities",
                                   realized=name in ("source", "dependent_equipment", "production_lines", "production_runs"),
                                   status=FindingStatus.verified, basis="structural/temporal relation in the knowledge graph",
                                   depends_on=[prev] if prev else [], evidence_ids=ev_ids))
        prev = sid


def _local_to_ledger(res: ToolResult) -> dict[str, str]:
    """Tool-local evidence ids (E1..) referenced inside ``res.data`` -> ledger ids (same order)."""
    return {f"E{i}": e.id for i, e in enumerate(res.evidence, start=1)}


def interpret_documents(o: Outcome, c: Collector) -> None:
    res = o.result
    if not res.evidence:
        if res.summary:
            c.uncertainty.append(_clip(res.summary, 200))
        return
    section = o.step.section if o.step else "why"
    for e in res.evidence[:3]:
        untrusted = "untrusted_instructions" in (e.flags or [])
        citation = e.title.split(" [UNTRUSTED")[0]
        if untrusted:  # never reproduce instruction-like text in the answer; the passage stays inspectable as evidence
            claim = citation + t(c.lang, "doc_untrusted")
        else:
            claim = t(c.lang, "doc", citation=citation, excerpt=_clip(e.excerpt, 240))
        from nexus.agent.verifier import CAUSAL_RE

        states_cause = bool(CAUSAL_RE.search(e.excerpt or "")) and not untrusted
        c.add_finding(claim, FindingStatus.inferred if untrusted else FindingStatus.verified, [e.id], section,
                      basis=CauseBasis.documented if states_cause else None,
                      notes="document passage (untrusted data, quoted verbatim)")
    if res.status != "ok":
        c.uncertainty.append(_clip(res.summary, 200))


def interpret_generic(o: Outcome, c: Collector) -> None:
    """Analytics / investigation tools: keep their findings, charts and typed extras as returned."""
    res = o.result
    section = o.step.section if o.step else "what_happened"
    if res.status not in ("ok", "insufficient"):
        c.uncertainty.append(f"{res.tool}: {_clip(res.summary, 200)}")
        return
    for f in res.findings:
        ev = [e for e in f.evidence_ids if c.ledger.has(e)]
        c.add_finding(f.claim, f.status, ev, section, basis=f.basis, notes=f.notes)
    if not res.findings and res.status == "ok" and res.summary and res.evidence:
        ev = c.add_computation(f"{res.tool} result", f"deterministic output of {res.tool}", {"params": o.params},
                               res.summary, res.tool)
        c.add_finding(res.summary, FindingStatus.verified, [ev, *_ev(res)[:2]], section)
    c.charts.extend(res.charts)
    d = res.data if isinstance(res.data, dict) else {}
    for st in d.get("impact_chain") or []:
        try:
            c.impact.append(ImpactStep.model_validate(st))
        except Exception:  # noqa: BLE001
            pass
    for ev in d.get("timeline") or []:
        try:
            c.timeline.append(TimelineEvent.model_validate(ev))
        except Exception:  # noqa: BLE001
            pass
    for r in d.get("recommendations") or []:
        if isinstance(r, dict):
            c.recommendations.append({**r, "advisory": True})
        elif isinstance(r, str):
            c.recommendations.append({"text": r, "evidence_ids": _ev(res)[:2], "advisory": True})
    if res.status == "insufficient":
        c.uncertainty.append(f"{res.tool}: {_clip(res.summary, 200)}")
    for w in res.warnings[:2]:
        c.uncertainty.append(f"{res.tool}: {_clip(w, 160)}")


def interpret_graph_generic(o: Outcome, c: Collector) -> None:
    res = o.result
    if res.status != "ok":
        c.uncertainty.append(_clip(res.summary, 200))
        return
    ev = c.add_computation(f"{res.tool} summary", f"deterministic graph query {res.tool}", {"params": o.params},
                           res.summary, res.tool)
    c.add_finding(res.summary, FindingStatus.verified, [ev, *_ev(res)[:2]], o.step.section if o.step else "what_happened")


def interpret_dependencies(o: Outcome, c: Collector) -> None:
    res = o.result
    if res.status != "ok":
        c.uncertainty.append(_clip(res.summary, 200))
        return
    d = res.data if isinstance(res.data, dict) else {}
    nodes = [n for n in d.get("nodes") or [] if n.get("depth", 0) > 0]
    lines = sorted({ln for n in nodes for ln in (n.get("lines") or [])})
    ev = c.add_computation("Dependency closure counts", "distinct dependent assets / lines in the closure",
                           {"seed": d.get("seed"), "direction": d.get("direction")},
                           {"assets": len(nodes), "lines": len(lines)}, res.tool)
    c.add_finding(t(c.lang, "deps", seed=d.get("seed"), n=len(nodes), lines=len(lines)), FindingStatus.verified,
                  [ev, *_ev(res)[:1]], "affected")
    for n in nodes[:8]:
        via = (n.get("via") or [{}])[-1]
        c.add_finding(f"{n.get('node_id')} ({n.get('label')}) — {via.get('rel', '?')} from {via.get('src', '?')}",
                      FindingStatus.verified, _ev(res)[:1], "affected")


def interpret_measure(o: Outcome, c: Collector) -> None:
    """Derived / compared measures: findings, charts, data notes and the methodology as computed."""
    res = o.result
    d = res.data if isinstance(res.data, dict) else {}
    section = o.step.section if o.step else "what_happened"
    if res.status == "error":
        c.uncertainty.append(_clip(res.summary, 200))
        return
    for f in res.findings:
        ev = [e for e in f.evidence_ids if c.ledger.has(e)]
        c.add_finding(f.claim, f.status, ev, section, notes=f.notes)
        if f.status == FindingStatus.insufficient:
            c.uncertainty.append(f.claim)
    c.charts.extend(res.charts)
    for x in d.get("uncertainty") or []:
        c.uncertainty.append(_clip(x, 240))
    for w in res.warnings[:2]:
        c.uncertainty.append(_clip(w, 200))
    if d.get("methodology"):
        c.methodology.append(d["methodology"])


def interpret_ranking(o: Outcome, c: Collector) -> None:
    res = o.result
    if res.status != "ok":
        c.uncertainty.append(_clip(res.summary, 200))
        return
    cols, rows = _rows(res)
    if not rows:
        return
    dim_col = cols[0]
    total_col = next((k for k in cols if k.startswith("total_")), None)
    sql_ev = _ev(res, EvidenceKind.sql)
    for r in rows[:5]:
        total = f", {fmt_num(r[total_col], c.lang)} min" if total_col and r.get(total_col) is not None else ""
        c.add_finding(t(c.lang, "rank", dim=dim_col.replace("_id", ""), id=r.get(dim_col), events=fmt_num(r.get("events"), c.lang),
                        total=total), FindingStatus.verified, sql_ev, "what_happened")
    ycol = total_col or "events"
    c.charts.append({"type": "bar", "title": f"{ycol} by {dim_col}", "x": dim_col, "y": [ycol],
                     "data": rows[:20], "unit": "min" if total_col else None, "evidence_ids": sql_ev[:1]})


def interpret_quality(o: Outcome, c: Collector) -> None:
    res = o.result
    if res.status != "ok":
        c.uncertainty.append(_clip(res.summary, 200))
        return
    d = res.data if isinstance(res.data, dict) else {}
    q = d.get("quality") or {}
    evs = _ev(res)
    src = [s for s in q.get("source_tables") or [] if s.get("quality_score") is not None]
    for s in src[:3]:
        c.add_finding(t(c.lang, "quality", source=s.get("source_id"), sheet=s.get("sheet"), table=s.get("canonical_table"),
                        score=fmt_num(s.get("quality_score"), c.lang, 1)), FindingStatus.verified, evs[1:2] or evs, "what_happened")
    issues = q.get("issues_by_type") or {}
    if issues:
        parts = ", ".join(f"{k}: {fmt_num(v, c.lang)}" for k, v in list(issues.items())[:8])
        c.add_finding(t(c.lang, "issues", parts=parts), FindingStatus.verified, evs[1:2] or evs, "what_happened")
    if not q:
        tables = [x for x in d.get("tables") or [] if x.get("rows")]
        ev = evs[:1]
        parts = ", ".join(f"{x['table']} ({fmt_num(x['rows'], c.lang)})" for x in tables[:12])
        c.add_finding(parts, FindingStatus.verified, ev, "what_happened")


INTERPRETERS: dict[str, Interpreter] = {
    "kpi": interpret_kpi,
    "events": interpret_events,
    "linked_failure": interpret_linked_failure,
    "linked_wo": interpret_linked_wo,
    "exceedances": interpret_exceedances,
    "timeline": interpret_timeline,
    "propagation": interpret_propagation,
    "documents": interpret_documents,
    "generic": interpret_generic,
    "graph_generic": interpret_graph_generic,
    "dependencies": interpret_dependencies,
    "ranking": interpret_ranking,
    "measure": interpret_measure,
    "quality": interpret_quality,
}


# ----------------------------------------------------------------------------- rendering

_BASIS_KEY = {CauseBasis.documented: "documented", CauseBasis.temporal: "temporal",
              CauseBasis.statistical: "statistical", CauseBasis.hypothesis: "hypothesis"}


def _cite(f: Finding) -> str:
    return "".join(f"[{e}]" for e in f.evidence_ids)


def render_markdown(c: Collector, *, assumptions: list[str] | None = None) -> str:
    """Executive structure: one-line summary, then sections with cited bullets."""
    lang = c.lang
    out: list[str] = []
    by_sec: dict[str, list[Finding]] = {s: [] for s in SECTIONS}
    for f in c.findings:
        if f.status == FindingStatus.insufficient:
            continue
        by_sec[c.sections.get(f.id or "", "what_happened")].append(f)
    lead = next((f for f in c.findings if f.id == c.focus.get("lead") and f.status == FindingStatus.verified), None)
    if lead is None:
        lead = next((f for s in ("what_happened", "why") for f in by_sec[s] if f.status == FindingStatus.verified), None)
    if lead is not None:
        out.append(f"**{_sentence(lead.claim)}** {_cite(lead)}".rstrip())
        out.append("")
    for sec in SECTIONS:
        items = [f for f in by_sec[sec] if f is not lead]
        recs = c.recommendations if sec == "actions" else []
        if not items and not recs:
            continue
        out.append(f"### {t(lang, sec)}")
        for f in items:
            prefix = ""
            if f.basis in _BASIS_KEY and sec == "why":
                prefix = f"*{t(lang, _BASIS_KEY[f.basis])}:* "
            elif f.status == FindingStatus.inferred:
                prefix = "*" + ("Ehtimal" if lang == "az" else "Inferred") + ":* "
            out.append(f"- {prefix}{_sentence(f.claim)} {_cite(f)}".rstrip())
        for r in recs:
            cites = "".join(f"[{e}]" for e in r.get("evidence_ids") or [] if c.ledger.has(e))
            out.append(f"- {_sentence(str(r.get('text', '')))} {cites}".rstrip())
        out.append("")
    unc = list(dict.fromkeys([*(assumptions or []), *c.uncertainty]))
    if unc:
        out.append(f"### {t(lang, 'uncertainty')}")
        out += [f"- {u}" for u in unc[:10]]
    return "\n".join(out).strip()


def _sentence(s: str) -> str:
    s = s.strip()
    return s if s.endswith((".", "!", "?", "\"", ")")) else s + "."


def abstain_text(lang: str, reason: str | None = None) -> str:
    txt = t(lang, "abstain")
    if reason:
        txt += "\n\n" + t(lang, "abstain_reason", reason=reason)
    return txt


def unsupported_text(lang: str) -> str:
    if lang == "az":
        return ("Bu platforma gələcəyi proqnozlaşdırmır və ssenari simulyasiyası aparmır. O, **nə baş verdiyini, niyə baş "
                "verdiyini və nəyə təsir etdiyini** sübutlarla izah edir.\n\nMəsələn soruşun: “Dünən istehsal niyə dayandı?” "
                "və ya “Kompressorun dayanması hansı sifarişlərə təsir etdi?”")
    return ("This platform does not forecast the future or run what-if simulations. It explains **what happened, why it "
            "happened and what it affected**, with evidence.\n\nTry for example: “Why did production stop yesterday?” or "
            "“Which orders were affected by the compressor stop?”")


def gap_text(lang: str, title: str) -> str:
    if lang == "az":
        return f"**{title}** — başqa cədvəllərdən təxmini cavab qurulmadı.\n\nAşağıda nəyin lazım olduğu və nəyi mümkün edəcəyi göstərilib."
    return f"**{title}** — no answer was built from unrelated tables.\n\nBelow: what is needed and what it would make possible."


def out_of_scope_text(lang: str) -> str:
    return t(lang, "oos")


def clarify_markdown(lang: str, clarification: dict[str, Any]) -> str:
    lines = [t(lang, "clarify_intro"), "", f"**{clarification.get('question')}**", ""]
    for i, o in enumerate(clarification.get("options") or [], start=1):
        ctx = f" — {o['context']}" if o.get("context") else ""
        lines.append(f"{i}. {o.get('label') or o.get('id')} (`{o.get('node_id')}`){ctx}")
    return "\n".join(lines)
