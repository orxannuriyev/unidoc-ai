"""Evidence & result contracts shared by every tool, the orchestrator, the API and the UI.

Rule: a claim may only cite evidence ids that a tool actually produced in the
current investigation. The verifier enforces this; nothing may construct an
EvidenceRef pointing at a record that does not exist in the warehouse.
"""
from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


class EvidenceKind(str, Enum):
    record = "record"              # one or more canonical/raw rows (row-level lineage)
    sql = "sql"                    # an executed, validated SQL query + result summary
    graph = "graph"                # knowledge-graph edges / subgraph with provenance
    document = "document"          # a document chunk (file + page + section)
    computation = "computation"    # deterministic calculation (formula + inputs + output)


class SourceLocator(BaseModel):
    """Points back to the ORIGINAL source: file, sheet, row, page."""
    source_id: str | None = None
    source_file: str | None = None
    sheet: str | None = None
    row: int | None = None          # 1-based row in the original file/sheet
    page: int | None = None         # 1-based PDF page
    section: str | None = None
    record_id: str | None = None    # canonical _record_id


class EvidenceRef(BaseModel):
    id: str = Field(description="investigation-scoped id, e.g. E3")
    kind: EvidenceKind
    title: str
    table: str | None = None
    record_ids: list[str] = Field(default_factory=list, description="canonical _record_id values")
    locators: list[SourceLocator] = Field(default_factory=list)
    sql: str | None = None
    row_count: int | None = None
    preview: list[dict[str, Any]] = Field(default_factory=list, description="small sample of rows / values")
    graph_edges: list[dict[str, Any]] = Field(default_factory=list, description="[{src, rel, dst, valid_from, valid_to, provenance}]")
    excerpt: str | None = None
    formula: str | None = None
    inputs: dict[str, Any] = Field(default_factory=dict)
    output: Any = None
    warehouse_version: str | None = None
    tool: str | None = None
    flags: list[str] = Field(default_factory=list,
                             description="machine-readable caveats, e.g. 'untrusted_instructions' (document chunk "
                                         "contains instruction-like text), 'derived', 'truncated'")
    conflicts_with: list[str] = Field(default_factory=list,
                                      description="ids of evidence items that contradict this one (shown side by side)")


class FindingStatus(str, Enum):
    verified = "verified"                 # directly supported by records / deterministic computation
    inferred = "inferred"                 # hypothesis / statistical association / temporal precedence
    insufficient = "insufficient_evidence"


class CauseBasis(str, Enum):
    documented = "documented"             # a record or document explicitly states the cause
    statistical = "statistical"           # association found by analysis (NOT causation)
    temporal = "temporal"                 # preceded the event in time
    hypothesis = "hypothesis"


class Finding(BaseModel):
    id: str | None = Field(default=None, description="stable claim id within an answer, e.g. 'F3' (deep links ?claim=F3)")
    claim: str
    status: FindingStatus
    evidence_ids: list[str] = Field(default_factory=list)
    basis: CauseBasis | None = None
    notes: str | None = None


class ToolResult(BaseModel):
    tool: str
    status: Literal["ok", "error", "insufficient", "rejected"] = "ok"
    summary: str = ""
    data: Any = None
    evidence: list[EvidenceRef] = Field(default_factory=list)
    findings: list[Finding] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    coverage: dict[str, Any] = Field(default_factory=dict, description="what data was/wasn't available")
    charts: list[dict[str, Any]] = Field(default_factory=list, description="chart specs: {type, title, x, y, series, data}")
    elapsed_ms: float | None = None


class ChartSpec(BaseModel):
    type: Literal["line", "bar", "stacked_bar", "scatter", "area", "waterfall", "gantt", "table"]
    title: str
    x: str | None = None
    y: list[str] = Field(default_factory=list)
    data: list[dict[str, Any]] = Field(default_factory=list)
    unit: str | None = None
    evidence_ids: list[str] = Field(default_factory=list)
    annotations: list[dict[str, Any]] = Field(
        default_factory=list, description="[{kind: threshold|band|anomaly|cursor|forecast, ...}]")
    point_evidence: dict[str, list[str]] = Field(
        default_factory=dict, description="row index (as string) -> evidence ids, so a clicked point opens its evidence")


class TimelineEvent(BaseModel):
    id: str
    ts: str = Field(description="ISO timestamp (UTC)")
    end_ts: str | None = None
    kind: str = Field(description="downtime | failure | work_order | anomaly | sensor_exceedance | document | order | ...")
    entity_id: str | None = Field(default=None, description="graph node id 'Class:id'")
    label: str
    severity: Literal["critical", "high", "medium", "low"] | None = None
    status: FindingStatus = FindingStatus.verified
    evidence_ids: list[str] = Field(default_factory=list)


class ImpactStep(BaseModel):
    id: str
    stage: str = Field(description="equipment | line | run | product | inventory | order | customer | finance")
    entity_id: str | None = None
    quantity: float | None = None
    unit: str | None = None
    realized: bool = Field(default=True, description="False = potential exposure, not (yet) an observed loss")
    status: FindingStatus = FindingStatus.verified
    basis: str | None = None
    depends_on: list[str] = Field(default_factory=list)
    missing_inputs: list[str] = Field(default_factory=list, description="why a magnitude is unknown ('?' in the UI)")
    evidence_ids: list[str] = Field(default_factory=list)


class TraceStep(BaseModel):
    step: int
    kind: Literal["plan", "tool_call", "tool_result", "verify", "correct", "synthesize", "abstain", "error"]
    name: str
    input: Any = None
    output_summary: str | None = None
    status: str | None = None
    elapsed_ms: float | None = None
    at_ms: float | None = Field(default=None, description="time since the investigation started when the step was recorded")
    evidence_ids: list[str] = Field(default_factory=list, description="evidence this step added to the ledger")


class Visual(BaseModel):
    """One presentation of analytical results, chosen for the question (shared contract with the frontend).

    Data never originates here: line/bar/waterfall/gantt reference ``Answer.charts[chart_index]``; timeline and
    impact_chain reference ``Answer.timeline`` / ``Answer.impact_chain``; graph and table carry rows/edges copied
    from evidence items of this investigation (their ids are in ``evidence_ids``)."""
    id: str
    kind: Literal["timeline", "impact_chain", "line", "bar", "waterfall", "gantt", "graph", "table"]
    role: Literal["primary", "secondary"] = "secondary"
    title: str
    reason: str = Field(default="", description="why this presentation fits (data shape + question)")
    score: float = 0.0
    chart_index: int | None = None
    data: dict[str, Any] = Field(default_factory=dict, description="graph: {nodes, edges}; table: {columns, rows}")
    evidence_ids: list[str] = Field(default_factory=list)


class ConflictSide(BaseModel):
    label: str = Field(description="where this value comes from: file › sheet/page/row")
    value: str
    evidence_id: str | None = None
    kind: str | None = Field(default=None, description="document | record | computation")
    quote: str | None = None


class Conflict(BaseModel):
    """Two sources disagree about the same thing. Both sides are shown; none is silently chosen."""
    id: str
    topic: str = Field(description="what is disputed, e.g. 'downtime duration'")
    entity: str | None = None
    kind: Literal["value_mismatch", "duplicate_record", "definition_mismatch"] = "value_mismatch"
    sides: list[ConflictSide] = Field(default_factory=list)
    status: str = "unresolved"
    note: str | None = Field(default=None, description="how the investigation handled it (stated, not hidden)")


class KnowledgeGap(BaseModel):
    """Something the answer could not establish, with what would be needed and what it would unlock."""
    id: str
    kind: Literal["not_loaded", "missing_field", "data_gap", "no_match", "unresolved_reference"]
    title: str
    detail: str | None = None
    required: list[str] = Field(default_factory=list, description="table.column / record types needed")
    sources: list[str] = Field(default_factory=list, description="loaded files that could carry it (or none)")
    unlocks: list[str] = Field(default_factory=list, description="analyses that become possible with it")
    evidence_ids: list[str] = Field(default_factory=list)


class Answer(BaseModel):
    question: str
    answer_markdown: str = Field(description="cites evidence as [E1], [E2] ...")
    findings: list[Finding] = Field(default_factory=list)
    evidence: list[EvidenceRef] = Field(default_factory=list)
    charts: list[ChartSpec] = Field(default_factory=list)
    timeline: list[TimelineEvent] = Field(default_factory=list)
    impact_chain: list[ImpactStep] = Field(default_factory=list)
    visuals: list[Visual] = Field(default_factory=list, description="adaptive presentation: at most one primary")
    conflicts: list[Conflict] = Field(default_factory=list, description="cross-source disagreements found in the evidence")
    gaps: list[KnowledgeGap] = Field(default_factory=list, description="what is missing and what it would unlock")
    overrides: dict[str, Any] | None = Field(default=None, description="filters the user changed before this run")
    filters: list[dict[str, Any]] = Field(default_factory=list, description="filters applied, in plain language; editable ones can be changed and re-run")
    methodology: list[dict[str, Any]] = Field(default_factory=list, description="how each number was calculated: metric, formula, periods, filters, grouping, assumptions, coverage")
    entities: list[str] = Field(default_factory=list, description="resolved graph node ids the answer is about")
    time_window: dict[str, str] | None = Field(default=None, description="{start, end} ISO (UTC) of the investigation")
    recommendations: list[dict[str, Any]] = Field(default_factory=list)
    uncertainty: list[str] = Field(default_factory=list)
    abstained: bool = False
    mode: Literal["llm", "offline"] = "offline"
    intent: str | None = None
    trace: list[TraceStep] = Field(default_factory=list)
    verification: dict[str, Any] = Field(default_factory=dict)
    usage: dict[str, Any] = Field(default_factory=dict, description="tokens, est. cost, latency")
    warehouse_version: str | None = None
