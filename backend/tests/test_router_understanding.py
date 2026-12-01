"""Offline semantic router: language, intent taxonomy (EN/AZ), entities, time windows, follow-ups."""
from __future__ import annotations

import pytest

from nexus.agent.router import classify_intent, detect_language, route

from .test_agent_support import fixture_ctx  # noqa: F401  (session fixture)


@pytest.mark.parametrize("text,lang", [
    ("Why did production stop yesterday?", "en"),
    ("Dünən istehsal niyə dayandı?", "az"),
    ("dunen istehsal niye dayandi", "az"),
    ("Почему остановилась линия?", "ru"),
])
def test_language_detection(text, lang):
    assert detect_language(text) == lang


@pytest.mark.parametrize("q,intent", [
    ("Why did production stop yesterday?", "root_cause"),
    ("Dünən istehsal niyə dayandı?", "root_cause"),
    ("What was the OEE last week?", "kpi_query"),
    ("Ötən həftə OEE nə qədər olub?", "kpi_query"),
    ("What would happen if the filler is down for 8 hours?", "what_if"),
    ("Əgər kompressor 8 saat dayansa nə olar?", "what_if"),
    ("Which equipment is upstream of the filler?", "relationship"),
    ("What does the SOP say about lockout?", "document_question"),
    ("Show me the timeline of events on the compressor", "timeline"),
    ("Were there any anomalies in vibration?", "anomaly"),
    ("Which orders are at risk of delay next week?", "risk_forecast"),
    ("What is the business impact of the stop?", "impact"),
    ("Rank lines by downtime", "comparison"),
    ("How good is the data quality of the downtime log?", "data_quality"),
    ("Write me a poem about the sea", "out_of_scope"),
    ("What is the capital of France?", "out_of_scope"),
])
def test_intent_taxonomy(q, intent, fixture_ctx):
    u = route(fixture_ctx, q)
    assert u.intent == intent, (q, u.intent, u.intent_scores)


def test_classifier_is_not_question_matching():
    # paraphrases with different words reach the same intent
    for q in ("What caused the outage?", "Reason for the stoppage?", "Kök səbəb nə idi?"):
        intent, _ = classify_intent(q, glossary_hits=1)
        assert intent == "root_cause", q


def test_entities_metric_and_time(fixture_ctx):
    u = route(fixture_ctx, "What was the OEE of Bottling line 1 last week?")
    assert u.metrics == ["oee"]
    assert u.resolved == ["ProductionLine:L1"]
    assert u.time_window and u.time_window["label"].startswith("last week")
    # local (Asia/Baku) calendar week converted to UTC-naive
    assert u.time_window["timezone"] == "Asia/Baku"
    assert u.time_window["start"].endswith("20:00:00")
    assert u.dims() == {"line": ["L1"]}


def test_alias_and_shop_floor_names_resolve(fixture_ctx):
    u = route(fixture_ctx, "Why did Machine_01 stop on 4 March 2024?")
    assert "Equipment:BKU-L1-CMP01" in u.resolved
    assert u.time_window["label"].startswith("4 March 2024") or "2024-03-04" in u.time_window["label"]


def test_azerbaijani_time_and_metric(fixture_ctx):
    u = route(fixture_ctx, "Ötən ay xətt üzrə plansız dayanma nə qədər olub?")
    assert u.language == "az"
    assert "unplanned_downtime" in u.metrics
    assert u.time_window is not None and u.time_window["grain"] == "month"


def test_followup_other_line_uses_memory(fixture_ctx):
    first = route(fixture_ctx, "What was the OEE of Bottling line 1 last week?")
    history = [{"question": first.question, "intent": first.intent, "entities": first.resolved,
                "time_window": first.time_window, "metrics": first.metrics, "tables": first.tables}]
    for q in ("and the other line?", "bəs digər xətt?"):
        u = route(fixture_ctx, q, history=history)
        assert u.followup
        assert u.resolved == ["ProductionLine:L2"], (q, u.resolved, u.notes)
        assert u.metrics == ["oee"] and "metrics" in u.carried_over
        assert u.time_window == first.time_window
        assert u.intent == "kpi_query"


def test_followup_without_entities_carries_previous(fixture_ctx):
    history = [{"question": "Why did Compressor A stop?", "intent": "root_cause",
                "entities": ["Equipment:BKU-L1-CMP01"], "time_window": None, "metrics": []}]
    u = route(fixture_ctx, "and last week?", history=history)
    assert u.resolved == ["Equipment:BKU-L1-CMP01"] and "entities" in u.carried_over
    assert u.time_window is not None


def test_out_of_scope_has_no_domain_signal(fixture_ctx):
    u = route(fixture_ctx, "Tell me a joke")
    assert u.intent == "out_of_scope" and not u.resolved and not u.metrics


@pytest.mark.parametrize("q,kind,field,value", [
    ("What if Compressor A is down for 8 hours?", "downtime", "hours", 8.0),
    ("Əgər kompressor 2 gün dayansa nə olar?", "downtime", "hours", 48.0),
    ("What if demand increases by 15%?", "demand", "demand_change_pct", 15.0),
    ("What if demand drops by 10%?", "demand", "demand_change_pct", -10.0),
    ("What if we add a backup compressor?", "redundancy", None, None),
])
def test_what_if_scenario_parsing(q, kind, field, value):
    from nexus.agent.router import parse_scenario

    sc = parse_scenario(q)
    assert sc and sc["kind"] == kind
    if field:
        assert sc[field] == pytest.approx(value)


def test_glossary_value_terms_become_sql_filters(fixture_ctx):
    u = route(fixture_ctx, "List the unplanned stops")
    assert any("unplanned" in p for p in u.value_filters.get("downtime_event", []))
