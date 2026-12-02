"""Integrity layer: cross-source conflicts and knowledge gaps.

Everything here is read from what the investigation actually produced (tool results, evidence ledger,
verification report, router understanding) — nothing is inferred by a model and nothing is invented:

* Conflicts — the same quantity stated differently by different sources (document vs. structured log,
  two computations of the same formula), and records duplicated inside one source. Both sides are shown with
  their file locations; neither is silently preferred.
* Knowledge gaps — what the answer could not establish: data that is not loaded at all, inputs a metric needed
  but did not find, holes in time series, searches that matched nothing. Each gap names the canonical fields
  required, the loaded files that could carry them, and which governed metrics would become computable
  (read from the semantic layer's ``required`` lists, not hand-written).
"""
from __future__ import annotations

import re
from typing import Any, Callable, Iterable

from nexus.core.evidence import Answer, Conflict, ConflictSide, EvidenceRef, KnowledgeGap

# ---------------------------------------------------------------------------------------------------------------
# data concepts that plants ask about but that are not part of the canonical model. Detected only when the
# question resolved no governed metric; reported as "not loaded", never answered from unrelated tables.
DATA_CONCEPTS: dict[str, dict[str, Any]] = {
    "energy": {
        "phrases": ["energy", "electricity", "power consumption", "kwh", "kilowatt", "enerji", "elektrik", "elektrik enerjisi",
                    "enerji serfiyyati", "enerji sərfiyyatı", "энерг", "электроэнерг"],
        "title": {"en": "Energy consumption data is not loaded", "az": "Enerji sərfiyyatı datası yüklənməyib"},
        "required": ["meter or equipment id", "timestamp", "energy (kWh)"],
        "unlocks": {"en": ["energy per line and per machine", "energy per unit produced", "energy wasted during stops"],
                    "az": ["xətt və avadanlıq üzrə enerji sərfiyyatı", "məhsul vahidinə düşən enerji", "dayanmalar zamanı itirilən enerji"]},
    },
    "water_utility": {
        "phrases": ["water consumption", "water usage", "su serfiyyati", "su sərfiyyatı", "gas consumption", "qaz serfiyyati",
                    "qaz sərfiyyatı", "steam consumption", "buxar serfiyyati", "buxar sərfiyyatı"],
        "title": {"en": "Utility consumption (water / gas / steam) data is not loaded", "az": "Kommunal sərfiyyat (su / qaz / buxar) datası yüklənməyib"},
        "required": ["meter or equipment id", "timestamp", "quantity and unit"],
        "unlocks": {"en": ["utility use per line", "utility use per unit produced"],
                    "az": ["xətt üzrə kommunal sərfiyyat", "məhsul vahidinə düşən sərfiyyat"]},
    },
    "invoice": {
        "phrases": ["invoice", "invoices", "invoiced", "billing", "billed", "faktura", "hesab-faktura", "hesab faktura",
                    "qaimə", "qaime", "счет-фактур", "счёт-фактур"],
        "title": {"en": "Invoice data is not loaded", "az": "Faktura datası yüklənməyib"},
        "required": ["invoice number", "invoice date", "customer", "amount and currency", "order reference"],
        "unlocks": {"en": ["invoiced revenue per period and customer", "order-to-invoice gap", "unbilled shipments"],
                    "az": ["dövr və müştəri üzrə fakturalı gəlir", "sifariş və faktura arasındakı fərq", "fakturası kəsilməmiş göndərişlər"]},
    },
    "emissions": {
        "phrases": ["emission", "emissions", "co2", "carbon footprint", "emissiya", "karbon"],
        "title": {"en": "Emissions data is not loaded", "az": "Emissiya datası yüklənməyib"},
        "required": ["source (line / equipment)", "timestamp", "emission quantity (t CO₂e)"],
        "unlocks": {"en": ["emissions per line", "emissions per unit produced"], "az": ["xətt üzrə emissiya", "məhsul vahidinə düşən emissiya"]},
    },
    "raw_material": {
        "phrases": ["raw material", "material consumption", "bill of materials", "xammal", "xammal serfiyyati", "xammal sərfiyyatı"],
        "title": {"en": "Raw-material consumption data is not loaded", "az": "Xammal sərfiyyatı datası yüklənməyib"},
        "required": ["material id", "batch or production run", "quantity consumed"],
        "unlocks": {"en": ["material yield per line", "material lost in scrap"], "az": ["xətt üzrə xammal çıxımı", "brakda itirilən xammal"]},
    },
    "workforce": {
        "phrases": ["attendance", "absenteeism", "overtime", "shift roster", "davamiyyet", "davamiyyət", "elave is saati", "əlavə iş saatı"],
        "title": {"en": "Workforce / attendance data is not loaded", "az": "İşçi heyəti / davamiyyət datası yüklənməyib"},
        "required": ["operator id", "shift date", "hours worked"],
        "unlocks": {"en": ["staffing vs. downtime", "overtime per line"], "az": ["heyət sayı ilə dayanmaların əlaqəsi", "xətt üzrə əlavə iş saatı"]},
    },
    "safety": {
        "phrases": ["safety incident", "injury", "accident", "near miss", "tehlukesizlik hadisesi", "təhlükəsizlik hadisəsi", "xesaret", "xəsarət", "qeza", "qəza"],
        "title": {"en": "Safety incident data is not loaded", "az": "Təhlükəsizlik hadisələri datası yüklənməyib"},
        "required": ["incident id", "timestamp", "line / equipment", "severity"],
        "unlocks": {"en": ["safety incidents per line", "incidents around stops"], "az": ["xətt üzrə təhlükəsizlik hadisələri", "dayanmalar ətrafında hadisələr"]},
    },
    "procurement": {
        "phrases": ["supplier", "purchase order", "procurement", "techizatci", "təchizatçı", "satinalma", "satınalma"],
        "title": {"en": "Supplier / purchasing data is not loaded", "az": "Təchizatçı / satınalma datası yüklənməyib"},
        "required": ["supplier id", "purchase order", "material", "delivery date"],
        "unlocks": {"en": ["late deliveries behind stock shortages"], "az": ["anbar çatışmazlığının arxasında gecikən tədarüklər"]},
    },
}


def detect_missing_concept(norm_question: str, populated_tables: Iterable[str]) -> str | None:
    """Concept key when the question asks about data the canonical model does not carry."""
    tables = set(populated_tables)
    for key, c in DATA_CONCEPTS.items():
        if any(t.startswith(key) for t in tables):
            continue
        for p in c["phrases"]:
            p2 = p.lower()
            if (" " in p2 and p2 in norm_question) or re.search(rf"(?<!\w){re.escape(p2)}", norm_question):
                return key
    return None


def concept_gap(key: str, lang: str) -> KnowledgeGap:
    c = DATA_CONCEPTS[key]
    return KnowledgeGap(id="G1", kind="not_loaded", title=c["title"]["az" if lang == "az" else "en"],
                        detail=("Heç bir yüklənmiş fayl bu növ data daşımır." if lang == "az"
                                else "None of the loaded files carries this kind of data."),
                        required=list(c["required"]), sources=[], unlocks=list(c["unlocks"]["az" if lang == "az" else "en"]))


# ---------------------------------------------------------------------------------------------------------------
def _where(ev: EvidenceRef | None) -> str:
    if ev is None:
        return "?"
    loc = ev.locators[0] if ev.locators else None
    if loc and loc.source_file:
        parts = [loc.source_file]
        if loc.sheet and loc.sheet != "-":
            parts.append(loc.sheet)
        if loc.page is not None:
            parts.append(f"p.{loc.page}")
        elif loc.row is not None:
            parts.append(f"row {loc.row}" + (f" +{len(ev.locators) - 1}" if len(ev.locators) > 1 else ""))
        return " › ".join(parts)
    return ev.title


def _walk(obj: Any, key: str, depth: int = 0) -> Iterable[Any]:
    if depth > 6:
        return
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == key:
                yield v
            else:
                yield from _walk(v, key, depth + 1)
    elif isinstance(obj, list):
        for x in obj[:200]:
            yield from _walk(x, key, depth + 1)


def collect_conflicts(ans: Answer, outcomes: list[Any], lang: str) -> list[Conflict]:
    items = {e.id: e for e in ans.evidence}
    out: list[Conflict] = []
    seen: set[tuple] = set()

    def add(c: Conflict, key: tuple) -> None:
        if key in seen:
            return
        seen.add(key)
        c.id = f"C{len(out) + 1}"
        out.append(c)

    # (1) analytics tools that compare documents with structured logs (root-cause analysis)
    for o in outcomes:
        # ids inside a tool's data are tool-local (E1.. in the order of its evidence list)
        local = {f"E{i}": e.id for i, e in enumerate(o.result.evidence, start=1)}
        for lst in _walk(getattr(o.result, "data", None), "contradictions"):
            for c in lst if isinstance(lst, list) else []:
                if not isinstance(c, dict) or "documented_value" not in c:
                    continue
                d_eid = local.get(c.get("doc_eid") or (c.get("doc_evidence_ids") or [None])[0])
                l_eid = local.get(c.get("log_evidence_id"))
                sides = [ConflictSide(label=_where(items.get(d_eid)) if d_eid in items else str(c.get("doc")), value=str(c["documented_value"]),
                                      evidence_id=d_eid if d_eid in items else None, kind="document", quote=c.get("phrase")),
                         ConflictSide(label=_where(items.get(l_eid)) if l_eid in items else "log", value=str(c.get("structured_value")),
                                      evidence_id=l_eid if l_eid in items else None, kind="record")]
                for corr in c.get("corroborating") or []:
                    if isinstance(corr, dict) and corr.get("value"):
                        cid = local.get(corr.get("evidence_id"))
                        sides.append(ConflictSide(label=_where(items.get(cid)) if cid in items else str(corr.get("source_file")),
                                                  value=str(corr["value"]), evidence_id=cid if cid in items else None, kind="document"))
                note = ("Hər iki dəyər göstərilir; hesablamalarda zaman damğalı jurnal istifadə olunur (açıq bildirilir)." if lang == "az"
                        else "Both values are shown; calculations use the timestamped log (stated, not hidden).")
                add(Conflict(id="", topic=str(c.get("what")), kind="value_mismatch", sides=sides, note=note),
                    ("rca", str(c.get("what")), str(c.get("doc")), str(c.get("documented_value"))))
    # (2) verifier: same quantity, different sources
    for c in ans.verification.get("contradictions") or []:
        vals = c.get("values") or []
        if len(vals) < 2:
            continue
        sides = [ConflictSide(label=_where(items.get(v.get("evidence_id"))), value=str(v.get("value")),
                              evidence_id=v.get("evidence_id"), kind=v.get("source"), quote=v.get("text")) for v in vals]
        add(Conflict(id="", topic=str(c.get("quantity")), entity=c.get("entity"), sides=sides),
            ("ver", str(c.get("quantity")), tuple(sorted(str(v.get("value")) for v in vals))))
    # (3) the same event recorded twice inside one source
    for ev in ans.evidence:
        if ev.kind.value not in ("record", "sql"):
            continue
        rows = [r for r in ev.preview if isinstance(r, dict)]
        dup = [i for i, r in enumerate(rows) if r.get("_is_duplicate") is True or r.get("is_duplicate") is True]
        if not dup:
            continue
        locs = [ev.locators[i] for i in dup if i < len(ev.locators)]
        label = ", ".join(f"{l.source_file} › {l.sheet + ' › ' if l.sheet and l.sheet != '-' else ''}row {l.row}" for l in locs[:3]) or _where(ev)
        add(Conflict(id="", topic=("təkrarlanan qeyd" if lang == "az" else "duplicate record"), kind="duplicate_record",
                     sides=[ConflictSide(label=label, value=(f"{len(dup)} təkrar sətir" if lang == "az" else f"{len(dup)} duplicate row(s)"),
                                         evidence_id=ev.id, kind="record")],
                     note=("Təkrar sətirlər cəmlərə daxil edilmir." if lang == "az" else "Duplicate rows are excluded from totals.")),
            ("dup", ev.table, tuple(str(l.row) for l in locs)))
    return out[:10]


# ---------------------------------------------------------------------------------------------------------------
_COL = re.compile(r"\b([a-z_]+)\.([a-z_]+)\b")
_GAP_RE = re.compile(r"(sensor\s+\S+|[A-Z][\w-]+):\s*data gap of ([\d.]+)\s*h", re.I)


def _unlocks(cols: list[str], sem: Any, lang: str) -> list[str]:
    if sem is None or not cols:
        return []
    out = []
    for name, m in getattr(sem, "metrics", {}).items():
        req = set(getattr(m, "required", None) or [])
        if req & set(cols):
            lab = getattr(m, "label", None)
            text = (lab.get(lang) or lab.get("en")) if isinstance(lab, dict) else (getattr(lab, lang, None) or getattr(lab, "en", None) or name)
            out.append(str(text or name))
    return out[:6]


def _sources_for(tables: list[str], ctx: Any) -> list[str]:
    if ctx is None or not tables:
        return []
    try:
        con = ctx.connect()
        try:
            q = "SELECT DISTINCT source_id FROM meta.source_tables WHERE canonical_table IN (" + ",".join("?" * len(tables)) + ")"
            return [r[0] for r in con.execute(q, tables).fetchall()][:5]
        finally:
            con.close()
    except Exception:  # noqa: BLE001
        return []


_TOOL_NAME = {
    "root_cause_analysis": ("Root-cause analysis", "Kök səbəb təhlili"),
    "business_impact": ("Business-impact analysis", "Biznes təsiri təhlili"),
    "kpi_calculate": ("KPI calculation", "Göstərici hesabı"),
    "anomaly_detect": ("Anomaly check", "Anomaliya yoxlaması"),
    "document_search": ("Document search", "Sənəd axtarışı"),
    "event_timeline": ("Timeline", "Zaman xətti"),
    "sql_query": ("Data query", "Data sorğusu"),
    "graph_query": ("Knowledge-graph query", "Bilik qrafı sorğusu"),
    "entity_resolve": ("Name matching", "Ad uyğunlaşdırması"),
    "schema_discover": ("Data catalogue", "Data kataloqu"),
    "source_records": ("Source records", "Mənbə qeydləri"),
    "chart_build": ("Chart", "Qrafik"),
    "evidence_verify": ("Evidence check", "Sübut yoxlaması"),
}
_STATUS_NAME = {"ok": ("result", "nəticə var"), "no_match": ("nothing matched", "uyğunluq yoxdur"),
                "error": ("error", "xəta"), "insufficient_evidence": ("not enough evidence", "sübut azdır")}


def tool_label(tool: str, status: str, az: bool) -> str:
    n = _TOOL_NAME.get(tool, (tool, tool))[1 if az else 0]
    st = _STATUS_NAME.get(str(status), (str(status), str(status)))[1 if az else 0]
    return f"{n} ({st})"


def _no_match_detail(tool: str, summary: str, az: bool) -> str:
    if tool in ("root_cause_analysis", "business_impact") and re.search(r"no matching (stop|downtime)", summary, re.I):
        return ("Seçilmiş dövr və obyekt üçün dayanma və ya nasazlıq qeydi yoxdur. Bu təhlil dayanma hadisələrinə əsaslanır; "
                "keyfiyyət problemləri üçün qüsur və yoxlama qeydlərinə baxın." if az else
                "No stop or failure records exist for the chosen period and subject. This analysis starts from stop events; "
                "for quality problems, look at defect and inspection records.")
    return summary[:240]


def collect_gaps(u: Any, ans: Answer, outcomes: list[Any], ctx: Any, sem: Any, lang: str) -> list[KnowledgeGap]:
    az = lang == "az"
    out: list[KnowledgeGap] = []
    seen: set[str] = set()

    def add(g: KnowledgeGap) -> None:
        key = g.kind + "|" + g.title
        if key in seen:
            return
        seen.add(key)
        g.id = f"G{len(out) + 1}"
        out.append(g)

    concept = getattr(u, "missing_concept", None) if u is not None else None
    if concept:
        add(concept_gap(concept, lang))

    for o in outcomes:
        res = o.result
        # inputs a metric / impact stage needed but did not find
        for lst in _walk(res.data, "missing_inputs"):
            for mi in lst if isinstance(lst, list) else []:
                text = str(mi)
                if text.startswith("known metrics"):
                    continue
                cols = [f"{a}.{b}" for a, b in _COL.findall(text)]
                tables = sorted({c.split(".")[0] for c in cols}) or ([text] if re.fullmatch(r"[a-z_]+", text) else [])
                add(KnowledgeGap(id="", kind="missing_field",
                                 title=(f"Lazımi məlumat tapılmadı: {text}" if az else f"Required input not found: {text}"),
                                 required=cols or [text], sources=_sources_for(tables, ctx),
                                 unlocks=_unlocks(cols, sem, lang), evidence_ids=[e.id for e in res.evidence[:2]]))
        # holes in time series (sensor data before an event, etc.): one gap per duration, listing the sensors
        holes: dict[str, list[str]] = {}
        for w in res.warnings:
            m = _GAP_RE.search(w)
            if m:
                holes.setdefault(m.group(2), []).append(re.sub(r"^sensor\s+", "", m.group(1), flags=re.I))
        for hours, sensors in holes.items():
            names = ", ".join(dict.fromkeys(sensors))
            add(KnowledgeGap(id="", kind="data_gap",
                             title=(f"Hadisədən əvvəl {hours} saat sensor datası yoxdur" if az else f"{hours} h of sensor data missing before the event"),
                             detail=((f"Sensorlar: {names}. Bu müddət üçün ölçmə olmadığından erkən xəbərdarlıq siqnalları yoxlana bilmədi.") if az
                                     else f"Sensors: {names}. Without readings for this period, early-warning signals could not be checked."),
                             required=["sensor_reading.value", "sensor_reading.ts"], sources=_sources_for(["sensor_reading"], ctx),
                             unlocks=[("nasazlıqdan əvvəlki sensor meylinin yoxlanması" if az else "checking the sensor trend before the failure")]))
        # searches that matched nothing
        if res.status == "insufficient" and res.summary:
            tname = _TOOL_NAME.get(res.tool, (res.tool, res.tool))
            add(KnowledgeGap(id="", kind="no_match",
                             title=(f"{tname[1]}: uyğun hadisə tapılmadı" if az else f"{tname[0]}: nothing matched"),
                             detail=_no_match_detail(res.tool, res.summary, az), required=[], sources=[], unlocks=[]))

    # freshness: the data a table holds ends well before the asked period ends
    try:
        _freshness_gaps(u, ans, ctx, sem, lang, add)
    except Exception:  # noqa: BLE001
        pass

    for st in ans.impact_chain:
        for mi in st.missing_inputs:
            cols = [f"{a}.{b}" for a, b in _COL.findall(mi)]
            add(KnowledgeGap(id="", kind="missing_field",
                             title=(f"Təsir hesabı üçün lazımi məlumat yoxdur: {mi}" if az else f"Impact input missing: {mi}"),
                             required=cols or [mi], sources=_sources_for(sorted({c.split('.')[0] for c in cols}), ctx),
                             unlocks=_unlocks(cols, sem, lang), evidence_ids=list(st.evidence_ids[:2])))
    return out[:8]


def _freshness_gaps(u: Any, ans: Answer, ctx: Any, sem: Any, lang: str, add: Callable[[KnowledgeGap], None]) -> None:
    from datetime import datetime, timedelta  # noqa: PLC0415

    from nexus.core.rules import load_rules  # noqa: PLC0415

    tw = getattr(u, "time_window", None) or {}
    end = tw.get("end")
    if not end or ctx is None or sem is None:
        return
    warn = int((load_rules().get("freshness") or {}).get("warn_after_days", 2))
    end_dt = datetime.fromisoformat(str(end)[:19])
    tables = {str(e.table).split(".")[-1] for e in ans.evidence if e.table}
    con = ctx.connect()
    try:
        for t in sorted(tables):
            tmp = getattr(sem, "temporal", {}).get(t)
            col = getattr(tmp, "start", None) if tmp else None
            if not col:
                continue
            mx = con.execute(f'SELECT max("{col}") FROM main."{t}"').fetchone()[0]
            if mx is None:
                continue
            mx_dt = mx if isinstance(mx, datetime) else datetime.fromisoformat(str(mx)[:19])
            if end_dt - mx_dt > timedelta(days=warn + 1):
                day = str(mx_dt)[:10]
                add(KnowledgeGap(id="", kind="data_gap",
                                 title=(f"{t} datası {day} tarixində bitir — soruşulan dövr {str(end)[:10]}-ə qədərdir" if lang == "az"
                                        else f"{t} data ends on {day} — the asked period runs to {str(end)[:10]}"),
                                 detail=("Bu tarixdən sonrakı hadisələr cavaba daxil ola bilməz; mənbə faylının yenilənməsi lazımdır." if lang == "az"
                                         else "Anything after this date cannot be in the answer; the source needs a newer extract."),
                                 required=[f"{t}.{col}"], sources=_sources_for([t], ctx), unlocks=[]))
    finally:
        con.close()
