#!/usr/bin/env python
"""Measure the platform on the BLIND dataset (data/blind/raw) with the real build pipeline.

Nothing here tunes or special-cases the backend: it builds a warehouse into a temporary data dir
exactly as the end-to-end tests do (tests/e2e_support.build_dataset, default post-build hooks) and
compares it with data/blind/ground_truth using the generic e2e helpers. Re-run it after generic
improvements to re-measure (the blind set itself must stay untouched).

    cd backend && ../.venv/bin/python ../data/blind/measure_blind.py [--out ../data/blind/measurement/latest.json]

Output: a JSON summary on stdout (and in --out), including per-item details used for eval/blind_report.md.
"""
from __future__ import annotations

import argparse
import contextlib
import copy
import json
import sys
import tempfile
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

BACKEND = Path(__file__).resolve().parents[2] / "backend"
sys.path.insert(0, str(BACKEND))

from nexus.core.context import AppContext  # noqa: E402
from nexus.ingest.canonical import load_schema  # noqa: E402
from nexus.ingest.schema_mapping import header_key  # noqa: E402
from nexus.ingest.text import norm_key  # noqa: E402
from tests.e2e_facts import FactChecker, summarize  # noqa: E402
from tests.e2e_mapping import DATASET_TABLE, _expected_column, alias_accuracy, load_truth, mapping_accuracy  # noqa: E402
from tests.e2e_support import DATA_ROOT, build_dataset, document_checks, issue_checks, load_issues  # noqa: E402

VARIANT = "blind"


def synonym_split(con: Any, conv: dict[str, Any]) -> dict[str, Any]:
    """Column accuracy split by whether the source header normalizes to an exact name/synonym of its target.

    Correctness is decided exactly as in tests/e2e_mapping.mapping_accuracy (same lookups), per spec.
    """
    schema = load_schema()
    cmap: dict[tuple[str, str], dict[str, tuple[Any, Any]]] = defaultdict(dict)
    for sid, sheet, scol, ctab, ccol, status in con.execute(
            "SELECT source_id, sheet, source_column, canonical_table, canonical_column, status FROM meta.column_mappings"
    ).fetchall():
        tgt = ccol if ccol and status in ("auto", "needs_review", "confirmed") else None
        prev = cmap[(sid, sheet)].get(scol)
        cmap[(sid, sheet)][scol] = (tgt, ctab) if tgt or prev is None else prev
    out: dict[str, Any] = {"exact_synonym": Counter(), "non_synonym": Counter(), "items": []}
    src = {r[0]: r[1] for r in con.execute("SELECT file_name, source_id FROM meta.sources").fetchall()}
    sheets = defaultdict(list)
    for sid, sheet in con.execute("SELECT source_id, sheet FROM meta.source_tables").fetchall():
        sheets[sid].append(sheet)
    for f in conv["files"]:
        table = DATASET_TABLE[f["dataset"]]
        sid = src.get(f["file"])
        if sid is None:
            continue
        cands = sheets.get(sid, [])
        sheet = f.get("sheet") if f.get("sheet") in cands else (cands[0] if len(cands) == 1 else (f.get("sheet") or "-"))
        for col, header in f["columns"].items():
            exp = _expected_column(f["dataset"], table, col, schema)
            if exp is None:
                continue
            t, c = exp.split(".", 1) if "." in exp else (table, exp)
            ccol = schema.tables[t].columns[c]
            names = {norm_key(ccol.name)} | {norm_key(x) for x in ccol.synonyms}
            hk = header_key(header)
            kind = "exact_synonym" if hk in names else "non_synonym"
            got, gt = cmap.get((sid, sheet), {}).get(header, (None, None))
            got_full = None if got is None else (got if gt == table else f"{gt}.{got}")
            ok = got_full == exp
            out[kind]["correct" if ok else "wrong"] += 1
            out["items"].append(dict(file=f["file"], sheet=f.get("sheet"), dataset=f["dataset"], header=header,
                                     header_key=hk, expected=exp, got=got_full, kind=kind, ok=ok))
    for k in ("exact_synonym", "non_synonym"):
        d = out[k]
        n = d["correct"] + d["wrong"]
        out[k] = dict(correct=d["correct"], total=n, accuracy=round(d["correct"] / n, 4) if n else None)
    return out


def mention_linking(con: Any, conv: dict[str, Any]) -> dict[str, Any]:
    found = defaultdict(set)
    methods = Counter()
    for f, et, eid, meth in con.execute(
            "SELECT source_file, entity_type, entity_id, method FROM meta.document_mentions").fetchall():
        found[f].add(str(eid))
        methods[meth] += 1
    per_doc, hit, total = [], 0, 0
    for d in conv["documents"]:
        name = d["file"].split("/")[-1]
        exp = set(d["mentions"])
        got = found.get(name, set())
        hit += len(exp & got)
        total += len(exp)
        per_doc.append(dict(file=name, lang=d["lang"], expected=sorted(exp), recovered=sorted(exp & got),
                            missed=sorted(exp - got), other_links=sorted(got - exp)))
    return dict(recovered=hit, expected=total, methods=dict(methods), per_doc=per_doc)


def source_tables(con: Any) -> list[dict[str, Any]]:
    rows = con.execute("SELECT s.file_name, t.sheet, t.header_row, t.rows, t.columns, t.canonical_table, "
                       "t.table_score, t.mapping_status, t.layout, t.notes FROM meta.source_tables t "
                       "JOIN meta.sources s USING (source_id) ORDER BY 1, 2").fetchall()
    keys = ["file", "sheet", "header_row", "rows", "columns", "canonical_table", "table_score", "mapping_status",
            "layout", "notes"]
    return [dict(zip(keys, r)) for r in rows]


def column_status(con: Any) -> dict[str, Any]:
    rows = con.execute("SELECT s.file_name, m.sheet, m.source_column, m.canonical_table, m.canonical_column, "
                       "m.method, m.score, m.status FROM meta.column_mappings m JOIN meta.sources s USING (source_id) "
                       "ORDER BY 1, 2, 3").fetchall()
    keys = ["file", "sheet", "source_column", "canonical_table", "canonical_column", "method", "score", "status"]
    return dict(status_counts=dict(Counter(r[7] for r in rows)), rows=[dict(zip(keys, r)) for r in rows])


def flat_file_names(conv: dict[str, Any]) -> dict[str, Any]:
    """meta.sources stores base file names; conventions use paths relative to raw/ (``erp/x.json``)."""
    c = copy.deepcopy(conv)
    for f in c["files"]:
        f["file"] = f["file"].split("/")[-1]
    return c


def measure(s: Any, facts: dict[str, Any], conv: dict[str, Any], aliases: list[dict[str, Any]]) -> dict[str, Any]:
    res: dict[str, Any] = {}
    conv = flat_file_names(conv)
    ctx = AppContext(s)
    con = ctx.connect()
    try:
        m = mapping_accuracy(con, conv)
        res["tables"] = m["tables"]
        res["columns"] = {k: m["columns"][k] for k in ("correct", "total", "accuracy", "wrong", "false_positive")}
        res["columns_by_header_kind"] = synonym_split(con, conv)
        res["aliases"] = alias_accuracy(con, aliases)
        st = con.execute("SELECT status, count(*) FROM meta.entity_aliases GROUP BY 1").fetchall()
        res["alias_table_status"] = {k: int(v) for k, v in st}
        res["issues"] = issue_checks(con, load_issues(VARIANT))
        res["documents"] = document_checks(con, conv)
        res["mentions"] = mention_linking(con, conv)
        res["source_tables"] = source_tables(con)
        res["column_mappings"] = column_status(con)
        res["quality_issue_types"] = dict(con.execute(
            "SELECT issue_type, count(*) FROM meta.quality_issues GROUP BY 1 ORDER BY 2 DESC").fetchall())
        res["row_counts"] = {t: int(con.execute(f"SELECT count(*) FROM main.{t}").fetchone()[0]) for t in [
            r[0] for r in con.execute("SELECT table_name FROM information_schema.tables "
                                      "WHERE table_schema='main' ORDER BY 1").fetchall()]}
    finally:
        con.close()
    ck = FactChecker(ctx.connect, as_of=facts["as_of"], doc_index=ctx.doc_index)
    checks = ck.run(facts["facts"])
    by_id = {f["id"]: f for f in facts["facts"]}
    res["facts"] = summarize(checks)
    res["fact_results"] = [dict(id=c.id, kind=c.kind, ok=c.ok, skipped=c.skipped, expected=c.expected,
                                actual=c.actual, method=c.method, detail=c.detail,
                                source_files=by_id[c.id].get("source_files"), scenario=by_id[c.id].get("scenario"))
                           for c in checks]
    return res


def write_reviewed_mapping(s: Any, conv: dict[str, Any]) -> dict[str, int]:
    """Simulate a reviewer who confirms every table and column mapping of the ground truth.

    Uses the product's own human-decision store (``overrides.json``, the review-queue mechanism); no
    backend code is changed. A stacked CSV can only be confirmed as ONE canonical table: the record
    type with the most columns/rows (first spec) is chosen, the other record type stays automatic.
    Aliases, units, time zones and value vocabularies are NOT confirmed - they remain under test.
    """
    from nexus.storage.overrides import ColumnMappingOverride, OverrideStore, TableMappingOverride

    schema = load_schema()
    conv = flat_file_names(conv)
    store = OverrideStore(Path(s.data_dir) / "overrides.json")
    ctx = AppContext(s)
    con = ctx.connect()
    try:
        src = {r[0]: r[1] for r in con.execute("SELECT file_name, source_id FROM meta.sources").fetchall()}
        sheets = defaultdict(list)
        for sid, sheet in con.execute("SELECT source_id, sheet FROM meta.source_tables").fetchall():
            sheets[sid].append(sheet)
        cols = defaultdict(set)
        for sid, sheet, c in con.execute("SELECT source_id, sheet, source_column FROM meta.column_mappings").fetchall():
            cols[(sid, sheet)].add(c)
    finally:
        con.close()
    n = Counter()
    done: set[tuple[str, str]] = set()
    for f in conv["files"]:
        sid = src.get(f["file"])
        if sid is None:
            n["missing_source"] += 1
            continue
        cands = sheets.get(sid, [])
        sheet = f.get("sheet") if f.get("sheet") in cands else (cands[0] if len(cands) == 1 else None)
        if sheet is None or (sid, sheet) in done:
            n["skipped_second_record_type"] += 1
            continue
        done.add((sid, sheet))
        table = DATASET_TABLE[f["dataset"]]
        store.update("table_mappings", TableMappingOverride(source_id=sid, sheet=sheet, canonical_table=table,
                                                            by="blind-oracle-review"))
        n["tables"] += 1
        for col, header in f["columns"].items():
            exp = _expected_column(f["dataset"], table, col, schema)
            if exp is None:
                continue
            t, c = exp.split(".", 1) if "." in exp else (table, exp)
            if header not in cols[(sid, sheet)]:
                n["header_not_found"] += 1
                continue
            store.update("column_mappings", ColumnMappingOverride(
                source_id=sid, sheet=sheet, source_column=header, canonical_table=t, canonical_column=c,
                by="blind-oracle-review"))
            n["columns"] += 1
    return dict(n)


def write_reviewed_aliases(s: Any, truth: list[dict[str, Any]]) -> dict[str, int]:
    """Simulate a reviewer who works through the alias review queue (``meta.entity_aliases`` status
    ``pending``) and confirms the ground-truth id of every queued alias that has an unambiguous answer.

    Only aliases the system itself put into the queue are confirmed (what a reviewer can see);
    ambiguous aliases and aliases without evidence stay pending.
    """
    from nexus.storage.overrides import AliasOverride, OverrideStore

    want = {(a["entity_type"], a["alias"].strip().lower()): a["canonical_id"] for a in truth
            if a["expected_status"] == "auto" and a["canonical_id"]}
    store = OverrideStore(Path(s.data_dir) / "overrides.json")
    con = AppContext(s).connect()
    try:
        queued = con.execute("SELECT DISTINCT entity_type, alias FROM meta.entity_aliases WHERE status = 'pending'"
                             ).fetchall()
    finally:
        con.close()
    n = Counter()
    for et, alias in queued:
        cid = want.get((et, str(alias).strip().lower()))
        if cid is None:
            n["queued_not_confirmable"] += 1
            continue
        store.update("entity_aliases", AliasOverride(entity_type=et, alias=str(alias), canonical_id=cid,
                                                     by="blind-oracle-review"))
        n["confirmed"] += 1
    return dict(n)


def _brief(res: dict[str, Any]) -> dict[str, Any]:
    b: dict[str, Any] = {"tables": {k: res["tables"][k] for k in ("correct", "total", "accuracy")},
                         "columns": {k: res["columns"][k] for k in ("correct", "total", "accuracy")},
                         "columns_by_header_kind": {k: v for k, v in res["columns_by_header_kind"].items()
                                                    if k != "items"},
                         "aliases": {k: res["aliases"][k] for k in ("counts", "total", "accuracy_seen",
                                                                     "wrong_auto_merges")},
                         "alias_table_status": res["alias_table_status"], "issues": res["issues"],
                         "documents": res["documents"],
                         "mentions": {k: res["mentions"][k] for k in ("recovered", "expected")},
                         "facts": {k: res["facts"][k] for k in ("total", "matched", "mismatched", "skipped")}}
    return b


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--no-reviewed", action="store_true", help="skip the oracle-reviewed-mapping condition")
    ap.add_argument("--ai", action="store_true", help="automatic condition with AI-assisted, data-validated schema mapping "
                                                       "(needs OPENAI_API_KEY; proposals are cached in var/)")
    ap.add_argument("--keep", type=Path, default=None,
                    help="build into this (new, empty) data dir and keep it for inspection instead of a temp dir")
    a = ap.parse_args(argv)
    facts, conv, aliases = load_truth(DATA_ROOT / VARIANT)
    out: dict[str, Any] = {"variant": VARIANT}
    if a.keep is not None:
        a.keep.mkdir(parents=True, exist_ok=False)
    with (contextlib.nullcontext(str(a.keep)) if a.keep else tempfile.TemporaryDirectory(prefix="blind_measure_")) as tmp:
        t0 = time.time()
        table_ai = None
        if a.ai:
            from nexus.agent.llm.factory import get_llm  # noqa: PLC0415
            from nexus.core.config import get_settings  # noqa: PLC0415
            from nexus.ingest.llm_schema import make_table_ai  # noqa: PLC0415

            table_ai = make_table_ai(get_llm(get_settings()), Path(get_settings().data_dir) / "llm_schema_cache.json")
        s, report = build_dataset(VARIANT, Path(tmp), table_ai=table_ai)
        out["build"] = dict(seconds=round(time.time() - t0, 1), published=report.published,
                            sources={x.file_name: x.status for x in report.sources},
                            warnings={x.file_name: x.warnings for x in report.sources if x.warnings},
                            hooks={k: v.get("status") for k, v in report.hooks.items()})
        out["automatic"] = measure(s, facts, conv, aliases)
        if not a.no_reviewed:
            out["review_decisions"] = write_reviewed_mapping(s, conv)
            from nexus.ingest.pipeline import build_warehouse
            t0 = time.time()
            r2 = build_warehouse(settings=s, actor="blind-oracle-review")
            out["build_reviewed"] = dict(seconds=round(time.time() - t0, 1), published=r2.published)
            out["reviewed_mapping"] = measure(s, facts, conv, aliases)
            out["alias_review_decisions"] = write_reviewed_aliases(s, aliases)
            t0 = time.time()
            r3 = build_warehouse(settings=s, actor="blind-oracle-review")
            out["build_reviewed_aliases"] = dict(seconds=round(time.time() - t0, 1), published=r3.published)
            out["reviewed_mapping_and_aliases"] = measure(s, facts, conv, aliases)
    text = json.dumps(out, ensure_ascii=False, indent=1, default=str)
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(text + "\n", encoding="utf-8")
    brief = {"build": out["build"], "automatic": _brief(out["automatic"])}
    if "reviewed_mapping" in out:
        brief["review_decisions"] = out["review_decisions"]
        brief["reviewed_mapping"] = _brief(out["reviewed_mapping"])
        brief["alias_review_decisions"] = out["alias_review_decisions"]
        brief["reviewed_mapping_and_aliases"] = _brief(out["reviewed_mapping_and_aliases"])
    print(json.dumps(brief, ensure_ascii=False, indent=1, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
