"""Ground-truth fact checker for end-to-end tests (demo + held-out datasets).

Every fact of ``data/<variant>/ground_truth/facts.json`` is recomputed from a BUILT warehouse
through the platform's own read-only tool paths, never from the raw files:

* ``kpi``  — :class:`nexus.analytics.kpi.KpiEngine` (the ``kpi_calculate`` tool);
* ``sql``  — :class:`nexus.sql.executor.SqlExecutor` (guarded, read-only; the ``run_sql`` tool);
* ``doc``  — the persisted document index / ``meta.document_chunks`` (document facts).

Where the generator's documented formula differs from the KPI engine's definition (e.g. MTBF on
calendar time vs. operating time) the fact is recomputed with the generator's formula from the
canonical tables and the KPI value is attached as ``kpi_value`` for the report; the reason is in
:data:`DEFINITION_NOTES`. Nothing here knows a dataset: ids, dates and expected values all come
from the facts file, so the same checker runs on any variant.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Callable

import duckdb

from nexus.analytics.kpi import KpiEngine, KpiParams, data_timezone
from nexus.sql.executor import SqlExecutor

#: fact kind -> why the check recomputes the generator's formula instead of trusting a KPI
DEFINITION_NOTES = {
    "mtbf_hours": "generator MTBF is calendar-based (period_hours / corrective WOs); the KPI engine's MTBF "
                  "divides line operating time (ISO 22400 style). Failure count is checked through the KPI "
                  "engine, the calendar division is applied here.",
    "mttr_hours": "generator MTTR = mean(completed_ts - created_ts) of corrective WOs; checked through the KPI "
                  "engine with basis=wo_created_to_completed (its default basis is time-to-restore from linked "
                  "downtime); the SQL recomputation is kept in extra for comparison.",
}


@dataclass
class FactCheck:
    id: str
    kind: str
    expected: Any
    actual: Any = None
    ok: bool = False
    method: str = ""
    detail: str = ""
    skipped: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def line(self) -> str:
        st = "SKIP" if self.skipped else ("ok  " if self.ok else "FAIL")
        return f"{st} {self.id:6s} {self.kind:26s} exp={self.expected!r:.60} got={self.actual!r:.60} [{self.method}] {self.detail or self.skipped or ''}"


def _q(v: Any) -> str:
    """SQL string literal (the guard forbids bind parameters, so literals are inlined safely)."""
    return "'" + str(v).replace("'", "''") + "'"


def _close(a: Any, b: Any, tol: float | None) -> bool:
    if a is None or b is None:
        return a is None and b is None
    if isinstance(b, bool) or isinstance(a, bool):
        return bool(a) == bool(b)
    if isinstance(b, (int, float)) and isinstance(a, (int, float)):
        if isinstance(a, float) and math.isnan(a):
            return False
        t = float(tol or 0.0)
        return abs(float(a) - float(b)) <= t + 1e-9 * max(1.0, abs(float(b)))
    return a == b


def _month(m: str) -> tuple[datetime, datetime]:
    y, mo = (int(x) for x in m.split("-"))
    s = datetime(y, mo, 1)
    e = datetime(y + (mo == 12), mo % 12 + 1, 1)
    return s, e


def _day(d: str) -> tuple[datetime, datetime]:
    s = datetime.fromisoformat(d[:10])
    return s, s + timedelta(days=1)


class FactChecker:
    def __init__(self, con_factory: Callable[[], duckdb.DuckDBPyConnection], *, as_of: str | None = None,
                 doc_index: Any = None):
        self.factory = con_factory
        self.kpi = KpiEngine(con_factory)
        self.sql = SqlExecutor(con_factory)
        self.as_of = as_of
        self.doc_index = doc_index
        con = con_factory()
        try:
            self.tz = data_timezone(con)
        finally:
            con.close()
        self._lost_good: dict[str, dict[str, float]] = {}

    # ------------------------------------------------------------------ primitives
    def rows(self, sql: str) -> list[list[Any]]:
        ex = self.sql.execute(sql, with_lineage=False)
        if not ex.ok:
            raise AssertionError(f"SQL rejected/failed: {ex.error} :: {sql}")
        return ex.rows

    def scalar(self, sql: str) -> Any:
        r = self.rows(sql)
        return r[0][0] if r else None

    def kpi_value(self, **kw: Any) -> Any:
        res = self.kpi.compute(KpiParams(**kw))
        return res

    # ------------------------------------------------------------------ driver
    def check(self, fact: dict[str, Any]) -> FactCheck:
        kind = fact["kind"]
        fc = FactCheck(id=fact["id"], kind=kind, expected=fact["value"])
        fn = getattr(self, "k_" + kind, None)
        if fn is None:
            fc.skipped = "no check implemented for this kind"
            return fc
        try:
            fn(fact, fc)
        except Exception as e:  # noqa: BLE001 - reported per fact
            fc.ok, fc.detail = False, f"{type(e).__name__}: {e}"
        return fc

    def run(self, facts: list[dict[str, Any]]) -> list[FactCheck]:
        # lost_good_units first: margin_loss facts reference them
        order = sorted(facts, key=lambda f: (f["kind"] != "lost_good_units", f["id"]))
        out = {f["id"]: self.check(f) for f in order}
        return [out[f["id"]] for f in facts]

    def _cmp(self, fact: dict[str, Any], fc: FactCheck, actual: Any, method: str, detail: str = "") -> None:
        fc.actual, fc.method, fc.detail = actual, method, detail
        exp = fact["value"]
        if isinstance(exp, (int, float)) and not isinstance(exp, bool) and isinstance(actual, (int, float)):
            fc.actual = round(float(actual), 6)
        fc.ok = _close(actual, exp, fact.get("tolerance"))

    # ------------------------------------------------------------------ KPI-engine facts
    _KPI_METRIC = {"availability": "availability", "performance": "performance", "quality": "quality_rate",
                   "oee": "oee"}

    def _kpi(self, fact: dict[str, Any], fc: FactCheck, **kw: Any) -> None:
        res = self.kpi.compute(KpiParams(**kw))
        if res.status != "ok":
            fc.actual, fc.method, fc.ok = None, "kpi", fact["value"] is None
            fc.detail = f"status={res.status} {res.missing_inputs or res.warnings or res.undefined_reason}"
            return
        self._cmp(fact, fc, res.value, "kpi")

    def k_kpi_month(self, f: dict[str, Any], fc: FactCheck) -> None:
        s, e = _month(f["params"]["month"])
        self._kpi(f, fc, metric=self._KPI_METRIC[f["params"]["metric"]], line=f["params"]["line_id"], start=s, end=e)

    def k_downtime_month(self, f: dict[str, Any], fc: FactCheck) -> None:
        s, e = _month(f["params"]["month"])
        self._kpi(f, fc, metric=f"{f['params']['category']}_downtime", line=f["params"]["line_id"], start=s, end=e)

    def k_downtime_day(self, f: dict[str, Any], fc: FactCheck) -> None:
        s, e = _day(f["params"]["date"])
        self._kpi(f, fc, metric=f"{f['params']['category']}_downtime", line=f["params"]["line_id"], start=s, end=e)

    def k_scrap_rate_mes(self, f: dict[str, Any], fc: FactCheck) -> None:
        s, e = _month(f["params"]["month"])
        self._kpi(f, fc, metric="scrap_rate", line=f["params"]["line_id"], start=s, end=e)

    def k_defect_rate_lims(self, f: dict[str, Any], fc: FactCheck) -> None:
        s, e = _month(f["params"]["month"])
        self._kpi(f, fc, metric="defect_rate", line=f["params"]["line_id"], start=s, end=e)

    def _window(self, p: dict[str, Any]) -> tuple[datetime, datetime]:
        return datetime.fromisoformat(p["start"][:10]), datetime.fromisoformat(p["end"][:10]) + timedelta(days=1)

    def k_defect_rate_lims_window(self, f: dict[str, Any], fc: FactCheck) -> None:
        s, e = self._window(f["params"])
        self._kpi(f, fc, metric="defect_rate", line=f["params"]["line_id"], start=s, end=e)

    def k_scrap_rate_mes_window(self, f: dict[str, Any], fc: FactCheck) -> None:
        s, e = self._window(f["params"])
        self._kpi(f, fc, metric="scrap_rate", line=f["params"]["line_id"], start=s, end=e)

    def k_line_output(self, f: dict[str, Any], fc: FactCheck) -> None:
        res = self.kpi.compute(KpiParams(metric="output", line=f["params"]["line_id"]))
        key = "produced_qty" if f["params"]["metric"] == "produced_qty" else "good_qty_reported"
        val = res.value if key == "produced_qty" else res.components.get(key)
        self._cmp(f, fc, val, "kpi")

    def k_late_orders_count(self, f: dict[str, Any], fc: FactCheck) -> None:
        site = f["params"].get("site_id")
        if site is None:
            self._kpi(f, fc, metric="late_orders", as_of=self._as_of_end())
            return
        # sales orders carry no site: attribute an order to the site whose lines produce its product
        n = self.scalar(
            "SELECT count(*) FROM main.sales_order so WHERE NOT so._is_duplicate "
            f"AND so.due_date <= DATE {_q(self.as_of)} AND (so.ship_date IS NULL OR so.ship_date > so.due_date) "
            "AND so.product_id IN (SELECT DISTINCT pr.product_id FROM main.production_run pr "
            f"JOIN main.line l ON pr.line_id = l.line_id WHERE l.site_id = {_q(site)})")
        self._cmp(f, fc, n, "sql", "site via producing lines")

    def _as_of_end(self) -> datetime | None:
        # facts state as_of as a calendar date: orders due on that date are due "by as_of"
        return datetime.fromisoformat(self.as_of[:10]) + timedelta(hours=23, minutes=59, seconds=59) if self.as_of else None

    def k_top_downtime_asset(self, f: dict[str, Any], fc: FactCheck) -> None:
        res = self.kpi.compute(KpiParams(metric="unplanned_downtime", site=f["params"]["site_id"],
                                         group_by=["equipment"]))
        rows = [r for r in res.breakdown if r.get("value") is not None and r.get("equipment_id")]
        best = max(rows, key=lambda r: r["value"]) if rows else None
        self._cmp(f, fc, best["equipment_id"] if best else None, "kpi",
                  f"{best['value'] if best else None} min (truth {f['alt_values'].get('minutes')})")

    def k_lowest_availability_line(self, f: dict[str, Any], fc: FactCheck) -> None:
        res = self.kpi.compute(KpiParams(metric="availability", site=f["params"]["site_id"], group_by=["line"]))
        rows = [r for r in res.breakdown if r.get("value") is not None and r.get("line_id")]
        worst = min(rows, key=lambda r: r["value"]) if rows else None
        self._cmp(f, fc, worst["line_id"] if worst else None, "kpi",
                  str({r["line_id"]: round(r["value"], 6) for r in rows}))

    # ------------------------------------------------------------------ reliability
    def _corrective(self, eq: str) -> str:
        return f"FROM main.failure WHERE NOT _is_duplicate AND equipment_id = {_q(eq)}"

    def k_failure_count(self, f: dict[str, Any], fc: FactCheck) -> None:
        res = self.kpi.compute(KpiParams(metric="mtbf", equipment=f["params"]["equipment_id"]))
        n = res.components.get("failures")
        if n is None:
            n = self.scalar("SELECT count(*) " + self._corrective(f["params"]["equipment_id"]))
            self._cmp(f, fc, n, "sql")
        else:
            self._cmp(f, fc, n, "kpi")

    def k_mtbf_hours(self, f: dict[str, Any], fc: FactCheck) -> None:
        res = self.kpi.compute(KpiParams(metric="mtbf", equipment=f["params"]["equipment_id"]))
        n = res.components.get("failures")
        method = "kpi(count)+calendar"
        if n is None:
            n = self.scalar("SELECT count(*) " + self._corrective(f["params"]["equipment_id"]))
            method = "sql(count)+calendar"
        val = f["params"]["period_hours"] / n if n else None
        self._cmp(f, fc, val, method, DEFINITION_NOTES["mtbf_hours"][:60])
        fc.extra["kpi_mtbf_min"] = res.value

    def k_mttr_hours(self, f: dict[str, Any], fc: FactCheck) -> None:
        """Engine MTTR on the generator's basis (WO created -> completed), cross-checked by SQL."""
        eq = f["params"]["equipment_id"]
        sql_v = self.scalar(
            "SELECT avg(date_diff('second', w.created_ts, w.completed_ts)) / 3600.0 FROM main.maintenance_work_order w "
            f"WHERE NOT w._is_duplicate AND w.wo_type = 'corrective' AND w.equipment_id = {_q(eq)} "
            "AND w.completed_ts IS NOT NULL")
        res = self.kpi.compute(KpiParams(metric="mttr", equipment=eq, basis="wo_created_to_completed"))
        kpi_h = res.value / 60.0 if res.value is not None else None
        fc.extra["sql_mttr_hours"] = sql_v
        fc.extra["kpi_time_to_restore_min"] = self.kpi.compute(KpiParams(metric="mttr", equipment=eq)).value
        if kpi_h is None:
            self._cmp(f, fc, sql_v, "sql (kpi insufficient)")
        else:
            self._cmp(f, fc, kpi_h, "kpi(basis=wo_created_to_completed)")

    def k_recurring_failures(self, f: dict[str, Any], fc: FactCheck) -> None:
        p = f["params"]
        n = self.scalar(f"SELECT count(*) {self._corrective(p['equipment_id'])} AND failure_mode = {_q(p['failure_mode'])}")
        self._cmp(f, fc, n, "sql")

    def k_recurring_interval_days(self, f: dict[str, Any], fc: FactCheck) -> None:
        p = f["params"]
        v = self.scalar(
            "SELECT avg(d) FROM (SELECT date_diff('second', lag(detected_ts) OVER (ORDER BY detected_ts), detected_ts) "
            f"/ 86400.0 AS d {self._corrective(p['equipment_id'])} AND failure_mode = {_q(p['failure_mode'])}) t")
        self._cmp(f, fc, v, "sql")

    def k_wo_missing_completion_count(self, f: dict[str, Any], fc: FactCheck) -> None:
        st = f["params"]["status"]
        n = self.scalar("SELECT count(*) FROM main.maintenance_work_order WHERE NOT _is_duplicate "
                        f"AND lower(status) = lower({_q(st)}) AND completed_ts IS NULL")
        self._cmp(f, fc, n, "sql")

    # ------------------------------------------------------------------ events / impact
    def k_event_downtime(self, f: dict[str, Any], fc: FactCheck) -> None:
        p = f["params"]
        v = self.scalar(
            "SELECT sum(duration_min) FROM main.downtime_event WHERE NOT _is_duplicate "
            f"AND equipment_id = {_q(p['equipment_id'])} AND line_id = {_q(p['line_id'])} "
            f"AND start_ts = TIMESTAMP {_q(p['start_utc'].replace('T', ' '))}")
        self._cmp(f, fc, v, "sql")

    def k_lost_units_capacity(self, f: dict[str, Any], fc: FactCheck) -> None:
        p = f["params"]
        rate = self.scalar(f"SELECT nominal_rate_per_hour FROM main.line WHERE line_id = {_q(p['line_id'])}")
        self._cmp(f, fc, None if rate is None else p["duration_min"] / 60.0 * rate, "sql")

    def _param(self, name: str, scope: str) -> Any:
        """Value of a financial parameter, matched by canonical name or any alias in the semantic layer."""
        vals = [v for p, v in self.rows("SELECT parameter, value FROM main.financial_parameter WHERE NOT _is_duplicate "
                                        f"AND scope = {_q(scope)} AND value IS NOT NULL")
                if self.kpi.layer.financial_parameter_key(p) == name or p == name]
        return max(vals) if vals else None

    def k_downtime_cost(self, f: dict[str, Any], fc: FactCheck) -> None:
        p = f["params"]
        rate = self._param("downtime_cost_per_hour", p["line_id"])
        self._cmp(f, fc, None if rate is None else p["duration_min"] / 60.0 * rate, "sql")

    def k_financial_param(self, f: dict[str, Any], fc: FactCheck) -> None:
        p = f["params"]
        self._cmp(f, fc, self._param(p["parameter"], p.get("line_id") or p.get("site_id") or "*"), "sql")

    def k_lost_good_units(self, f: dict[str, Any], fc: FactCheck) -> None:
        p = f["params"]
        s, e = p["start_utc"].replace("T", " "), p["end_utc"].replace("T", " ")
        lines = ", ".join(_q(x) for x in p["line_ids"])
        rows = self.rows(
            "SELECT product_id, sum(date_diff('second', greatest(start_ts, TIMESTAMP " + _q(s) + "), "
            "least(end_ts, TIMESTAMP " + _q(e) + ")) / 60.0 * good_qty / run_time_min) AS lost "
            f"FROM main.production_run WHERE NOT _is_duplicate AND line_id IN ({lines}) "
            f"AND start_ts < TIMESTAMP {_q(e)} AND end_ts > TIMESTAMP {_q(s)} AND run_time_min > 0 GROUP BY product_id")
        self._lost_good[f["id"]] = {r[0]: float(r[1]) for r in rows}
        self._cmp(f, fc, sum(float(r[1]) for r in rows) if rows else None, "sql")

    def k_margin_loss(self, f: dict[str, Any], fc: FactCheck) -> None:
        lost = self._lost_good.get(f["params"]["lost_good_fact"])
        if not lost:
            fc.skipped = "referenced lost_good_units fact unavailable"
            return
        ids = ", ".join(_q(x) for x in lost)
        prices = {r[0]: (r[1], r[2]) for r in self.rows(
            f"SELECT product_id, unit_price, unit_cost FROM main.product WHERE product_id IN ({ids})")}
        val = sum(q * (prices[pid][0] - prices[pid][1]) for pid, q in lost.items() if pid in prices)
        self._cmp(f, fc, val, "sql")

    # ------------------------------------------------------------------ orders
    def _ids(self, ids: list[str]) -> str:
        return ", ".join(_q(x) for x in ids)

    def k_order_value(self, f: dict[str, Any], fc: FactCheck) -> None:
        p = f["params"]
        extra = " AND ship_date IS NULL" if p.get("only_unshipped") else ""
        v = self.scalar(f"SELECT sum(qty * unit_price) FROM main.sales_order WHERE NOT _is_duplicate "
                        f"AND order_id IN ({self._ids(p['order_ids'])}){extra}")
        self._cmp(f, fc, v, "sql")

    def k_penalty_exposure(self, f: dict[str, Any], fc: FactCheck) -> None:
        p = f["params"]
        v = self.scalar(
            f"SELECT sum(qty * unit_price * {float(p['pct_per_day'])} / 100.0 * greatest(0, "
            f"date_diff('day', due_date, coalesce(ship_date, DATE {_q(p['as_of'])})))) FROM main.sales_order "
            f"WHERE NOT _is_duplicate AND order_id IN ({self._ids(p['order_ids'])})")
        self._cmp(f, fc, v, "sql")

    def k_order_set(self, f: dict[str, Any], fc: FactCheck) -> None:
        ids = f["value"]
        late = [r[0] for r in self.rows(
            f"SELECT order_id FROM main.sales_order WHERE NOT _is_duplicate AND order_id IN ({self._ids(ids)}) "
            f"AND due_date <= DATE {_q(self.as_of)} AND (ship_date IS NULL OR ship_date > due_date) ORDER BY 1")]
        fc.actual, fc.method = late, "sql"
        fc.ok = sorted(late) == sorted(ids)
        fc.detail = "checks only that every listed order is late (counterfactual attribution not re-derivable)"

    def k_open_backorders_count(self, f: dict[str, Any], fc: FactCheck) -> None:
        n = self.scalar(f"SELECT count(*) FROM main.sales_order WHERE NOT _is_duplicate "
                        f"AND due_date <= DATE {_q(self.as_of)} AND ship_date IS NULL")
        self._cmp(f, fc, n, "sql")

    # ------------------------------------------------------------------ inventory
    def _stock(self, pid: str, d: str) -> list[list[Any]]:
        return self.rows("SELECT sum(on_hand_qty), sum(safety_stock), count(*) FROM main.inventory_snapshot "
                         f"WHERE NOT _is_duplicate AND product_id = {_q(pid)} AND snapshot_date = DATE {_q(d)}")

    def k_inventory_on_hand(self, f: dict[str, Any], fc: FactCheck) -> None:
        r = self._stock(f["params"]["product_id"], f["params"]["date"])
        self._cmp(f, fc, r[0][0], "sql")

    def k_below_safety_stock(self, f: dict[str, Any], fc: FactCheck) -> None:
        r = self._stock(f["params"]["product_id"], f["params"]["date"])
        oh, ss, n = r[0]
        self._cmp(f, fc, None if not n or oh is None or ss is None else bool(oh < ss), "sql")

    def k_snapshot_missing(self, f: dict[str, Any], fc: FactCheck) -> None:
        r = self._stock(f["params"]["product_id"], f["params"]["date"])
        self._cmp(f, fc, r[0][2] == 0, "sql")

    def k_batches_with_lot(self, f: dict[str, Any], fc: FactCheck) -> None:
        p = f["params"]
        n = self.scalar("SELECT count(DISTINCT batch_id) FROM main.product_batch WHERE NOT _is_duplicate "
                        f"AND line_id = {_q(p['line_id'])} AND material_lot = {_q(p['material_lot'])}")
        self._cmp(f, fc, n, "sql")

    # ------------------------------------------------------------------ sensors
    def k_sensor_daily_max(self, f: dict[str, Any], fc: FactCheck) -> None:
        p = f["params"]
        s, e = _day(p["date_utc"])
        v = self.scalar(f"SELECT max(value) FROM main.sensor_reading WHERE NOT _is_duplicate "
                        f"AND sensor_id = {_q(p['sensor_id'])} AND ts >= TIMESTAMP {_q(s)} AND ts < TIMESTAMP {_q(e)}")
        self._cmp(f, fc, v, "sql")

    def k_sensor_first_exceed(self, f: dict[str, Any], fc: FactCheck) -> None:
        p = f["params"]
        before = datetime.fromisoformat(p["before_utc"])
        start = before - timedelta(days=int(p["lookback_days"]))
        lim = self.scalar(f"SELECT max(normal_max) FROM main.sensor WHERE sensor_id = {_q(p['sensor_id'])}")
        ts = self.scalar(
            "SELECT min(r.ts) FROM main.sensor_reading r JOIN main.sensor s ON r.sensor_id = s.sensor_id "
            f"WHERE NOT r._is_duplicate AND r.sensor_id = {_q(p['sensor_id'])} AND r.ts >= TIMESTAMP {_q(start)} "
            f"AND r.ts < TIMESTAMP {_q(before)} AND r.value > s.normal_max")
        val = str(ts).replace(" ", "T")[:16] if ts is not None else None
        self._cmp(f, fc, val, "sql", f"limit in warehouse={lim} (truth {p['limit']})")
        if lim is None or abs(float(lim) - float(p["limit"])) > 0.01:
            fc.ok = False

    def k_sensor_missing_readings(self, f: dict[str, Any], fc: FactCheck) -> None:
        p = f["params"]
        s, e = p["start_utc"].replace("T", " "), p["end_utc"].replace("T", " ")
        r = self.rows(
            "WITH ss AS (SELECT s.sensor_id FROM main.sensor s JOIN main.equipment eq ON s.equipment_id = eq.equipment_id "
            f"JOIN main.line l ON eq.line_id = l.line_id WHERE l.site_id = {_q(p['site_id'])}) "
            "SELECT (SELECT count(*) FROM ss), (SELECT count(*) FROM main.sensor_reading r WHERE NOT r._is_duplicate "
            f"AND r.sensor_id IN (SELECT sensor_id FROM ss) AND r.ts >= TIMESTAMP {_q(s)} AND r.ts < TIMESTAMP {_q(e)})")
        n_sensors, present = r[0]
        hours = (datetime.fromisoformat(p["end_utc"]) - datetime.fromisoformat(p["start_utc"])).total_seconds() / 3600
        self._cmp(f, fc, int(n_sensors * hours - present), "sql", f"{n_sensors} sensors x {hours:g} h")

    # ------------------------------------------------------------------ documents
    def k_doc_stated_value(self, f: dict[str, Any], fc: FactCheck) -> None:
        p = f["params"]
        fname = p["file"].split("/")[-1]
        con = self.factory()
        try:  # meta.document_chunks is deliberately not exposed to generated SQL; read it directly
            texts = [r[0] for r in con.execute(
                "SELECT text FROM meta.document_chunks WHERE source_file = ? AND page = ?", [fname, int(p["page"])]
            ).fetchall()]
        finally:
            con.close()
        val = str(f["value"])
        import re
        found = any(re.search(rf"(?<![\d.,]){re.escape(val)}(?![\d])", t) for t in texts)
        fc.actual, fc.method = (f["value"] if found else None), "doc"
        fc.ok = found
        fc.detail = f"{len(texts)} chunk(s) on page {p['page']}"
        if self.doc_index is not None:
            hits = self.doc_index.search(f"{p['quantity']} {fname}", k=5, filters={"source_file": fname})
            fc.extra["doc_index_hit_pages"] = [h.chunk.page for h in hits]


def summarize(checks: list[FactCheck]) -> dict[str, Any]:
    by_kind: dict[str, dict[str, int]] = {}
    for c in checks:
        d = by_kind.setdefault(c.kind, {"ok": 0, "fail": 0, "skip": 0})
        d["skip" if c.skipped else ("ok" if c.ok else "fail")] += 1
    n_ok = sum(1 for c in checks if c.ok and not c.skipped)
    n_skip = sum(1 for c in checks if c.skipped)
    return {"total": len(checks), "matched": n_ok, "mismatched": len(checks) - n_ok - n_skip, "skipped": n_skip,
            "by_kind": by_kind}
