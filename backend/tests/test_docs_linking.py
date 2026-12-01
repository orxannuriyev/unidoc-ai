"""Entity linking: word boundaries, case/diacritic/separator tolerance, ambiguity, exact spans."""
from __future__ import annotations

from pathlib import Path

from nexus.documents.linking import attach_mentions, build_alias_index, link_mentions
from nexus.documents.parser import Chunk, parse_document

FIX = Path(__file__).parent / "fixtures" / "docs"


def _chunk(text: str, cid: str = "c1") -> Chunk:
    return Chunk(chunk_id=cid, doc_id="d", source_id="s", source_file="f.md", text=text)


def test_basic_spans_and_separator_variants():
    aliases = build_alias_index([("Equipment", "PMP-204", ["cooling water pump"]), ("Equipment", "CMP-07", [])])
    text = "The pmp 204 cooling WATER pump tripped; CMP07 and CMP-07 were fine. PMP-2045 is another tag."
    links = link_mentions([_chunk(text)], aliases)
    got = [(l["node_id"], l["text"]) for l in links]
    assert ("PMP-204", "pmp 204") in got
    assert ("PMP-204", "cooling WATER pump") in got
    assert ("CMP-07", "CMP07") in got and ("CMP-07", "CMP-07") in got
    assert not any(t == "PMP-2045" or t.startswith("PMP-204") and len(t) > 7 for _, t in got)  # word boundary
    for l in links:
        s, e = l["span"]
        assert text[s:e] == l["text"]
        assert l["node"] == f"Equipment:{l['node_id']}" and not l["ambiguous"]


def test_diacritic_and_case_insensitive_az():
    aliases = {"Kompressor otağı": [("Area", "AREA-1")], "Mühərrik M1": [("Equipment", "MTR-1")]}
    text = "KOMPRESSOR OTAĞI-nda muherrik m1 yoxlanıldı. İş bitdi."
    links = link_mentions([_chunk(text)], aliases)
    nodes = {l["node_id"]: l["text"] for l in links}
    assert nodes["AREA-1"] == "KOMPRESSOR OTAĞI"
    assert nodes["MTR-1"] == "muherrik m1"


def test_ambiguous_alias_returns_all_candidates_flagged():
    aliases = {"Pump 1": [("Equipment", "L1-PMP-01"), ("Equipment", "L2-PMP-01")], "Line 2": [("ProductionLine", "L2")]}
    links = link_mentions([_chunk("Pump 1 on Line 2 leaked.")], aliases)
    amb = [l for l in links if l["alias"] == "Pump 1"]
    assert {l["node_id"] for l in amb} == {"L1-PMP-01", "L2-PMP-01"}
    assert all(l["ambiguous"] and l["n_candidates"] == 2 for l in amb)
    assert all(l["span"] == amb[0]["span"] for l in amb)
    line = [l for l in links if l["node_id"] == "L2"]
    assert line and not line[0]["ambiguous"]
    # ambiguous links are not attached as graph mentions by default
    chunks = attach_mentions([_chunk("Pump 1 on Line 2 leaked.")], links)
    assert chunks[0].mentions == ["ProductionLine:L2"]
    chunks = attach_mentions([_chunk("Pump 1 on Line 2 leaked.")], links, include_ambiguous=True)
    assert set(chunks[0].mentions) == {"ProductionLine:L2", "Equipment:L1-PMP-01", "Equipment:L2-PMP-01"}


def test_longest_alias_wins_on_overlap():
    aliases = {"oil cooler": [("Component", "OC-1")], "oil": [("Material", "OIL")], "cooler fan": [("Component", "FAN-1")]}
    links = link_mentions([_chunk("The oil cooler fan was dirty. Check oil level.")], aliases)
    got = [(l["node_id"], l["text"]) for l in links]
    assert ("OC-1", "oil cooler") in got
    assert ("OIL", "oil") in got and got.count(("OIL", "oil")) == 1  # only the standalone "oil"
    assert ("FAN-1", "cooler fan") not in got  # overlaps the longer, earlier match


def test_short_and_numeric_aliases_ignored():
    aliases = {"A": [("X", "a")], "12": [("X", "n")], "123": [("X", "m")]}
    links = link_mentions([_chunk("A value of 12 and 123 units")], aliases)
    assert [l["node_id"] for l in links] == ["m"]


def test_linking_on_real_fixture_chunks():
    chunks = parse_document(FIX / "novbe_jurnali_L2_mart.txt", "s")
    aliases = build_alias_index([("Equipment", "PMP-204", []), ("Equipment", "CNV-12", []), ("Equipment", "CMP-07", [])])
    links = link_mentions(chunks, aliases)
    assert {l["node_id"] for l in links} == {"PMP-204", "CNV-12", "CMP-07"}
    by_id = {c.chunk_id: c for c in chunks}
    for l in links:
        s, e = l["span"]
        assert by_id[l["chunk_id"]].text[s:e].replace("-", "").upper() == l["node_id"].replace("-", "")


# ---- review fixes: no matches across line breaks / sentence periods / decimals; strong doc anchors --


def test_alias_parts_never_span_line_breaks_periods_or_decimals():
    from nexus.documents.linking import AliasMatcher

    m = AliasMatcher({"Boiler 1": [("Equipment", "B1")], "Line 2": [("ProductionLine", "L2")],
                      "PMP-204": [("Equipment", "P")], "Boiler No. 3": [("Equipment", "B3")]})

    def hits(t: str) -> list[str]:
        return [t[s:e] for s, e, _ in m.find(t)]

    assert hits("SB-series steam boiler\n\n1. General") == []
    assert hits("replace the boiler. 1 week later") == []
    assert hits("see line 2.5 bar") == [] and hits("valve 2,5 turns on line 2,5") == []
    assert hits("Boiler 1 tripped; line 2.") == ["Boiler 1", "line 2"]
    assert hits("PMP 204 / pmp_204 / PMP204 / PMP.204 / pmp - 204") == ["PMP 204", "pmp_204", "PMP204", "PMP.204",
                                                                       "pmp - 204"]
    assert hits("Boiler No. 3 ok") == ["Boiler No. 3"]


def test_name_only_asset_match_does_not_anchor_document_context():
    from nexus.documents.parser import Chunk
    from nexus.ingest.entity_resolution import EntityResolver
    from nexus.ingest.pipeline import extract_mentions

    r = EntityResolver()
    for site, eq in (("S1", "319001"), ("S2", "329001")):
        r.add_entity("site", site, names=[f"Plant {site} Northfield"])
        r.add_entity("line", f"{site}-BOIL", names=[f"Boiler house {site}"], context={"site": site})
        r.add_entity("equipment", eq, names=[f"Boiler {eq[1]}"], context={"line": f"{site}-BOIL"})
        r.add_entity("component", f"{eq}-BRN", names=["Burner"], context={"equipment": eq})

    def chunk(text: str) -> Chunk:
        return Chunk(chunk_id="c1", doc_id="d1", source_id="s", source_file="manual.pdf", text=text)

    generic = extract_mentions([chunk("Series manual. Boiler 1 start-up: light the Burner after purge.")], r)
    assert [(m["entity_id"], m["method"]) for m in generic] == [("319001", "alias_surface")]
    # an exact id anchors the document -> the generic component word resolves to that boiler's burner
    anchored = extract_mentions([chunk("Unit 319001 log: Burner flame failure.")], r)
    assert ("319001-BRN", "alias_doc_context") in {(m["entity_id"], m["method"]) for m in anchored}
