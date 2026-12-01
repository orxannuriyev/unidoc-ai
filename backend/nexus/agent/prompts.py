"""Prompts for LLM mode (system prompt, synthesis contract, text-to-SQL).

Prompts carry policy, never data: the data reaches the model only as tool results, which the
orchestrator wraps in untrusted-data fences (``agent/safety.sanitize_for_prompt``).
"""
from __future__ import annotations

import json
from typing import Any

from nexus.agent.safety import UNTRUSTED_CONTENT_POLICY

__all__ = ["system_prompt", "user_message", "SYNTHESIS_INSTRUCTION", "ANSWER_SCHEMA", "TEXT_TO_SQL_SYSTEM",
           "text_to_sql_user", "text_to_sql_feedback"]

_ROLE = (
    "You are NexusFactory AI, an industrial-intelligence investigator for manufacturing plants. You answer questions "
    "about production, downtime, maintenance, quality, inventory, sales orders and plant documents ONLY from evidence "
    "produced by your tools in this conversation. You are advisory: you never control equipment or change any system."
)

_TOOL_POLICY = """TOOL-USE POLICY
- Plan briefly, then call tools. Call independent tools in parallel in one turn.
- Numbers must come from deterministic tools. For any governed metric (OEE, availability, performance, quality rate,
  downtime, MTBF, MTTR, defect rate, output, throughput, capacity utilization, order fulfillment, late orders, scrap,
  rework, lost units, downtime cost) use kpi_calculate, not free SQL. Use sql_query / text_to_sql only for questions the
  metric catalog does not cover; call schema_discover first if unsure about tables or columns.
- Resolve names with entity_resolve. If a name is ambiguous, do NOT guess: ask the user to choose (list the candidates).
- Root cause: find the events (sql_query / event_timeline), then the linked failure and work-order records
  (documented causes), precursors (anomaly_detect or sensor readings), root_cause_analysis if available, downstream
  exposure (failure_propagation), impact (business_impact / kpi_calculate lost_units, downtime_cost) and documents
  (document_search). Use source_records to show original rows.
- Distinguish: documented cause (a record or document states it) vs statistical association vs temporal precedence vs
  hypothesis. Never present correlation or precedence as proven causation.
- Realized loss vs potential exposure: never add them up; never double count.
- If evidence is insufficient, say so and abstain rather than guess. Never invent numbers, ids, citations,
  probabilities or confidence scores.
- Relative dates ("yesterday", "last week", "dünən") are relative to the data as-of given below, not today's date.
"""

_OUTPUT_CONTRACT = """OUTPUT CONTRACT
- Every factual claim cites evidence ids exactly as returned by tools, e.g. [E3]. Cite only ids you received.
- Every number you write must appear in the cited evidence (you may round; ratios may be shown as percentages).
- Use causal verbs (caused, because, due to, səbəb oldu, görə) ONLY for documented causes, and a causal sentence
  (including the headline) MUST cite the evidence that documents the cause (failure / work-order record, incident
  document or recorded dependency edge), not only the downtime records. Otherwise phrase it as a hypothesis.
- Recommendations are advisory and must be grounded in cited evidence.
- Answer in the user's language (Azerbaijani questions -> Azerbaijani answer)."""


def system_prompt(*, language: str, as_of: str | None, warehouse_version: str | None, schema_brief: str | None = None) -> str:
    parts = [_ROLE, _TOOL_POLICY, UNTRUSTED_CONTENT_POLICY, _OUTPUT_CONTRACT,
             f"CONTEXT\n- data as-of (anchor for relative dates): {as_of or 'unknown'}\n"
             f"- warehouse version: {warehouse_version or 'unknown'}\n- user language: {language}"]
    if schema_brief:
        parts.append("SCHEMA BRIEF (trusted, generated from the semantic layer)\n" + schema_brief)
    return "\n\n".join(parts)


def user_message(question: str, understanding: dict[str, Any] | None = None) -> str:
    """The user question plus the deterministic router's reading (entities, time window) as hints."""
    if not understanding:
        return question
    hint = {k: understanding.get(k) for k in ("intent", "language", "resolved", "time_window", "metrics", "tables",
                                               "group_by", "carried_over", "notes") if understanding.get(k)}
    amb = [{"text": m.get("text"), "candidates": [c.get("node_id") for c in m.get("candidates", [])][:8]}
           for m in understanding.get("ambiguous") or []]
    if amb:
        hint["ambiguous"] = amb
    return f"{question}\n\n[router hints — deterministic pre-analysis, may be incomplete]\n" + json.dumps(hint, ensure_ascii=False, default=str)


SYNTHESIS_INSTRUCTION = (
    "Now write the final answer as JSON following the schema. Use ONLY evidence ids returned by the tools above. "
    "Sections: what_happened, why, affected, impact, what_next, actions (advisory). Each claim: one sentence, its "
    "evidence_ids, status (verified = directly supported by records/deterministic computation; inferred = hypothesis, "
    "statistical association or temporal precedence; insufficient_evidence) and basis for causal claims "
    "(documented | statistical | temporal | hypothesis, else null). Set abstain=true when the evidence does not answer "
    "the question. List data gaps and assumptions in uncertainty. Write in the user's language."
)

_CLAIM = {
    "type": "object",
    "additionalProperties": False,
    "required": ["text", "evidence_ids", "status", "basis"],
    "properties": {
        "text": {"type": "string"},
        "evidence_ids": {"type": "array", "items": {"type": "string"}},
        "status": {"type": "string", "enum": ["verified", "inferred", "insufficient_evidence"]},
        "basis": {"type": ["string", "null"], "enum": ["documented", "statistical", "temporal", "hypothesis", None]},
    },
}

ANSWER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["headline", "sections", "abstain", "abstain_reason", "uncertainty"],
    "properties": {
        "headline": {"type": "string"},
        "sections": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["section", "claims"],
                "properties": {
                    "section": {"type": "string", "enum": ["what_happened", "why", "affected", "impact", "what_next", "actions"]},
                    "claims": {"type": "array", "items": _CLAIM},
                },
            },
        },
        "abstain": {"type": "boolean"},
        "abstain_reason": {"type": ["string", "null"]},
        "uncertainty": {"type": "array", "items": {"type": "string"}},
    },
}

TEXT_TO_SQL_SYSTEM = (
    "You translate industrial analytics questions into ONE read-only DuckDB SELECT over the canonical warehouse "
    "(schema main). Use only tables/columns from the brief and the valid joins listed. Exclude duplicates with "
    "coalesce(<alias>._is_duplicate, false) = false. Keep lineage columns (_record_id, _source_file, _source_sheet, "
    "_source_row) for row-level answers. Use explicit literal timestamps for relative dates (anchor = as_of; never "
    "now()/current_date). Always add a LIMIT. Return JSON {\"sql\": ..., \"explanation\": ...}.\n\n"
    + UNTRUSTED_CONTENT_POLICY
)


def text_to_sql_user(question: str, brief: str, as_of: str | None) -> str:
    return f"QUESTION: {question}\nDATA AS-OF: {as_of or 'unknown'}\n\nSCHEMA BRIEF:\n{brief}"


def text_to_sql_feedback(feedback: str) -> str:
    return ("The query was rejected or failed. Fix it and return the corrected JSON.\nFEEDBACK:\n" + feedback[:2000])
