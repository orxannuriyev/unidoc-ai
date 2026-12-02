"""How each number in an answer was obtained, from what the tools actually executed (never re-derived).

One entry per calculation: metric, formula, period, comparison period, filters, grouping, assumptions, source
coverage and the executed SQL. Dynamic measures report their own methodology (analytics/measures.py); governed
KPIs and record queries are described here from their tool results.
"""
from __future__ import annotations

import re
from typing import Any


def _label_az(metric: str | None, fallback: str) -> str:
    try:
        from nexus.semantic.layer import load_semantic_layer

        md = load_semantic_layer().metrics.get(metric or "")
        return (md.label.get("az") if md else None) or fallback
    except Exception:  # noqa: BLE001
        return fallback


def _where(sql: str | None) -> list[str]:
    """Top-level predicates of the WHERE clause (for display)."""
    if not sql:
        return []
    m = re.search(r"\bWHERE\b(.*?)(\bGROUP BY\b|\bORDER BY\b|\bLIMIT\b|$)", sql, re.I | re.S)
    if not m:
        return []
    body, depth, cur, out = m.group(1), 0, "", []
    i = 0
    while i < len(body):
        ch = body[i]
        depth += ch == "("
        depth -= ch == ")"
        if depth == 0 and body[i:i + 5].upper() == " AND ":
            out.append(cur.strip())
            cur = ""
            i += 5
            continue
        cur += ch
        i += 1
    if cur.strip():
        out.append(cur.strip())
    return [p for p in out if "_is_duplicate" not in p][:12]


def build(u: Any, collected: list[dict[str, Any]], outcomes: list[Any]) -> list[dict[str, Any]]:
    from nexus.semantic.timeparse import display_label

    lang = getattr(u, "language", "en")
    out = list(collected)
    for o in outcomes:
        res = o.result
        d = res.data if isinstance(res.data, dict) else {}
        if res.tool == "kpi_calculate" and res.status == "ok":
            tr = d.get("time_range") or {}
            cov = d.get("coverage") or {}
            label = _label_az(d.get("metric"), d.get("label") or "") if lang == "az" else (d.get("label") or d.get("metric"))
            out.append({
                "kind": "governed", "metric": label, "measure": d.get("metric"), "formula": d.get("formula"),
                "aggregation": "kpi", "unit": d.get("unit"),
                "period": {"label": display_label(tr.get("label"), lang), "start": tr.get("start"), "end": tr.get("end"),
                           "timezone": tr.get("timezone")} if tr else None,
                "comparison": None,
                "filters": [f"{k} = {', '.join(map(str, v))}" for k, v in (d.get("filters") or {}).items() if v],
                "grouping": list(d.get("group_by") or []) + ([d["time_grain"]] if d.get("time_grain") else []),
                "assumptions": list(d.get("assumptions") or [])[:8],
                "coverage": {"rows": sum((d.get("record_totals") or {}).values()) or None,
                             "tables": sorted((d.get("record_totals") or {}).keys()),
                             "data_extent": next((v.get("data_extent") for v in cov.values() if isinstance(v, dict) and v.get("data_extent")), None)
                             if isinstance(cov, dict) else None},
                "sql": list(d.get("sql") or [])[:3],
            })
        elif res.tool == "sql_query" and res.status == "ok" and d.get("sql"):
            tw = getattr(u, "time_window", None) or {}
            m = re.search(r"FROM\s+main\.(\w+)", d.get("sql") or "", re.I)
            out.append({
                "kind": "query", "metric": (o.step.purpose if o.step else None) or "records", "table": m.group(1) if m else None,
                "formula": None, "aggregation": "records",
                "period": {"label": display_label(tw.get("label"), lang), "start": tw.get("local_start") or tw.get("start"),
                           "end": tw.get("local_end") or tw.get("end"), "timezone": tw.get("timezone")} if tw else None,
                "comparison": None, "filters": _where(d.get("sql")), "grouping": [], "assumptions": [],
                "coverage": {"rows": d.get("row_count")}, "sql": [d.get("sql")],
            })
    # one entry per calculation
    seen: set[str] = set()
    uniq = []
    for m in out:
        k = f"{m.get('kind')}|{m.get('metric')}|{(m.get('period') or {}).get('label')}"
        if k not in seen:
            seen.add(k)
            uniq.append(m)
    return uniq[:6]
