"""Learning semantic memory API: everything people have taught the system, with reversible decisions.

* GET  /memory                    — approved / revoked terms, confirmed schema mappings, entity decisions, metric catalog
* POST /memory/terms              — teach "term -> metric" (a person approves; source=ai when an AI suggestion was accepted)
* POST /memory/terms/{id}/revoke  — undo (kept for audit); POST /memory/terms/{id}/restore — redo
* POST /memory/suggest            — AI (cheap model) or similarity proposals for an unknown term; never stored by itself
"""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Path
from pydantic import BaseModel, Field

from nexus.core.audit import audit_event
from nexus.storage.overrides import TermOverride, get_override_store

from ..deps import AppState, get_actor, get_state
from ..errors import ApiError, not_found

router = APIRouter(tags=["memory"])


class TermRequest(BaseModel):
    term: str = Field(min_length=2, max_length=80)
    metric: str = Field(min_length=2, max_length=60, pattern=r"^[a-z_]+$")
    lang: Literal["az", "en", "ru"] = "az"
    source: Literal["human", "ai"] = "human"
    note: str | None = Field(default=None, max_length=300)


class SuggestRequest(BaseModel):
    term: str = Field(min_length=2, max_length=80)
    lang: Literal["az", "en", "ru"] = "az"
    use_ai: bool = True


def _base_layer() -> Any:
    from nexus.semantic.layer import load_semantic_layer  # noqa: PLC0415

    return load_semantic_layer()


def _refresh(state: AppState) -> None:
    for ctx in list(getattr(state, "_contexts", {}).values()):
        forget = getattr(ctx, "forget", None)
        if callable(forget):
            forget("semantic")


@router.get("/memory")
def get_memory(state: AppState = Depends(get_state)) -> dict[str, Any]:
    ov = get_override_store(state.settings).load()
    base = _base_layer()
    catalog = [{"metric": n, "label": m.label, "formula": m.formula, "unit": m.unit, "direction": m.direction} for n, m in base.metrics.items()]
    return {
        "terms": [t.model_dump() for t in reversed(ov.terms)],
        "column_mappings": [o.model_dump() for o in reversed(ov.column_mappings)],
        "table_mappings": [o.model_dump() for o in reversed(ov.table_mappings)],
        "entity_aliases": [o.model_dump() for o in reversed(ov.entity_aliases)],
        "metrics": catalog,
    }


@router.post("/memory/terms")
def teach_term(req: TermRequest, state: AppState = Depends(get_state), actor: str = Depends(get_actor)) -> dict[str, Any]:
    base = _base_layer()
    if req.metric not in base.metrics:
        raise ApiError(422, "unknown_metric", f"unknown metric {req.metric!r}")
    term = req.term.strip()
    if any(term.lower() == a.lower() for a in base.metrics[req.metric].all_aliases()):
        raise ApiError(409, "already_known", f"'{term}' is already a name of {req.metric}")
    store = get_override_store(state.settings)
    if any(t.term.lower() == term.lower() and t.status == "approved" for t in store.load().terms):
        raise ApiError(409, "already_taught", f"'{term}' is already taught")
    item = TermOverride(term=term, lang=req.lang, metric=req.metric, source=req.source, note=req.note, by=actor)
    store.update("terms", item)
    _refresh(state)
    audit_event("memory.term.approve", actor=actor, target=item.id, settings=state.settings,
                details={"term": term, "metric": req.metric, "source": req.source})
    return item.model_dump()


@router.post("/memory/terms/{term_id}/{action}")
def change_term(term_id: str = Path(pattern=r"^term_[0-9a-f]{10}$"), action: str = Path(pattern="^(revoke|restore)$"),
                state: AppState = Depends(get_state), actor: str = Depends(get_actor)) -> dict[str, Any]:
    hit = get_override_store(state.settings).set_term_status(term_id, "revoked" if action == "revoke" else "approved", actor)
    if hit is None:
        raise not_found("term", term_id)
    _refresh(state)
    audit_event(f"memory.term.{action}", actor=actor, target=term_id, settings=state.settings, details={"term": hit.term})
    return hit.model_dump()


@router.post("/memory/suggest")
def suggest(req: SuggestRequest, state: AppState = Depends(get_state)) -> dict[str, Any]:
    from nexus.semantic.memory import suggest_metric  # noqa: PLC0415

    llm = state.llm() if req.use_ai else None
    return {"term": req.term, "ai_available": llm is not None, "suggestions": suggest_metric(req.term, _base_layer(), llm, req.lang)}


# ------------------------------------------------------------------------------------------- business rules
class RulesRequest(BaseModel):
    kpi_targets: dict[str, dict[str, Any]] | None = None
    freshness: dict[str, Any] | None = None
    privacy: dict[str, Any] | None = None


@router.get("/rules")
def get_rules(state: AppState = Depends(get_state)) -> dict[str, Any]:
    from nexus.core.rules import load_rules  # noqa: PLC0415

    return load_rules(state.settings)


@router.put("/rules")
def put_rules(req: RulesRequest, state: AppState = Depends(get_state), actor: str = Depends(get_actor)) -> dict[str, Any]:
    from nexus.core.rules import load_rules, save_rules  # noqa: PLC0415

    cur = load_rules(state.settings)
    base = _base_layer()
    for name, spec in (req.kpi_targets or {}).items():
        if name not in base.metrics:
            raise ApiError(422, "unknown_metric", f"unknown metric {name!r}")
        t = spec.get("target")
        if t is None:   # removing a target: stored as null so the default does not come back
            cur["kpi_targets"][name] = {"target": None}
            continue
        if not isinstance(t, (int, float)) or isinstance(t, bool) or t < 0:
            raise ApiError(422, "bad_target", f"target of {name} must be a non-negative number")
        cur["kpi_targets"][name] = {**cur["kpi_targets"].get(name, {}), **spec}
    if req.freshness:
        d = req.freshness.get("warn_after_days")
        if d is not None and (not isinstance(d, int) or not 0 <= d <= 365):
            raise ApiError(422, "bad_freshness", "warn_after_days must be 0..365")
        cur["freshness"].update(req.freshness)
    if req.privacy:
        cols = req.privacy.get("sensitive_columns")
        if cols is not None and (not isinstance(cols, list) or any(not isinstance(c, str) or "." not in c for c in cols)):
            raise ApiError(422, "bad_privacy", "sensitive_columns must be a list of 'table.column'")
        cur["privacy"].update(req.privacy)
    out = save_rules(cur, state.settings)
    audit_event("rules.update", actor=actor, target="business_rules", settings=state.settings,
                details=req.model_dump(exclude_none=True))
    return out
