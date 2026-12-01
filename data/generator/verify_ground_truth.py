#!/usr/bin/env python
"""Independent re-computation of ground-truth facts from the RAW files.

Uses only pandas + the Python standard library (no generator internals, no backend code).
Inputs: ``<data>/raw/*`` plus ``<data>/ground_truth/{conventions,entity_alias_truth,facts}.json``.
The conventions file states how each source serialises its data (headers, timestamp modes, value
vocabularies) -- the same knowledge a data engineer would write down after profiling the files.
Time-zone offsets for "local" timestamps are detected from the HEADER text (e.g. "(UTC+4)") or
from the value itself; they are not taken from the conventions file.

Exit code 0 when every verifiable fact reproduces within tolerance.

    .venv/bin/python data/generator/verify_ground_truth.py --data data/demo
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pandas as pd

TS_FIELDS_UTC_NAIVE = True


class Data:
    def __init__(self, root: Path):
        self.root = root
        self.raw = root / "raw"
        gt = root / "ground_truth"
        self.conv = json.loads((gt / "conventions.json").read_text(encoding="utf-8"))
        self.aliases = json.loads((gt / "entity_alias_truth.json").read_text(encoding="utf-8"))["aliases"]
        self.facts = json.loads((gt / "facts.json").read_text(encoding="utf-8"))["facts"]
        self.as_of = date.fromisoformat(self.conv["as_of"])
        self.site_off = {s["site_id"]: s["utc_offset_h"] for s in self.conv["sites"]}
        self._alias_global: dict[tuple[str, str], str] = {}
        self._alias_src: dict[tuple[str, str, str], str] = {}
        for a in self.aliases:
            if a["canonical_id"]:
                self._alias_global[(a["entity_type"], a["alias"])] = a["canonical_id"]
            for s in a["sources"]:
                if s["context_resolution"]:
                    self._alias_src[(a["entity_type"], a["alias"], s["source"])] = s["context_resolution"]
        self.cache: dict[str, pd.DataFrame] = {}

    # -------------------------------------------------------------- reading
    def resolve(self, etype: str, raw: Any, source: str) -> Any:
        if raw is None or (isinstance(raw, float) and math.isnan(raw)):
            return None
        raw = str(raw)
        return self._alias_src.get((etype, raw, source)) or self._alias_global.get((etype, raw)) or raw

    @staticmethod
    def header_offset(header: str) -> int | None:
        m = re.search(r"(?:UTC|GMT)\s*([+-]\s*\d{1,2})", header)
        if m:
            return int(m.group(1).replace(" ", ""))
        if re.search(r"\b(?:UTC|GMT)\b", header):
            return 0
        return None

    def read_part(self, fs: dict[str, Any]) -> pd.DataFrame:
        path = self.raw / fs["file"]
        fmt = fs["fmt"]
        if fmt == "csv":
            df = pd.read_csv(path, sep=fs["sep"], skiprows=fs["header_row_index"], dtype=str, keep_default_na=False,
                             na_values=[""])
        elif fmt == "xlsx":
            df = pd.read_excel(path, sheet_name=fs["sheet"], header=fs["header_row_index"])
        elif fmt == "json":
            obj = json.loads(path.read_text(encoding="utf-8"))
            recs = obj
            for part in (fs["json_root"].split(".") if fs["json_root"] else []):
                recs = recs[part]
            df = pd.json_normalize(recs)
        elif fmt == "jsonl":
            df = pd.json_normalize([json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x])
        elif fmt == "parquet":
            df = pd.read_parquet(path)
        else:
            raise ValueError(fmt)
        if fs.get("unit_row"):
            df = df.iloc[1:]                                        # unit row directly under the header
        if fs.get("footer_rows"):
            df = df.iloc[: len(df) - len(fs["footer_rows"])]
        for h, v in (fs.get("const_columns") or {}).items():       # stacked record types: keep this one
            df = df[df[h] == v]
        df = df.drop_duplicates().reset_index(drop=True)          # convention: drop exact duplicates
        src = f"{fs['file']}{'#' + fs['sheet'] if fs['sheet'] else ''}"
        out = pd.DataFrame(index=df.index)
        inv_cols = fs["columns"]
        for field, header in inv_cols.items():
            col = df[header]
            vm = fs["value_maps"].get(field)
            if vm:
                inv = {v: k for k, v in vm.items()}
                col = col.map(lambda v, inv=inv: inv.get(v, v))
            if field in fs["ts"]:
                col = self.parse_ts(col, fs["ts"][field], header)
            elif field in ("equipment_id", "from_equipment_id", "to_equipment_id"):
                col = col.map(lambda v, h=header: self.resolve("equipment", v, f"{src}:{h}"))
            elif field == "line_id":
                col = col.map(lambda v, h=header: self.resolve("line", v, f"{src}:{h}"))
            elif field == "site_id":
                col = col.map(lambda v, h=header: self.resolve("site", v, f"{src}:{h}"))
            elif field == "product_id":
                col = col.map(lambda v: str(v).strip().upper() if v is not None and v == v else None)
            out[field] = col.values
        return out

    def parse_ts(self, col: pd.Series, tf: dict[str, Any], header: str) -> pd.Series:
        mode, fmt = tf["mode"], tf["fmt"]
        if mode == "iso_offset" or mode == "iso_z":
            return pd.to_datetime(col, utc=True, format="ISO8601").dt.tz_convert(None)
        if mode == "epoch_ms":
            return pd.to_datetime(pd.to_numeric(col), unit="ms")
        if mode == "arrow_utc":
            return pd.to_datetime(col, utc=True).dt.tz_convert(None)
        if mode in ("excel_utc", "excel_local", "text_local", "text_utc"):
            ts = pd.to_datetime(col, format=fmt) if fmt else pd.to_datetime(col)
            off = self.header_offset(header)
            if off is None:
                raise ValueError(f"no time-zone marker in header {header!r}")
            return ts - pd.Timedelta(hours=off)
        if mode in ("date_text", "excel_date"):
            return (pd.to_datetime(col, format=fmt) if fmt else pd.to_datetime(col)).dt.date
        raise ValueError(mode)

    def ds(self, dataset: str) -> pd.DataFrame:
        if dataset not in self.cache:
            parts = [self.read_part(fs) for fs in self.conv["files"] if fs["dataset"] == dataset]
            self.cache[dataset] = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()
        return self.cache[dataset]

    # -------------------------------------------------------------- canonical helpers
    def lines(self) -> pd.DataFrame:
        ln = self.ds("line").copy()
        ln["nominal_rate_per_hour"] = pd.to_numeric(ln["nominal_rate_per_hour"], errors="coerce")
        return ln.set_index("line_id")

    def off_line(self, line_id: str) -> int:
        return self.site_off[self.lines().at[line_id, "site_id"]]

    def runs(self) -> pd.DataFrame:
        if "_runs" not in self.cache:
            r = self.ds("production_run").copy()
            for c in ("planned_time_min", "run_time_min", "produced_qty", "good_qty", "scrap_qty", "planned_qty"):
                if c in r:
                    r[c] = pd.to_numeric(r[c])
            offs = r.line_id.map(self.off_line)
            r["local_start"] = r.start + pd.to_timedelta(offs, unit="h")
            r["local_date"] = r.local_start.dt.date
            r["month"] = r.local_start.dt.strftime("%Y-%m")
            r["month_utc"] = r.start.dt.strftime("%Y-%m")
            self.cache["_runs"] = r
        return self.cache["_runs"]

    def downtime(self) -> pd.DataFrame:
        if "_dt" not in self.cache:
            d = self.ds("downtime").copy()
            d["duration_min"] = pd.to_numeric(d["duration_min"])
            offs = d.line_id.map(self.off_line)
            d["local_start"] = d.start + pd.to_timedelta(offs, unit="h")
            d["local_date"] = d.local_start.dt.date
            d["utc_date"] = d.start.dt.date
            d["month"] = d.local_start.dt.strftime("%Y-%m")
            d["month_utc"] = d.start.dt.strftime("%Y-%m")
            self.cache["_dt"] = d
        return self.cache["_dt"]

    def wos(self) -> pd.DataFrame:
        w = self.ds("work_order")
        return w

    def sensors(self) -> pd.DataFrame:
        if "_sr" not in self.cache:
            s = self.ds("sensor_reading").copy()
            s["value"] = pd.to_numeric(s["value"])
            s = s[s.value < 9999.0]
            u = s.unit.astype(str)
            v = s.value.astype(float)
            v = v.where(~u.isin(["°F", "degF", "F"]), (v - 32) * 5 / 9)
            v = v.where(~u.isin(["psi"]), v / 14.5037738)
            v = v.where(~u.isin(["MPa"]), v * 10.0)
            s["c"] = v
            self.cache["_sr"] = s
        return self.cache["_sr"]

    def orders(self) -> pd.DataFrame:
        if "_o" not in self.cache:
            o = self.ds("sales_order").copy()
            o["qty"] = pd.to_numeric(o.qty)
            o["unit_price"] = pd.to_numeric(o.unit_price)
            prod = self.ds("product").set_index("product_id")
            o["site_id"] = o.product_id.map(prod["site_id"])
            o["late"] = (o.due_date <= self.as_of) & (o.ship_date.isna() | (o.ship_date > o.due_date))
            self.cache["_o"] = o
        return self.cache["_o"]

    def finance(self, parameter: str, scope_entity: str, etype: str) -> float | None:
        f = self.ds("financial").copy()
        f = f[f.parameter == parameter]
        src = next(fs for fs in self.conv["files"] if fs["dataset"] == "financial")["file"] + ":scope"
        for r in f.itertuples():
            if self.resolve(etype, r.scope, src) == scope_entity:
                return float(r.value)
        return None

    def kpi(self, r: pd.DataFrame, line_id: str) -> dict[str, float]:
        nom = float(self.lines().at[line_id, "nominal_rate_per_hour"])
        a = r.run_time_min.sum() / r.planned_time_min.sum()
        p = r.produced_qty.sum() / (r.run_time_min.sum() / 60 * nom)
        q = r.good_qty.sum() / r.produced_qty.sum()
        return dict(availability=a, performance=p, quality=q, oee=a * p * q)

    # -------------------------------------------------------------- fact kinds
    def compute(self, f: dict[str, Any]) -> Any:
        k, p = f["kind"], f["params"]
        if k == "kpi_month":
            r = self.runs()
            col = "month" if p["basis"] == "local" else "month_utc"
            return self.kpi(r[(r.line_id == p["line_id"]) & (r[col] == p["month"])], p["line_id"])[p["metric"]]
        if k == "downtime_month":
            d = self.downtime()
            col = "month" if p["basis"] == "local" else "month_utc"
            return int(d[(d.line_id == p["line_id"]) & (d[col] == p["month"]) & (d.category == p["category"])
                         ].duration_min.sum())
        if k == "downtime_day":
            d = self.downtime()
            col = "local_date" if p["basis"] == "local" else "utc_date"
            return int(d[(d.line_id == p["line_id"]) & (d[col] == date.fromisoformat(p["date"])) & (
                d.category == p["category"])].duration_min.sum())
        if k == "event_downtime":
            d = self.downtime()
            t = pd.Timestamp(p["start_utc"])
            m = d[(d.line_id == p["line_id"]) & (d.equipment_id == p["equipment_id"]) & (d.start == t)]
            return int(m.duration_min.iloc[0]) if len(m) else None
        if k == "line_output":
            r = self.runs()
            return int(r[r.line_id == p["line_id"]][p["metric"]].sum())
        if k in ("failure_count", "mtbf_hours", "mttr_hours"):
            w = self.wos()
            g = w[(w.equipment_id == p["equipment_id"]) & (w.wo_type == "corrective")]
            if k == "failure_count":
                return len(g)
            if k == "mtbf_hours":
                return p["period_hours"] / len(g)
            u = g[g.completed.notna()]
            return float(((u.completed - u.created).dt.total_seconds() / 3600).mean())
        if k == "defect_rate_lims":
            i = self.ds("inspection").copy()
            i = i[(i.line_id == p["line_id"]) & (pd.to_datetime(i.inspected_date).dt.strftime("%Y-%m") == p["month"])]
            return pd.to_numeric(i.defect_qty).sum() / pd.to_numeric(i.inspected_qty).sum()
        if k == "defect_rate_lims_window":
            i = self.ds("inspection").copy()
            a, b = date.fromisoformat(p["start"]), date.fromisoformat(p["end"])
            i = i[(i.line_id == p["line_id"]) & (i.inspected_date >= a) & (i.inspected_date <= b)]
            return pd.to_numeric(i.defect_qty).sum() / pd.to_numeric(i.inspected_qty).sum()
        if k == "scrap_rate_mes":
            r = self.runs()
            r = r[(r.line_id == p["line_id"]) & (r.month == p["month"])]
            return r.scrap_qty.sum() / r.produced_qty.sum()
        if k == "scrap_rate_mes_window":
            r = self.runs()
            a, b = date.fromisoformat(p["start"]), date.fromisoformat(p["end"])
            r = r[(r.line_id == p["line_id"]) & (r.local_date >= a) & (r.local_date <= b)]
            return r.scrap_qty.sum() / r.produced_qty.sum()
        if k == "batches_with_lot":
            r = self.runs()
            return int(((r.line_id == p["line_id"]) & (r.material_lot == p["material_lot"])).sum())
        if k in ("inventory_on_hand", "below_safety_stock", "snapshot_missing"):
            inv = self.ds("inventory")
            m = inv[(inv.product_id == p["product_id"]) & (inv.snapshot_date == date.fromisoformat(p["date"]))]
            if k == "snapshot_missing":
                return len(m) == 0
            if k == "inventory_on_hand":
                return int(pd.to_numeric(m.on_hand_qty).iloc[0])
            return bool(float(m.on_hand_qty.iloc[0]) < float(m.safety_stock.iloc[0]))
        if k == "late_orders_count":
            o = self.orders()
            if p.get("site_id"):
                o = o[o.site_id == p["site_id"]]
            return int(o.late.sum())
        if k == "open_backorders_count":
            o = self.orders()
            return int(((o.due_date <= self.as_of) & o.ship_date.isna()).sum())
        if k == "order_set":
            o = self.orders().set_index("order_id")
            return sorted(i for i in f["value"] if bool(o.at[str(i), "late"]))
        if k == "order_value":
            o = self.orders().set_index("order_id").loc[[str(i) for i in p["order_ids"]]]
            if p["only_unshipped"]:
                o = o[o.ship_date.isna()]
            return float((o.qty * o.unit_price).sum())
        if k == "penalty_exposure":
            if p["pct_per_day"] is None:
                return None
            o = self.orders().set_index("order_id").loc[[str(i) for i in p["order_ids"]]]
            tot = 0.0
            for r in o.itertuples():
                end = self.as_of if pd.isna(r.ship_date) else r.ship_date
                tot += r.qty * r.unit_price * p["pct_per_day"] / 100 * max(0, (end - r.due_date).days)
            return tot
        if k == "lost_units_capacity":
            return p["duration_min"] / 60 * float(self.lines().at[p["line_id"], "nominal_rate_per_hour"])
        if k == "downtime_cost":
            rate = self.finance("downtime_cost_per_hour", p["line_id"], "line")
            return None if rate is None else p["duration_min"] / 60 * rate
        if k == "lost_good_units":
            r = self.runs()
            a, b = pd.Timestamp(p["start_utc"]), pd.Timestamp(p["end_utc"])
            tot = 0.0
            for x in r[r.line_id.isin(p["line_ids"])].itertuples():
                ov = max(0.0, (min(b, x.end) - max(a, x.start)).total_seconds() / 60)
                if ov > 0 and x.run_time_min > 0:
                    tot += ov * x.good_qty / x.run_time_min
            return tot
        if k == "margin_loss":
            lf = next(x for x in self.facts if x["id"] == p["lost_good_fact"])["params"]
            r = self.runs()
            a, b = pd.Timestamp(lf["start_utc"]), pd.Timestamp(lf["end_utc"])
            prod = self.ds("product").set_index("product_id")
            tot = 0.0
            for x in r[r.line_id.isin(lf["line_ids"])].itertuples():
                ov = max(0.0, (min(b, x.end) - max(a, x.start)).total_seconds() / 60)
                if ov > 0 and x.run_time_min > 0:
                    m = float(prod.at[x.product_id, "unit_price"]) - float(prod.at[x.product_id, "unit_cost"])
                    tot += ov * x.good_qty / x.run_time_min * m
            return tot
        if k == "sensor_daily_max":
            s = self.sensors()
            m = s[(s.sensor_id == p["sensor_id"]) & (s.ts.dt.date == date.fromisoformat(p["date_utc"]))]
            return round(float(m.c.max()), 2)
        if k == "sensor_first_exceed":
            s = self.sensors()
            t = pd.Timestamp(p["before_utc"])
            m = s[(s.sensor_id == p["sensor_id"]) & (s.ts < t) & (s.ts >= t - pd.Timedelta(days=p["lookback_days"]))
                  & (s.c > p["limit"])]
            return None if m.empty else m.ts.min().strftime("%Y-%m-%dT%H:%M")
        if k == "top_downtime_asset":
            d = self.downtime()
            ln = self.lines()
            d = d[(d.line_id.map(ln["site_id"]) == p["site_id"]) & (d.category == "unplanned")]
            d = d.drop_duplicates(["equipment_id", "start"])
            return str(d.groupby("equipment_id").duration_min.sum().idxmax())
        if k == "lowest_availability_line":
            r = self.runs()
            ln = self.lines()
            av = {}
            for lid in ln[ln.site_id == p["site_id"]].index:
                rr = r[r.line_id == lid]
                if len(rr):
                    av[lid] = rr.run_time_min.sum() / rr.planned_time_min.sum()
            return min(av, key=av.get)
        if k == "recurring_failures":
            w = self.wos()
            return int(((w.equipment_id == p["equipment_id"]) & (w.failure_mode == p["failure_mode"]) &
                        (w.wo_type == "corrective")).sum())
        if k == "recurring_interval_days":
            w = self.wos()
            g = w[(w.equipment_id == p["equipment_id"]) & (w.failure_mode == p["failure_mode"]) &
                  (w.wo_type == "corrective")].sort_values("created")
            return float(g.created.diff().dt.total_seconds().dropna().mean() / 86400)
        if k == "wo_missing_completion_count":
            w = self.wos()
            return int(((w.status == "completed") & w.completed.isna()).sum())
        if k == "sensor_missing_readings":
            s = self.ds("sensor_reading")
            sens = self.ds("sensor")
            eq = self.ds("equipment").set_index("equipment_id")
            site_sensors = sens[sens.equipment_id.map(eq["site_id"]) == p["site_id"]].sensor_id.tolist()
            a, b = pd.Timestamp(p["start_utc"]), pd.Timestamp(p["end_utc"])
            hours = int((b - a).total_seconds() // 3600)
            present = s[s.sensor_id.isin(site_sensors) & (s.ts >= a) & (s.ts < b)]
            return len(site_sensors) * hours - len(present)
        if k == "financial_param":
            if "line_id" in p:
                return self.finance(p["parameter"], p["line_id"], "line")
            return self.finance(p["parameter"], p["site_id"], "site")
        return NotImplemented


def compare(expected: Any, got: Any, tol: float | None) -> bool:
    if expected is None or got is None:
        return expected is None and got is None
    if isinstance(expected, bool) or isinstance(got, bool):
        return bool(expected) == bool(got)
    if isinstance(expected, (int, float)) and isinstance(got, (int, float)):
        return abs(float(expected) - float(got)) <= (tol if tol is not None else 1e-9) + 1e-9
    if isinstance(expected, list):
        return sorted(map(str, expected)) == sorted(map(str, got))
    return str(expected) == str(got)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True, type=Path)
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)
    d = Data(a.data)
    # sanity: every raw table loads
    loaded = {ds: len(d.ds(ds)) for ds in sorted({fs["dataset"] for fs in d.conv["files"]})}
    stats: dict[str, int] = defaultdict(int)
    failures = []
    for f in d.facts:
        if not f["verifiable_by_script"]:
            stats["skipped_not_scriptable"] += 1
            continue
        got = d.compute(f)
        if got is NotImplemented:
            stats["skipped_kind"] += 1
            continue
        if compare(f["value"], got, f["tolerance"]):
            stats["ok"] += 1
        else:
            stats["mismatch"] += 1
            failures.append(dict(id=f["id"], kind=f["kind"], params=f["params"], expected=f["value"], got=got))
    print(json.dumps(dict(data=str(a.data), tables_loaded=loaded, facts=len(d.facts), **stats), indent=1,
                     default=str))
    for x in failures[:50]:
        print("MISMATCH", json.dumps(x, default=str, ensure_ascii=False))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
