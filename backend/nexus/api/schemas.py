"""Request / response models of the REST API (see API.md for examples)."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

_ID = r"^[A-Za-z0-9_.:\-]{1,128}$"


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ------------------------------------------------------------------ data hub
class BuildRequest(Strict):
    as_of: str | None = Field(default=None, max_length=40,
                              description="anchor for relative time expressions (ISO); default: settings / latest event")
    naive_timezone: str | None = Field(default=None, max_length=64, description="IANA zone for naive timestamps")


class DemoRequest(Strict):
    build: bool = Field(default=False, description="also start a build job after registering")


class MappingOverrideRequest(Strict):
    kind: Literal["column", "table"] = "column"
    source_id: str = Field(pattern=_ID)
    sheet: str = Field(default="-", max_length=200)
    source_column: str | None = Field(default=None, max_length=300)
    canonical_table: str | None = Field(default=None, max_length=64)
    canonical_column: str | None = Field(default=None, max_length=64)
    status: Literal["confirmed", "rejected"] = "confirmed"
    note: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def _check(self) -> "MappingOverrideRequest":
        if self.kind == "column":
            if not self.source_column:
                raise ValueError("source_column is required for a column override")
            if self.status == "confirmed" and not (self.canonical_table and self.canonical_column):
                raise ValueError("canonical_table and canonical_column are required to confirm a column mapping")
        return self


class AliasDecisionRequest(Strict):
    action: Literal["confirm", "reject"]
    canonical_id: str = Field(min_length=1, max_length=200)
    note: str | None = Field(default=None, max_length=500)


# ------------------------------------------------------------------ copilot
class FilterPeriod(Strict):
    start: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    end: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$", description="inclusive last day")


class FilterOverrides(Strict):
    """Filters the user changed on an answer: the question is re-run with them (never adds conditions)."""
    period: FilterPeriod | None = None
    compare: bool | None = None
    remove_terms: list[str] = Field(default_factory=list, max_length=20)
    remove_entities: list[str] = Field(default_factory=list, max_length=20)


class AskRequest(Strict):
    question: str = Field(min_length=1, max_length=4000)
    conversation_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_\-]{1,64}$")
    mode: Literal["auto", "llm", "offline"] = "auto"
    overrides: FilterOverrides | None = None


# ------------------------------------------------------------------ evidence
class EvidenceSqlRequest(Strict):
    answer_id: str = Field(pattern=r"^ans_[0-9a-f]{16}$")
    evidence_id: str = Field(pattern=r"^E\d{1,5}$")
    use_current_version: bool = Field(default=False, description="re-run on CURRENT instead of the answer's version")


# ------------------------------------------------------------------ reports
class ReportRequest(Strict):
    kind: Literal["investigation", "kpi", "data_quality"]
    format: Literal["pdf", "xlsx"] = "pdf"
    answer_id: str | None = Field(default=None, pattern=r"^ans_[0-9a-f]{16}$")
    params: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check(self) -> "ReportRequest":
        if self.kind == "investigation" and not self.answer_id:
            raise ValueError("answer_id is required for an investigation report")
        return self
