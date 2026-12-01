"""Semantic layer: validation against the canonical schema, glossary (EN/AZ), joins, context."""
from __future__ import annotations

import copy

import pytest
import yaml

from nexus.analytics.kpi import IMPLEMENTED_METRICS
from nexus.semantic.layer import (
    LAYER_PATH,
    SemanticLayer,
    SemanticLayerError,
    az_stem_candidates,
    load_canonical_schema,
    load_semantic_layer,
)
from nexus.sql.guard import SchemaCatalog, validate_sql


@pytest.fixture(scope="module")
def layer() -> SemanticLayer:
    return load_semantic_layer()


REQUIRED_METRICS = {"oee", "availability", "performance", "quality_rate", "downtime", "planned_downtime",
                    "unplanned_downtime", "mtbf", "mttr", "defect_rate", "throughput", "capacity_utilization",
                    "order_fulfillment", "scrap_rate", "rework_rate", "lost_units", "downtime_cost"}


def test_layer_loads_and_has_all_metrics(layer: SemanticLayer) -> None:
    assert REQUIRED_METRICS <= set(layer.metrics)
    assert set(layer.metrics) == set(IMPLEMENTED_METRICS)  # every declared metric is computable
    for m in layer.metrics.values():
        assert m.formula and m.required and m.dimensions and m.time_grains
        assert m.label.get("en") and m.label.get("az")


def test_context_loader_signature(layer: SemanticLayer) -> None:
    class Ctx:  # AppContext passes itself to load_semantic_layer
        pass

    assert load_semantic_layer(Ctx()) is layer


@pytest.mark.parametrize("text,expected", [
    ("Dünən dayanmaların səbəbi nə idi?", {"downtime", "cause"}),
    ("Why did production stop yesterday?", {"production", "downtime"}),
    ("nasazlığın kök səbəbi", {"failure", "cause"}),
    ("avadanlığın nasazlıqları", {"equipment", "failure"}),
    ("1 saylı xətdə dayandı", {"line", "downtime"}),
    ("sifarişlərin statusu", {"sales_order"}),
    ("gecikmə olan sifarişlər", {"late", "sales_order"}),
    ("planlı təmir", {"preventive"}),
    ("Show stoppages and breakdowns", {"downtime", "failure"}),
    ("ehtiyat çatışmazlığı var?", {"below_safety_stock"}),
    ("temperatur sensorları", {"temperature", "sensor"}),
])
def test_glossary_lookup_en_az(layer: SemanticLayer, text: str, expected: set[str]) -> None:
    ids = {m.term_id for m in layer.glossary_lookup(text)}
    assert expected <= ids, ids


def test_glossary_targets_and_spans(layer: SemanticLayer) -> None:
    text = "Ötən həftə plansız dayanmalar"
    hits = layer.glossary_lookup(text)
    assert hits[0].metric == "unplanned_downtime"
    assert text[hits[0].start:hits[0].end] == "plansız dayanmalar"
    late = layer.glossary_lookup("gecikmiş")[0]
    pred = late.targets[0].predicate("o", as_of_date="2026-11-30")
    assert "o.ship_date > o.due_date" in pred and "2026-11-30" in pred


def test_glossary_fuzzy_typo(layer: SemanticLayer) -> None:
    hits = layer.glossary_lookup("show the dowtime events")
    assert hits and hits[0].term_id == "downtime" and hits[0].score < 1


def test_no_false_positive_on_plain_english(layer: SemanticLayer) -> None:
    ids = {m.term_id for m in layer.glossary_lookup("Please summarize what happened")}
    assert not ids


def test_az_stemmer() -> None:
    assert "dayanma" in az_stem_candidates("dayanmaların")
    assert "nasazliq" in az_stem_candidates("nasazlığı")
    assert "sifaris" in az_stem_candidates("sifarişlərin")
    assert "run" in az_stem_candidates("running")


@pytest.mark.parametrize("alias,name", [("OEE", "oee"), ("ümumi effektivlik", "oee"), ("Mean Time To Repair", "mttr"),
                                         ("plansız dayanma", "unplanned_downtime"), ("brak faizi", "scrap_rate"),
                                         ("on-time delivery", "order_fulfillment")])
def test_metric_aliases(layer: SemanticLayer, alias: str, name: str) -> None:
    assert layer.metric(alias).name == name


def test_unknown_metric(layer: SemanticLayer) -> None:
    with pytest.raises(KeyError, match="did you mean"):
        layer.metric("mtbff")


def test_joins_derived_from_references(layer: SemanticLayer) -> None:
    fks = {(j.left_table, j.left_column, j.right_table) for j in layer.joins() if j.kind == "foreign_key"}
    assert ("downtime_event", "equipment_id", "equipment") in fks
    assert ("line", "site_id", "site") in fks
    assert any(j.kind == "temporal" for j in layer.joins())


def test_joins_for_builds_connected_tree(layer: SemanticLayer) -> None:
    joins = layer.joins_for(["quality_inspection", "site"])
    assert [(j.left_table, j.right_table) for j in joins] == [
        ("quality_inspection", "product_batch"), ("product_batch", "line"), ("line", "site")]
    assert layer.joins_for(["line"]) == []
    with pytest.raises(KeyError):
        layer.joins_for(["line", "no_such_table"])


def test_join_sql_is_guard_valid(layer: SemanticLayer) -> None:
    frm = layer.join_sql(["downtime_event", "site"], aliases={"downtime_event": "d", "line": "l", "site": "s"})
    res = validate_sql(f"SELECT s.site_id, sum(d.duration_min) {frm} GROUP BY 1", SchemaCatalog.from_canonical())
    assert res.ok, res.errors


def test_compact_context_focus_and_budget(layer: SemanticLayer) -> None:
    ctx = layer.compact_context("Dünən hansı avadanlıqda plansız dayanmalar olub?", max_tokens=800, as_of="2026-11-30")
    assert "main.downtime_event" in ctx and "main.equipment" in ctx
    assert "category" in ctx and "2026-11-30" in ctx
    assert len(ctx) <= 800 * 4 + 64
    tiny = layer.compact_context("OEE by line", max_tokens=200)
    assert len(tiny) <= 200 * 4 + 64 and "truncated" in tiny


def test_temporal_semantics(layer: SemanticLayer) -> None:
    assert layer.time_column("downtime_event") == "start_ts"
    assert layer.temporal["production_run"].kind == "interval"
    assert layer.temporal["failure"].kind == "point"


def _doc() -> dict:
    return yaml.safe_load(LAYER_PATH.read_text(encoding="utf-8"))


@pytest.mark.parametrize("mutate,needle", [
    (lambda d: d["glossary"].append({"id": "x", "kind": "entity", "en": ["x"], "maps_to": [{"table": "nope"}]}), "unknown table nope"),
    (lambda d: d["glossary"].append({"id": "y", "kind": "attribute", "en": ["y"], "maps_to": [{"table": "line", "column": "nope"}]}), "unknown column line.nope"),
    (lambda d: d["glossary"].append({"id": "z", "kind": "value", "en": ["z"], "maps_to": [{"table": "downtime_event", "column": "category", "op": "=", "value": "sometimes"}]}), "not allowed"),
    (lambda d: d["metrics"]["oee"].update({"required": ["production_run.nope"]}), "unknown required column"),
    (lambda d: d["metrics"]["oee"].update({"dimensions": ["galaxy"]}), "unknown dimensions"),
    (lambda d: d["temporal"]["tables"]["failure"].update({"start": "nope"}), "unknown column nope"),
])
def test_validation_rejects_bad_layer(mutate, needle: str) -> None:
    d = copy.deepcopy(_doc())
    mutate(d)
    with pytest.raises(SemanticLayerError) as ei:
        SemanticLayer.from_dict(d, load_canonical_schema())
    assert any(needle in p for p in ei.value.problems), ei.value.problems
