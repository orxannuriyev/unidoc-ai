"""Render synthetic technical documents (PDF via PyMuPDF Story, Markdown shift logs).

Document *content* is produced by per-variant builder functions (see
``variants/*_docs.py``) from the simulation state, so numbers quoted in documents
are consistent with the structured data -- except where a scenario deliberately
injects a contradiction.  PDFs are deterministic: fixed metadata dates and
``no_new_id=True``.  Every page carries a "SYNTHETIC" footer with the page number.
"""
from __future__ import annotations

import html
from pathlib import Path
from typing import Any

import pymupdf

from .model import DocSpec

CSS = """
body { font-family: sans-serif; font-size: 10pt; line-height: 1.35; }
h1 { font-size: 16pt; margin-bottom: 4pt; }
h2 { font-size: 12.5pt; margin-top: 12pt; margin-bottom: 4pt; }
h3 { font-size: 11pt; margin-top: 8pt; }
table { border-collapse: collapse; margin-top: 4pt; margin-bottom: 6pt; }
th, td { border: 1px solid #555; padding: 3pt 5pt; font-size: 9pt; text-align: left; vertical-align: top; }
th { background-color: #e6e6e6; }
p.meta { font-size: 9pt; color: #333; }
p.small { font-size: 8.5pt; color: #444; }
"""


def esc(s: Any) -> str:
    return html.escape(str(s))


def table(headers: list[str], rows: list[list[Any]]) -> str:
    h = "".join(f"<th>{esc(x)}</th>" for x in headers)
    body = "".join("<tr>" + "".join(f"<td>{esc(c)}</td>" for c in r) + "</tr>" for r in rows)
    return f"<table><tr>{h}</tr>{body}</table>"


def render_pdf(path: Path, doc: DocSpec, sections: list[tuple[str, str]], meta_date: str, footer: str) -> int:
    """sections: [(heading, html_body)]; heading '' = no heading. Returns page count."""
    parts = [f"<h1>{esc(doc.title)}</h1>"]
    for heading, body in sections:
        if heading:
            parts.append(f"<h2>{esc(heading)}</h2>")
        parts.append(body)
    story = pymupdf.Story(html="".join(parts), user_css=CSS)
    tmp = path.with_suffix(".tmp.pdf")
    writer = pymupdf.DocumentWriter(str(tmp))
    mediabox = pymupdf.paper_rect("a4")
    where = mediabox + (56, 56, -56, -64)
    more = 1
    while more:
        dev = writer.begin_page(mediabox)
        more, _ = story.place(where)
        story.draw(dev)
        writer.end_page()
    writer.close()
    pdf = pymupdf.open(str(tmp))
    n = pdf.page_count
    for i, page in enumerate(pdf):
        page.insert_text((56, mediabox.height - 32), f"{footer} | {doc.file} | page {i + 1}/{n}", fontsize=7.5,
                         fontname="helv", color=(0.35, 0.35, 0.35))
    pdf.set_metadata({
        "title": doc.title, "author": "Synthetic dataset generator", "subject": "SYNTHETIC DOCUMENT",
        "keywords": "synthetic, fictional, test data", "creator": "NexusFactory data/generator",
        "producer": "PyMuPDF", "creationDate": meta_date, "modDate": meta_date,
    })
    pdf.save(str(path), garbage=3, deflate=True, no_new_id=True)
    pdf.close()
    tmp.unlink()
    return n


def render_md(path: Path, doc: DocSpec, sections: list[tuple[str, str]], banner: str) -> int:
    out = [f"# {doc.title}", "", f"> {banner}", ""]
    for heading, body in sections:
        if heading:
            out += [f"## {heading}", ""]
        out += [body.rstrip(), ""]
    path.write_text("\n".join(out), encoding="utf-8")
    return 1
