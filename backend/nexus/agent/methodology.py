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


def _az_col(sem: Any, table: str, col: str) -> str:
    try:
        from nexus.analytics.measures import _az_word

        return _az_word(sem, table, col)
    except Exception:  # noqa: BLE001
        return col


def build_filters(u: Any, methodology: list[dict[str, Any]], ctx: Any = None) -> list[dict[str, Any]]:
    """The filters the investigation applied, in plain language. ``editable`` / ``removable`` items can be changed
    on the answer and the question re-run (``AskRequest.overrides``)."""
    from datetime import datetime, timedelta

    from nexus.semantic.timeparse import display_label

    az = getattr(u, "language", "en") == "az"
    sem = getattr(ctx, "semantic", None)
    if sem is None:
        try:
            from nexus.semantic.layer import load_semantic_layer

            sem = load_semantic_layer()
        except Exception:  # noqa: BLE001
            sem = None
    out: list[dict[str, Any]] = []
    can_compare = bool(getattr(u, "measure", None) or getattr(u, "metrics", None))

    def span(w: dict[str, Any]) -> tuple[str, str]:
        s = str(w.get("local_start") or w.get("start") or "")[:19]
        e = str(w.get("local_end") or w.get("end") or "")[:19]
        try:
            ed = datetime.fromisoformat(e)
            last = (ed - timedelta(days=1)) if ed.time() == datetime.min.time() else ed
            return s[:10], last.date().isoformat()
        except ValueError:
            return s[:10], e[:10]

    tw = getattr(u, "time_window", None)
    if tw:
        a, b = span(tw)
        tz = tw.get("timezone")
        out.append({"kind": "period", "id": "period", "label": display_label(tw.get("label"), u.language) or f"{a} – {b}",
                    "detail": f"{a} – {b}" + (f" ({tz})" if tz and tz != "UTC" else ""), "start": a, "end": b,
                    "editable": True, "removable": False, "can_compare": can_compare})
    cmp = getattr(u, "compare", None)
    if cmp:
        a, b = span(cmp)
        out.append({"kind": "compare", "id": "compare",
                    "label": ("müqayisə: " if az else "vs ") + (display_label(cmp.get("label"), u.language) or f"{a} – {b}"),
                    "detail": f"{a} – {b}", "editable": False, "removable": True})
    names = {m.node_id: m.text for m in getattr(u, "entities", []) if getattr(m, "node_id", None)}
    cls_az = {"Site": "Zavod", "ProductionLine": "Xətt", "Equipment": "Avadanlıq", "Product": "Məhsul", "Customer": "Müştəri"}
    for nid in getattr(u, "resolved", []):
        cls, _, raw = nid.partition(":")
        kind = cls_az.get(cls, cls) if az else cls
        txt = names.get(nid)
        out.append({"kind": "entity", "id": nid, "label": f"{kind}: {raw}",
                    "detail": (f"sualda: “{txt}”" if az else f"in the question: “{txt}”") if txt and txt != raw else None,
                    "editable": False, "removable": True})
    for tid, tables in (getattr(u, "value_terms", None) or {}).items():
        term = next((g for g in getattr(sem, "glossary", []) if g.id == tid), None) if sem is not None else None
        words = ((term.az if az else term.en) or term.en or [tid]) if term is not None else [tid]
        detail = (term.description.get("az" if az else "en") if term is not None and term.description else None)
        if not detail and term is not None:
            parts = []
            for tg in term.maps_to:
                if tg.column and tg.op in ("=", "in"):
                    col = _az_col(sem, tg.table, tg.column) if az else tg.column.replace("_", " ")
                    vals = tg.value if isinstance(tg.value, list) else [tg.value]
                    parts.append(f"{col} = {', '.join(map(str, vals))}")
            detail = "; ".join(parts) or None
        defines_metric = term is not None and term.metric and term.metric in (getattr(u, "metrics", None) or [])
        out.append({"kind": "condition", "id": tid, "label": words[0], "detail": detail,
                    "sql": [p for ps in tables.values() for p in ps], "editable": False, "removable": not defines_metric})
    # data-quality rules applied by the calculation itself (not removable)
    quality = ["Təkrarlanan qeydlər çıxarılıb" if az else "Duplicate records excluded"] if methodology else []
    for m in methodology:
        for f in m.get("filters") or []:
            fl = str(f)
            if "ləğv" in fl or "cancelled" in fl.lower() or "doldurulub" in fl or " is set" in fl:
                quality.append(fl)
        cov = m.get("coverage") or {}
        if cov.get("missing_inputs"):
            quality.append(f"{cov['missing_inputs']} qeyd lazımi dəyər olmadığı üçün çıxarılıb" if az
                           else f"{cov['missing_inputs']} records without the needed values excluded")
    for q in dict.fromkeys(quality):
        out.append({"kind": "quality", "id": f"q:{q[:40]}", "label": q, "detail": None, "editable": False, "removable": False})
    return out
