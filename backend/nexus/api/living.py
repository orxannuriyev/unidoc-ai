"""Living answers: version-aware lineage of saved answers.

A saved answer records the warehouse version it was computed on and, through its evidence, the source files and
canonical tables it read. When a newer version is published, this module compares the content fingerprints
(``meta.sources.sha256``) of exactly those sources between the two versions and looks for newly added sources that
feed the same tables. Only answers whose own inputs changed are marked "affected"; re-validation re-runs the same
question on the current data and compares the verified statements before and after — numbers come from the two
real runs, never from an estimate.
"""
from __future__ import annotations

import re
import threading
from typing import Any

_LOCK = threading.Lock()
_CACHE: dict[str, dict[str, Any]] = {}


def _version_meta(wm: Any, version: str) -> dict[str, Any] | None:
    with _LOCK:
        if version in _CACHE:
            return _CACHE[version]
    try:
        with wm.connection(version) as con:
            src = {r[0]: {"file": r[1], "sha": r[2]} for r in con.execute("SELECT source_id, file_name, sha256 FROM meta.sources").fetchall()}
            tabs: dict[str, set[str]] = {}
            for sid, tab in con.execute("SELECT source_id, canonical_table FROM meta.source_tables WHERE canonical_table IS NOT NULL").fetchall():
                tabs.setdefault(sid, set()).add(tab)
    except Exception:  # noqa: BLE001 — a pruned / unreadable version
        return None
    meta = {"sources": src, "tables": tabs}
    with _LOCK:
        _CACHE[version] = meta
    return meta


def _used(answer: dict[str, Any]) -> tuple[set[str], set[str], set[str]]:
    sids, files, tables = set(), set(), set()
    for ev in answer.get("evidence") or []:
        t = ev.get("table")
        if t:
            tables.add(str(t).split(".")[-1])
        for loc in ev.get("locators") or []:
            if loc.get("source_id"):
                sids.add(loc["source_id"])
            if loc.get("source_file"):
                files.add(loc["source_file"])
    return sids, files, tables


def freshness(wm: Any, doc: dict[str, Any]) -> dict[str, Any]:
    a = doc.get("answer") or {}
    base = a.get("warehouse_version")
    cur = wm.current_version()
    out: dict[str, Any] = {"answer_version": base, "current_version": cur, "status": "current", "changed": [], "added": []}
    if not base or not cur or base == cur:
        return out
    old, new = _version_meta(wm, base), _version_meta(wm, cur)
    if new is None:
        out["status"] = "unknown"
        return out
    sids, files, tables = _used(a)
    if old is None:
        # the base version was pruned: compare by file name only, conservatively
        out["status"] = "check"
        out["note"] = "base version no longer stored"
        return out
    by_file_old = {v["file"]: k for k, v in old["sources"].items()}
    used_ids = sids | {by_file_old[f] for f in files if f in by_file_old}
    for sid in sorted(used_ids):
        o, n = old["sources"].get(sid), new["sources"].get(sid)
        if o is None:
            continue
        if n is None:
            out["changed"].append({"source_id": sid, "file": o["file"], "change": "removed"})
        elif (o.get("sha") or "") != (n.get("sha") or ""):
            out["changed"].append({"source_id": sid, "file": n["file"], "change": "modified"})
    for sid, n in new["sources"].items():
        if sid in old["sources"]:
            continue
        overlap = sorted(new["tables"].get(sid, set()) & tables)
        if overlap:
            out["added"].append({"source_id": sid, "file": n["file"], "tables": overlap})
    out["status"] = "affected" if (out["changed"] or out["added"]) else "unaffected"
    return out


_EID = re.compile(r"\s*\[(?:E\d+\s*[,;]?\s*)+\]")
_NUM = re.compile(r"-?\d[\d\s.,]*\d|-?\d")


def _headline(a: dict[str, Any]) -> str:
    for line in (a.get("answer_markdown") or "").splitlines():
        t = _EID.sub("", line).strip().strip("*#- ").strip()
        if t:
            return t[:300]
    return ""


def _claims(a: dict[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for f in a.get("findings") or []:
        if f.get("status") != "verified":
            continue
        text = _EID.sub("", str(f.get("claim") or "")).strip()
        key = _NUM.sub("#", text)
        out.setdefault(key, text)
    return out


def compare(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """Statement-level comparison of two real runs of the same question."""
    oc, nc = _claims(old), _claims(new)
    changed = [{"before": oc[k], "after": nc[k]} for k in oc if k in nc and oc[k] != nc[k]]
    removed = [oc[k] for k in oc if k not in nc]
    added = [nc[k] for k in nc if k not in oc]
    ov, nv = old.get("verification") or {}, new.get("verification") or {}
    return {
        "headline_before": _headline(old), "headline_after": _headline(new),
        "same_headline": _headline(old) == _headline(new),
        "changed": changed[:20], "removed": removed[:20], "added": added[:20],
        "unchanged": sum(1 for k in oc if k in nc and oc[k] == nc[k]),
        "verified_before": [ov.get("supported"), ov.get("claims_total")],
        "verified_after": [nv.get("supported"), nv.get("claims_total")],
        "version_before": old.get("warehouse_version"), "version_after": new.get("warehouse_version"),
    }
