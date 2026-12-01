"""Excel rendering of a :class:`~nexus.reports.model.ReportDoc` with xlsxwriter.

Sheets: ``Summary`` (metadata, synthetic label, summary text), ``Findings``, one sheet per
table block (``T1 …``), ``Charts`` (native Excel charts over the chart data), ``Formulas``,
``Evidence`` (one row per evidence item) and ``Locators`` (one row per original
file / sheet / row / page reference).

Security: every string is written with ``write_string`` so text starting with ``=``, ``+``,
``-`` or ``@`` is never interpreted as a formula (spreadsheet formula injection).
"""
from __future__ import annotations

import io
import math
import re
from typing import Any

from .charts import chart_series
from .model import ReportDoc, fmt_cell, locator_text

MAX_ROWS = 50_000
_SHEET_BAD = re.compile(r"[\[\]:*?/\\]")


def _sheet_name(base: str, taken: set[str]) -> str:
    name = _SHEET_BAD.sub(" ", base).strip().strip("'")[:31] or "Sheet"
    cand, i = name, 2
    while cand.lower() in taken:
        suffix = f" ({i})"
        cand = name[: 31 - len(suffix)] + suffix
        i += 1
    taken.add(cand.lower())
    return cand


def _md_plain(md: str) -> str:
    t = re.sub(r"```.*?```", "", md or "", flags=re.S)
    t = re.sub(r"[*`#]+", "", t)
    return t.strip()


class _Writer:
    def __init__(self, wb: Any):
        self.wb = wb
        self.taken: set[str] = set()
        self.f_title = wb.add_format({"bold": True, "font_size": 15, "font_color": "#10192E"})
        self.f_h = wb.add_format({"bold": True, "bg_color": "#EEF1F6", "font_color": "#23304F", "border": 1,
                                  "border_color": "#D5DAE3", "text_wrap": True, "valign": "top"})
        self.f_key = wb.add_format({"font_color": "#5B6476"})
        self.f_wrap = wb.add_format({"text_wrap": True, "valign": "top"})
        self.f_syn = wb.add_format({"bold": True, "font_color": "#FFFFFF", "bg_color": "#B3261E"})
        self.f_muted = wb.add_format({"font_color": "#6B7385", "italic": True})
        self.f_num = wb.add_format({"num_format": "#,##0.####"})
        self.status_fmt = {
            "verified": wb.add_format({"font_color": "#1F7A4F", "bold": True}),
            "inferred": wb.add_format({"font_color": "#A35D00", "bold": True}),
            "insufficient_evidence": wb.add_format({"font_color": "#8A8F98", "bold": True}),
        }

    def sheet(self, name: str) -> Any:
        return self.wb.add_worksheet(_sheet_name(name, self.taken))

    def cell(self, ws: Any, r: int, c: int, v: Any, fmt: Any = None) -> None:
        if v is None:
            ws.write_blank(r, c, None, fmt)
        elif isinstance(v, bool):
            ws.write_boolean(r, c, v, fmt)
        elif isinstance(v, (int, float)) and not (isinstance(v, float) and (math.isnan(v) or math.isinf(v))):
            ws.write_number(r, c, v, fmt or self.f_num)
        else:
            s = fmt_cell(v, max_chars=32_000) if not isinstance(v, str) else v[:32_000]
            ws.write_string(r, c, s, fmt)

    def table(self, ws: Any, top: int, columns: list[str], rows: list[list[Any]], widths: list[int] | None = None) -> int:
        for c, name in enumerate(columns):
            ws.write_string(top, c, str(name), self.f_h)
            ws.set_column(c, c, (widths[c] if widths and c < len(widths) else min(48, max(10, len(str(name)) + 4))))
        for r, row in enumerate(rows[:MAX_ROWS], start=top + 1):
            for c, v in enumerate(row):
                self.cell(ws, r, c, v)
        if columns:
            ws.autofilter(top, 0, top + max(1, min(len(rows), MAX_ROWS)), len(columns) - 1)
            ws.freeze_panes(top + 1, 0)
        return top + 1 + min(len(rows), MAX_ROWS)


def render_xlsx(doc: ReportDoc) -> bytes:
    import xlsxwriter

    buf = io.BytesIO()
    wb = xlsxwriter.Workbook(buf, {"in_memory": True, "strings_to_formulas": False, "strings_to_urls": False,
                                   "nan_inf_to_errors": True})
    w = _Writer(wb)
    wb.set_properties({"title": doc.title, "subject": f"{doc.kind} report", "author": "NexusFactory AI",
                       "keywords": "synthetic" if doc.synthetic else "", "comments": doc.disclaimer})

    # ---------------------------------------------------------------- summary
    ws = w.sheet("Summary")
    ws.set_column(0, 0, 26)
    ws.set_column(1, 1, 100)
    ws.write_string(0, 0, doc.title, w.f_title)
    r = 1
    if doc.subtitle:
        ws.write_string(r, 0, doc.subtitle, w.f_muted)
        r += 1
    if doc.synthetic:
        ws.write_string(r, 0, "SYNTHETIC DATA", w.f_syn)
        ws.write_string(r, 1, "Computed from synthetic demonstration data; it does not describe a real plant.", w.f_syn)
        r += 1
    r += 1
    for k, v in [("report kind", doc.kind), ("generated (UTC)", doc.generated_at),
                 ("warehouse version", doc.warehouse_version), ("data as of", doc.as_of), *doc.meta]:
        if v in (None, "", [], {}):
            continue
        ws.write_string(r, 0, str(k), w.f_key)
        w.cell(ws, r, 1, v, w.f_wrap)
        r += 1
    if doc.summary_markdown:
        r += 1
        ws.write_string(r, 0, "Summary", w.f_h)
        r += 1
        for para in _md_plain(doc.summary_markdown).split("\n"):
            if para.strip():
                ws.write_string(r, 1, para.strip(), w.f_wrap)
                r += 1
    r += 1
    ws.write_string(r, 0, "Disclaimer", w.f_key)
    ws.write_string(r, 1, doc.disclaimer, w.f_wrap)

    # ---------------------------------------------------------------- findings + blocks
    findings = [f for s in doc.sections for b in s.blocks if b.kind == "findings" for f in b.findings]
    if findings:
        ws = w.sheet("Findings")
        cols = ["id", "claim", "status", "basis", "evidence ids", "notes"]
        w.table(ws, 0, cols, [[f.get("id"), f.get("claim"), f.get("status"), f.get("basis"),
                               ", ".join(f.get("evidence_ids") or []), f.get("notes")] for f in findings],
                widths=[6, 80, 18, 14, 18, 50])
        for i, f in enumerate(findings, start=1):
            fmt = w.status_fmt.get(str(f.get("status")))
            if fmt is not None:
                ws.write_string(i, 2, str(f.get("status")), fmt)

    t_no = 0
    chart_blocks = []
    for sec in doc.sections:
        for b in sec.blocks:
            if b.kind == "table" and b.columns:
                t_no += 1
                ws = w.sheet(f"T{t_no} {b.title or sec.title}")
                ws.write_string(0, 0, f"{sec.title} — {b.title or ''}".strip(" —"), w.f_title)
                top = 1
                if b.note:
                    ws.write_string(1, 0, b.note, w.f_muted)
                    top = 2
                w.table(ws, top + 1, b.columns, b.rows)
            elif b.kind == "chart" and b.chart:
                chart_blocks.append((sec.title, b))
            elif b.kind in ("bullets", "callout") and (b.items or b.text):
                t_no += 1
                ws = w.sheet(f"T{t_no} {b.title or sec.title}")
                ws.set_column(0, 0, 120)
                rr = 0
                if b.text:
                    ws.write_string(rr, 0, _md_plain(b.text), w.f_wrap)
                    rr += 1
                for it in b.items:
                    ws.write_string(rr, 0, _md_plain(it), w.f_wrap)
                    rr += 1

    # ---------------------------------------------------------------- native charts
    if chart_blocks:
        ws = w.sheet("Charts")
        data_ws = w.sheet("Chart data")
        anchor_row, data_col = 0, 0
        for sec_title, b in chart_blocks:
            spec = b.chart or {}
            cats, series = chart_series(spec)
            title = b.title or spec.get("title") or sec_title
            if not cats or not series:
                continue
            data_ws.write_string(0, data_col, str(title)[:200], w.f_h)
            data_ws.write_string(1, data_col, str(spec.get("x") or "category"), w.f_h)
            for j, name in enumerate(series, start=1):
                data_ws.write_string(1, data_col + j, str(name), w.f_h)
            for i, c in enumerate(cats, start=2):
                data_ws.write_string(i, data_col, c)
                for j, vals in enumerate(series.values(), start=1):
                    w.cell(data_ws, i, data_col + j, vals[i - 2])
            ctype = spec.get("type")
            kind = {"bar": "column", "stacked_bar": "column", "waterfall": "column", "scatter": "scatter",
                    "area": "area"}.get(str(ctype), "line")
            chart = wb.add_chart({"type": kind, **({"subtype": "stacked"} if ctype == "stacked_bar" else {})})
            for j, name in enumerate(series, start=1):
                chart.add_series({
                    "name": str(name)[:60],
                    "categories": [data_ws.name, 2, data_col, 1 + len(cats), data_col],
                    "values": [data_ws.name, 2, data_col + j, 1 + len(cats), data_col + j],
                })
            chart.set_title({"name": str(title)[:80], "name_font": {"size": 11}})
            if spec.get("unit"):
                chart.set_y_axis({"name": str(spec["unit"])})
            chart.set_legend({"position": "bottom"} if len(series) > 1 else {"none": True})
            chart.set_size({"width": 760, "height": 300})
            ws.insert_chart(anchor_row, 0, chart)
            ev = spec.get("evidence_ids") or []
            if ev:
                ws.write_string(anchor_row + 15, 0, "evidence: " + ", ".join(ev), w.f_muted)
            anchor_row += 17
            data_col += len(series) + 2

    # ---------------------------------------------------------------- formulas
    if doc.formulas:
        ws = w.sheet("Formulas")
        w.table(ws, 0, ["name", "formula", "assumptions", "coverage"],
                [[f.get("name"), f.get("formula"), "\n".join(map(str, f.get("assumptions") or [])),
                  fmt_cell(f.get("coverage"), 32_000) if f.get("coverage") else None] for f in doc.formulas],
                widths=[22, 70, 70, 60])

    # ---------------------------------------------------------------- evidence + locators
    if doc.evidence:
        ws = w.sheet("Evidence")
        rows = []
        loc_rows = []
        for ev in doc.evidence:
            locs = ev.get("locators") or []
            rows.append([ev.get("id"), ev.get("kind"), ev.get("title"), ev.get("tool"), ev.get("table"),
                         ev.get("row_count"), ev.get("formula"), fmt_cell(ev.get("output"), 2000) if ev.get("output")
                         is not None else None, ev.get("sql"), ", ".join(ev.get("flags") or []) or None,
                         "; ".join(locator_text(l) for l in locs[:5]) + (" …" if len(locs) > 5 else ""),
                         ", ".join(map(str, (ev.get("record_ids") or [])[:50])), ev.get("excerpt"),
                         ev.get("warehouse_version")])
            for l in locs:
                loc_rows.append([ev.get("id"), l.get("source_id"), l.get("source_file"), l.get("sheet"), l.get("row"),
                                 l.get("page"), l.get("section"), l.get("record_id")])
        w.table(ws, 0, ["id", "kind", "title", "tool", "table", "rows", "formula", "output", "sql", "flags",
                        "sources", "record ids", "excerpt", "warehouse version"], rows,
                widths=[6, 11, 50, 16, 18, 8, 40, 20, 50, 18, 50, 40, 50, 10])
        if loc_rows:
            ws = w.sheet("Locators")
            w.table(ws, 0, ["evidence id", "source id", "source file", "sheet", "row", "page", "section", "record id"],
                    loc_rows, widths=[10, 24, 30, 16, 8, 8, 24, 40])
    wb.close()
    return buf.getvalue()
