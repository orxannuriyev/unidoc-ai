"""Static chart rendering for reports: ChartSpec dict -> PNG bytes.

matplotlib is used when importable (it is not a hard dependency); otherwise a small
pymupdf vector renderer draws bar / line charts and rasterises them. Unsupported or
empty specs return ``None`` and the caller shows the data as a table instead.
"""
from __future__ import annotations

import io
import math
from typing import Any

PALETTE = ["#2F6FDE", "#E0822F", "#2E9E6A", "#C2417A", "#7A5BD6", "#8A8F98", "#C9A227", "#1F9AA8"]


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) or math.isinf(f) else f


def chart_series(spec: dict[str, Any], max_points: int = 400) -> tuple[list[str], dict[str, list[float | None]]]:
    """Normalise a ChartSpec into (categories, {series name: values}).

    Long data with ``series`` columns (e.g. KPI by period *and* line) is pivoted so each
    series-key combination becomes one series of the first ``y`` field.
    """
    data = [r for r in (spec.get("data") or []) if isinstance(r, dict)][:5000]
    if not data:
        return [], {}
    x = spec.get("x") or next((k for k in data[0] if not isinstance(data[0][k], (int, float))), None)
    ys = [y for y in (spec.get("y") or []) if isinstance(y, str)]
    if not ys:
        ys = [k for k, v in data[0].items() if k != x and _num(v) is not None][:4]
    if not ys:
        return [], {}
    series_cols = [s for s in (spec.get("series") or []) if isinstance(s, str) and s != x]
    cats: list[str] = []
    out: dict[str, dict[str, float | None]] = {}
    for i, r in enumerate(data):
        c = str(r.get(x)) if x else str(i + 1)
        if c not in cats:
            cats.append(c)
        if series_cols:
            name = " / ".join(str(r.get(s)) for s in series_cols)
            out.setdefault(name, {})[c] = _num(r.get(ys[0]))
        else:
            for y in ys:
                out.setdefault(y, {})[c] = _num(r.get(y))
    cats = cats[:max_points]
    return cats, {k: [v.get(c) for c in cats] for k, v in list(out.items())[:8]}


def chart_png(spec: dict[str, Any], *, width_in: float = 6.8, height_in: float = 2.8) -> bytes | None:
    ctype = spec.get("type")
    if ctype in (None, "table", "gantt"):
        return None
    cats, series = chart_series(spec)
    if not cats or not series or all(v is None for vals in series.values() for v in vals):
        return None
    try:
        return _mpl_png(spec, cats, series, width_in, height_in)
    except ImportError:
        return _pymupdf_png(spec, cats, series, width_in, height_in)


# ------------------------------------------------------------------------------ matplotlib
def _mpl_png(spec: dict[str, Any], cats: list[str], series: dict[str, list[float | None]],
             w: float, h: float) -> bytes:
    import matplotlib

    matplotlib.use("Agg", force=False)
    import matplotlib.pyplot as plt

    ctype = spec.get("type")
    fig, ax = plt.subplots(figsize=(w, h), dpi=130)
    try:
        xs = list(range(len(cats)))
        n = len(series)
        if ctype in ("bar", "stacked_bar", "waterfall"):
            if ctype == "waterfall":
                vals = [v or 0.0 for v in next(iter(series.values()))]
                bottoms, run = [], 0.0
                for v in vals:
                    bottoms.append(run if v >= 0 else run + v)
                    run += v
                ax.bar(xs, [abs(v) for v in vals], bottom=bottoms,
                       color=[PALETTE[2] if v >= 0 else PALETTE[3] for v in vals])
            else:
                width = 0.8 / (1 if ctype == "stacked_bar" else n)
                bottom = [0.0] * len(cats)
                for i, (name, vals) in enumerate(series.items()):
                    v = [x or 0.0 for x in vals]
                    if ctype == "stacked_bar":
                        ax.bar(xs, v, width, bottom=bottom, label=name, color=PALETTE[i % len(PALETTE)])
                        bottom = [a + b for a, b in zip(bottom, v)]
                    else:
                        ax.bar([x - 0.4 + width * (i + 0.5) for x in xs], v, width, label=name,
                               color=PALETTE[i % len(PALETTE)])
        elif ctype == "scatter":
            for i, (name, vals) in enumerate(series.items()):
                pts = [(x, v) for x, v in zip(xs, vals) if v is not None]
                ax.scatter([p[0] for p in pts], [p[1] for p in pts], s=14, label=name, color=PALETTE[i % len(PALETTE)])
        else:  # line / area
            for i, (name, vals) in enumerate(series.items()):
                pts = [(x, v) for x, v in zip(xs, vals) if v is not None]
                col = PALETTE[i % len(PALETTE)]
                ax.plot([p[0] for p in pts], [p[1] for p in pts], label=name, color=col, linewidth=1.6,
                        marker="o" if len(pts) <= 40 else None, markersize=3)
                if ctype == "area":
                    ax.fill_between([p[0] for p in pts], [p[1] for p in pts], alpha=0.15, color=col)
        for a in spec.get("annotations") or []:
            if isinstance(a, dict) and a.get("kind") == "threshold" and _num(a.get("value")) is not None:
                ax.axhline(float(a["value"]), color="#B3261E", linestyle="--", linewidth=1)
        step = max(1, len(cats) // 12)
        ax.set_xticks(xs[::step])
        ax.set_xticklabels([c[:16] for c in cats[::step]], rotation=30 if len(cats) > 6 else 0, ha="right"
                           if len(cats) > 6 else "center", fontsize=7)
        ax.tick_params(axis="y", labelsize=7)
        if spec.get("unit"):
            ax.set_ylabel(str(spec["unit"]), fontsize=8)
        ax.spines[["top", "right"]].set_visible(False)
        ax.grid(axis="y", color="#E3E5E8", linewidth=0.6)
        ax.set_axisbelow(True)
        if n > 1 or ctype == "stacked_bar":
            ax.legend(fontsize=7, frameon=False, ncol=min(n, 4))
        fig.tight_layout()
        buf = io.BytesIO()
        fig.savefig(buf, format="png")
        return buf.getvalue()
    finally:
        plt.close(fig)


# ------------------------------------------------------------------------------ pymupdf fallback
def _hex(c: str) -> tuple[float, float, float]:
    c = c.lstrip("#")
    return tuple(int(c[i:i + 2], 16) / 255 for i in (0, 2, 4))  # type: ignore[return-value]


def _pymupdf_png(spec: dict[str, Any], cats: list[str], series: dict[str, list[float | None]],
                 w_in: float, h_in: float) -> bytes:
    import pymupdf

    W, H = w_in * 72, h_in * 72
    doc = pymupdf.open()
    page = doc.new_page(width=W, height=H)
    left, right, top, bottom = 44, W - 10, 12, H - 30
    vals = [v for vs in series.values() for v in vs if v is not None]
    lo, hi = min(0.0, min(vals)), max(0.0, max(vals))
    if hi == lo:
        hi = lo + 1
    sy = (bottom - top) / (hi - lo)

    def y(v: float) -> float:
        return bottom - (v - lo) * sy

    shape = page.new_shape()
    shape.draw_line((left, top), (left, bottom))
    shape.draw_line((left, y(0)), (right, y(0)))
    shape.finish(color=(0.55, 0.55, 0.55), width=0.6)
    shape.commit()
    for t in range(5):
        v = lo + (hi - lo) * t / 4
        page.insert_text((2, y(v) + 3), f"{v:.3g}", fontsize=6, color=(0.35, 0.35, 0.35))
    n = len(cats)
    slot = (right - left) / max(n, 1)
    bar_like = spec.get("type") in ("bar", "stacked_bar", "waterfall")
    for si, (name, vs) in enumerate(series.items()):
        col = _hex(PALETTE[si % len(PALETTE)])
        sh = page.new_shape()
        if bar_like:
            bw = slot * 0.8 / len(series)
            for i, v in enumerate(vs):
                if v is None:
                    continue
                x0 = left + i * slot + slot * 0.1 + si * bw
                sh.draw_rect(pymupdf.Rect(x0, min(y(v), y(0)), x0 + bw, max(y(v), y(0))))
            sh.finish(color=col, fill=col, width=0)
        else:
            pts = [(left + i * slot + slot / 2, y(v)) for i, v in enumerate(vs) if v is not None]
            for a, b in zip(pts, pts[1:]):
                sh.draw_line(a, b)
            sh.finish(color=col, width=1.4)
        sh.commit()
    step = max(1, n // 10)
    for i in range(0, n, step):
        page.insert_text((left + i * slot + 2, bottom + 10), cats[i][:12], fontsize=6, color=(0.3, 0.3, 0.3))
    if len(series) > 1:
        x = left
        for si, name in enumerate(series):
            page.draw_rect(pymupdf.Rect(x, H - 10, x + 6, H - 4), color=None, fill=_hex(PALETTE[si % len(PALETTE)]))
            page.insert_text((x + 8, H - 4), name[:20], fontsize=6)
            x += 90
    pix = page.get_pixmap(matrix=pymupdf.Matrix(2, 2))
    out = pix.tobytes("png")
    doc.close()
    return out
