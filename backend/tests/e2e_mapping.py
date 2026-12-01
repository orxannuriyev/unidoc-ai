"""Schema-mapping and alias-resolution accuracy of a built warehouse vs. a dataset's ground truth.

Inputs are the generator's ``conventions.json`` (per file/sheet: dataset + canonical column ->
source header) and ``entity_alias_truth.json``. Used by the end-to-end tests and by the
held-out measurement; nothing here is dataset-specific.
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import duckdb

from nexus.ingest.canonical import load_schema

#: generator dataset name -> canonical table
DATASET_TABLE = {"site": "site", "line": "line", "equipment": "equipment", "dependency": "equipment_dependency",
                 "component": "component", "sensor": "sensor", "production_run": "production_run",
                 "downtime": "downtime_event", "work_order": "maintenance_work_order",
                 "sensor_reading": "sensor_reading", "inspection": "quality_inspection",
                 "inventory": "inventory_snapshot", "sales_order": "sales_order", "customer": "customer",
                 "product": "product", "financial": "financial_parameter", "operator": "operator"}

#: generator column names that differ from canonical names: (dataset, column) -> "table.column" or column
COLUMN_ALIASES = {"start": "start_ts", "end": "end_ts", "created": "created_ts", "started": "started_ts",
                  "completed": "completed_ts", "inspected_date": "inspected_ts",
                  ("work_order", "failure_mode"): "failure.failure_mode",
                  ("work_order", "component_name"): "failure.component_id",
                  ("production_run", "material_lot"): "product_batch.material_lot",
                  ("production_run", "supplier"): "product_batch.supplier",
                  ("inspection", "defect_type"): "defect.defect_type"}


def _expected_column(dataset: str, table: str, col: str, schema: Any) -> str | None:
    """Canonical target of a generator column, or None when the model has no home for it."""
    tgt = COLUMN_ALIASES.get((dataset, col)) or COLUMN_ALIASES.get(col) or col  # type: ignore[call-overload]
    if "." in tgt:
        t, c = tgt.split(".", 1)
        return tgt if t in schema.tables and c in schema.tables[t].columns else None
    return tgt if tgt in schema.tables[table].columns else None


def mapping_accuracy(con: duckdb.DuckDBPyConnection, conventions: dict[str, Any]) -> dict[str, Any]:
    schema = load_schema()
    src = {r[0]: r[1] for r in con.execute("SELECT file_name, source_id FROM meta.sources").fetchall()}
    tables = {(r[0], r[1]): r[2] for r in con.execute(
        "SELECT source_id, sheet, canonical_table FROM meta.source_tables").fetchall()}
    cmap: dict[tuple[str, str], dict[str, tuple[str | None, str]]] = defaultdict(dict)
    for sid, sheet, scol, ctab, ccol, status in con.execute(
            "SELECT source_id, sheet, source_column, canonical_table, canonical_column, status FROM meta.column_mappings"
    ).fetchall():
        tgt = None
        if ccol and status in ("auto", "needs_review", "confirmed"):
            tgt = ccol
        prev = cmap[(sid, sheet)].get(scol)
        # derived projections are stored with their own canonical_table (e.g. failure.failure_mode)
        cmap[(sid, sheet)][scol] = (tgt, ctab) if tgt or prev is None else prev
    res: dict[str, Any] = {"tables": {"correct": 0, "total": 0, "wrong": []},
                           "columns": {"correct": 0, "total": 0, "wrong": [], "false_positive": []}}
    for f in conventions["files"]:
        exp_table = DATASET_TABLE.get(f["dataset"])
        sid = src.get(f["file"])
        if exp_table is None or sid is None:
            continue
        sheet_candidates = [k for k in tables if k[0] == sid]
        sheet = next((k[1] for k in sheet_candidates if f.get("sheet") and k[1] == f["sheet"]), None)
        if sheet is None:
            sheet = sheet_candidates[0][1] if len(sheet_candidates) == 1 else (f.get("sheet") or "-")
        got_table = tables.get((sid, sheet))
        res["tables"]["total"] += 1
        if got_table == exp_table:
            res["tables"]["correct"] += 1
        else:
            res["tables"]["wrong"].append(f"{f['file']}#{sheet}: expected {exp_table}, got {got_table}")
        got_cols = cmap.get((sid, sheet), {})
        for col, header in f["columns"].items():
            exp = _expected_column(f["dataset"], exp_table, col, schema)
            got, gt = got_cols.get(header, (None, None))
            got_full = None if got is None else (got if gt == exp_table else f"{gt}.{got}")
            if exp is None:
                if got_full is not None:
                    res["columns"]["false_positive"].append(f"{f['file']}#{sheet}:{header} -> {got_full} (no canonical home)")
                continue
            res["columns"]["total"] += 1
            if got_full == exp:
                res["columns"]["correct"] += 1
            else:
                res["columns"]["wrong"].append(f"{f['file']}#{sheet}:{header} expected {exp}, got {got_full}")
    for k in ("tables", "columns"):
        d = res[k]
        d["accuracy"] = round(d["correct"] / d["total"], 4) if d["total"] else None
    return res


def alias_accuracy(con: duckdb.DuckDBPyConnection, truth: list[dict[str, Any]]) -> dict[str, Any]:
    """Compare meta.entity_aliases (+ resolved reference columns) with entity_alias_truth.json.

    Outcomes per truth alias:
    * ``correct``  — expected ``auto`` and resolved to the right id, or expected
      ``pending_human_review`` and left pending (never auto-merged);
    * ``wrong``    — auto-resolved to a different id, or an ambiguous alias auto-merged globally;
    * ``pending_but_resolvable`` — expected auto, left for human review (safe, but a miss);
    * ``not_seen`` — the alias never reaches a mapped reference column.
    """
    schema = load_schema()
    rows = con.execute("SELECT entity_type, alias, canonical_id, method, status FROM meta.entity_aliases").fetchall()
    by: dict[tuple[str, str], list[tuple[Any, ...]]] = defaultdict(list)
    for r in rows:
        by[(r[0], str(r[1]).strip().lower())].append(r)
    # resolved occurrences in reference columns (<col>_raw -> <col>)
    occ: dict[tuple[str, str], Counter] = defaultdict(Counter)
    for t in schema.tables.values():
        for c in t.reference_columns():
            if not c.ref_table or c.ref_table not in ("equipment", "line", "site"):
                continue
            try:
                for raw, rid, n in con.execute(
                        f'SELECT "{c.name}_raw", "{c.name}", count(*) FROM main.{t.name} GROUP BY 1, 2').fetchall():
                    if raw is not None:
                        occ[(c.ref_table, str(raw).strip().lower())][rid] += n
            except duckdb.Error:
                continue
    out = Counter()
    details: list[str] = []
    for a in truth:
        k = (a["entity_type"], a["alias"].strip().lower())
        recs = by.get(k, [])
        statuses = {r[4] for r in recs}
        global_auto = {r[2] for r in recs if r[4] in ("auto", "confirmed") and "context" not in str(r[3])}
        any_auto = {r[2] for r in recs if r[4] in ("auto", "confirmed")}
        o = occ.get(k, Counter())
        seen = bool(recs) or bool(o)
        if a["expected_status"] == "pending_human_review":
            if a.get("ambiguous"):
                ok = not global_auto  # context-based resolution of single rows is allowed
                ctx_ok = all(i in a["candidate_ids"] for i in any_auto)
                out["correct" if ok and ctx_ok else "wrong"] += 1
                if not (ok and ctx_ok):
                    details.append(f"AMBIGUOUS auto-merged: {a['alias']} -> {sorted(map(str, any_auto))}")
            elif not seen:
                out["not_seen"] += 1
            elif any_auto - {a["canonical_id"]}:
                out["wrong"] += 1
                details.append(f"WRONG {a['alias']}: expected {a['canonical_id']} (pending), got {sorted(map(str, any_auto))}")
            else:
                out["correct"] += 1   # pending (or correctly resolved) - never wrongly merged
            continue
        exp = a["canonical_id"]
        # a value passed through unchanged (no master data to resolve against) is not a resolution
        resolved = any_auto | {i for i in o if i is not None and str(i).strip().lower() != k[1]}
        if not seen:
            out["not_seen"] += 1
            details.append(f"NOT SEEN {a['entity_type']} {a['alias']} ({[s['source'] for s in a['sources']]})")
        elif resolved and resolved - {exp}:
            out["wrong"] += 1
            details.append(f"WRONG {a['alias']}: expected {exp}, got {sorted(map(str, resolved))}")
        elif exp in resolved:
            out["correct"] += 1
        elif "pending" in statuses or None in o or o:
            out["pending_but_resolvable"] += 1
            details.append(f"PENDING {a['alias']} (expected {exp})")
        else:
            out["other"] += 1
            details.append(f"OTHER {a['alias']} expected {exp}: {recs[:2]} {dict(o)}")
    seen_n = sum(v for k, v in out.items() if k != "not_seen")
    return {"counts": dict(out), "total": len(truth),
            "accuracy_seen": round(out["correct"] / seen_n, 4) if seen_n else None,
            "wrong_auto_merges": out["wrong"], "details": details}


def load_truth(variant_dir: Path) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    gt = variant_dir / "ground_truth"
    facts = json.loads((gt / "facts.json").read_text(encoding="utf-8"))
    conv = json.loads((gt / "conventions.json").read_text(encoding="utf-8"))
    aliases = json.loads((gt / "entity_alias_truth.json").read_text(encoding="utf-8"))["aliases"]
    return facts, conv, aliases
