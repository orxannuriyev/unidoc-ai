"""Human decisions (``var/overrides.json``) — applied on every rebuild and always win.

Kinds of decisions:

* ``column_mappings`` — confirm a source column -> canonical column mapping (or map it to
  nothing with ``status="rejected"``).
* ``table_mappings`` — force a source table/sheet onto a canonical table (or ``null`` = raw only).
* ``entity_aliases`` — confirm ``alias -> canonical_id`` for an entity type, or reject a
  proposed pair so it is never auto-matched again.
* ``units`` — declare the unit of a source column when it cannot be detected.
* ``timezones`` — declare the timezone of naive timestamps of a source.

Every decision carries ``by`` and ``at`` and is also written to the audit log by the
callers in :mod:`nexus.ingest.entity_resolution` / :mod:`nexus.ingest.schema_mapping`.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import secrets
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from .sources import utcnow_iso


class ColumnMappingOverride(BaseModel):
    source_id: str
    sheet: str = "-"
    source_column: str
    canonical_table: str | None = None
    canonical_column: str | None = None
    status: Literal["confirmed", "rejected"] = "confirmed"
    by: str = "user"
    at: str = Field(default_factory=utcnow_iso)


class TableMappingOverride(BaseModel):
    source_id: str
    sheet: str = "-"
    canonical_table: str | None = None   # None => keep raw only
    by: str = "user"
    at: str = Field(default_factory=utcnow_iso)


class AliasOverride(BaseModel):
    entity_type: str
    alias: str
    canonical_id: str
    status: Literal["confirmed", "rejected"] = "confirmed"
    by: str = "user"
    at: str = Field(default_factory=utcnow_iso)
    note: str | None = None


class UnitOverride(BaseModel):
    source_id: str
    sheet: str = "-"
    source_column: str
    unit: str
    by: str = "user"
    at: str = Field(default_factory=utcnow_iso)


class TimezoneOverride(BaseModel):
    source_id: str
    timezone: str               # IANA name ("Asia/Baku") or fixed offset ("+04:00")
    by: str = "user"
    at: str = Field(default_factory=utcnow_iso)


class TermOverride(BaseModel):
    """Business terminology taught by a person: ``term`` means governed metric ``metric``.

    Only ``approved`` terms reach the semantic layer. An AI suggestion is stored only after a person approves it
    (``source="ai"`` keeps the provenance). Revoking keeps the record (reversible, auditable)."""
    id: str = Field(default_factory=lambda: f"term_{secrets.token_hex(5)}")
    term: str
    lang: Literal["az", "en", "ru"] = "az"
    metric: str
    status: Literal["approved", "revoked"] = "approved"
    source: Literal["human", "ai"] = "human"
    note: str | None = None
    by: str = "user"
    at: str = Field(default_factory=utcnow_iso)
    revoked_by: str | None = None
    revoked_at: str | None = None


class Overrides(BaseModel):
    version: int = 1
    column_mappings: list[ColumnMappingOverride] = Field(default_factory=list)
    table_mappings: list[TableMappingOverride] = Field(default_factory=list)
    entity_aliases: list[AliasOverride] = Field(default_factory=list)
    units: list[UnitOverride] = Field(default_factory=list)
    timezones: list[TimezoneOverride] = Field(default_factory=list)
    terms: list[TermOverride] = Field(default_factory=list)

    # ---------------------------------------------------------------- lookups
    def column_override(self, source_id: str, sheet: str, column: str) -> ColumnMappingOverride | None:
        for o in reversed(self.column_mappings):  # last decision wins
            if o.source_id == source_id and o.sheet in (sheet, "*") and o.source_column == column:
                return o
        return None

    def table_override(self, source_id: str, sheet: str) -> TableMappingOverride | None:
        for o in reversed(self.table_mappings):
            if o.source_id == source_id and o.sheet in (sheet, "*"):
                return o
        return None

    def unit_override(self, source_id: str, sheet: str, column: str) -> str | None:
        for o in reversed(self.units):
            if o.source_id == source_id and o.sheet in (sheet, "*") and o.source_column == column:
                return o.unit
        return None

    def timezone_override(self, source_id: str) -> str | None:
        for o in reversed(self.timezones):
            if o.source_id == source_id:
                return o.timezone
        return None

    def alias_decisions(self) -> dict[tuple[str, str], dict[str, str]]:
        """``{(entity_type, alias): {canonical_id: status}}`` with the latest decision per pair."""
        out: dict[tuple[str, str], dict[str, str]] = {}
        for o in self.entity_aliases:
            out.setdefault((o.entity_type, o.alias), {})[o.canonical_id] = o.status
        return out


class OverrideStore:
    """``var/overrides.json`` with an inter-process lock and atomic replace."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        with open(self.path.with_suffix(self.path.suffix + ".lock"), "a+") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

    def load(self) -> Overrides:
        if not self.path.exists():
            return Overrides()
        txt = self.path.read_text(encoding="utf-8").strip()
        return Overrides.model_validate(json.loads(txt)) if txt else Overrides()

    def _save(self, ov: Overrides) -> None:
        tmp = self.path.with_name(f".{self.path.name}.{secrets.token_hex(4)}.tmp")
        tmp.write_text(json.dumps(ov.model_dump(), indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)

    def update(self, kind: str, item: BaseModel) -> Overrides:
        """Append a decision of ``kind`` (field name of :class:`Overrides`)."""
        with self._locked():
            ov = self.load()
            lst: list[Any] = getattr(ov, kind)
            lst.append(item)
            self._save(ov)
        return ov

    def set_term_status(self, term_id: str, status: str, actor: str) -> TermOverride | None:
        with self._locked():
            ov = self.load()
            hit = next((t for t in ov.terms if t.id == term_id), None)
            if hit is None:
                return None
            hit.status = status  # type: ignore[assignment]
            if status == "revoked":
                hit.revoked_by, hit.revoked_at = actor, utcnow_iso()
            else:
                hit.revoked_by = hit.revoked_at = None
            self._save(ov)
            return hit

    def remove(self, kind: str, predicate: Any) -> int:
        with self._locked():
            ov = self.load()
            lst: list[Any] = getattr(ov, kind)
            keep = [x for x in lst if not predicate(x)]
            n = len(lst) - len(keep)
            setattr(ov, kind, keep)
            self._save(ov)
        return n


def get_override_store(settings: Any = None) -> OverrideStore:
    from nexus.core.config import get_settings

    s = settings or get_settings()
    return OverrideStore(Path(s.data_dir) / "overrides.json")
