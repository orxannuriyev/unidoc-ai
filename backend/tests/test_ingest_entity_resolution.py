"""Entity resolution: exact/alias/code/name matching, row context, ambiguity -> pending, human decisions."""
from __future__ import annotations

import pytest

from nexus.ingest.entity_resolution import EntityResolver, code_score, name_score
from nexus.ingest.text import code_tokens
from nexus.storage.overrides import AliasOverride, Overrides


def _resolver(overrides: Overrides | None = None) -> EntityResolver:
    r = EntityResolver(overrides)
    r.add_entity("site", "BKU")
    r.add_entity("line", "L1", context={"site": "BKU"})
    r.add_entity("line", "L2", context={"site": "BKU"})
    r.add_entity("equipment", "BKU-L1-CMP01", names=["Compressor A"], aliases=["Machine_01|M-001"], context={"line": "L1"})
    r.add_entity("equipment", "BKU-L1-CMP02", names=["Compressor B"], context={"line": "L1"})
    r.add_entity("equipment", "BKU-L2-CMP01", names=["Compressor C"], context={"line": "L2"})
    r.add_entity("equipment", "BKU-L1-FIL01", names=["Filler 1"], context={"line": "L1"})
    return r


def test_code_tokens_and_scores():
    assert code_tokens("Machine_01") == ("machine", "1") and code_tokens("M-001") == ("m", "1")
    # different coding schemes are only *proposed* (review), never auto-matched on their own
    assert code_score(code_tokens("Machine_01"), code_tokens("M-001")) == (0.80, "code_abbrev")
    assert code_score(code_tokens("M01"), code_tokens("M-001"))[0] >= 0.9
    assert code_score(code_tokens("M-001"), code_tokens("M-010"))[0] == 0.0          # numbers must match
    assert code_score(code_tokens("CMP01"), code_tokens("BKU-L1-CMP01"))[1] == "code_suffix"
    assert name_score("Compressor A", "Compressor B")[0] == 0.0                     # distinguishing token differs
    assert name_score("Compresor A", "Compressor A")[0] >= 0.85                     # typo


@pytest.mark.parametrize("value,expected,method", [
    ("BKU-L1-CMP01", "BKU-L1-CMP01", "exact"),
    ("bku-l1-cmp01", "BKU-L1-CMP01", "exact_ci"),
    ("Machine_01", "BKU-L1-CMP01", "master_alias"),
    ("M-001", "BKU-L1-CMP01", "master_alias"),
    ("Compressor A", "BKU-L1-CMP01", "name_exact"),
    ("compressor-a", "BKU-L1-CMP01", "name_exact"),
])
def test_auto_resolution(value, expected, method):
    res = _resolver().resolve("equipment", value)
    assert res.status == "auto" and res.canonical_id == expected and res.method.startswith(method)


def test_unseen_code_variant_resolves_by_normalized_code():
    r = EntityResolver()
    r.add_entity("equipment", "M-001")
    r.add_entity("equipment", "M-002")
    res = r.resolve("equipment", "Machine_01")
    assert res.status == "pending" and res.candidates[0].canonical_id == "M-001"
    assert r.resolve("equipment", "M01").canonical_id == "M-001"          # same code, other formatting
    assert r.resolve("equipment", "m 001").canonical_id == "M-001"
    assert r.resolve("equipment", "Machine_03").status == "unresolved"
    # context cannot lift a heuristic code match to auto
    assert r.resolve("equipment", "Machine_01", {"line": "X"}).status == "pending"


def test_name_evidence_in_same_row_resolves_unknown_code():
    r = _resolver()
    res = r.resolve_with_fallback("equipment", "Machine_77", None, "Filler 1")
    assert res.status == "auto" and res.canonical_id == "BKU-L1-FIL01" and res.method.startswith("row_name")
    # a weak name that disagrees with an exact-ish code keeps the value in review
    res2 = r.resolve_with_fallback("equipment", "Compressor", None, "Filler 1")
    assert res2.status == "pending"


def test_azerbaijani_equipment_words_and_context_unique():
    r = EntityResolver()
    r.add_entity("line", "SMQ-L1")
    r.add_entity("line", "SMQ-L2")
    r.add_entity("equipment", "SMQ-L1-CT01", names=["Planetary Cutter L1"], context={"line": "SMQ-L1"})
    r.add_entity("equipment", "SMQ-L2-CT01", names=["Planetary Cutter L2"], context={"line": "SMQ-L2"})
    assert r.resolve("equipment", "Kəsici").status == "pending"            # two cutters
    res = r.resolve("equipment", "Kəsici 1", {"line": "SMQ-L1"})
    assert res.status == "auto" and res.canonical_id == "SMQ-L1-CT01"


def test_row_context_narrows_candidates():
    r = _resolver()
    no_ctx = r.resolve("equipment", "CMP01")
    assert no_ctx.status == "pending" and no_ctx.canonical_id is None
    l2 = r.resolve("equipment", "CMP01", {"line": "L2"})
    assert l2.status == "auto" and l2.canonical_id == "BKU-L2-CMP01"
    l1 = r.resolve("equipment", "CMP01", {"line": "L1"})
    assert l1.canonical_id == "BKU-L1-CMP01"


def test_ambiguous_name_goes_to_pending_never_merged():
    r = _resolver()
    res = r.resolve("equipment", "Compressor", {"line": "L1"})
    assert res.status == "pending" and res.canonical_id is None
    assert {c.canonical_id for c in res.candidates[:2]} == {"BKU-L1-CMP01", "BKU-L1-CMP02"}
    rows = [a for a in r.alias_rows() if a["alias"] == "Compressor"]
    assert rows and rows[0]["status"] == "pending"


def test_unknown_value_with_master_is_unresolved_and_queued():
    r = _resolver()
    res = r.resolve("equipment", "Turbine 9")
    assert res.status == "unresolved" and res.canonical_id is None
    assert any(a["alias"] == "Turbine 9" and a["status"] == "pending" for a in r.alias_rows())


def test_passthrough_without_master_data():
    res = EntityResolver().resolve("customer", "C-77")
    assert res.status == "passthrough" and res.canonical_id == "C-77"


def test_human_confirm_and_reject():
    ov = Overrides(entity_aliases=[
        AliasOverride(entity_type="equipment", alias="Compressor", canonical_id="BKU-L1-CMP02", status="confirmed"),
        AliasOverride(entity_type="equipment", alias="M-001", canonical_id="BKU-L1-CMP01", status="rejected"),
    ])
    r = _resolver(ov)
    c = r.resolve("equipment", "Compressor")
    assert c.status == "confirmed" and c.canonical_id == "BKU-L1-CMP02"
    rej = r.resolve("equipment", "M-001")
    assert rej.canonical_id != "BKU-L1-CMP01"
    statuses = {(a["alias"], a["status"]) for a in r.alias_rows()}
    assert ("Compressor", "confirmed") in statuses and ("M-001", "rejected") in statuses


def test_master_aliases_recorded_as_auto():
    rows = _resolver().alias_rows()
    assert {"entity_type": "equipment", "alias": "Machine_01", "canonical_id": "BKU-L1-CMP01"}.items() <= next(
        a for a in rows if a["alias"] == "Machine_01").items()


def test_exact_id_never_penalized_by_context_conflict():
    res = _resolver().resolve("equipment", "BKU-L1-CMP01", {"line": "L2"})
    assert res.status == "auto" and res.canonical_id == "BKU-L1-CMP01"


@pytest.mark.parametrize("value,target", [("Mixer 4", "S1-L1-MIX01"), ("Air Compressor 3", "S1-L1-CMP01")])
def test_extra_identity_token_never_auto_merges_via_context(value, target):
    """'Mixer 4' on a line whose only mixer is 'Mixer' is more likely another, unregistered asset."""
    r = EntityResolver()
    r.add_entity("site", "S1")
    r.add_entity("line", "S1-L1", context={"site": "S1"})
    r.add_entity("equipment", "S1-L1-MIX01", names=["Mixer"], context={"line": "S1-L1"})
    r.add_entity("equipment", "S1-L1-CMP01", names=["Air Compressor"], context={"line": "S1-L1"})
    res = r.resolve("equipment", value, {"line": "S1-L1"})
    assert res.status != "auto" and res.canonical_id is None
    assert res.status == "pending" and res.candidates[0].canonical_id == target   # proposed for review
    # the same names without the extra number still resolve automatically
    assert r.resolve("equipment", value.rsplit(" ", 1)[0], {"line": "S1-L1"}).status == "auto"


def test_missing_number_on_the_value_side_can_still_use_context():
    r = EntityResolver()
    r.add_entity("line", "S1-L1")
    r.add_entity("equipment", "S1-L1-FIL01", names=["Filler 1"], context={"line": "S1-L1"})
    res = r.resolve("equipment", "Filler", {"line": "S1-L1"})
    assert res.status == "auto" and res.canonical_id == "S1-L1-FIL01"
