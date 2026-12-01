"""Neutral report model rendered by :mod:`nexus.reports.pdf` and :mod:`nexus.reports.excel`.

Builders (:mod:`nexus.reports.builder`) turn an investigation ``Answer``, KPI results or the
data-quality tables of a warehouse version into a :class:`ReportDoc`; the renderers never
compute anything themselves, so PDF and Excel always show the same numbers.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field


class Block(BaseModel):
    kind: Literal["text", "markdown", "table", "chart", "findings", "bullets", "callout", "kv"]
    title: str | None = None
    text: str | None = None
    columns: list[str] = Field(default_factory=list)
    rows: list[list[Any]] = Field(default_factory=list)
    chart: dict[str, Any] | None = None          # ChartSpec-like dict
    findings: list[dict[str, Any]] = Field(default_factory=list)
    items: list[str] = Field(default_factory=list)
    pairs: list[tuple[str, Any]] = Field(default_factory=list)
    tone: Literal["info", "warning", "danger", "neutral"] = "neutral"
    note: str | None = None                       # e.g. "first 200 of 1 234 rows"


class Section(BaseModel):
    title: str
    blocks: list[Block] = Field(default_factory=list)


class ReportDoc(BaseModel):
    kind: str
    title: str
    subtitle: str | None = None
    generated_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).replace(tzinfo=None)
                              .isoformat(timespec="seconds") + "Z")
    warehouse_version: str | None = None
    as_of: str | None = None
    synthetic: bool = False
    meta: list[tuple[str, Any]] = Field(default_factory=list)
    summary_markdown: str | None = None
    sections: list[Section] = Field(default_factory=list)
    formulas: list[dict[str, Any]] = Field(default_factory=list, description="[{name, formula, assumptions, coverage}]")
    evidence: list[dict[str, Any]] = Field(default_factory=list, description="EvidenceRef dicts (appendix)")
    disclaimer: str = ("Advisory output. Numbers come from deterministic SQL/analytics over the cited records; "
                       "recommendations require human review before any operational action.")


def fmt_cell(v: Any, max_chars: int = 400) -> str:
    """Human-readable cell text (used by the PDF and for Excel cells that are not numbers)."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, float):
        if v != v:  # NaN
            return ""
        if abs(v) >= 1000:
            return f"{v:,.1f}"
        return f"{v:.4g}" if abs(v) < 1 else f"{v:,.2f}".rstrip("0").rstrip(".")
    if isinstance(v, (list, tuple)):
        s = ", ".join(fmt_cell(x, max_chars) for x in v)
    elif isinstance(v, dict):
        s = "; ".join(f"{k}={fmt_cell(x, max_chars)}" for k, x in v.items())
    else:
        s = str(v)
    return s if len(s) <= max_chars else s[: max_chars - 1] + "…"


def locator_text(loc: dict[str, Any]) -> str:
    parts = [str(loc.get("source_file") or loc.get("source_id") or "?")]
    if loc.get("sheet") and loc.get("sheet") != "-":
        parts.append(f"sheet {loc['sheet']}")
    if loc.get("row") is not None:
        parts.append(f"row {loc['row']}")
    if loc.get("page") is not None:
        parts.append(f"page {loc['page']}")
    if loc.get("section"):
        parts.append(f"§ {loc['section']}")
    return ", ".join(parts)
