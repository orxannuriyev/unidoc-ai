"""Temporal industrial knowledge graph (ARCHITECTURE.md §4).

* :mod:`.builder` — ``build_graph(con, mentions)`` from ``semantic/ontology.yaml``
* :mod:`.store`   — ``IndustrialGraph`` (networkx MultiDiGraph + provenance, lookup, persistence)
* :mod:`.queries` — neighborhood, paths, dependency closure, impact propagation, timeline,
  genealogy, cross-department summary (all evidence-linked, bounded)
* :mod:`.export`  — React Flow JSON views (subgraph, neighborhood, asset flow)
"""
from .builder import build_and_save, build_graph, load_ontology
from .store import IndustrialGraph, TimeWindow

__all__ = ["IndustrialGraph", "TimeWindow", "build_graph", "build_and_save", "load_ontology"]
