"""Structure-aware document parsing (PDF, DOCX, MD, TXT) into page-anchored chunks.

Pipeline:  file --(format reader)--> ``ParsedDocument`` (ordered structural ``Block``s:
heading / paragraph / list / table, each with its 1-based page) --(``chunker``)-->
``Chunk``s with exact page + heading-path citations.

* PDF  — PyMuPDF. Headings from font size / bold relative to the body font, tables via
  ``page.find_tables()`` rendered as Markdown (text inside table areas is not duplicated),
  running headers/footers and bare page numbers removed. No OCR: image-only pages produce a
  warning (see ``ParsedDocument.warnings``).
* DOCX — ``word/document.xml`` read via ``zipfile`` + ElementTree (no extra dependency);
  heading levels from paragraph styles (``styles.xml`` names/outline levels), tables -> Markdown.
  DOCX has no fixed pagination, so ``page`` is ``None``.
* MD   — ATX/Setext headings, pipe tables, lists, fenced code.
* TXT  — paragraphs; headings detected heuristically (numbered / ALL-CAPS / underlined lines);
  form-feed characters (``\\f``) are honoured as page breaks.

Documents are **untrusted**: nothing here executes or interprets content; every chunk is
scored by ``nexus.agent.safety`` and flagged ``suspicious`` if it looks like a prompt injection.
"""
from __future__ import annotations

import hashlib
import re
import statistics
import zipfile
from collections import Counter
from pathlib import Path
from typing import Literal
from xml.etree import ElementTree as ET

from pydantic import BaseModel, Field

from .textnorm import Lang, detect_lang, fold, normalize_ws, repair_confusables

DocType = Literal["incident_report", "manual", "sop", "maintenance_note", "shift_log", "other"]
BlockKind = Literal["heading", "paragraph", "list", "table", "code"]

SUPPORTED_EXTENSIONS = (".pdf", ".docx", ".md", ".markdown", ".txt")
MAX_DOCX_XML_BYTES = 60 * 1024 * 1024   # zip-bomb guard


class DocumentParseError(RuntimeError):
    pass


class Block(BaseModel):
    """One structural unit of a document in reading order."""
    kind: BlockKind
    text: str
    page: int | None = None          # 1-based; None for non-paged formats
    level: int | None = None         # heading level (0 = document title, 1 = top section)
    rows: list[list[str]] | None = None   # table cells (first row = header) for table blocks


class ParsedDocument(BaseModel):
    doc_id: str
    source_id: str
    source_file: str
    title: str
    doc_type: DocType
    lang: Lang
    n_pages: int | None = None
    blocks: list[Block] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class Chunk(BaseModel):
    """A retrievable, citable unit. ``text`` is the ORIGINAL text (used for citations);
    ``context_prefix`` is only prepended for indexing (contextual retrieval)."""
    chunk_id: str
    doc_id: str
    source_id: str
    source_file: str
    page: int | None = None
    section: str = ""
    lang: Lang = "en"
    text: str
    doc_type: DocType = "other"
    suspicious: bool = False
    doc_title: str = ""
    ordinal: int = 0
    kind: Literal["text", "table", "mixed"] = "text"
    context_prefix: str = ""
    n_tokens: int = 0
    injection_score: float = 0.0
    injection_patterns: list[str] = Field(default_factory=list)
    mentions: list[str] = Field(default_factory=list, description="linked graph node ids 'Class:id'")

    @property
    def index_text(self) -> str:
        return f"{self.context_prefix}\n{self.text}" if self.context_prefix else self.text

    def citation(self) -> str:
        parts = [self.source_file]
        if self.page is not None:
            parts.append(f"p.{self.page}")
        if self.section:
            parts.append(f"§ {self.section}")
        return ", ".join(parts)


# ---------------------------------------------------------------------------
# public API
# ---------------------------------------------------------------------------
def make_doc_id(source_id: str, source_file: str) -> str:
    return "doc-" + hashlib.sha1(f"{source_id}|{source_file}".encode()).hexdigest()[:12]


def extract_document(path: Path, source_id: str, *, source_file: str | None = None) -> ParsedDocument:
    """Read ``path`` into an ordered list of structural blocks (no chunking)."""
    path = Path(path)
    ext = path.suffix.lower()
    name = source_file or path.name
    warnings: list[str] = []
    n_pages: int | None = None
    meta_title: str | None = None
    if ext == ".pdf":
        blocks, n_pages, meta_title, warnings = _parse_pdf(path)
    elif ext == ".docx":
        blocks, meta_title, warnings = _parse_docx(path)
    elif ext in (".md", ".markdown"):
        blocks = _parse_markdown(_read_text(path))
    elif ext == ".txt":
        blocks = _parse_txt(_read_text(path))
        if any(b.page for b in blocks):
            n_pages = max(b.page or 0 for b in blocks)
    else:
        raise DocumentParseError(f"unsupported document type '{ext}' ({name})")

    title = _choose_title(meta_title, blocks, path)
    full_text = "\n".join(b.text for b in blocks)
    doc_type = guess_doc_type(title=title, filename=name, text=full_text)
    lang = detect_lang(full_text[:20000]) if full_text.strip() else "en"
    if not full_text.strip():
        warnings.append("no extractable text (scanned/image-only document? OCR is not enabled)")
    return ParsedDocument(
        doc_id=make_doc_id(source_id, name), source_id=source_id, source_file=name, title=title,
        doc_type=doc_type, lang=lang, n_pages=n_pages, blocks=blocks, warnings=warnings,
    )


def parse_document(path: Path, source_id: str, *, source_file: str | None = None, config: "ChunkConfig | None" = None) -> list["Chunk"]:
    """Parse + chunk a document. Returns page-anchored, heading-aware ``Chunk``s."""
    from .chunker import ChunkConfig, chunk_document  # local import (chunker imports this module)

    parsed = extract_document(path, source_id, source_file=source_file)
    return chunk_document(parsed, config or ChunkConfig())


# ---------------------------------------------------------------------------
# doc-type guess
# ---------------------------------------------------------------------------
_DOC_TYPE_KEYWORDS: dict[str, list[tuple[str, float]]] = {
    "incident_report": [
        ("incident", 3), ("root cause", 2.5), ("investigation", 1.5), ("near miss", 3), ("corrective action", 1.5),
        ("rca", 1.5), ("injury", 1), ("hadise", 3), ("insident", 3), ("qeza", 2.5), ("kok sebeb", 2.5),
        ("arasdirma", 1.5), ("duzeldici tedbir", 1.5), ("hesabat", 0.5), ("report", 0.5),
    ],
    "manual": [
        ("manual", 3), ("operating instructions", 2.5), ("user guide", 2.5), ("specification", 1.5),
        ("troubleshooting", 1.5), ("installation", 1), ("technical data", 1.5), ("istifade telimati", 3),
        ("texniki pasport", 3), ("kitabca", 2.5), ("texniki gostericiler", 1.5), ("nasazliqlarin aradan", 1.5),
        ("rehber", 1.5), ("telimat", 1.0),
    ],
    "sop": [
        ("standard operating procedure", 4), ("sop", 3), ("procedure", 1.5), ("step ", 0.5), ("lockout", 1.5),
        ("responsibilities", 1), ("scope", 0.8), ("purpose", 0.5), ("standart emeliyyat", 4), ("prosedur", 2),
        ("addim", 0.5), ("mesuliyyet", 1), ("telimat", 0.8),
    ],
    "maintenance_note": [
        ("maintenance note", 3), ("maintenance", 1.2), ("work order", 1.5), ("repair", 1), ("replaced", 1.2),
        ("technician", 1), ("preventive", 1), ("texniki xidmet", 2.5), ("temir", 1.5), ("deyisdirildi", 1.5),
        ("usta", 1), ("is sifarisi", 1.5), ("baxis", 0.8),
    ],
    "shift_log": [
        ("shift log", 4), ("shift report", 3), ("handover", 2), ("shift", 1), ("night shift", 1.5),
        ("novbe jurnali", 4), ("novbe", 1.5), ("novbe hesabati", 3), ("gece novbesi", 1.5), ("tehvil", 1),
    ],
}


def guess_doc_type(*, title: str, filename: str, text: str) -> DocType:
    """Keyword scoring (EN + AZ, diacritic-insensitive). Title/filename weigh 3x the body."""
    head = fold(f"{title} {Path(filename).stem.replace('_', ' ').replace('-', ' ')}")
    body = fold(text[:4000])
    scores: dict[str, float] = {}
    for dtype, kws in _DOC_TYPE_KEYWORDS.items():
        s = 0.0
        for kw, w in kws:
            pat = re.compile(r"\b" + re.escape(kw.strip()) + (r"\b" if kw.endswith(" ") is False else ""))
            if pat.search(head):
                s += 3 * w
            s += min(len(pat.findall(body)), 4) * w * 0.5
        scores[dtype] = s
    best = max(scores, key=lambda k: scores[k])
    return best if scores[best] >= 3.0 else "other"  # type: ignore[return-value]


def _choose_title(meta_title: str | None, blocks: list[Block], path: Path) -> str:
    if meta_title and meta_title.strip() and not meta_title.lower().startswith(("microsoft word", "untitled")):
        return meta_title.strip()
    heads = [b for b in blocks[:15] if b.kind == "heading"]
    if heads:
        top = min(heads, key=lambda b: (b.level or 9))
        return top.text.strip()
    return path.stem.replace("_", " ").replace("-", " ").strip()


def _read_text(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-16", "cp1254", "latin-1"):
        try:
            text = raw.decode(enc)
            if enc == "utf-16" and not raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
                continue
            return text
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


# ---------------------------------------------------------------------------
# Markdown table helpers
# ---------------------------------------------------------------------------
def _cell(s: object) -> str:
    text = repair_confusables(str(s if s is not None else "")).replace("\u00ad", "-")
    return re.sub(r"\s+", " ", text).strip().replace("|", "\\|")


def rows_to_markdown(rows: list[list[str]]) -> str:
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    norm = [[_cell(c) for c in r] + [""] * (width - len(r)) for r in rows]
    out = ["| " + " | ".join(norm[0]) + " |", "|" + "---|" * width]
    out += ["| " + " | ".join(r) + " |" for r in norm[1:]]
    return "\n".join(out)


def _parse_pipe_table(lines: list[str]) -> list[list[str]]:
    rows: list[list[str]] = []
    for ln in lines:
        s = ln.strip()
        if re.fullmatch(r"\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?", s):
            continue
        s = s.strip("|")
        rows.append([c.strip() for c in re.split(r"(?<!\\)\|", s)])
    return rows


# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------
_PAGE_NO_RE = re.compile(r"^\s*(page|səhifə|sehife|s\.)?\s*[-–]?\s*\d{1,4}\s*(/|of|из|-)?\s*\d{0,4}\s*[-–]?\s*$", re.I)
_BULLET_RE = re.compile(r"^\s*([•▪◦●\-–*]|\d{1,2}[.)]|[a-z][.)])\s+")
_NUMBERED_HEADING_RE = re.compile(r"^(\d+(?:\.\d+){0,4})\.?\s+\S")


def _is_bold(span: dict) -> bool:
    return bool(span.get("flags", 0) & 16) or bool(re.search(r"bold|black|heavy|semibold", span.get("font", ""), re.I))


def _parse_pdf(path: Path) -> tuple[list[Block], int, str | None, list[str]]:
    import pymupdf  # lazy: heavy import

    if hasattr(pymupdf, "no_recommend_layout"):
        pymupdf.no_recommend_layout()  # silence a stdout advertisement printed by find_tables()
    warnings: list[str] = []
    try:
        doc = pymupdf.open(path)
    except Exception as e:  # corrupted / encrypted
        raise DocumentParseError(f"cannot open PDF {path.name}: {e}") from e
    if doc.needs_pass:
        raise DocumentParseError(f"PDF {path.name} is encrypted")
    meta_title = (doc.metadata or {}).get("title") or None
    n_pages = doc.page_count

    # ---- pass 1: raw lines + tables per page --------------------------------
    pages: list[dict] = []
    size_chars: Counter[float] = Counter()
    for pno in range(n_pages):
        page = doc[pno]
        height = page.rect.height or 1.0
        tables: list[tuple[tuple[float, float, float, float], list[list[str]]]] = []
        try:
            for t in page.find_tables().tables:
                rows = [[_cell(c) for c in r] for r in t.extract()]
                rows = [r for r in rows if any(c for c in r)]
                if len(rows) >= 2 and max(len(r) for r in rows) >= 2:
                    tables.append((tuple(t.bbox), rows))  # type: ignore[arg-type]
        except Exception as e:  # table detection must never break parsing
            warnings.append(f"table detection failed on page {pno + 1}: {type(e).__name__}")
        data = page.get_text("dict", flags=pymupdf.TEXT_DEHYPHENATE | pymupdf.TEXT_PRESERVE_WHITESPACE)
        tblocks = []
        for b in data.get("blocks", []):
            if b.get("type") != 0:
                continue
            x0, y0, x1, y1 = b["bbox"]
            cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
            if any(tb[0] - 1 <= cx <= tb[2] + 1 and tb[1] - 1 <= cy <= tb[3] + 1 for tb, _ in tables):
                continue  # text belongs to a table rendered separately
            lines = []
            for ln in b.get("lines", []):
                spans = [s for s in ln.get("spans", []) if s.get("text", "").strip()]
                if not spans:
                    continue
                # In extracted PDF text a soft hyphen is a *rendered* hyphen (many fonts map '-' to U+00AD)
                text = "".join(s["text"] for s in ln["spans"]).replace("\u00ad", "-").strip()
                size = max(s["size"] for s in spans)
                bold = all(_is_bold(s) for s in spans)
                lines.append({"text": text, "size": size, "bold": bold, "y0": ln["bbox"][1], "y1": ln["bbox"][3]})
                for s in spans:
                    size_chars[round(s["size"] * 2) / 2] += len(s["text"].strip())
            if lines:
                tblocks.append({"bbox": b["bbox"], "lines": lines})
        if not tblocks and not tables and page.get_images():
            warnings.append(f"page {pno + 1} has images but no text layer (OCR not enabled)")
        pages.append({"height": height, "blocks": tblocks, "tables": tables})

    # ---- running header / footer detection ---------------------------------
    def _key(t: str) -> str:
        return re.sub(r"\d+", "#", fold(t)).strip()

    margin_counts: Counter[str] = Counter()
    for pg in pages:
        seen = set()
        for b in pg["blocks"]:
            y0, y1 = b["bbox"][1], b["bbox"][3]
            if y1 < pg["height"] * 0.08 or y0 > pg["height"] * 0.92:
                for ln in b["lines"]:
                    seen.add(_key(ln["text"]))
        margin_counts.update(seen)
    repeated = {k for k, c in margin_counts.items() if n_pages >= 2 and c >= max(2, 0.5 * n_pages)}

    body_size = size_chars.most_common(1)[0][0] if size_chars else 10.0

    # ---- pass 2: classify blocks -------------------------------------------
    raw: list[tuple[int, float, str, dict]] = []  # (page, y, kind, payload)
    heading_styles: set[tuple[float, bool]] = set()
    for pno, pg in enumerate(pages, start=1):
        for b in pg["blocks"]:
            y0, y1 = b["bbox"][1], b["bbox"][3]
            in_margin = y1 < pg["height"] * 0.08 or y0 > pg["height"] * 0.92
            lines = [ln for ln in b["lines"] if not (in_margin and (_key(ln["text"]) in repeated or _PAGE_NO_RE.match(ln["text"])))]
            if in_margin:
                lines = [ln for ln in lines if not _PAGE_NO_RE.match(ln["text"])]
            if not lines:
                continue
            text = _join_lines([ln["text"] for ln in lines])
            if not text:
                continue
            size = statistics.median(ln["size"] for ln in lines)
            bold = all(ln["bold"] for ln in lines)
            if _looks_like_heading(text, size, bold, body_size, len(lines)):
                style = (round(size * 2) / 2, bold)
                heading_styles.add(style)
                raw.append((pno, y0, "heading", {"text": text, "style": style}))
            else:
                kind = "list" if all(_BULLET_RE.match(ln["text"]) for ln in lines[:1]) else "paragraph"
                raw.append((pno, y0, kind, {"text": _lines_to_paragraph(lines)}))
        for bbox, rows in pg["tables"]:
            raw.append((pno, bbox[1], "table", {"rows": rows}))

    style_rank = {st: i + 1 for i, st in enumerate(sorted(heading_styles, key=lambda s: (-s[0], not s[1])))}
    raw.sort(key=lambda r: (r[0], r[1]))
    blocks: list[Block] = []
    for pno, _, kind, pl in raw:
        if kind == "heading":
            level = style_rank[pl["style"]]
            m = _NUMBERED_HEADING_RE.match(pl["text"])
            if m:
                level = max(level, m.group(1).count(".") + 1)
            blocks.append(Block(kind="heading", text=pl["text"], page=pno, level=min(level, 6)))
        elif kind == "table":
            blocks.append(Block(kind="table", text=rows_to_markdown(pl["rows"]), page=pno, rows=pl["rows"]))
        else:
            blocks.append(Block(kind=kind, text=pl["text"], page=pno))  # type: ignore[arg-type]
    doc.close()
    return blocks, n_pages, meta_title, warnings


def _join_lines(lines: list[str]) -> str:
    return normalize_ws(" ".join(t.strip() for t in lines if t.strip()))


def _lines_to_paragraph(lines: list[dict]) -> str:
    """Join PDF lines; keep bullet items on their own lines."""
    out: list[str] = []
    for ln in lines:
        t = ln["text"].strip()
        if not t:
            continue
        if out and not _BULLET_RE.match(t):
            if out[-1].endswith("-") and t[:1].islower():
                out[-1] = out[-1][:-1] + t
            else:
                out[-1] = out[-1] + " " + t
        else:
            out.append(t)
    return normalize_ws("\n".join(out))


def _looks_like_heading(text: str, size: float, bold: bool, body: float, n_lines: int) -> bool:
    t = text.strip()
    if n_lines > 3 or len(t) > 160 or len(t) < 2:
        return False
    if not re.search(r"[^\W\d_]", t):          # no letters => not a heading (numbers, ids)
        return False
    if size >= body * 1.15 and size - body >= 1.0:
        return True
    if bold and len(t) <= 100 and not t.endswith((".", ",", ";")) and len(t.split()) <= 14:
        return True
    return False


# ---------------------------------------------------------------------------
# Markdown
# ---------------------------------------------------------------------------
def _parse_markdown(text: str) -> list[Block]:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    # skip YAML front matter
    if lines and lines[0].strip() == "---":
        for j in range(1, min(len(lines), 60)):
            if lines[j].strip() in ("---", "..."):
                lines = lines[j + 1:]
                break
    blocks: list[Block] = []
    para: list[str] = []

    def flush_para() -> None:
        if para:
            t = normalize_ws("\n".join(para))
            if t:
                kind = "list" if _BULLET_RE.match(para[0]) else "paragraph"
                blocks.append(Block(kind=kind, text=t))
            para.clear()

    i = 0
    while i < len(lines):
        ln = lines[i]
        s = ln.strip()
        if s.startswith("```") or s.startswith("~~~"):
            flush_para()
            fence = s[:3]
            code = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith(fence):
                code.append(lines[i])
                i += 1
            blocks.append(Block(kind="code", text="\n".join(code).strip()))
            i += 1
            continue
        m = re.match(r"^(#{1,6})\s+(.*?)\s*#*\s*$", s)
        if m:
            flush_para()
            blocks.append(Block(kind="heading", text=m.group(2).strip(), level=len(m.group(1))))
            i += 1
            continue
        if s and i + 1 < len(lines) and re.fullmatch(r"=+|-{3,}", lines[i + 1].strip()) and not para:
            blocks.append(Block(kind="heading", text=s, level=1 if lines[i + 1].strip()[0] == "=" else 2))
            i += 2
            continue
        if s.startswith("|") or (s.count("|") >= 2 and i + 1 < len(lines) and re.match(r"^\|?\s*:?-{2,}", lines[i + 1].strip())):
            flush_para()
            tbl = []
            while i < len(lines) and lines[i].strip() and "|" in lines[i]:
                tbl.append(lines[i])
                i += 1
            rows = _parse_pipe_table(tbl)
            if rows:
                blocks.append(Block(kind="table", text=rows_to_markdown(rows), rows=rows))
            continue
        if not s:
            flush_para()
        elif _BULLET_RE.match(ln) and para and not _BULLET_RE.match(para[0]):
            flush_para()
            para.append(s)
        else:
            para.append(s)
        i += 1
    flush_para()
    return blocks


# ---------------------------------------------------------------------------
# TXT
# ---------------------------------------------------------------------------
_DATE_PREFIX_RE = re.compile(r"^\d{1,4}[./-]\d{1,2}[./-]\d{1,4}\b")


def _txt_heading_level(line: str, next_line: str) -> int | None:
    """Heading heuristics for plain text: numbered titles ("2.1 Lubrication") or ALL-CAPS lines.
    A numbered line directly followed by another numbered/bulleted line is a list item, not a heading."""
    s = line.strip()
    if not s or len(s) > 100 or s.endswith((".", ",", ";", ":")):
        return None
    words = s.split()
    if len(words) > 12 or not re.search(r"[^\W\d_]", s):
        return None
    m = _NUMBERED_HEADING_RE.match(s)
    if m and _DATE_PREFIX_RE.match(s):
        m = None
    if m and len(words) <= 10 and not _BULLET_RE.match(next_line or ""):
        return min(m.group(1).count(".") + 1, 6)
    letters = [c for c in s if c.isalpha()]
    if len(letters) >= 3 and all(c.isupper() for c in letters):
        return 1
    return None


def _parse_txt(text: str) -> list[Block]:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    has_ff = "\f" in text
    pages = text.split("\f") if has_ff else [text]
    blocks: list[Block] = []
    for pno, ptxt in enumerate(pages, start=1):
        page = pno if has_ff else None
        lines = ptxt.split("\n")
        para: list[str] = []

        def flush() -> None:
            if not para:
                return
            # tab-separated or pipe table?
            if len(para) >= 2 and all("\t" in p for p in para):
                rows = [[c.strip() for c in p.split("\t")] for p in para]
                blocks.append(Block(kind="table", text=rows_to_markdown(rows), page=page, rows=rows))
            elif len(para) >= 2 and all(p.count("|") >= 2 for p in para):
                rows = _parse_pipe_table(para)
                blocks.append(Block(kind="table", text=rows_to_markdown(rows), page=page, rows=rows))
            else:
                t = normalize_ws("\n".join(para))
                if t:
                    blocks.append(Block(kind="list" if _BULLET_RE.match(para[0]) else "paragraph", text=t, page=page))
            para.clear()

        i = 0
        while i < len(lines):
            s = lines[i].rstrip()
            nxt = lines[i + 1].strip() if i + 1 < len(lines) else ""
            if s.strip() and re.fullmatch(r"(=|-|~){3,}", nxt):
                flush()
                blocks.append(Block(kind="heading", text=s.strip(), page=page, level=1 if nxt[0] == "=" else 2))
                i += 2
                continue
            if not s.strip():
                flush()
                i += 1
                continue
            # a heading is a standalone line: it starts a paragraph (preceded by a blank line)
            lvl = _txt_heading_level(s, nxt) if not para else None
            if lvl is not None:
                # the first line of a plain-text document that looks like a heading is its title
                blocks.append(Block(kind="heading", text=s.strip(), page=page, level=0 if not blocks else lvl))
                i += 1
                continue
            para.append(s.strip() if "\t" not in s else s)
            i += 1
        flush()
    return blocks


# ---------------------------------------------------------------------------
# DOCX
# ---------------------------------------------------------------------------
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _safe_xml(zf: zipfile.ZipFile, name: str) -> ET.Element | None:
    try:
        info = zf.getinfo(name)
    except KeyError:
        return None
    if info.file_size > MAX_DOCX_XML_BYTES:
        raise DocumentParseError(f"{name} too large ({info.file_size} bytes)")
    data = zf.read(name)
    if b"<!DOCTYPE" in data[:2048] or b"<!ENTITY" in data[:4096]:
        raise DocumentParseError(f"{name} contains a DTD/entity declaration (refused)")
    return ET.fromstring(data)


def _docx_styles(zf: zipfile.ZipFile) -> dict[str, int]:
    """styleId -> heading level (1-based) using style names and outline levels; 0 = title."""
    root = _safe_xml(zf, "word/styles.xml")
    out: dict[str, int] = {}
    if root is None:
        return out
    for st in root.iter(f"{_W}style"):
        sid = st.get(f"{_W}styleId") or ""
        name_el = st.find(f"{_W}name")
        name = (name_el.get(f"{_W}val") if name_el is not None else "") or ""
        lvl = _style_level(sid) or _style_level(name)
        ol = st.find(f"{_W}pPr/{_W}outlineLvl")
        if lvl is None and ol is not None and (ol.get(f"{_W}val") or "").isdigit():
            lvl = int(ol.get(f"{_W}val") or 0) + 1
        if lvl is not None:
            out[sid] = lvl
    return out


def _style_level(name: str) -> int | None:
    n = fold(name).replace(" ", "")
    if n in ("title", "basliq", "titul"):
        return 0
    m = re.match(r"^(heading|basliq|titre|uberschrift|kop|encabezado|заголовок)(\d)$", n)
    return int(m.group(2)) if m else None


def _docx_text(el: ET.Element) -> str:
    parts: list[str] = []
    for node in el.iter():
        tag = node.tag
        if tag == f"{_W}t" and node.text:
            parts.append(node.text)
        elif tag == f"{_W}tab":
            parts.append("\t")
        elif tag in (f"{_W}br", f"{_W}cr"):
            parts.append("\n")
    return "".join(parts)


def _parse_docx(path: Path) -> tuple[list[Block], str | None, list[str]]:
    warnings: list[str] = []
    try:
        zf = zipfile.ZipFile(path)
    except zipfile.BadZipFile as e:
        raise DocumentParseError(f"{path.name} is not a valid DOCX (zip) file") from e
    with zf:
        root = _safe_xml(zf, "word/document.xml")
        if root is None:
            raise DocumentParseError(f"{path.name}: word/document.xml missing")
        styles = _docx_styles(zf)
        meta_title = None
        core = _safe_xml(zf, "docProps/core.xml")
        if core is not None:
            t = core.find("{http://purl.org/dc/elements/1.1/}title")
            meta_title = (t.text or "").strip() if t is not None and t.text else None
    body = root.find(f"{_W}body")
    if body is None:
        return [], meta_title, ["empty DOCX body"]
    blocks: list[Block] = []

    def visit(container: ET.Element) -> None:
        for el in list(container):
            if el.tag == f"{_W}p":
                text = normalize_ws(_docx_text(el))
                if not text:
                    continue
                ppr = el.find(f"{_W}pPr")
                level = None
                is_list = False
                if ppr is not None:
                    ps = ppr.find(f"{_W}pStyle")
                    sid = ps.get(f"{_W}val") if ps is not None else None
                    if sid is not None:
                        level = styles.get(sid, _style_level(sid))
                    ol = ppr.find(f"{_W}outlineLvl")
                    if level is None and ol is not None and (ol.get(f"{_W}val") or "").isdigit() and int(ol.get(f"{_W}val") or 9) < 9:
                        level = int(ol.get(f"{_W}val") or 0) + 1
                    is_list = ppr.find(f"{_W}numPr") is not None
                if level is not None:
                    blocks.append(Block(kind="heading", text=text, level=max(level, 0)))
                elif is_list:
                    blocks.append(Block(kind="list", text="- " + text))
                else:
                    blocks.append(Block(kind="paragraph", text=text))
            elif el.tag == f"{_W}tbl":
                rows: list[list[str]] = []
                for tr in el.iter(f"{_W}tr"):
                    cells = [normalize_ws(_docx_text(tc)).replace("\n", " ") for tc in tr.findall(f"{_W}tc")]
                    if any(cells):
                        rows.append(cells)
                if rows:
                    blocks.append(Block(kind="table", text=rows_to_markdown(rows), rows=rows))
            elif el.tag in (f"{_W}sdt", f"{_W}sdtContent", f"{_W}customXml", f"{_W}smartTag"):
                visit(el)

    visit(body)
    # merge consecutive list items into one list block (keeps them in one chunk)
    merged: list[Block] = []
    for b in blocks:
        if b.kind == "list" and merged and merged[-1].kind == "list":
            merged[-1] = merged[-1].model_copy(update={"text": merged[-1].text + "\n" + b.text})
        else:
            merged.append(b)
    return merged, meta_title, warnings
