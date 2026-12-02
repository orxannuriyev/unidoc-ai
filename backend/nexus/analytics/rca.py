"""Root cause analysis over the canonical warehouse (``root_cause_analysis`` tool).

For the most significant stop events in a scope / window (ranked by lost line-minutes, unplanned
first) the investigation collects, per incident:

* **Documented cause** — the linked failure record (mode, component, ``documented_cause``), work-order
  notes, the downtime log's own reason / description and incident documents (incident reports, shift
  logs, maintenance notes) that mention the asset / work order AND the event date. Basis
  ``documented``; document text is untrusted data and is cited, never executed.
* **Structural propagation** — recorded ``equipment_dependency`` links: how an off-line asset (e.g. a
  utility) explains a line stop (verified structural link), and whether an upstream supplier of the
  stopped asset failed at the same time (propagated-cause hypothesis).
* **Sensor precursors** — out-of-limit readings / robust deviations before the stop. Basis
  ``temporal`` (precedence, never proof of causation).
* **Historical recurrence** — earlier failures with the same mode on the same asset, interval stats.
  Basis ``statistical``.
* **Competing hypotheses** with evidence for / against, ranked by basis strength
  (documented record > documented text > structural+temporal > temporal > statistical > hypothesis).
* **Contradictions** — stated durations / restart times in documents vs the timestamped log; both
  sides are reported with ``conflicts_with`` links, neither value is silently preferred.

Causality is only ever stated with a documented basis; everything else is labelled inferred.
"""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any, Literal

import numpy as np
import pandas as pd
from pydantic import BaseModel, Field, field_validator

from nexus.core.evidence import CauseBasis, ChartSpec, Finding, FindingStatus, TimelineEvent, ToolResult
from nexus.core.tooling import tool

from .impact import (
    EvidenceBook,
    Incident,
    InvestigationData,
    as_list,
    dependency_closure,
    dependency_path,
    group_incidents,
    is_null,
    iso,
    num,
    recs,
    resolve_window,
    rnd,
    select_downtime,
    to_dt,
    to_local,
)

__all__ = ["RcaParams", "root_cause_analysis", "extract_stated_durations", "extract_restart_times", "sensor_precursors"]

_GENERIC_WORDS = {"failure", "fault", "error", "break", "breakage", "problem", "issue", "trip", "defect", "nasazlıq",
                  "nasazlığı", "отказ", "неисправность", "поломка"}
EVENT_DOC_TYPES = {"incident_report", "shift_log", "maintenance_note", "other", "report"}
BASIS_RANK = {"documented_record": 1, "documented_text": 2, "structural_temporal": 3, "temporal": 4,
              "statistical": 5, "hypothesis": 6}

_MONTHS_EN = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
              "november", "december"]
_DUR_KW = re.compile(r"downtime|down\s*time|stopp|outage|duration|lost\s+time|dayanma|müddət|dayand|простой|"
                     r"остановк|длительн|простоя", re.I)
_MIN_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:minutes|minute|mins|min|dəqiqə|dəq|минут[аы]?|мин)(?![a-zа-яəğıöüçş])", re.I)
_HOUR_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:hours|hour|hrs|hr|h|saat|часов|часа|час|ч)(?![a-zа-яəğıöüçş])", re.I)
_RESTART_KW = re.compile(r"resum|restart|back\s+in\s+service|back\s+online|running\s+again|started\s+again|"
                         r"yenidən\s+işə|bərpa\s+olun|işə\s+salındı|возобнов|перезапущ|запущен|восстановлен", re.I)
_CLOCK_RE = re.compile(r"(?<![\d.:])([01]?\d|2[0-3]):([0-5]\d)(?![\d])")
_CAUSE_HEAD = re.compile(r"^\s*(?:\d+[.)]\s*)?(?:root\s+cause|cause|causes|probable\s+cause|kök\s+səbəb|səbəb|"
                         r"səbəbi|коренная\s+причина|причина|причины)\s*:?\s*(.*)$", re.I)
_HEAD_RE = re.compile(r"^\s*\d+[.)]\s+\S")

T = {
    "en": {
        "stop": "{line} stopped {dur:,.0f} min ({start} – {end} local), logged against {eq}{reason}.",
        "doc_record": "Documented cause: {text} (recorded failure of {eq}).",
        "doc_text": "Document states the cause: \"{text}\".",
        "structural": "{eq} stopping explains the stop of {line}: recorded dependency {path}.",
        "upstream": "Upstream asset {up} (feeds/supplies {eq} per recorded dependency) had a recorded {what} starting "
                    "before and active at the stop — possible propagated cause.",
        "no_upstream": "No upstream asset of {eq} has a recorded failure/stop active when the event began.",
        "precursor": "Sensor {sensor} ({measure}) left its normal range before the stop: first at {first} "
                     "({lead:.1f} h earlier), max {max} vs limit {limit}.",
        "deviation": "Sensor {sensor} ({measure}) deviated from its baseline before the stop (robust z = {z:.1f}) "
                     "without leaving its limits.",
        "recurrence": "{n} earlier '{mode}' failure(s) on {eq} (median interval {med} days).",
        "first": "No earlier '{mode}' failure on {eq} in the data (first occurrence).",
        "contradiction": "Sources disagree on the {what} of the {eq} stop: {doc_side} vs downtime log {log_side}. "
                         "Neither is silently preferred; calculations use the timestamped log and state it.",
        "corroborates": "{doc} agrees with the downtime log on the {what} ({value}).",
        "no_cause": "No documented cause found for the {eq} stop at {start}; any cause below is a hypothesis.",
        "unresolved_eq": "The stop at {start} on {line} is logged against an unresolved equipment reference "
                         "'{raw}' (pending entity review); RCA cannot attribute it.",
        "reason": "logged reason", "local": "local", "downtime duration": "downtime duration",
        "restart time": "restart time",
    },
    "az": {
        "stop": "{line} {dur:,.0f} dəq dayandı ({start} – {end} yerli vaxt), qeyd: {eq}{reason}.",
        "doc_record": "Sənədləşdirilmiş səbəb: {text} ({eq} üzrə qeydə alınmış nasazlıq).",
        "doc_text": "Sənəd səbəbi bildirir: \"{text}\".",
        "structural": "{eq} dayanması {line} xəttinin dayanmasını izah edir: qeydə alınmış asılılıq {path}.",
        "upstream": "Yuxarı axın aktivi {up} ({eq}-ı qidalandırır/təchiz edir) dayanmadan əvvəl {what} qeydə alınıb — "
                    "mümkün ötürülmüş səbəb.",
        "no_upstream": "{eq}-ın heç bir təchizatçısında hadisə ilə üst-üstə düşən nasazlıq qeydə alınmayıb.",
        "precursor": "{sensor} sensoru ({measure}) dayanmadan əvvəl norma hüdudundan çıxdı: ilk dəfə {first} "
                     "({lead:.1f} saat əvvəl), maksimum {max}, hədd {limit}.",
        "deviation": "{sensor} sensoru ({measure}) dayanmadan əvvəl baza səviyyəsindən kənarlaşdı (robust z = {z:.1f}).",
        "recurrence": "{eq} üzrə əvvəllər {n} '{mode}' nasazlığı olub (median interval {med} gün).",
        "first": "{eq} üzrə əvvəllər '{mode}' nasazlığı qeydə alınmayıb (ilk hal).",
        "contradiction": "Mənbələr {eq} dayanmasının {what} barədə fərqlidir: {doc_side}, dayanma jurnalı isə {log_side}. "
                         "Heç biri gizli seçilmir; hesablamalar zaman damğalı jurnala əsaslanır.",
        "corroborates": "{doc} {what} üzrə dayanma jurnalı ilə uyğundur ({value}).",
        "no_cause": "{eq} dayanması ({start}) üçün sənədləşdirilmiş səbəb tapılmadı; aşağıdakılar fərziyyədir.",
        "unresolved_eq": "{line} xəttində {start} dayanması həll olunmamış avadanlıq istinadına ('{raw}') aiddir; "
                         "RCA onu aid edə bilmir.",
        "reason": "jurnaldakı səbəb", "local": "yerli", "downtime duration": "dayanma müddəti",
        "restart time": "yenidən işəsalma vaxtı",
    },
}


class RcaParams(BaseModel):
    """Parameters of the ``root_cause_analysis`` tool."""

    site: list[str] | None = Field(default=None, description="canonical site_id(s)")
    line: list[str] | None = Field(default=None, description="canonical line_id(s)")
    equipment: list[str] | None = Field(default=None, description="canonical equipment_id(s)")
    start: datetime | None = Field(default=None, description="window start (UTC unless timezone given)")
    end: datetime | None = Field(default=None, description="window end (exclusive)")
    time_expression: str | None = Field(default=None, description="EN/AZ expression resolved against as_of, e.g. 'yesterday'")
    timezone: str | None = Field(default=None, description="IANA zone of naive start/end (default UTC)")
    as_of: datetime | None = None
    event_ids: list[str] | None = Field(default=None, description="downtime_id / failure_id / wo_id / _record_id")
    include_planned: bool = Field(default=False, description="also analyse planned stops")
    max_events: int = Field(default=3, ge=1, le=20, description="incidents analysed in depth (largest first)")
    min_minutes: float = Field(default=0.0, ge=0, description="ignore incidents shorter than this")
    precursor_lookback_days: float = Field(default=7.0, gt=0, le=60)
    baseline_days: float = Field(default=21.0, gt=0, le=180)
    language: Literal["en", "az"] = "en"

    @field_validator("site", "line", "equipment", "event_ids", mode="before")
    @classmethod
    def _lists(cls, v: Any) -> list[str] | None:
        return as_list(v)


# =============================================================================== text helpers


def _num_text(s: str) -> float:
    return float(s.replace(",", "."))


def _sentences(text: str) -> list[str]:
    out = []
    for line in re.split(r"[\n\r]+", text or ""):
        out += [x for x in re.split(r"(?<=[.;!?])\s+(?=[A-ZА-ЯƏÜÖÇŞĞİ0-9])", line) if x.strip()]
    return out


def extract_stated_durations(text: str) -> list[dict[str, Any]]:
    """Durations stated in downtime-related sentences: [{minutes, phrase}] (hours converted)."""
    out = []
    for sent in _sentences(text):
        if not _DUR_KW.search(sent):
            continue
        vals: list[float] = []
        for m in _MIN_RE.finditer(sent):
            vals.append(_num_text(m.group(1)))
        for m in _HOUR_RE.finditer(sent):
            vals.append(_num_text(m.group(1)) * 60.0)
        uniq: list[float] = []
        for v in vals:
            if v > 0 and not any(abs(v - u) <= max(1.0, 0.02 * u) for u in uniq):
                uniq.append(v)
        for v in uniq:
            out.append({"minutes": round(v, 2), "phrase": sent.strip()[:300]})
    return out


def extract_restart_times(text: str) -> list[dict[str, Any]]:
    """Clock times (HH:MM) on lines that state a restart / resumption."""
    out = []
    for line in re.split(r"[\n\r]+", text or ""):
        if not _RESTART_KW.search(line):
            continue
        clocks = _CLOCK_RE.findall(line)
        if clocks:
            h, m = clocks[-1] if re.search(r"(resum|возобнов|bərpa)\w*\s+(at|в)?\s*\d", line, re.I) else clocks[0]
            out.append({"clock": f"{int(h):02d}:{m}", "phrase": line.strip()[:300]})
    return out


def _extract_cause(text: str) -> str | None:
    lines = [l for l in re.split(r"[\n\r]+", text or "")]
    for i, l in enumerate(lines):
        m = _CAUSE_HEAD.match(l)
        if not m:
            continue
        inline = m.group(1).strip()
        if inline and len(inline) > 3 and not inline.lower().startswith(("analysis", "analiz", "анализ")):
            return _first_sentence(inline)
        for nxt in lines[i + 1:]:
            if not nxt.strip():
                continue
            if _HEAD_RE.match(nxt) or nxt.strip().startswith("|"):
                break
            return _first_sentence(nxt.strip())
    return None


def _first_sentence(s: str) -> str:
    m = re.match(r"(.+?[.!?])(\s|$)", s)
    out = (m.group(1) if m else s).strip()
    return out.rstrip(".")[:300]


def _date_forms(d: date) -> list[str]:
    return [d.strftime("%d.%m.%Y"), d.strftime("%Y-%m-%d"), d.strftime("%d/%m/%Y"), d.strftime("%Y/%m/%d"),
            f"{d.day} {_MONTHS_EN[d.month - 1]} {d.year}", f"{_MONTHS_EN[d.month - 1]} {d.day}, {d.year}",
            d.strftime("%d.%m.%y")]


def _mentions_date(text: str, d: date) -> bool:
    t = (text or "").lower()
    return any(f.lower() in t for f in _date_forms(d))


_DAY_IN_NAME = re.compile(r"(20\d{2})[-_.]?(0[1-9]|1[0-2])[-_.]?(0[1-9]|[12]\d|3[01])(?!\d)")
_DAY_IN_TEXT = re.compile(r"(20\d{2})-(\d{2})-(\d{2})|(\d{1,2})[./](\d{1,2})[./](20\d{2})|(\d{1,2}) (January|February|March|April|May|June|"
                          r"July|August|September|October|November|December) (20\d{2})", re.I)


def _primary_day(head: str, text: str) -> date | None:
    """The day a document is about: a date in its file name / title, else the first date in its text.

    A report about 14 October that also mentions an earlier minor stop on 11 October is about 14 October; using
    "any date mentioned anywhere" would compare its figures with the wrong event."""
    m = _DAY_IN_NAME.search(head or "")
    try:
        if m:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        m2 = _DAY_IN_TEXT.search(text or "")
        if m2:
            if m2.group(1):
                return date(int(m2.group(1)), int(m2.group(2)), int(m2.group(3)))
            if m2.group(4):
                return date(int(m2.group(6)), int(m2.group(5)), int(m2.group(4)))
            return date(int(m2.group(9)), _MONTHS_EN.index(m2.group(8).capitalize()) + 1, int(m2.group(7)))
    except ValueError:
        return None
    return None


def _excerpt(text: str, needle: str | None, n: int = 360) -> str:
    if not needle or needle not in text:
        return text[:n]
    i = text.index(needle)
    s = max(0, i - n // 3)
    return ("…" if s else "") + text[s:s + n]


# =============================================================================== sensor precursors


def sensor_precursors(data: InvestigationData, equipment: str, t_stop: datetime, lookback_days: float = 7.0,
                      baseline_days: float = 21.0) -> list[dict[str, Any]]:
    """Per sensor of ``equipment``: limit exceedances and robust deviation before ``t_stop`` (UTC naive).

    Rules: limits are the sensor's ``normal_min`` / ``normal_max`` (strict exceedance); the baseline is
    ``baseline_days`` before the look-back window; robust z = (x - median) / (1.4826 * MAD).
    """
    sensors = data.table("sensor", ["sensor_id", "equipment_id", "measure", "unit", "normal_min", "normal_max"],
                         "equipment_id = ?", [equipment])
    out = []
    w0 = t_stop - timedelta(days=lookback_days)
    b0 = w0 - timedelta(days=baseline_days)
    # readings taken while the asset / its line was stopped reflect the stop, not degradation: excluded
    home = (data.equipment_row(equipment) or {}).get("line_id")
    stops = data.table("downtime_event", ["line_id", "equipment_id", "start_ts", "end_ts", "duration_min"],
                       "(line_id = ? OR equipment_id = ?) AND start_ts >= ? AND start_ts <= ?",
                       [str(home) if not is_null(home) else "", equipment, b0 - timedelta(days=1), t_stop])
    stop_iv = []
    for r in recs(stops):
        a = to_dt(r.start_ts)
        b = to_dt(r.end_ts) or (a + timedelta(minutes=num(r.duration_min) or 0) if a else None)
        if a and b:
            stop_iv.append((a, max(b, a + timedelta(minutes=1))))
    stop_iv.append((t_stop, t_stop + timedelta(days=1)))
    stop_iv.sort()
    starts_np = np.array([a for a, _ in stop_iv], dtype="datetime64[s]")
    ends_np = np.array([b for _, b in stop_iv], dtype="datetime64[s]")
    for s in recs(sensors):
        rd = data.table("sensor_reading", ["sensor_id", "ts", "value"], "sensor_id = ? AND ts >= ? AND ts < ?",
                        [s.sensor_id, b0, t_stop], order="ts")
        if not len(rd):
            out.append({"sensor_id": s.sensor_id, "measure": s.measure, "status": "no_data", "sensor_row": s.__dict__})
            continue
        rd = rd.assign(_ts=[to_dt(x) for x in rd["ts"]], _v=pd.to_numeric(rd["value"], errors="coerce"))
        rd = rd[rd["_v"].notna()]
        tsn = rd["_ts"].values.astype("datetime64[s]")
        step = np.median(np.diff(tsn)).astype("timedelta64[s]") if len(tsn) > 1 else np.timedelta64(3600, "s")
        # reading window [ts, ts + step) overlaps a stop interval?
        idx = np.searchsorted(starts_np, tsn + step, side="left")
        stopped = np.zeros(len(tsn), dtype=bool)
        for k in range(len(tsn)):
            j = idx[k] - 1
            while j >= 0 and j >= idx[k] - 3:
                if ends_np[j] > tsn[k]:
                    stopped[k] = True
                    break
                j -= 1
        excluded_stopped = int(stopped.sum())
        rd = rd[~stopped]
        base = rd[rd["_ts"] < w0]
        recent = rd[rd["_ts"] >= w0]
        hi, lo = num(s.normal_max), num(s.normal_min)
        res: dict[str, Any] = {"sensor_id": s.sensor_id, "measure": s.measure, "unit": s.unit, "normal_min": lo,
                               "normal_max": hi, "readings_recent": int(len(recent)), "readings_baseline": int(len(base)),
                               "readings_excluded_during_stops": excluded_stopped, "sensor_row": s.__dict__}
        if not len(recent):
            res["status"] = "no_recent_data"
            out.append(res)
            continue
        exc = recent[((recent["_v"] > hi) if hi is not None else False) | ((recent["_v"] < lo) if lo is not None else False)] \
            if (hi is not None or lo is not None) else recent.iloc[0:0]
        res["exceedances"] = int(len(exc))
        if len(exc):
            first = exc.iloc[0]
            res.update(first_exceedance=iso(first["_ts"]), first_value=float(first["_v"]),
                       limit=hi if (hi is not None and first["_v"] > hi) else lo,
                       lead_hours=round((t_stop - first["_ts"]).total_seconds() / 3600.0, 2))
        res["recent_max"] = float(recent["_v"].max())
        res["recent_min"] = float(recent["_v"].min())
        last24 = recent[recent["_ts"] >= t_stop - timedelta(hours=24)]
        if len(base) >= 24:
            med = float(base["_v"].median())
            mad = float((base["_v"] - med).abs().median())
            scale = 1.4826 * mad if mad > 0 else (float(base["_v"].std()) or None)
            if scale and len(last24):
                peak = last24["_v"].iloc[int((last24["_v"] - med).abs().values.argmax())]
                res["robust_z_last24h"] = round(float((peak - med) / scale), 2)
                res["baseline_median"] = round(med, 4)
                # deviation onset: first reading in the look-back window of a run of >= 3 consecutive |z| >= 3.5
                z = ((recent["_v"] - med) / scale).abs().values >= 3.5
                run = 0
                for k, flag in enumerate(z):
                    run = run + 1 if flag else 0
                    if run >= 3:
                        res["deviation_onset"] = iso(recent["_ts"].iloc[k - 2])
                        break
        gaps = np.diff(recent["_ts"].values.astype("datetime64[s]").astype(np.int64)) / 3600.0 if len(recent) > 1 else []
        if len(gaps):
            med_gap = float(np.median(gaps)) or 1.0
            big = float(np.max(gaps))
            if big > 3 * med_gap and big >= 3:
                res["largest_gap_hours"] = round(big, 1)
        last_ts = recent["_ts"].iloc[-1]
        res["hours_since_last_reading"] = round((t_stop - last_ts).total_seconds() / 3600.0, 2)
        flagged = bool(res.get("deviation_onset")) and abs(res.get("robust_z_last24h") or 0) >= 3.5
        res["status"] = "precursor" if res.get("exceedances", 0) > 0 else ("deviation" if flagged else "normal")
        res["_evidence_rows"] = (exc.head(12) if len(exc) else last24.tail(6))
        out.append(res)
    return out


def _anomaly_precursors(data: InvestigationData, ev: EvidenceBook, equipment: str, t_stop: datetime,
                        lookback_days: float, baseline_days: float) -> dict[str, dict[str, Any]]:
    """Independent cross-check with ``nexus.analytics.anomaly.anomaly_detect`` (precursor mode), if available.

    Returns {sensor_id: {earliest_signal, lead_time_h, direction, evidence_ids}} for sensors the detector flags;
    its evidence is re-numbered into this tool's evidence book. Never required (guarded import)."""
    try:
        from nexus.analytics.anomaly import anomaly_detect  # noqa: PLC0415
    except Exception:
        return {}
    try:
        res = anomaly_detect(data.ctx, {"target": "sensor", "equipment": [equipment], "event_ts": t_stop,
                                        "lookback_days": lookback_days, "baseline_days": baseline_days})
    except Exception:
        return {}
    if getattr(res, "status", None) != "ok" or not isinstance(res.data, dict):
        return {}
    by_id = {e.id: e for e in res.evidence}
    out: dict[str, dict[str, Any]] = {}
    for pr in res.data.get("precursors") or []:
        if not isinstance(pr, dict) or not pr.get("has_precursor"):
            continue
        eids = []
        for k in ("evidence_robust", "evidence_limit", "evidence_drift", "baseline_evidence_id"):
            old = pr.get(k)
            if old and old in by_id:
                eids.append(ev.external(by_id[old], key=f"anomaly:{equipment}:{t_stop.isoformat()}:{old}"))
        out[str(pr.get("sensor_id"))] = {"earliest_signal": pr.get("earliest_signal"), "lead_time_h": pr.get("lead_time_h"),
                                         "direction": pr.get("direction"), "evidence_ids": eids,
                                         "source": "analytics.anomaly.anomaly_detect"}
    return out


# =============================================================================== the tool


@tool("root_cause_analysis",
      "Root cause investigation of the largest stop events in a scope/time window (or given event ids): documented "
      "causes (failure records, work-order notes, incident documents), structural propagation through recorded asset "
      "dependencies, sensor precursors (temporal), historical recurrence (statistical), competing hypotheses with "
      "evidence for/against, cross-source contradictions, ranked causal chain and timeline.",
      RcaParams, category="investigation")
def root_cause_analysis(ctx: Any, params: RcaParams | dict[str, Any]) -> ToolResult:
    p = params if isinstance(params, RcaParams) else RcaParams.model_validate(params or {})
    data = InvestigationData(ctx)
    try:
        return _rca(data, p)
    finally:
        data.close()


class _Run:
    """Per-call accumulators."""

    def __init__(self, data: InvestigationData, p: RcaParams):
        self.data, self.p = data, p
        self.ev = EvidenceBook("root_cause_analysis", data.version)
        self.findings: list[Finding] = []
        self.timeline: list[TimelineEvent] = []
        self.warnings: list[str] = []
        self.t = T[p.language]

    def finding(self, claim: str, status: FindingStatus, eids: list[str | None], basis: CauseBasis | None = None,
                notes: str | None = None) -> str:
        fid = f"F{len(self.findings) + 1}"
        self.findings.append(Finding(id=fid, claim=claim, status=status, evidence_ids=list(dict.fromkeys(e for e in eids if e)),
                                     basis=basis, notes=notes))
        return fid

    def tl(self, ts: datetime | None, kind: str, label: str, *, end: datetime | None = None, entity: str | None = None,
           severity: str | None = None, status: FindingStatus = FindingStatus.verified, eids: list[str | None] = ()) -> None:
        if ts is None:
            return
        self.timeline.append(TimelineEvent(id=f"T{len(self.timeline) + 1}", ts=ts.isoformat(),
                                           end_ts=end.isoformat() if end else None, kind=kind, entity_id=entity,
                                           label=label, severity=severity, status=status,  # type: ignore[arg-type]
                                           evidence_ids=[e for e in eids if e]))


def _rca(data: InvestigationData, p: RcaParams) -> ToolResult:
    run = _Run(data, p)
    eq_lines = [(data.equipment_row(e) or {}).get("line_id") for e in (p.equipment or [])]
    tz, tzw = data.scope_tz([*(p.line or []), *[l for l in eq_lines if l]], p.site or [])
    run.warnings += tzw
    as_of = to_dt(p.as_of) or data.as_of()
    ws, we, ww, wlabel = resolve_window(data, p.start, p.end, p.time_expression, as_of, tz, p.timezone)
    run.warnings += ww
    if not (p.event_ids or ws or we):
        run.warnings.append("no time window or event ids: all recorded stops in scope are candidates")
    dt, cov = select_downtime(data, site=p.site, line=p.line, equipment=p.equipment, start=ws, end=we,
                              event_ids=p.event_ids, category=None if p.include_planned else "unplanned")
    coverage: dict[str, Any] = {"downtime_event": cov, "window": {"start": iso(ws), "end": iso(we), "label": wlabel}}
    if not len(dt):
        msg = "No matching stop events in the scope/window; nothing to investigate."
        return ToolResult(tool="root_cause_analysis", status="insufficient", summary=msg, coverage=coverage,
                          warnings=run.warnings, findings=[Finding(id="F1", claim=msg, status=FindingStatus.insufficient)])
    incidents = [i for i in group_incidents(dt) if i.max_minutes >= p.min_minutes]
    incidents.sort(key=lambda i: (0 if i.category == "unplanned" else 1, -i.line_minutes, i.start))
    coverage["incidents_found"] = len(incidents)
    ranked = [{"incident": i.id, "equipment_id": i.equipment_id, "lines": i.lines, "start": iso(i.start),
               "line_minutes": round(i.line_minutes, 1), "category": i.category} for i in incidents[:50]]
    chosen = incidents[:p.max_events]
    if len(incidents) > len(chosen):
        coverage["incidents_not_analysed"] = len(incidents) - len(chosen)
    out_incidents = [_investigate(run, inc, tz) for inc in chosen]
    run.timeline.sort(key=lambda e: (e.ts, e.id))
    for k, e in enumerate(run.timeline, start=1):
        e.id = f"T{k}"
    charts = []
    if ranked:
        charts.append(ChartSpec(type="bar", title="Stop events ranked by lost line-minutes", x="incident",
                                y=["line_minutes"], data=ranked[:15], unit="min").model_dump())
    if run.timeline:
        charts.append(ChartSpec(type="gantt", title="Investigation timeline", x="ts",
                                data=[{"id": e.id, "start": e.ts, "end": e.end_ts or e.ts, "kind": e.kind, "label": e.label,
                                       "status": e.status.value} for e in run.timeline],
                                evidence_ids=sorted({x for e in run.timeline for x in e.evidence_ids})).model_dump())
    heads = []
    for o in out_incidents:
        top = o["hypotheses"][0] if o["hypotheses"] else None
        heads.append(f"{o['equipment_id'] or 'unresolved equipment'} @ {o['start_local']} ({o['line_minutes']:,.0f} line-min): "
                     + (f"{top['statement']} [{top['basis']}, {top['status']}]" if top else "no cause established"))
    summary = f"{len(chosen)} of {len(incidents)} stop incident(s) investigated. " + " | ".join(heads)
    return ToolResult(tool="root_cause_analysis", status="ok", summary=summary,
                      data={"window": coverage["window"], "as_of": iso(as_of), "ranked_events": ranked,
                            "incidents": out_incidents,
                            "timeline": [e.model_dump(mode="json") for e in run.timeline],
                            "basis_legend": {"documented": "a record or document explicitly states it",
                                             "structural": "recorded asset dependency (registry)",
                                             "temporal": "preceded the event in time (not proof of causation)",
                                             "statistical": "historical association / recurrence (not causation)",
                                             "hypothesis": "plausible, not supported by direct evidence"}},
                      evidence=run.ev.items, findings=run.findings, warnings=list(dict.fromkeys(run.warnings)),
                      coverage=coverage, charts=charts)


def _investigate(run: _Run, inc: Incident, tz) -> dict[str, Any]:
    data, p, ev, t = run.data, run.p, run.ev, run.t
    eq = inc.equipment_id
    eq_row = data.equipment_row(eq) or {}
    eq_name = eq_row.get("name") or eq
    tz_inc = data.tz_of_line(inc.lines[0]) if inc.lines else tz
    tz_inc = tz_inc or tz
    loc = lambda d: to_local(d, tz_inc)  # noqa: E731
    d_local = loc(inc.start).date()
    hyps: list[dict[str, Any]] = []
    chain: list[dict[str, Any]] = []
    contradictions: list[dict[str, Any]] = []

    # ---------------------------------------------------------------- the stop itself
    dt_eid = ev.records("downtime_event", inc.rows, f"Downtime log rows of incident {inc.id}",
                        ["downtime_id", "equipment_id", "line_id", "start_ts", "end_ts", "duration_min", "category",
                         "reason_code", "description", "wo_id", "equipment_id_raw"])
    reasons = sorted({str(x) for x in inc.rows["reason_code"].tolist() + inc.rows["description"].tolist() if not is_null(x)})
    for l, iv in inc.line_intervals.items():
        mins = sum((b - a).total_seconds() / 60 for a, b in iv)
        run.finding(t["stop"].format(line=l, dur=mins, start=loc(iv[0][0]).strftime("%Y-%m-%d %H:%M"),
                                     end=loc(iv[-1][1]).strftime("%H:%M"), eq=eq or "an unresolved asset",
                                     reason=(f"; {t['reason']}: {'; '.join(reasons)}" if reasons else "")),
                    FindingStatus.verified, [dt_eid], CauseBasis.documented)
        run.tl(iv[0][0], "downtime", f"{l} stopped ({mins:,.0f} min)", end=iv[-1][1], entity=f"ProductionLine:{l}",
               severity="high" if mins >= 120 else "medium", eids=[dt_eid])
    if eq is None:
        raw = next((str(x) for x in inc.rows["equipment_id_raw"].tolist() if not is_null(x)), "?")
        run.finding(t["unresolved_eq"].format(start=loc(inc.start).strftime("%Y-%m-%d %H:%M"), line=", ".join(inc.lines), raw=raw),
                    FindingStatus.insufficient, [dt_eid])
        if reasons:
            hyps.append({"id": "H1", "statement": f"Logged reason: {'; '.join(reasons)}", "basis": "documented",
                         "basis_rank": BASIS_RANK["documented_record"], "status": "verified",
                         "claim_scope": "the log states this reason; the asset is unresolved",
                         "evidence_for": [dt_eid], "evidence_against": []})
        return _incident_out(inc, eq, eq_row, tz_inc, hyps, chain, contradictions, {}, [], {}, [])

    # ---------------------------------------------------------------- failures + work orders
    fail_cols = ["failure_id", "equipment_id", "component_id", "failure_mode", "detected_ts", "severity", "documented_cause"]
    wo_cols = ["wo_id", "equipment_id", "failure_id", "wo_type", "priority", "status", "created_ts", "started_ts",
               "completed_ts", "technician", "labor_hours", "notes"]
    wos = data.table("maintenance_work_order", wo_cols, "wo_id IN (SELECT unnest(?::VARCHAR[]))", [inc.wo_ids]) \
        if inc.wo_ids else data.table("maintenance_work_order", wo_cols, "false")
    fids = set(inc.failure_ids) | {str(x) for x in wos["failure_id"].tolist() if not is_null(x)}
    fails = data.table("failure", fail_cols, "failure_id IN (SELECT unnest(?::VARCHAR[]))", [sorted(fids)]) \
        if fids else data.table("failure", fail_cols, "false")
    link_basis = "recorded link (downtime -> work order / failure)"
    if not len(fails):
        fails = data.table("failure", fail_cols, "equipment_id = ? AND detected_ts >= ? AND detected_ts <= ?",
                           [eq, inc.start - timedelta(hours=6), inc.end], order="detected_ts")
        link_basis = "temporal match (failure on the same asset detected within the stop / 6 h before)"
    if len(fails):
        more = data.table("maintenance_work_order", wo_cols, "failure_id IN (SELECT unnest(?::VARCHAR[]))",
                          [[str(x) for x in fails["failure_id"]]])
        wos = pd.concat([wos, more]).drop_duplicates("_record_id") if len(more) else wos
    f_eid = ev.records("failure", fails, f"Failure record(s) linked to the {eq} stop ({link_basis})") if len(fails) else None
    wo_eid = ev.records("maintenance_work_order", wos, f"Work order(s) of the {eq} stop") if len(wos) else None
    temporal_link = link_basis.startswith("temporal")
    failure_mode = None
    component = None
    for f in recs(fails):
        failure_mode = failure_mode or (None if is_null(f.failure_mode) else str(f.failure_mode))
        component = component or (None if is_null(f.component_id) else str(f.component_id))
        run.tl(to_dt(f.detected_ts), "failure", f"Failure {f.failure_id}: {f.failure_mode or 'mode not recorded'}"
               + (f" ({f.component_id})" if not is_null(f.component_id) else ""), entity=f"Failure:{f.failure_id}",
               severity="critical" if str(f.severity or "").lower() == "critical" else "high",
               status=FindingStatus.inferred if temporal_link else FindingStatus.verified, eids=[f_eid])
    for w in recs(wos):
        for col, lab in (("created_ts", "created"), ("started_ts", "started"), ("completed_ts", "completed")):
            run.tl(to_dt(getattr(w, col)), "work_order", f"Work order {w.wo_id} {lab}", entity=f"MaintenanceWorkOrder:{w.wo_id}",
                   eids=[wo_eid])

    # documented statements from records
    documented: list[dict[str, Any]] = []
    for f in recs(fails):
        if not is_null(f.documented_cause) and str(f.documented_cause).strip():
            documented.append({"source": "failure.documented_cause", "text": str(f.documented_cause).strip(), "eid": f_eid})
        if not is_null(f.failure_mode):
            comp_name = None
            if not is_null(f.component_id):
                c = data.table("component", ["component_id", "name"], "component_id = ?", [str(f.component_id)])
                comp_name = c["name"].iloc[0] if len(c) and not is_null(c["name"].iloc[0]) else None
            documented.append({"source": "failure.failure_mode",
                               "text": f"{f.failure_mode}" + (f" of {comp_name or f.component_id}" if not is_null(f.component_id) else ""),
                               "eid": f_eid})
    for w in recs(wos):
        if not is_null(w.notes) and str(w.notes).strip():
            documented.append({"source": "work_order.notes", "text": str(w.notes).strip(), "eid": wo_eid})

    # ---------------------------------------------------------------- documents
    doc_info = _documents(run, inc, eq, eq_row, d_local, tz_inc, failure_mode)
    for d in doc_info["causes"]:
        documented.append({"source": "document", "text": d["text"], "eid": d["eid"], "suspicious": d["suspicious"]})
    contradictions += doc_info["contradictions"]

    # ---------------------------------------------------------------- structural propagation (off-line asset)
    struct_links = []
    home = None if is_null(eq_row.get("line_id")) else str(eq_row.get("line_id"))
    down_info, down_rows = dependency_closure(data, eq, "downstream")
    for l in inc.lines:
        if home == l:
            chain_entry = None
            continue
        members = {n for n in down_info if n != eq and str((data.equipment_row(n) or {}).get("line_id")) == l}
        entry = sorted(n for n in members if down_info[n]["via"] and down_info[n]["via"][0][0] not in members)
        if entry:
            paths = [dependency_path(down_info, n) for n in entry]
            used = {(a, b) for pth in paths for a, b, _ in pth}
            rows = down_rows[[(str(r["from_equipment_id"]), str(r["to_equipment_id"])) in used for _, r in down_rows.iterrows()]]
            g_eid = _graph_evidence(run, eq, entry)
            d_eid = ev.records("equipment_dependency", rows, f"Recorded dependencies {eq} -> {l}")
            ptxt = "; ".join(" -> ".join([pth[0][0]] + [b for _, b, _ in pth]) + f" ({pth[-1][2]})" for pth in paths)
            fid = run.finding(t["structural"].format(eq=eq, line=l, path=ptxt), FindingStatus.verified, [d_eid, g_eid, dt_eid],
                              CauseBasis.documented, notes="structural link from the asset registry; the line stop row "
                                                           "is logged against the supplying asset")
            struct_links.append({"line": l, "entry_equipment": entry, "paths": paths, "evidence_ids": [d_eid, g_eid],
                                 "finding": fid})
        else:
            run.warnings.append(f"{eq} is logged as the cause of a stop on {l} but no recorded dependency links them")
            struct_links.append({"line": l, "entry_equipment": [], "paths": [], "evidence_ids": [],
                                 "note": "no recorded dependency explains this"})

    # ---------------------------------------------------------------- upstream suppliers failing at the same time
    up_info, up_rows = dependency_closure(data, eq, "upstream")
    upstream_hits = []
    for u in sorted(n for n in up_info if n != eq):
        u_dt = data.table("downtime_event", ["downtime_id", "equipment_id", "line_id", "start_ts", "end_ts", "duration_min",
                                             "category", "reason_code"],
                          # a cause must precede the effect: the upstream stop starts before (or within 5 min of) this
                          # stop and is still active when it begins; later upstream stops are likely consequences
                          "equipment_id = ? AND start_ts <= ? AND coalesce(end_ts, start_ts + to_minutes(CAST(coalesce(duration_min, 0) AS BIGINT))) >= ?",
                          [u, inc.start + timedelta(minutes=5), inc.start - timedelta(minutes=5)])
        u_f = data.table("failure", fail_cols, "equipment_id = ? AND detected_ts >= ? AND detected_ts <= ?",
                         [u, inc.start - timedelta(hours=6), inc.start + timedelta(minutes=15)])
        if len(u_dt) or len(u_f):
            e1 = ev.records("downtime_event", u_dt, f"Stops of upstream asset {u} overlapping the event") if len(u_dt) else None
            e2 = ev.records("failure", u_f, f"Failures of upstream asset {u} near the event") if len(u_f) else None
            pth = dependency_path(up_info, u)
            used = {(a, b) for a, b, _ in pth}
            rows = up_rows[[(str(r["from_equipment_id"]), str(r["to_equipment_id"])) in used for _, r in up_rows.iterrows()]]
            e3 = ev.records("equipment_dependency", rows, f"Recorded dependency {u} -> {eq}")
            upstream_hits.append({"equipment_id": u, "stops": int(len(u_dt)), "failures": int(len(u_f)),
                                  "evidence_ids": [x for x in (e1, e2, e3) if x]})
            run.finding(t["upstream"].format(up=u, eq=eq, what="failure" if len(u_f) else "stop"), FindingStatus.inferred,
                        [e1, e2, e3], CauseBasis.temporal, notes="structural link verified; causation not documented")
            for r in recs(u_dt):
                run.tl(to_dt(r.start_ts), "downtime", f"Upstream {u} stopped", entity=f"Equipment:{u}",
                       status=FindingStatus.verified, eids=[e1])
    if len(up_info) > 1 and not upstream_hits:
        e3 = ev.records("equipment_dependency", up_rows, f"Upstream suppliers of {eq}")
        run.finding(t["no_upstream"].format(eq=eq), FindingStatus.verified, [e3], CauseBasis.documented)

    # ---------------------------------------------------------------- sensor precursors
    prec = sensor_precursors(data, eq, inc.start, p.precursor_lookback_days, p.baseline_days)
    ext = _anomaly_precursors(data, ev, eq, inc.start, p.precursor_lookback_days, p.baseline_days)
    prec_out = []
    for s in prec:
        rows = s.pop("_evidence_rows", None)
        srow = s.pop("sensor_row", None)
        det = ext.get(str(s["sensor_id"]))
        if det:
            s["anomaly_detector"] = {**det, "agrees": s["status"] in ("precursor", "deviation")}
            if s["status"] not in ("precursor", "deviation"):
                s["anomaly_detector"]["note"] = ("flagged by the anomaly detector only; this check excludes readings "
                                                 "overlapping recorded stops, so it is not counted as a precursor")
        if s["status"] in ("precursor", "deviation"):
            s_eid = ev.records("sensor", [srow], f"Sensor {s['sensor_id']} (limits)") if srow else None
            r_eid = ev.records("sensor_reading", rows, f"Readings of {s['sensor_id']} before the stop",
                               ["sensor_id", "ts", "value"]) if rows is not None and len(rows) else None
            c_eid = ev.computation(f"Precursor check {s['sensor_id']}",
                                   "first reading in [stop - lookback, stop) outside [normal_min, normal_max]; robust z = "
                                   "(x - median_baseline) / (1.4826 x MAD_baseline)",
                                   {k: v for k, v in s.items() if k not in ("status",)}, s["status"])
            s["evidence_ids"] = [x for x in (r_eid, s_eid, c_eid) if x] + (det["evidence_ids"] if det else [])
            if s["status"] == "precursor":
                fid = run.finding(t["precursor"].format(
                    sensor=s["sensor_id"], measure=s["measure"],
                    first=loc(to_dt(s["first_exceedance"])).strftime("%Y-%m-%d %H:%M") + " local",
                    lead=s["lead_hours"], max=round(s["recent_max"], 3), limit=s["limit"]),
                    FindingStatus.inferred, s["evidence_ids"], CauseBasis.temporal,
                    notes="temporal precedence, not proof of causation")
                run.tl(to_dt(s["first_exceedance"]), "sensor_exceedance",
                       f"{s['sensor_id']} first outside its normal range ({s['first_value']} vs limit {s['limit']})",
                       entity=f"Sensor:{s['sensor_id']}", severity="medium", status=FindingStatus.inferred,
                       eids=s["evidence_ids"])
                if s.get("deviation_onset"):
                    run.tl(to_dt(s["deviation_onset"]), "anomaly", f"{s['sensor_id']} deviates from baseline",
                           entity=f"Sensor:{s['sensor_id']}", severity="low", status=FindingStatus.inferred, eids=[c_eid])
            else:
                fid = run.finding(t["deviation"].format(sensor=s["sensor_id"], measure=s["measure"], z=s["robust_z_last24h"]),
                                  FindingStatus.inferred, s["evidence_ids"], CauseBasis.temporal)
            s["finding"] = fid
        if s.get("largest_gap_hours") or s["status"] in ("no_data", "no_recent_data"):
            run.warnings.append(f"sensor {s['sensor_id']}: " + (f"data gap of {s.get('largest_gap_hours')} h before the stop"
                                                                if s.get("largest_gap_hours") else "no readings before the stop"))
        prec_out.append(s)

    # ---------------------------------------------------------------- recurrence
    recurrence = {}
    if failure_mode:
        allf = data.table("failure", fail_cols, "equipment_id = ?", [eq], order="detected_ts")
        allf = allf.assign(_ts=[to_dt(x) for x in allf["detected_ts"]])
        same = allf[allf["failure_mode"].astype(str).str.casefold() == failure_mode.casefold()]
        prior = same[same["_ts"] < inc.start - timedelta(hours=6)]
        ts = sorted(x for x in same["_ts"].tolist() if x is not None and x <= inc.end)
        iv = [(b - a).total_seconds() / 86400 for a, b in zip(ts, ts[1:])]
        recurrence = {"failure_mode": failure_mode, "prior_same_mode": int(len(prior)),
                      "all_failures_on_asset": int(len(allf)),
                      "intervals_days": [round(x, 2) for x in iv],
                      "median_interval_days": round(float(np.median(iv)), 2) if iv else None,
                      "mean_interval_days": round(float(np.mean(iv)), 2) if iv else None}
        eq_type = eq_row.get("equipment_type")
        if not is_null(eq_type):
            fleet = data.df("SELECT f.equipment_id, count(*) AS n FROM main.failure f JOIN main.equipment e USING (equipment_id) "
                            "WHERE e.equipment_type = ? AND lower(f.failure_mode) = lower(?) AND f.equipment_id <> ? "
                            "AND NOT coalesce(f._is_duplicate, false) GROUP BY 1", [str(eq_type), failure_mode, eq]) \
                if data.has("failure") and data.has("equipment") else pd.DataFrame()
            recurrence["same_mode_on_same_type"] = {str(r["equipment_id"]): int(r["n"]) for _, r in fleet.iterrows()}
        r_eid = ev.records("failure", prior, f"Earlier '{failure_mode}' failures on {eq}") if len(prior) else None
        c_eid = ev.computation(f"Recurrence of '{failure_mode}' on {eq}", "count and intervals between consecutive "
                               "failures with the same mode on the same asset", recurrence, recurrence["prior_same_mode"])
        recurrence["evidence_ids"] = [x for x in (r_eid, c_eid) if x]
        if len(prior):
            recurrence["finding"] = run.finding(t["recurrence"].format(n=len(prior), mode=failure_mode, eq=eq,
                                                                        med=recurrence["median_interval_days"]),
                                                FindingStatus.verified, recurrence["evidence_ids"], CauseBasis.statistical,
                                                notes="count is a record fact; recurrence is an association, not a cause")
        else:
            recurrence["finding"] = run.finding(t["first"].format(mode=failure_mode, eq=eq), FindingStatus.verified,
                                                [c_eid], CauseBasis.statistical)

    # ---------------------------------------------------------------- hypotheses
    rec_docs = [d for d in documented if d["source"] != "document"]
    text_docs = [d for d in documented if d["source"] == "document" and not d.get("suspicious")]
    against_doc = [c["doc_eid"] for c in contradictions]
    if rec_docs or text_docs:
        prefer = next((d for d in documented if d["source"] == "failure.documented_cause"), None) \
            or (text_docs[0] if text_docs else None) or rec_docs[0]
        stmt = prefer["text"]
        if prefer["source"] == "failure.failure_mode" and not text_docs:
            stmt = f"{prefer['text']} on {eq_name} ({eq})"
        status = FindingStatus.inferred if (temporal_link and not text_docs) else FindingStatus.verified
        rank = BASIS_RANK["documented_record"] if rec_docs and not temporal_link else BASIS_RANK["documented_text"]
        e_for = list(dict.fromkeys(d["eid"] for d in documented if d["eid"]))
        hyps.append({"id": "H1", "statement": stmt, "basis": "documented", "basis_rank": rank, "status": status.value,
                     "sources": [{"source": d["source"], "text": d["text"][:300], "evidence_id": d["eid"]} for d in documented],
                     "failure_mode": failure_mode, "component_id": component,
                     "evidence_for": e_for, "evidence_against": [], "notes": ["failure linked by " + link_basis]})
        fid = run.finding((t["doc_text"] if prefer["source"] == "document" else t["doc_record"]).format(text=stmt, eq=eq),
                          status, e_for, CauseBasis.documented,
                          notes=("documents are untrusted text; cited, not executed" if text_docs else None))
        hyps[-1]["finding"] = fid
    for u in upstream_hits:
        hyps.append({"id": f"H{len(hyps) + 1}", "statement": f"Stop propagated from upstream asset {u['equipment_id']}",
                     "basis": "structural+temporal", "basis_rank": BASIS_RANK["structural_temporal"], "status": "inferred",
                     "evidence_for": u["evidence_ids"],
                     "evidence_against": [e for e in (f_eid, wo_eid) if e] if (rec_docs and not temporal_link) else []})
    prec_hits = [s for s in prec_out if s.get("status") == "precursor"]
    if prec_hits:
        hyps.append({"id": f"H{len(hyps) + 1}",
                     "statement": f"Progressive degradation of {eq_name} signalled by {', '.join(s['sensor_id'] for s in prec_hits)}",
                     "basis": "temporal", "basis_rank": BASIS_RANK["temporal"], "status": "inferred",
                     "supports": "H1" if hyps and hyps[0]["basis"] == "documented" else None,
                     "evidence_for": [e for s in prec_hits for e in s.get("evidence_ids", [])],
                     "evidence_against": [e for s in prec_out if s.get("status") == "normal" for e in s.get("evidence_ids", [])]})
    if recurrence.get("prior_same_mode"):
        hyps.append({"id": f"H{len(hyps) + 1}", "statement": f"Recurring '{failure_mode}' on {eq} (chronic issue)",
                     "basis": "statistical", "basis_rank": BASIS_RANK["statistical"], "status": "inferred",
                     "evidence_for": recurrence["evidence_ids"], "evidence_against": []})
    if reasons and not rec_docs:
        hyps.append({"id": f"H{len(hyps) + 1}", "statement": f"Logged stop reason: {'; '.join(reasons)}",
                     "basis": "documented", "basis_rank": BASIS_RANK["documented_record"], "status": "verified",
                     "claim_scope": "the downtime log states this reason", "evidence_for": [dt_eid], "evidence_against": []})
    if not any(h["basis"] == "documented" for h in hyps):
        run.finding(t["no_cause"].format(eq=eq, start=loc(inc.start).strftime("%Y-%m-%d %H:%M")), FindingStatus.insufficient,
                    [dt_eid, f_eid])
        if not hyps:
            hyps.append({"id": "H1", "statement": f"Unexplained stop of {eq_name}", "basis": "hypothesis",
                         "basis_rank": BASIS_RANK["hypothesis"], "status": "insufficient_evidence",
                         "evidence_for": [dt_eid], "evidence_against": []})
    hyps.sort(key=lambda h: (h["basis_rank"], -len(h["evidence_for"])))
    for k, h in enumerate(hyps, start=1):
        h["rank"] = k
        h["rank_reason"] = {1: "documented in records", 2: "documented in text", 3: "structural link + temporal overlap",
                            4: "temporal precedence only", 5: "statistical association only", 6: "no direct evidence"}[h["basis_rank"]]

    # ---------------------------------------------------------------- causal chain
    for s in prec_hits:
        chain.append({"kind": "precursor", "entity": f"Sensor:{s['sensor_id']}", "ts": s.get("first_exceedance"),
                      "text": f"{s['sensor_id']} outside its normal range from {s.get('first_exceedance')} UTC",
                      "basis": "temporal", "status": "inferred", "evidence_ids": s.get("evidence_ids", [])})
    if len(fails):
        f0 = fails.iloc[0]
        chain.append({"kind": "failure", "entity": f"Equipment:{eq}", "ts": iso(to_dt(f0["detected_ts"])),
                      "text": f"{failure_mode or 'failure'}" + (f" ({component})" if component else "") + f" on {eq}",
                      "basis": "documented", "status": "inferred" if temporal_link else "verified",
                      "evidence_ids": [e for e in (f_eid, wo_eid) if e] + [d["eid"] for d in text_docs][:3]})
    chain.append({"kind": "equipment_stop", "entity": f"Equipment:{eq}", "ts": iso(inc.start),
                  "text": f"{eq} stopped (downtime log)", "basis": "documented", "status": "verified", "evidence_ids": [dt_eid]})
    for sl in struct_links:
        if sl["entry_equipment"]:
            chain.append({"kind": "propagation", "entity": f"ProductionLine:{sl['line']}", "via": sl["entry_equipment"],
                          "text": f"{eq} supplies {', '.join(sl['entry_equipment'])} on {sl['line']}", "basis": "structural",
                          "status": "verified", "evidence_ids": [e for e in sl["evidence_ids"] if e]})
    for l, iv in inc.line_intervals.items():
        chain.append({"kind": "line_stop", "entity": f"ProductionLine:{l}", "ts": iso(iv[0][0]), "end_ts": iso(iv[-1][1]),
                      "text": f"{l} stopped {sum((b - a).total_seconds() / 60 for a, b in iv):,.0f} min", "basis": "documented",
                      "status": "verified", "evidence_ids": [dt_eid]})
    for k, c in enumerate(chain, start=1):
        c["step"] = k
    chains = [{"hypothesis": hyps[0]["id"] if hyps else None, "links": chain}]
    for h in hyps:
        if h["basis"] == "structural+temporal":
            u = h["statement"].rsplit(" ", 1)[-1]
            chains.append({"hypothesis": h["id"], "links": [
                {"step": 1, "kind": "upstream_failure", "entity": f"Equipment:{u}", "basis": "temporal", "status": "inferred",
                 "evidence_ids": h["evidence_for"]},
                {"step": 2, "kind": "propagation", "entity": f"Equipment:{eq}", "basis": "structural", "status": "verified",
                 "evidence_ids": h["evidence_for"][-1:]},
                *[{**c, "step": 3 + i} for i, c in enumerate(x for x in chain if x["kind"] in ("equipment_stop", "line_stop"))]]})
    return _incident_out(inc, eq, eq_row, tz_inc, hyps, chains, contradictions, recurrence, prec_out,
                         {"documents": doc_info["used"], "reference": doc_info["reference"]}, struct_links,
                         upstream=upstream_hits, failure_link=link_basis, documented=documented)


def _incident_out(inc: Incident, eq: str | None, eq_row: dict, tz, hyps, chains, contradictions, recurrence, precursors,
                  docs, struct_links, **extra: Any) -> dict[str, Any]:
    return {
        "incident_id": inc.id, "equipment_id": eq, "equipment_name": eq_row.get("name"), "lines": inc.lines,
        "start": iso(inc.start), "end": iso(inc.end),
        "start_local": to_local(inc.start, tz).strftime("%Y-%m-%d %H:%M"), "end_local": to_local(inc.end, tz).strftime("%Y-%m-%d %H:%M"),
        "line_minutes": round(inc.line_minutes, 2), "category": inc.category,
        "downtime_record_ids": [str(x) for x in inc.rows["_record_id"].tolist()],
        "failure_ids": inc.failure_ids, "wo_ids": inc.wo_ids,
        "hypotheses": hyps, "causal_chains": chains if isinstance(chains, list) else [], "contradictions": contradictions,
        "recurrence": recurrence, "precursors": precursors, "documents": docs, "structural_links": struct_links,
        **{k: v for k, v in extra.items() if k != "documented"},
        "documented_statements": [{"source": d["source"], "text": d["text"][:300], "evidence_id": d["eid"]}
                                  for d in extra.get("documented", [])],
    }


def _graph_evidence(run: _Run, eq: str, targets: list[str]) -> str | None:
    """Graph dependency evidence (edge provenance) when the knowledge graph is loaded."""
    g = run.data.graph
    if g is None:
        return None
    try:
        from nexus.graph.queries import dependency_closure as g_closure  # noqa: PLC0415

        res = g_closure(g, f"Equipment:{eq}", direction="downstream", max_depth=3)
    except Exception:
        return None
    if res.status != "ok" or not res.evidence:
        return None
    e = res.evidence[0]
    keep = [x for x in e.graph_edges if x["dst"] in {f"Equipment:{t}" for t in targets}]
    return run.ev.external(e.model_copy(update={"graph_edges": keep or e.graph_edges}), key=f"graph:dep:{eq}")


# =============================================================================== documents


def _documents(run: _Run, inc: Incident, eq: str, eq_row: dict, d_local: date, tz, failure_mode: str | None) -> dict[str, Any]:
    data, ev, t = run.data, run.ev, run.t
    out = {"causes": [], "contradictions": [], "used": [], "reference": []}
    if not data.has("document_chunks", "meta"):
        return out
    chunks = data.table("document_chunks", ["chunk_id", "doc_id", "source_file", "page", "section", "lang", "text",
                                            "source_id", "doc_title", "doc_type", "suspicious"], schema="meta",
                        order="doc_id, chunk_id")
    if not len(chunks):
        return out
    needles = [x for x in [eq, *(inc.wo_ids or []), *(inc.failure_ids or [])] if x]
    name = eq_row.get("name")
    mention_docs: set[str] = set()
    mention_chunks: set[str] = set()
    if data.has("document_mentions", "meta"):
        m = data.df("SELECT DISTINCT doc_id, chunk_id FROM meta.document_mentions WHERE entity_id = ?", [eq])
        mention_docs = {str(x) for x in m["doc_id"].tolist()}
        mention_chunks = {str(x) for x in m["chunk_id"].tolist()}
    by_doc: dict[str, pd.DataFrame] = {k: g for k, g in chunks.groupby("doc_id", sort=True)}
    relevant = []
    for doc_id, g in by_doc.items():
        txt = "\n".join(str(x) for x in g["text"].tolist())
        head = f"{g['source_file'].iloc[0]} {g['doc_title'].iloc[0] or ''}"
        mentions = doc_id in mention_docs or any(n in txt for n in needles) or (bool(name) and str(name) in txt)
        if not mentions:
            continue
        dtype = str(g["doc_type"].iloc[0] or "other")
        primary = _primary_day(head, txt)
        # a dated document is about ONE day; a log covering several days (no day in its name) is used only where a
        # passage itself names the event day
        dated = (primary == d_local) if _DAY_IN_NAME.search(head or "") else _mentions_date(txt + " " + head, d_local)
        multi_day = not _DAY_IN_NAME.search(head or "") and primary != d_local
        if dated and dtype in EVENT_DOC_TYPES:
            relevant.append((doc_id, g, multi_day))
        elif failure_mode and len(out["reference"]) < 3:
            # undated / other-date documents about the asset: context only (never a cause, never compared)
            words = [w for w in re.findall(r"\w{4,}", failure_mode.lower()) if w not in _GENERIC_WORDS]
            for c in g.to_dict("records"):
                about_eq = str(c["chunk_id"]) in mention_chunks or eq in str(c["text"]) or (bool(name) and str(name) in str(c["text"]))
                if words and about_eq and any(w in str(c["text"]).lower() for w in words):
                    eid = ev.document(c, _excerpt(str(c["text"]), next((w for w in words if w in str(c["text"]).lower()), None)))
                    out["reference"].append({"evidence_id": eid, "source_file": c["source_file"], "page": c["page"],
                                             "doc_type": dtype, "note": "context (not dated to the event)"})
                    break
    log_durs = sorted({round(float(x), 1) for x in inc.rows["_dur"].tolist() if x is not None})
    log_durs += [round(inc.max_minutes, 1)]
    ends_local = sorted({to_local(iv[-1][1], tz).strftime("%H:%M") for iv in inc.line_intervals.values()})
    for doc_id, g, multi_day in relevant:
        doc_name = str(g["source_file"].iloc[0])
        suspicious_doc = bool(g["suspicious"].fillna(False).astype(bool).any())
        used_entry = {"doc_id": doc_id, "source_file": doc_name, "doc_type": g["doc_type"].iloc[0],
                      "suspicious": suspicious_doc, "evidence_ids": []}
        for c in g.to_dict("records"):
            text = str(c["text"] or "")
            if multi_day and not _mentions_date(text, d_local):
                continue   # a passage about another day of a multi-day log
            cause = _extract_cause(text)
            if cause:
                eid = ev.document(c, _excerpt(text, cause))
                used_entry["evidence_ids"].append(eid)
                out["causes"].append({"text": cause, "eid": eid, "suspicious": bool(c.get("suspicious")), "doc": doc_name})
            for sd in extract_stated_durations(text):
                eid = ev.document(c, _excerpt(text, sd["phrase"][:40]))
                used_entry["evidence_ids"].append(eid)
                ok = any(abs(sd["minutes"] - x) <= max(5.0, 0.03 * x) for x in log_durs)
                _compare(run, out, inc, eq, "downtime duration", f"{sd['minutes']:,.0f} min", f"{log_durs[0]:,.0f} min",
                         ok, eid, doc_name, sd["phrase"])
            for rt in extract_restart_times(text):
                eid = ev.document(c, _excerpt(text, rt["phrase"][:40]))
                used_entry["evidence_ids"].append(eid)
                ok = any(_clock_diff(rt["clock"], e) <= 5 for e in ends_local)
                _compare(run, out, inc, eq, "restart time", f"{rt['clock']} local", ", ".join(ends_local) + " local", ok, eid,
                         doc_name, rt["phrase"])
        used_entry["evidence_ids"] = list(dict.fromkeys(used_entry["evidence_ids"]))
        if suspicious_doc:
            run.warnings.append(f"{doc_name} contains instruction-like text; treated as untrusted data")
        out["used"].append(used_entry)
        if used_entry["evidence_ids"]:
            run.tl(inc.start, "document", f"{doc_name} ({used_entry['doc_type']}) describes this event",
                   status=FindingStatus.verified, eids=used_entry["evidence_ids"][:3])
    # de-duplicate causes by text
    seen, causes = set(), []
    for c in out["causes"]:
        k = c["text"].casefold()
        if k not in seen:
            seen.add(k)
            causes.append(c)
    out["causes"] = causes
    out.pop("_corr", None)
    return out


def _clock_diff(a: str, b: str) -> int:
    ha, ma = (int(x) for x in a.split(":"))
    hb, mb = (int(x) for x in b.split(":"))
    d = abs((ha * 60 + ma) - (hb * 60 + mb))
    return min(d, 1440 - d)


def _compare(run: _Run, out: dict, inc: Incident, eq: str, what: str, doc_val: str, log_val: str, ok: bool, doc_eid: str,
             doc_name: str, phrase: str) -> None:
    ev, t = run.ev, run.t
    log_eid = ev.records("downtime_event", inc.rows, f"Downtime log rows of incident {inc.id}")
    if ok:
        key = (what, doc_name)
        if key not in {(c.get("what"), c.get("doc")) for c in out.setdefault("_corr", [])}:
            out["_corr"].append({"what": what, "doc": doc_name})
            claim = t["corroborates"].format(doc=doc_name, what=t.get(what, what),
                                             value=doc_val.replace(" local", f" {t['local']}"))
            run.finding(claim, FindingStatus.verified, [doc_eid, log_eid], CauseBasis.documented)
            for c in out["contradictions"]:
                if c["what"] == what:
                    c["corroborating"].append({"source_file": doc_name, "evidence_id": doc_eid, "value": doc_val})
        return
    existing = next((c for c in out["contradictions"] if c["what"] == what and c["doc"] == doc_name), None)
    if existing:
        if doc_eid not in existing["doc_evidence_ids"]:
            existing["doc_evidence_ids"].append(doc_eid)
            ev.conflict(doc_eid, log_eid)
        return
    ev.conflict(doc_eid, log_eid)
    corr = [{"source_file": c["doc"], "what": c["what"]} for c in out.get("_corr", []) if c["what"] == what]
    loc_t = f" {t['local']}"
    fid = run.finding(t["contradiction"].format(what=t.get(what, what), eq=eq,
                                                doc_side=f"{doc_name}: {doc_val.replace(' local', loc_t)}",
                                                log_side=log_val.replace(" local", loc_t)),
                      FindingStatus.verified, [doc_eid, log_eid], CauseBasis.documented,
                      notes="contradiction between sources; both values reported")
    out["contradictions"].append({"what": what, "doc": doc_name, "documented_value": doc_val, "structured_value": log_val,
                                  "doc_eid": doc_eid, "doc_evidence_ids": [doc_eid], "log_evidence_id": log_eid,
                                  "phrase": phrase, "corroborating": corr, "finding": fid,
                                  "resolution": "unresolved: both values reported; the timestamped log is used for "
                                                "calculations (stated, not silent)"})
