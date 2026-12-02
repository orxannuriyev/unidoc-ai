"""Organisation-specific business rules and data-protection policy (``<data_dir>/business_rules.json``).

Editable by people (API ``/api/rules``, Data → Memory); every change is audited. Used for:

* KPI targets — answers compare a computed KPI with the organisation's own target (cited as a business rule);
* freshness — when the data behind an answer ends well before the asked period, the answer says so;
* privacy — personal data (configured columns, e-mail addresses, phone numbers) is masked as soon as evidence is
  created, so it never reaches the AI model, the API or the UI in clear text.
"""
from __future__ import annotations

import copy
import json
import re
import threading
from pathlib import Path
from typing import Any

DEFAULTS: dict[str, Any] = {
    "kpi_targets": {
        "oee": {"target": 0.85, "direction": "higher_is_better", "note": "commonly cited world-class level"},
        "availability": {"target": 0.90, "direction": "higher_is_better"},
        "defect_rate": {"target": 0.015, "direction": "lower_is_better"},
        "scrap_rate": {"target": 0.02, "direction": "lower_is_better"},
    },
    "freshness": {"warn_after_days": 2},
    "privacy": {"sensitive_columns": ["operator.name"], "mask_emails": True, "mask_phones": True},
}
_LOCK = threading.Lock()
_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}


def _path(settings: Any = None) -> Path:
    from nexus.core.config import get_settings  # noqa: PLC0415

    s = settings or get_settings()
    return Path(s.data_dir) / "business_rules.json"


def load_rules(settings: Any = None) -> dict[str, Any]:
    p = _path(settings)
    try:
        mtime = p.stat().st_mtime
    except OSError:
        return copy.deepcopy(DEFAULTS)
    with _LOCK:
        hit = _CACHE.get(str(p))
        if hit and hit[0] == mtime:
            return copy.deepcopy(hit[1])
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return copy.deepcopy(DEFAULTS)
    merged = copy.deepcopy(DEFAULTS)
    for k, v in doc.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k].update(v)
        else:
            merged[k] = v
    with _LOCK:
        _CACHE[str(p)] = (mtime, merged)
    return copy.deepcopy(merged)


def save_rules(doc: dict[str, Any], settings: Any = None) -> dict[str, Any]:
    p = _path(settings)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)
    return load_rules(settings)


# --------------------------------------------------------------------------------------------- privacy
_EMAIL = re.compile(r"\b([A-Za-z0-9._%+-])[A-Za-z0-9._%+-]*@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
# a phone number starts with "+<country>" or a trunk "0" and has separators; plain digit runs (order numbers,
# quantities, ids) and ISO dates are never touched
_PHONE = re.compile(r"(?<![\w-])(?:\+\d{1,3}|\(?0\d{1,3}\)?)[ -]?\d{2,4}(?:[ -]\d{2,4}){1,3}(?![\w-])")


def _mask_name(v: str) -> str:
    return " ".join((w[0] + "***") if w else w for w in str(v).split())


def mask_text(text: str, rules: dict[str, Any] | None = None) -> str:
    if not isinstance(text, str) or not text:
        return text
    pr = (rules or load_rules())["privacy"]
    if pr.get("mask_emails", True):
        text = _EMAIL.sub(lambda m: f"{m.group(1)}***@{m.group(2)}", text)
    if pr.get("mask_phones", True):
        text = _PHONE.sub(lambda m: m.group(0)[:4] + "*** ** " + m.group(0)[-2:] if len(re.sub(r"\D", "", m.group(0))) >= 9 else m.group(0), text)
    return text


def sensitive_columns(table: str | None, rules: dict[str, Any] | None = None) -> set[str]:
    if not table:
        return set()
    t = str(table).split(".")[-1]
    return {c.split(".", 1)[1] for c in (rules or load_rules())["privacy"].get("sensitive_columns") or []
            if "." in c and c.split(".", 1)[0] == t}


def redact_row(row: dict[str, Any], table: str | None, rules: dict[str, Any] | None = None) -> dict[str, Any]:
    """Mask configured personal columns and e-mail / phone patterns in one row (a copy)."""
    r = rules or load_rules()
    cols = sensitive_columns(table, r)
    out: dict[str, Any] = {}
    masked_values: set[str] = set()
    for k, v in row.items():
        if k in cols and isinstance(v, str) and v:
            masked_values.add(v)
            out[k] = _mask_name(v)
        elif isinstance(v, str):
            out[k] = mask_text(v, r)
        else:
            out[k] = v
    if masked_values:   # the same personal value under another (raw) header
        out = {k: (_mask_name(v) if isinstance(v, str) and v in masked_values else v) for k, v in out.items()}
    return out
