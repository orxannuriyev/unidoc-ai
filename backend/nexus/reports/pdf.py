"""PDF rendering of a :class:`~nexus.reports.model.ReportDoc` with pymupdf ``Story`` (HTML -> PDF).

Layout: title block (with a SYNTHETIC DATA badge when any source is synthetic), metadata table,
summary, sections (text, tables, findings, charts as PNG), formulas, and an evidence appendix
that resolves every evidence id to its original file / sheet / row / page. Every page gets a
footer with the warehouse version, the synthetic label and page numbers.

All text is HTML-escaped: answers and evidence may quote untrusted document content.
"""
from __future__ import annotations

import html
import io
import re
from typing import Any

from .charts import chart_png
from .model import Block, ReportDoc, fmt_cell, locator_text

PAGE_MARGIN = 42
MAX_TABLE_ROWS = 300

CSS = """
* { font-family: sans-serif; }
body { font-size: 9pt; color: #1d2330; line-height: 1.35; }
h1 { font-size: 17pt; margin: 0 0 2pt 0; color: #10192e; }
h2 { font-size: 12.5pt; margin: 14pt 0 5pt 0; color: #10192e; border-bottom: 1px solid #c9ced8; }
h3 { font-size: 10.5pt; margin: 9pt 0 3pt 0; color: #23304f; }
p { margin: 2pt 0 5pt 0; }
.sub { color: #5b6476; font-size: 10pt; margin-bottom: 6pt; }
.badge { color: #ffffff; background-color: #b3261e; font-weight: bold; font-size: 8pt; padding: 1pt 4pt; }
.muted { color: #6b7385; font-size: 8pt; }
table { border-collapse: collapse; width: 100%; margin: 3pt 0 7pt 0; }
th { background-color: #eef1f6; color: #23304f; font-size: 8pt; text-align: left; padding: 2pt 3pt;
     border: 1px solid #d5dae3; }
td { font-size: 8pt; padding: 2pt 3pt; border: 1px solid #e1e5ec; vertical-align: top; }
.kvp { margin: 0 0 1.5pt 0; }
.kvp .k { color: #5b6476; }
table.dense td, table.dense th { font-size: 7pt; padding: 1.5pt 2pt; }
.callout { background-color: #f4f6fa; border-left: 3px solid #2f6fde; padding: 4pt 6pt; margin: 4pt 0; }
.warning { background-color: #fff6e5; border-left: 3px solid #e0822f; }
.danger { background-color: #fdecea; border-left: 3px solid #b3261e; }
.verified { color: #1f7a4f; font-weight: bold; }
.inferred { color: #a35d00; font-weight: bold; }
.insufficient_evidence { color: #8a8f98; font-weight: bold; }
code { font-family: monospace; font-size: 7.5pt; color: #33415c; }
pre { font-family: monospace; font-size: 7pt; color: #33415c; background-color: #f6f7f9; padding: 3pt; }
.cite { color: #2f6fde; font-weight: bold; }
"""

_CITE = re.compile(r"\[(E\d+(?:\s*,\s*E\d+)*)\]")


_ZW = "\u200b"
_LONG_TOKEN = re.compile(r"\S{18,}")


def _breakable(s: str) -> str:
    """Allow line breaks inside long tokens (ids, file names, JSON paths) so tables fit the page."""
    return _LONG_TOKEN.sub(lambda m: re.sub(r"([_./\\])", r"\1" + _ZW, m.group(0)), s)


def _e(v: Any, brk: bool = False) -> str:
    t = fmt_cell(v) if not isinstance(v, str) else v
    return html.escape(_breakable(t) if brk else t, quote=False)


def _nb(v: Any) -> str:
    """Non-breaking label (keys of key/value tables)."""
    return html.escape(str(v), quote=False).replace(" ", "&nbsp;")


def _inline(text: str) -> str:
    """Escape then apply a safe subset of inline markdown (bold, italics, code, citations)."""
    t = html.escape(text, quote=False)
    t = re.sub(r"`([^`]+)`", r"<code>\1</code>", t)
    t = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", t)
    t = re.sub(r"(?<![*\w])\*([^*\n]+)\*(?!\w)", r"<i>\1</i>", t)
    t = _CITE.sub(lambda m: f'<span class="cite">[{m.group(1)}]</span>', t)
    return t


def markdown_to_html(md: str) -> str:
    """Minimal markdown: headings, bullet / numbered lists, tables (pipe), code fences, paragraphs."""
    out: list[str] = []
    lines = (md or "").replace("\r\n", "\n").split("\n")
    i, para, in_list = 0, [], None

    def flush_para() -> None:
        if para:
            out.append("<p>" + "<br/>".join(_inline(x) for x in para) + "</p>")
            para.clear()

    def close_list() -> None:
        nonlocal in_list
        if in_list:
            out.append(f"</{in_list}>")
            in_list = None

    while i < len(lines):
        ln = lines[i]
        s = ln.strip()
        if s.startswith("```"):
            flush_para(); close_list()
            j = i + 1
            code = []
            while j < len(lines) and not lines[j].strip().startswith("```"):
                code.append(lines[j]); j += 1
            out.append("<pre>" + html.escape("\n".join(code), quote=False) + "</pre>")
            i = j + 1
            continue
        if not s:
            flush_para(); close_list(); i += 1
            continue
        m = re.match(r"^(#{1,6})\s+(.*)$", s)
        if m:
            flush_para(); close_list()
            lvl = min(3, len(m.group(1)) + 1)
            out.append(f"<h{lvl}>{_inline(m.group(2))}</h{lvl}>")
            i += 1
            continue
        if s.startswith("|") and i + 1 < len(lines) and re.match(r"^\|?\s*:?-{2,}", lines[i + 1].strip()):
            flush_para(); close_list()
            head = [c.strip() for c in s.strip("|").split("|")]
            rows = []
            j = i + 2
            while j < len(lines) and lines[j].strip().startswith("|"):
                rows.append([c.strip() for c in lines[j].strip().strip("|").split("|")]); j += 1
            out.append("<table><tr>" + "".join(f"<th>{_inline(h)}</th>" for h in head) + "</tr>"
                       + "".join("<tr>" + "".join(f"<td>{_inline(c)}</td>" for c in r) + "</tr>" for r in rows)
                       + "</table>")
            i = j
            continue
        m = re.match(r"^([-*+]|\d+[.)])\s+(.*)$", s)
        if m:
            flush_para()
            tag = "ol" if m.group(1)[0].isdigit() else "ul"
            if in_list != tag:
                close_list(); out.append(f"<{tag}>"); in_list = tag
            out.append(f"<li>{_inline(m.group(2))}</li>")
            i += 1
            continue
        close_list()
        para.append(s)
        i += 1
    flush_para(); close_list()
    return "\n".join(out)


class _Html:
    def __init__(self) -> None:
        self.parts: list[str] = []
        self.images: dict[str, bytes] = {}

    def add(self, s: str) -> None:
        self.parts.append(s)

    def image(self, png: bytes, width: int = 500) -> None:
        name = f"img{len(self.images) + 1}.png"
        self.images[name] = png
        self.add(f'<p><img src="{name}" width="{width}"/></p>')

    def table(self, columns: list[str], rows: list[list[Any]], note: str | None = None) -> None:
        shown = rows[:MAX_TABLE_ROWS]
        cls = ' class="dense"' if len(columns) > 7 else ""
        h = [f"<table{cls}><tr>" + "".join(f"<th>{_e(str(c).replace('_', ' '))}</th>" for c in columns) + "</tr>"]
        for r in shown:
            h.append("<tr>" + "".join(f"<td>{_e(c, brk=True)}</td>" for c in r) + "</tr>")
        h.append("</table>")
        self.add("".join(h))
        extra = f"showing {len(shown)} of {len(rows)} rows" if len(rows) > len(shown) else None
        if note or extra:
            self.add(f'<p class="muted">{_e("; ".join(x for x in (note, extra) if x))}</p>')

    def kv(self, pairs: list[tuple[str, Any]]) -> None:
        """Key/value lines (paragraphs, not a table: Story tables collapse a short key column)."""
        for k, v in pairs:
            if v in (None, "", [], {}):
                continue
            self.add(f'<p class="kvp"><span class="k">{_nb(k)}:</span>&nbsp; {_e(v)}</p>')


def _block(h: _Html, b: Block) -> None:
    if b.title and b.kind != "chart":
        h.add(f"<h3>{_e(b.title)}</h3>")
    if b.kind == "text" and b.text:
        h.add(f"<p>{_e(b.text)}</p>")
    elif b.kind == "markdown" and b.text:
        h.add(markdown_to_html(b.text))
    elif b.kind == "callout" and (b.text or b.items):
        cls = {"warning": "callout warning", "danger": "callout danger"}.get(b.tone, "callout")
        body = _inline(b.text or "") + "".join(f"<br/>• {_inline(x)}" for x in b.items)
        h.add(f'<p class="{cls}">{body}</p>')
    elif b.kind == "bullets" and b.items:
        h.add("<ul>" + "".join(f"<li>{_inline(x)}</li>" for x in b.items) + "</ul>")
    elif b.kind == "kv":
        h.kv(b.pairs)
    elif b.kind == "table":
        if b.rows:
            h.table(b.columns, b.rows, b.note)
        else:
            h.add('<p class="muted">no rows</p>')
    elif b.kind == "findings":
        rows = []
        for f in b.findings:
            st = str(f.get("status") or "")
            rows.append(f'<tr><td>{_e(f.get("id") or "")}</td><td>{_inline(str(f.get("claim") or ""))}</td>'
                        f'<td class="{_e(st)}">{_e(st.replace("_", " "))}</td><td>{_e(f.get("basis") or "")}</td>'
                        f'<td>{_e(", ".join(f.get("evidence_ids") or []))}</td></tr>')
        h.add("<table><tr><th>id</th><th>claim</th><th>status</th><th>basis</th><th>evidence</th></tr>"
              + "".join(rows) + "</table>" if rows else '<p class="muted">no findings</p>')
    elif b.kind == "chart" and b.chart:
        spec = b.chart
        h.add(f"<h3>{_e(b.title or spec.get('title') or 'Chart')}</h3>")
        png = chart_png(spec)
        if png:
            h.image(png)
        else:
            data = [r for r in (spec.get("data") or []) if isinstance(r, dict)]
            cols = list(dict.fromkeys(k for r in data[:50] for k in r))[:10]
            if data and cols:
                h.table(cols, [[r.get(c) for c in cols] for r in data])
        ev = spec.get("evidence_ids") or []
        if ev:
            h.add(f'<p class="muted">evidence: {_e(", ".join(ev))}</p>')


def _evidence_appendix(h: _Html, evidence: list[dict[str, Any]]) -> None:
    h.add("<h2>Evidence appendix</h2>")
    h.add('<p class="muted">Each evidence id resolves to the original source file, sheet, row or page. '
          "Record ids are canonical <code>_record_id</code> values (row-level lineage).</p>")
    for ev in evidence:
        flags = ev.get("flags") or []
        h.add(f"<h3>[{_e(ev.get('id'))}] {_e(ev.get('title') or '')}</h3>")
        pairs: list[tuple[str, Any]] = [
            ("kind", ev.get("kind")), ("tool", ev.get("tool")), ("table", ev.get("table")),
            ("rows", ev.get("row_count")), ("warehouse version", ev.get("warehouse_version")),
            ("formula", ev.get("formula")), ("output", ev.get("output")),
            ("flags", ", ".join(flags) if flags else None),
            ("conflicts with", ", ".join(ev.get("conflicts_with") or []) or None),
        ]
        h.kv(pairs)
        if "untrusted_instructions" in flags:
            h.add('<p class="callout danger">This document excerpt contains instruction-like text. '
                  "It is shown as untrusted data only.</p>")
        if ev.get("excerpt"):
            h.add(f'<p class="callout">{_e(str(ev["excerpt"])[:1500])}</p>')
        if ev.get("sql"):
            h.add(f"<pre>{html.escape(str(ev['sql'])[:3000], quote=False)}</pre>")
        locs = ev.get("locators") or []
        if locs:
            h.table(["source", "record id"], [[locator_text(l), l.get("record_id") or ""] for l in locs[:40]],
                    note=f"{len(locs)} source locator(s)" + (" (first 40 shown)" if len(locs) > 40 else ""))
        elif ev.get("record_ids"):
            rids = ev["record_ids"]
            h.add(f'<p class="muted">records: {_e(", ".join(map(str, rids[:30])))}'
                  f'{" …" if len(rids) > 30 else ""}</p>')
        edges = ev.get("graph_edges") or []
        if edges:
            h.table(["src", "rel", "dst", "valid from", "valid to"],
                    [[e.get("src"), e.get("rel"), e.get("dst"), e.get("valid_from"), e.get("valid_to")]
                     for e in edges[:30]])


def build_html(doc: ReportDoc) -> _Html:
    h = _Html()
    badge = ' <span class="badge">SYNTHETIC DATA</span>' if doc.synthetic else ""
    h.add(f"<h1>{_e(doc.title)}{badge}</h1>")
    if doc.subtitle:
        h.add(f'<p class="sub">{_e(doc.subtitle)}</p>')
    meta = [("generated (UTC)", doc.generated_at), ("warehouse version", doc.warehouse_version),
            ("data as of", doc.as_of), *doc.meta]
    h.kv(meta)
    if doc.synthetic:
        h.add('<p class="callout warning">This report is computed from <b>synthetic</b> demonstration data. '
              "It does not describe a real plant.</p>")
    if doc.summary_markdown:
        h.add("<h2>Summary</h2>")
        h.add(markdown_to_html(doc.summary_markdown))
    for sec in doc.sections:
        if not sec.blocks:
            continue
        h.add(f"<h2>{_e(sec.title)}</h2>")
        for b in sec.blocks:
            _block(h, b)
    if doc.formulas:
        h.add("<h2>Formulas and assumptions</h2>")
        for f in doc.formulas:
            h.add(f"<h3>{_e(f.get('name'))}</h3>")
            h.add(f"<pre>{html.escape(str(f.get('formula') or ''), quote=False)}</pre>")
            if f.get("assumptions"):
                h.add("<ul>" + "".join(f"<li>{_e(a)}</li>" for a in f["assumptions"]) + "</ul>")
            if f.get("coverage"):
                h.add(f'<p class="muted">coverage: {_e(f["coverage"])}</p>')
    if doc.evidence:
        _evidence_appendix(h, doc.evidence)
    h.add(f'<p class="muted">{_e(doc.disclaimer)}</p>')
    return h


def render_pdf(doc: ReportDoc) -> bytes:
    import pymupdf

    h = build_html(doc)
    archive = pymupdf.Archive()
    for name, data in h.images.items():
        archive.add(data, name)
    story = pymupdf.Story(html="<body>" + "\n".join(h.parts) + "</body>", user_css=CSS, archive=archive)
    buf = io.BytesIO()
    writer = pymupdf.DocumentWriter(buf)
    mediabox = pymupdf.paper_rect("a4")
    where = mediabox + (PAGE_MARGIN, PAGE_MARGIN, -PAGE_MARGIN, -PAGE_MARGIN - 14)
    more, pages = 1, 0
    while more and pages < 400:
        dev = writer.begin_page(mediabox)
        more, _ = story.place(where)
        story.draw(dev)
        writer.end_page()
        pages += 1
    writer.close()
    # footer on every page (version, synthetic label, page x / n)
    pdf = pymupdf.open(stream=buf.getvalue(), filetype="pdf")
    n = pdf.page_count
    left = f"NexusFactory AI · {doc.kind} report · warehouse {doc.warehouse_version or '-'}"
    if doc.synthetic:
        left += " · SYNTHETIC DATA"
    for i, page in enumerate(pdf):
        y = page.rect.height - PAGE_MARGIN / 2
        page.insert_text((PAGE_MARGIN, y), left, fontsize=7, color=(0.42, 0.45, 0.52))
        label = f"page {i + 1} / {n}"
        page.insert_text((page.rect.width - PAGE_MARGIN - 50, y), label, fontsize=7, color=(0.42, 0.45, 0.52))
    pdf.set_metadata({"title": doc.title, "creator": "NexusFactory AI", "producer": "pymupdf",
                      "subject": f"{doc.kind} report", "keywords": "synthetic" if doc.synthetic else ""})
    out = pdf.tobytes(garbage=3, deflate=True)
    pdf.close()
    return out
