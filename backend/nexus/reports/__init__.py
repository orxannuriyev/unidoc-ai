"""Report generation: ReportDoc model, builders and PDF / Excel renderers."""
from __future__ import annotations

from typing import Literal

MEDIA_TYPES = {
    "pdf": "application/pdf",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}


def render_report(doc: "object", fmt: Literal["pdf", "xlsx"]) -> bytes:
    """Render a :class:`nexus.reports.model.ReportDoc` to PDF or XLSX bytes."""
    if fmt == "pdf":
        from .pdf import render_pdf

        return render_pdf(doc)  # type: ignore[arg-type]
    if fmt == "xlsx":
        from .excel import render_xlsx

        return render_xlsx(doc)  # type: ignore[arg-type]
    raise ValueError(f"unsupported report format {fmt!r}")
