"""Assemble :class:`ReportDoc` objects from investigation answers, KPI results and data-quality tables.

Nothing here invents numbers: investigation reports restate a stored ``Answer`` (with its
evidence), KPI reports call the deterministic KPI engine, data-quality reports read
``meta.*`` tables of the pinned warehouse version.
"""
from __future__ import annotations

import json
from typing import Any

from .model import Block, ReportDoc, Section

DEFAULT_KPI_METRICS = ["oee", "availability", "performance", "quality_rate", "downtime", "unplanned_downtime",
                       "mtbf", "mttr", "defect_rate", "throughput", "order_fulfillment", "late_orders"]


# ------------------------------------------------------------------------------ warehouse info
def warehouse_info(con: Any) -> dict[str, Any]:
    """``{as_of, synthetic, synthetic_sources, built_at}`` from ``meta.*`` (tolerant of missing tables)."""
    info: dict[str, Any] = {"as_of": None, "synthetic": False, "synthetic_sources": [], "built_at": None}
    try:
        kv = dict(con.execute("SELECT key, value FROM meta.build_info").fetchall())
        info["as_of"] = kv.get("as_of")
        info["built_at"] = kv.get("built_at")
    except Exception:  # noqa: BLE001 - older / partial warehouses
        pass
    try:
        syn = [r[0] for r in con.execute("SELECT source_id FROM meta.sources WHERE synthetic ORDER BY 1").fetchall()]
        info["synthetic_sources"] = syn
        info["synthetic"] = bool(syn)
    except Exception:  # noqa: BLE001
        pass
    return info


def _ev_dicts(evidence: list[Any]) -> list[dict[str, Any]]:
    out = []
    for e in evidence or []:
        out.append(e.model_dump(mode="json") if hasattr(e, "model_dump") else dict(e))
    return out


# ------------------------------------------------------------------------------ investigation
def investigation_report(answer: dict[str, Any], *, answer_id: str | None = None, synthetic: bool = False,
                         as_of: str | None = None) -> ReportDoc:
    a = answer
    tw = a.get("time_window") or {}
    meta: list[tuple[str, Any]] = [
        ("question", a.get("question")),
        ("answer id", answer_id),
        ("mode", a.get("mode")),
        ("intent", a.get("intent")),
        ("time window", f"{tw.get('start')} → {tw.get('end')}" if tw else None),
        ("entities", ", ".join(a.get("entities") or []) or None),
        ("abstained", "yes — evidence insufficient" if a.get("abstained") else None),
    ]
    sections: list[Section] = []
    findings = a.get("findings") or []
    if findings:
        sections.append(Section(title="Findings", blocks=[
            Block(kind="callout", tone="info", text="Status legend: verified = directly supported by records or a "
                  "deterministic computation; inferred = hypothesis, statistical association or temporal precedence "
                  "(not proven causation); insufficient evidence = the data cannot support the claim."),
            Block(kind="findings", findings=findings)]))
    charts = a.get("charts") or []
    if charts:
        sections.append(Section(title="Charts", blocks=[Block(kind="chart", chart=c, title=c.get("title"))
                                                        for c in charts if isinstance(c, dict)]))
    tl = a.get("timeline") or []
    if tl:
        sections.append(Section(title="Timeline", blocks=[Block(
            kind="table", columns=["time (UTC)", "end", "kind", "event", "severity", "status", "entity", "evidence"],
            rows=[[t.get("ts"), t.get("end_ts"), t.get("kind"), t.get("label"), t.get("severity"), t.get("status"),
                   t.get("entity_id"), ", ".join(t.get("evidence_ids") or [])] for t in tl])]))
    chain = a.get("impact_chain") or []
    if chain:
        sections.append(Section(title="Business impact chain", blocks=[
            Block(kind="callout", tone="info", text="Realized = observed loss in the records; potential = exposure "
                  "that has not (yet) materialised. Magnitudes are never summed across both."),
            Block(kind="table", columns=["step", "stage", "entity", "quantity", "unit", "realized / potential", "status",
                                         "basis", "depends on", "missing inputs", "evidence"],
                  rows=[[s.get("id"), s.get("stage"), s.get("entity_id"), s.get("quantity"), s.get("unit"),
                         "realized" if s.get("realized", True) else "potential", s.get("status"), s.get("basis"),
                         ", ".join(s.get("depends_on") or []), ", ".join(s.get("missing_inputs") or []),
                         ", ".join(s.get("evidence_ids") or [])] for s in chain])]))
    recs = a.get("recommendations") or []
    if recs:
        cols = list(dict.fromkeys(k for r in recs if isinstance(r, dict) for k in r))[:8]
        sections.append(Section(title="Recommendations (advisory)", blocks=[
            Block(kind="callout", tone="warning", text="Advisory only: every recommendation requires review and "
                  "approval by a responsible engineer before action."),
            Block(kind="table", columns=cols, rows=[[r.get(c) for c in cols] for r in recs if isinstance(r, dict)])]))
    unc = a.get("uncertainty") or []
    if unc:
        sections.append(Section(title="Uncertainty and limitations", blocks=[Block(kind="bullets", items=list(map(str, unc)))]))
    ver = a.get("verification") or {}
    trace = a.get("trace") or []
    blocks = []
    if ver:
        blocks.append(Block(kind="kv", title="Verification", pairs=[(str(k), v) for k, v in ver.items()]))
    if trace:
        blocks.append(Block(kind="table", title="Investigation trace", columns=["step", "kind", "name", "status", "summary", "ms"],
                            rows=[[t.get("step"), t.get("kind"), t.get("name"), t.get("status"), t.get("output_summary"),
                                   t.get("elapsed_ms")] for t in trace]))
    if a.get("usage"):
        blocks.append(Block(kind="kv", title="LLM usage", pairs=[(str(k), v) for k, v in (a.get("usage") or {}).items()]))
    if blocks:
        sections.append(Section(title="Verification and trace", blocks=blocks))
    evidence = _ev_dicts(a.get("evidence") or [])
    formulas = [{"name": f"[{e.get('id')}] {e.get('title')}", "formula": e.get("formula"),
                 "assumptions": ((e.get("inputs") or {}).get("assumptions") or []),
                 "coverage": (e.get("inputs") or {}).get("coverage")}
                for e in evidence if e.get("formula")]
    return ReportDoc(kind="investigation", title="Investigation report", subtitle=a.get("question"),
                     warehouse_version=a.get("warehouse_version"), as_of=as_of, synthetic=synthetic, meta=meta,
                     summary_markdown=a.get("answer_markdown") or None, sections=sections, formulas=formulas,
                     evidence=evidence)


# ------------------------------------------------------------------------------ KPI
def kpi_report(ctx: Any, params: dict[str, Any] | None = None) -> ReportDoc:
    from nexus.analytics.kpi import KpiEngine, KpiParams, to_tool_result
    from nexus.core.tooling import EvidenceLedger

    p = dict(params or {})
    metrics = p.pop("metrics", None) or DEFAULT_KPI_METRICS
    if isinstance(metrics, str):
        metrics = [m.strip() for m in metrics.split(",") if m.strip()]
    metrics = list(dict.fromkeys(metrics))[:25]
    common = {k: v for k, v in p.items() if k in KpiParams.model_fields and k != "metric"}
    con = ctx.connect()
    try:
        info = warehouse_info(con)
        sem = getattr(ctx, "semantic", None)
        from nexus.semantic.layer import SemanticLayer

        engine = KpiEngine(con, layer=sem if isinstance(sem, SemanticLayer) else None,
                           as_of=getattr(ctx.settings, "as_of", None) or None, warehouse_version=ctx.version)
        ledger = EvidenceLedger()
        summary_rows, sections, formulas, evidence = [], [], [], []
        time_label = None
        for m in metrics:
            kp = KpiParams.model_validate({**common, "metric": m})
            res = engine.compute(kp)
            tr = to_tool_result(res, warehouse_version=ctx.version)
            ledger.absorb(tr)
            evidence.extend(tr.evidence)
            if res.time_range and not time_label:
                time_label = res.time_range.get("label")
            ev_ids = [e.id for e in tr.evidence]
            summary_rows.append([res.label, res.value, res.unit, res.status,
                                 res.undefined_reason or "; ".join(res.missing_inputs) or None, ", ".join(ev_ids)])
            if res.status == "ok":
                formulas.append({"name": res.label, "formula": res.formula, "assumptions": res.assumptions,
                                 "coverage": res.coverage})
                blocks = []
                if res.breakdown:
                    cols = list(dict.fromkeys(k for r in res.breakdown for k in r))
                    blocks.append(Block(kind="table", title=f"{res.label} breakdown", columns=cols,
                                        rows=[[r.get(c) for c in cols] for r in res.breakdown]))
                for c in tr.charts:
                    blocks.append(Block(kind="chart", chart=c, title=c.get("title")))
                if res.warnings:
                    blocks.append(Block(kind="callout", tone="warning", items=res.warnings, text="Warnings"))
                if blocks:
                    sections.append(Section(title=res.label, blocks=blocks))
    finally:
        con.close()
    filt = {k: v for k, v in common.items() if v not in (None, [], "")}
    head = Section(title="KPI summary", blocks=[Block(
        kind="table", columns=["metric", "value", "unit", "status", "note", "evidence"], rows=summary_rows,
        note="value is empty when the inputs are missing or the metric is undefined (never 0 by default)")])
    return ReportDoc(kind="kpi", title="KPI report", subtitle=time_label or "all available data",
                     warehouse_version=ctx.version, as_of=str(info.get("as_of") or "") or None,
                     synthetic=bool(info.get("synthetic")),
                     meta=[("filters", json.dumps(filt, default=str, ensure_ascii=False) if filt else "none"),
                           ("metrics", ", ".join(metrics))],
                     sections=[head, *sections], formulas=formulas, evidence=_ev_dicts(evidence))


# ------------------------------------------------------------------------------ data quality
def _rows(con: Any, sql: str, params: list[Any] | None = None) -> tuple[list[str], list[list[Any]]]:
    try:
        cur = con.execute(sql, params or [])
    except Exception:  # noqa: BLE001 - missing meta table in partial warehouses
        return [], []
    cols = [d[0] for d in cur.description]
    return cols, [list(r) for r in cur.fetchall()]


def data_quality_report(ctx: Any, params: dict[str, Any] | None = None) -> ReportDoc:
    p = params or {}
    source_id = p.get("source_id")
    con = ctx.connect()
    try:
        info = warehouse_info(con)
        kv = dict(_rows(con, "SELECT key, value FROM meta.build_info")[1] or [])
        where, args = ("WHERE source_id = ?", [source_id]) if source_id else ("", [])
        src_cols, src_rows = _rows(con, f"""
            SELECT s.source_id, s.file_name, s.kind, s.synthetic, s.rows, s.sheets,
                   round(sum(t.quality_score * t.rows) / nullif(sum(t.rows), 0), 1) AS quality_score
            FROM meta.sources s LEFT JOIN meta.source_tables t USING (source_id)
            {where.replace('source_id', 's.source_id')}
            GROUP BY ALL ORDER BY s.source_id""", args)
        t_cols, t_rows = _rows(con, f"""
            SELECT source_id, sheet, canonical_table, mapping_status, rows, completeness, validity, uniqueness,
                   consistency, quality_score FROM meta.source_tables {where} ORDER BY source_id, sheet""", args)
        it_cols, it_rows = _rows(con, f"""
            SELECT issue_type, severity, count(*) AS issues FROM meta.quality_issues {where}
            GROUP BY ALL ORDER BY issues DESC""", args)
        n_issues = sum(r[2] for r in it_rows)
        i_cols, i_rows = _rows(con, f"""
            SELECT source_id, sheet, "row", "column", issue_type, severity, detail FROM meta.quality_issues {where}
            ORDER BY CASE severity WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END,
                     source_id, sheet, "row" LIMIT 500""", args)
        a_cols, a_rows = _rows(con, """
            SELECT entity_type, alias, canonical_id, method, round(score, 3) AS score FROM meta.entity_aliases
            WHERE status = 'pending' ORDER BY entity_type, alias, score DESC LIMIT 500""")
        m_cols, m_rows = _rows(con, f"""
            SELECT source_id, sheet, source_column, canonical_table, canonical_column, method, round(score, 3) AS score,
                   status FROM meta.column_mappings {where}
            {'AND' if where else 'WHERE'} status NOT IN ('auto', 'confirmed') ORDER BY source_id, sheet LIMIT 500""", args)
    finally:
        con.close()
    sections = [Section(title="Sources", blocks=[
        Block(kind="table", columns=src_cols, rows=src_rows,
              note="quality_score = row-weighted mean of the per-table scores"),
        Block(kind="chart", title="Data-quality score by source", chart={
            "type": "bar", "title": "Data-quality score by source", "x": "source_id", "y": ["quality_score"],
            "unit": "score (0-100)",
            "data": [{"source_id": r[0], "quality_score": r[-1]} for r in src_rows if r[-1] is not None]})])]
    sections.append(Section(title="Tables", blocks=[Block(kind="table", columns=t_cols, rows=t_rows)]))
    sections.append(Section(title="Issues", blocks=[
        Block(kind="table", title="Issues by type and severity", columns=it_cols, rows=it_rows),
        Block(kind="table", title="Issue list", columns=i_cols, rows=i_rows,
              note=f"{n_issues} issue(s) in total; first {len(i_rows)} shown by severity")]))
    sections.append(Section(title="Human review queue", blocks=[
        Block(kind="table", title="Pending entity aliases (never auto-merged)", columns=a_cols, rows=a_rows),
        Block(kind="table", title="Column mappings needing review", columns=m_cols, rows=m_rows)]))
    formulas = [{"name": "Data-quality score", "formula": kv.get("quality_formula") or "", "assumptions": [
        "computed per source table at build time over mapped columns", "issues are listed in meta.quality_issues"]}]
    return ReportDoc(kind="data_quality", title="Data-quality report",
                     subtitle=f"source {source_id}" if source_id else "all registered sources",
                     warehouse_version=ctx.version, as_of=str(info.get("as_of") or "") or None,
                     synthetic=bool(info.get("synthetic")),
                     meta=[("built at", info.get("built_at")), ("issues", n_issues),
                           ("pending aliases", len(a_rows))],
                     sections=sections, formulas=formulas)
