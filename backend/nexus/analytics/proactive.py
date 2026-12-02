"""Proactive findings after ingestion — only discrepancies that are checked against the data.

No "interesting insights" and no guesses. Each finding is the output of a deterministic check and carries the
records / document pages that prove it:

1. document vs. log — every incident / maintenance document that names a machine and the day of one of its logged
   stops is compared with that stop by the regular root-cause analysis (same comparison logic as an investigation);
   only real contradictions (stated duration / restart time differ beyond tolerance) are reported.
2. unknown codes — stop records whose machine code matches no machine in the master data, with the downtime minutes
   they leave unattributed.
3. stock vs. late orders — products below their minimum stock that also have late customer orders.

Suggested follow-up questions are fixed templates that are known to produce verified answers.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any

_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December"]


def _mentions_day(text: str, ts: Any) -> bool:
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", str(ts or ""))
    if not m:
        return False
    y, mo, d = m.groups()
    month = _MONTHS[int(mo) - 1]
    forms = [f"{y}-{mo}-{d}", f"{d}.{mo}.{y}", f"{d}/{mo}/{y}", f"{int(d)}.{int(mo)}.{y}", f"{int(d)} {month} {y}",
             f"{month} {int(d)}, {y}", f"{int(d)} {month[:3]} {y}"]
    return any(f in text for f in forms)


def _doc_vs_log(con: Any, ctx: Any) -> list[dict[str, Any]]:
    from nexus.analytics.rca import root_cause_analysis  # noqa: PLC0415

    pairs = con.execute(
        "SELECT DISTINCT m.doc_id, m.source_file, m.entity_id FROM meta.document_mentions m "
        "JOIN meta.document_chunks c ON c.chunk_id = m.chunk_id "
        "WHERE m.entity_type = 'equipment' AND c.doc_type IN ('incident_report', 'maintenance_note', 'shift_log')").fetchall()
    texts: dict[str, str] = {}
    for doc_id, _f, _e in pairs:
        if doc_id not in texts:
            texts[doc_id] = " ".join(r[0] or "" for r in con.execute(
                "SELECT text FROM meta.document_chunks WHERE doc_id = ? ORDER BY ordinal", [doc_id]).fetchall())
    events: dict[str, tuple[str, str, str]] = {}
    for doc_id, _f, eq in pairs:
        rows = con.execute(
            "SELECT _record_id, start_ts FROM main.downtime_event WHERE equipment_id = ? AND NOT coalesce(_is_duplicate, false) "
            "AND category = 'unplanned' ORDER BY duration_min DESC NULLS LAST LIMIT 400", [eq]).fetchall()
        for rid, ts in rows:
            if _mentions_day(texts.get(doc_id, ""), ts):
                events.setdefault(f"{eq}|{str(ts)[:10]}", (rid, eq, str(ts)))
    out: list[dict[str, Any]] = []
    for _k, (rid, eq, ts) in list(events.items())[:6]:
        start = datetime.fromisoformat(ts[:19]) - timedelta(hours=12)
        res = root_cause_analysis(ctx, {"equipment": [eq], "start": start, "end": start + timedelta(days=2)})
        local = {f"E{i}": e for i, e in enumerate(res.evidence, start=1)}
        seen: set[tuple[str, str]] = set()
        for inc in (res.data or {}).get("incidents") or []:
            for c in inc.get("contradictions") or []:
                key = (str(c.get("what")), str(c.get("doc")))
                if key in seen:
                    continue
                seen.add(key)
                doc_ev = local.get(c.get("doc_eid"))
                log_ev = local.get(c.get("log_evidence_id"))
                out.append({
                    "kind": "doc_vs_log", "equipment": eq, "day": ts[:10], "what": c.get("what"), "doc": c.get("doc"),
                    "documented_value": c.get("documented_value"), "structured_value": c.get("structured_value"),
                    "quote": c.get("phrase"),
                    "doc_page": (doc_ev.locators[0].page if doc_ev and doc_ev.locators else None),
                    "doc_id": (doc_ev.locators[0].source_id if doc_ev and doc_ev.locators else None),
                    "record_ids": list(log_ev.record_ids[:5]) if log_ev else [rid],
                })
    return out


def discover(ctx: Any, overview: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """All verified cross-source findings of the current warehouse version."""
    findings: list[dict[str, Any]] = []
    con = ctx.connect()
    try:
        names = {r[0]: r[1] for r in con.execute("SELECT equipment_id, name FROM main.equipment").fetchall()}
        # 1. documents vs. logs (grouped per stop)
        groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for c in _doc_vs_log(con, ctx):
            groups.setdefault((c["equipment"], c["day"]), []).append(c)
        seen_c: set[tuple] = set()
        for (eq, day), cs in groups.items():
            key = tuple(sorted((c["what"], c["doc"], str(c["documented_value"]), str(c["structured_value"])) for c in cs))
            if key in seen_c:      # the same contradiction reached through two documents / days
                continue
            seen_c.add(key)
            name = names.get(eq) or eq
            findings.append({
                "id": f"F-doc-{eq}-{day}", "kind": "doc_vs_log", "severity": "high",
                "title": {"en": f"Report and log disagree about the {name} stop on {day}",
                          "az": f"{name} dayanması ({day}): hesabat və jurnal fərqli deyir"},
                "items": [{"what": c["what"], "doc": c["doc"], "doc_value": c["documented_value"],
                           "log_value": c["structured_value"], "quote": c["quote"]} for c in cs],
                "records": cs[0]["record_ids"], "doc": {"doc_id": cs[0]["doc_id"], "page": cs[0]["doc_page"], "file": cs[0]["doc"]},
                "question": {"en": f"Why did {name} stop on {day}?", "az": f"{name} {day} tarixində niyə dayandı?"},
            })
        # 2. unknown machine codes in stop records
        rows = con.execute(
            "SELECT equipment_id_raw, count(*), sum(duration_min), list(_record_id ORDER BY duration_min DESC NULLS LAST)[1:5] "
            "FROM main.downtime_event WHERE equipment_id IS NULL AND equipment_id_raw IS NOT NULL "
            "AND NOT coalesce(_is_duplicate, false) GROUP BY 1 ORDER BY 3 DESC NULLS LAST").fetchall()
        if rows:
            n = sum(r[1] for r in rows)
            mins = sum(float(r[2] or 0) for r in rows)
            findings.append({
                "id": "F-unknown-codes", "kind": "unknown_codes", "severity": "medium",
                "title": {"en": f"{len(rows)} machine codes in the stop log match no machine — {n} stops, {mins:,.0f} min unattributed",
                          "az": f"Dayanma jurnalında {len(rows)} avadanlıq kodu heç bir avadanlığa uyğun gəlmir — {n} dayanma, "
                                f"{format(round(mins), ',').replace(',', ' ')} dəq heç bir avadanlığa bağlanmayıb"},
                "items": [{"code": r[0], "stops": int(r[1]), "minutes": float(r[2] or 0)} for r in rows[:8]],
                "records": [x for r in rows[:3] for x in (r[3] or [])][:8],
                "action": "data_review",
            })
    finally:
        con.close()
    # 3. low stock that already shows up in late orders
    if overview:
        low = (overview.get("inventory_below_safety_stock") or {}).get("items") or []
        late = (overview.get("late_orders") or {}).get("items") or []
        for p in low:
            orders = [o for o in late if o.get("product_id") == p.get("product_id")]
            if not orders:
                continue
            name = p.get("product_name") or p.get("product_id")
            findings.append({
                "id": f"F-stock-{p.get('product_id')}", "kind": "stock_vs_orders", "severity": "high",
                "title": {"en": f"{name}: below minimum stock and {len(orders)} customer orders already late",
                          "az": f"{name}: ehtiyat minimumdan aşağıdır və {len(orders)} müştəri sifarişi artıq gecikib"},
                "items": [{"on_hand": p.get("on_hand_qty"), "minimum": p.get("safety_stock"), "late_orders": [o.get("order_id") for o in orders[:6]]}],
                "records": [x for x in [(p.get("locator") or {}).get("record_id"), *[(o.get("locator") or {}).get("record_id") for o in orders[:5]]] if x],
                "question": {"en": f"Why is {p.get('product_id')} stock below the minimum?", "az": f"{name} ehtiyatı niyə azalıb?"},
            })
    order = {"high": 0, "medium": 1, "low": 2}
    return sorted(findings, key=lambda f: order.get(f["severity"], 3))
