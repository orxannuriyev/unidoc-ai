"""Read-only data connectors (database / REST): create, preview, sync a snapshot into the sources."""
from __future__ import annotations

from pathlib import Path as FsPath
from typing import Any

from fastapi import APIRouter, Depends, Path
from pydantic import BaseModel, Field

from nexus.core.audit import audit_event
from nexus.ingest.connectors import Connector, ConnectorError, ConnectorStore, preview, snapshot_bytes
from nexus.storage.sources import get_registry, store_upload

from ..deps import AppState, get_actor, get_state
from ..errors import ApiError, not_found

router = APIRouter(tags=["connectors"])


class ConnectorRequest(BaseModel):
    name: str = Field(min_length=2, max_length=60)
    kind: str = Field(pattern="^(database|rest)$")
    dsn: str | None = Field(default=None, max_length=500)
    query: str | None = Field(default=None, max_length=20000)
    url: str | None = Field(default=None, max_length=1000)
    headers: dict[str, str] = Field(default_factory=dict)
    auth_user: str | None = Field(default=None, max_length=120)
    auth_password: str | None = Field(default=None, max_length=300)
    records_path: str | None = Field(default=None, max_length=200)


def _store(state: AppState) -> ConnectorStore:
    return ConnectorStore(FsPath(state.settings.data_dir) / "connectors.json")


def _get(state: AppState, cid: str) -> Connector:
    c = next((x for x in _store(state).load() if x.id == cid), None)
    if c is None:
        raise not_found("connector", cid)
    return c


@router.get("/connectors")
def list_connectors(state: AppState = Depends(get_state)) -> dict[str, Any]:
    return {"connectors": [c.public() for c in _store(state).load()]}


@router.post("/connectors/test")
def test_connector(req: ConnectorRequest, state: AppState = Depends(get_state)) -> dict[str, Any]:
    """Run the connector read-only and return the first rows (nothing is stored)."""
    try:
        return preview(Connector(**req.model_dump()))
    except ConnectorError as e:
        raise ApiError(422, "connector_rejected", str(e)) from e
    except Exception as e:  # noqa: BLE001 — connection problems are reported, not raised
        raise ApiError(502, "connector_failed", f"{type(e).__name__}: {str(e)[:300]}") from e


@router.post("/connectors")
def create_connector(req: ConnectorRequest, state: AppState = Depends(get_state), actor: str = Depends(get_actor)) -> dict[str, Any]:
    c = Connector(**req.model_dump(), created_by=actor)
    if c.kind == "database":
        from nexus.ingest.connectors import check_select_only  # noqa: PLC0415

        try:
            check_select_only(c.query or "")
        except ConnectorError as e:
            raise ApiError(422, "connector_rejected", str(e)) from e
    items = _store(state).load()
    items.append(c)
    _store(state).save(items)
    audit_event("connector.create", actor=actor, target=c.id, settings=state.settings, details={"kind": c.kind, "name": c.name})
    return c.public()


@router.post("/connectors/{cid}/sync")
def sync_connector(cid: str = Path(pattern=r"^con_[0-9a-f]{10}$"), state: AppState = Depends(get_state),
                   actor: str = Depends(get_actor)) -> dict[str, Any]:
    """Take a fresh read-only snapshot and register it as a source (rebuild to use it)."""
    c = _get(state, cid)
    try:
        name, data, n = snapshot_bytes(c)
    except ConnectorError as e:
        raise ApiError(422, "connector_rejected", str(e)) from e
    except Exception as e:  # noqa: BLE001
        raise ApiError(502, "connector_failed", f"{type(e).__name__}: {str(e)[:300]}") from e
    rec = store_upload(name, data, settings=state.settings, registry=get_registry(state.settings), actor=actor)
    note = f"snapshot of connector {c.name} ({c.kind}, read-only), {n} rows"
    reg = get_registry(state.settings)
    items = reg._load()  # noqa: SLF001 — annotate provenance on the record just created
    if rec.source_id in items:
        items[rec.source_id].note = note
        reg._save(items)  # noqa: SLF001
    c.last_sync = {"at": rec.registered_at, "rows": n, "source_id": rec.source_id}
    store = _store(state)
    store.save([c if x.id == c.id else x for x in store.load()])
    audit_event("connector.sync", actor=actor, target=cid, settings=state.settings, details={"rows": n, "source_id": rec.source_id})
    return {"connector": c.public(), "source_id": rec.source_id, "rows": n, "rebuild_required": True}


@router.delete("/connectors/{cid}")
def delete_connector(cid: str = Path(pattern=r"^con_[0-9a-f]{10}$"), state: AppState = Depends(get_state),
                     actor: str = Depends(get_actor)) -> dict[str, Any]:
    store = _store(state)
    items = store.load()
    keep = [x for x in items if x.id != cid]
    if len(keep) == len(items):
        raise not_found("connector", cid)
    store.save(keep)
    audit_event("connector.delete", actor=actor, target=cid, settings=state.settings, details={})
    return {"deleted": True}
