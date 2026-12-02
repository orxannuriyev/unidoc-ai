"""Tool registry contract.

A tool = typed params (pydantic) + pure-ish function (ctx, params) -> ToolResult.
Tools are registered once and exposed to (a) the LLM as JSON-schema function
definitions, (b) the deterministic planner, (c) the REST API for direct calls.

Evidence ids inside a ToolResult are tool-local ("E1"...); the orchestrator
re-numbers them into the investigation-wide namespace via EvidenceLedger.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

from pydantic import BaseModel, ValidationError

from .evidence import EvidenceRef, ToolResult


@dataclass
class ToolSpec:
    name: str
    description: str
    params: type[BaseModel]
    fn: Callable[[Any, BaseModel], ToolResult]
    category: str = "general"          # sql | graph | document | analytics | impact | meta
    read_only: bool = True             # every agent tool MUST be read-only (advisory platform)

    def json_schema(self) -> dict[str, Any]:
        schema = self.params.model_json_schema()
        return {"name": self.name, "description": self.description, "parameters": schema}


_REGISTRY: dict[str, ToolSpec] = {}


def tool(name: str, description: str, params: type[BaseModel], category: str = "general"):
    """Decorator: @tool("kpi_calculate", "Compute OEE ...", KpiParams, category="analytics")."""

    def deco(fn: Callable[[Any, BaseModel], ToolResult]):
        if name in _REGISTRY:
            raise ValueError(f"duplicate tool {name}")
        _REGISTRY[name] = ToolSpec(name=name, description=description, params=params, fn=fn, category=category)
        return fn

    return deco


def registry() -> dict[str, ToolSpec]:
    return dict(_REGISTRY)


def run_tool(ctx: Any, name: str, raw_params: dict[str, Any]) -> ToolResult:
    spec = _REGISTRY.get(name)
    if spec is None:
        return ToolResult(tool=name, status="rejected", summary=f"unknown tool '{name}'")
    try:
        params = spec.params.model_validate(raw_params or {})
    except ValidationError as e:
        return ToolResult(tool=name, status="error", summary=f"invalid parameters: {e.errors()[:3]}")
    t0 = time.perf_counter()
    try:
        res = spec.fn(ctx, params)
    except Exception as e:  # tools must never crash the investigation
        res = ToolResult(tool=name, status="error", summary=f"{type(e).__name__}: {e}")
    res.tool = name
    res.elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
    return res


@dataclass
class EvidenceLedger:
    """Investigation-wide evidence store with stable ids E1..En."""

    items: dict[str, EvidenceRef] = field(default_factory=dict)

    def add(self, ev: EvidenceRef) -> str:
        new_id = f"E{len(self.items) + 1}"
        upd: dict[str, Any] = {"id": new_id}
        # data protection: personal data is masked the moment it becomes evidence, so it never reaches the
        # AI model, the API or the UI in clear text (numbers and ids are untouched; verification is unaffected)
        try:
            from nexus.core.rules import load_rules, mask_text, redact_row  # noqa: PLC0415

            r = load_rules()
            if ev.preview:
                upd["preview"] = [redact_row(x, ev.table, r) if isinstance(x, dict) else x for x in ev.preview]
            if ev.excerpt:
                upd["excerpt"] = mask_text(ev.excerpt, r)
        except Exception:  # noqa: BLE001 — never lose evidence because of the privacy layer
            pass
        self.items[new_id] = ev.model_copy(update=upd)
        return new_id

    def absorb(self, res: ToolResult) -> dict[str, str]:
        """Renumber a tool result's evidence; returns old->new id mapping and rewrites findings."""
        mapping = {ev.id: self.add(ev) for ev in res.evidence}
        res.evidence = [self.items[mapping[ev.id]] for ev in res.evidence]
        for ev in res.evidence:   # cross-links between a tool's own evidence must follow the renumbering
            ev.conflicts_with = list(dict.fromkeys(mapping.get(i, i) for i in ev.conflicts_with))
        for f in res.findings:
            f.evidence_ids = [mapping.get(i, i) for i in f.evidence_ids]
        for c in res.charts:
            if isinstance(c, dict) and "evidence_ids" in c:
                c["evidence_ids"] = [mapping.get(i, i) for i in c["evidence_ids"]]
        return mapping

    def has(self, eid: str) -> bool:
        return eid in self.items
