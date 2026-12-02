"""Learning semantic memory: only approved terms reach the semantic layer; suggestions are never guesses."""
from nexus.semantic.layer import load_semantic_layer
from nexus.semantic.memory import learned_layer, suggest_metric
from nexus.storage.overrides import TermOverride


def test_approved_terms_become_aliases_and_revoked_do_not():
    base = load_semantic_layer()
    approved = TermOverride(term="durğunluq", metric="downtime", lang="az")
    layer = learned_layer(base, [approved])
    assert "durğunluq" in layer.metrics["downtime"].aliases["az"]
    assert "durğunluq" not in base.metrics["downtime"].aliases.get("az", [])      # base layer untouched
    assert learned_layer(base, []) is base
    assert learned_layer(base, [TermOverride(term="x", metric="no_such_metric")]) is base  # unknown target ignored


def test_similarity_suggestions_are_strict():
    base = load_semantic_layer()
    assert suggest_metric("xyzabc", base, llm=None) == []                      # no random proposal
    s = suggest_metric("dayanma muddeti", base, llm=None)
    assert s and s[0]["metric"] == "downtime" and s[0]["source"] == "similarity"
