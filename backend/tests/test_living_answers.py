"""Living answers: only answers whose own sources changed are 'affected'; comparison uses two real runs."""
import contextlib

import duckdb

from nexus.api import living


class _WM:
    def __init__(self, dbs: dict, current: str):
        self.dbs, self.cur = dbs, current

    def current_version(self):
        return self.cur

    @contextlib.contextmanager
    def connection(self, v):
        yield self.dbs[v]


def _db(sources, tables):
    con = duckdb.connect()
    con.execute("CREATE SCHEMA meta")
    con.execute("CREATE TABLE meta.sources (source_id VARCHAR, file_name VARCHAR, sha256 VARCHAR)")
    con.execute("CREATE TABLE meta.source_tables (source_id VARCHAR, canonical_table VARCHAR)")
    con.executemany("INSERT INTO meta.sources VALUES (?, ?, ?)", sources)
    con.executemany("INSERT INTO meta.source_tables VALUES (?, ?)", tables)
    return con


def _answer(version):
    return {"answer": {"warehouse_version": version, "evidence": [
        {"table": "main.downtime_event", "locators": [{"source_id": "log", "source_file": "log.xlsx"}]}]}}


def test_unchanged_sources_are_unaffected_and_changed_ones_affected():
    living._CACHE.clear()
    v1 = _db([("log", "log.xlsx", "a"), ("orders", "o.csv", "x")], [("log", "downtime_event"), ("orders", "sales_order")])
    v2 = _db([("log", "log.xlsx", "a"), ("orders", "o.csv", "y")], [("log", "downtime_event"), ("orders", "sales_order")])
    assert living.freshness(_WM({"v1": v1, "v2": v2}, "v2"), _answer("v1"))["status"] == "unaffected"  # orders changed, not used
    living._CACHE.clear()
    v3 = _db([("log", "log.xlsx", "b"), ("plc", "plc.csv", "z")], [("log", "downtime_event"), ("plc", "downtime_event")])
    f = living.freshness(_WM({"v1": v1, "v3": v3}, "v3"), _answer("v1"))
    assert f["status"] == "affected"
    assert f["changed"] == [{"source_id": "log", "file": "log.xlsx", "change": "modified"}]
    assert f["added"] == [{"source_id": "plc", "file": "plc.csv", "tables": ["downtime_event"]}]


def test_compare_matches_statements_by_template():
    old = {"answer_markdown": "**Stop of 455 min** [E1]", "verification": {"supported": 2, "claims_total": 2},
           "findings": [{"status": "verified", "claim": "Downtime — L1: 455 min [E1]"}, {"status": "verified", "claim": "Root cause: bearing [E2]"}]}
    new = {"answer_markdown": "**Stop of 470 min** [E1]", "verification": {"supported": 2, "claims_total": 2},
           "findings": [{"status": "verified", "claim": "Downtime — L1: 470 min [E1]"}, {"status": "verified", "claim": "Root cause: bearing [E3]"}]}
    c = living.compare(old, new)
    assert c["changed"] == [{"before": "Downtime — L1: 455 min", "after": "Downtime — L1: 470 min"}]
    assert c["unchanged"] == 1 and not c["same_headline"]
