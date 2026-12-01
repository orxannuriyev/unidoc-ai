"""Render the simulated world into messy, source-system-specific raw files.

Each :class:`~generator.model.FileSpec` describes one table in one file/sheet:
which canonical fields go to which header, how timestamps are serialised, which
vocabulary is used for categories and which identifier *style* the source uses
for entities.  The writer is generic; all variant-specific behaviour lives in the
specs.  Data-quality issues injected while writing (duplicates, blanked values,
dropped rows, formatting noise) are recorded with their exact file/sheet/row so
that ``ground_truth/data_issues.json`` can point at them.

Row numbering conventions (also documented in DATA_MODEL.md):
  * ``row``           1-based data row, header and title rows excluded
                      (= the canonical ``_source_row`` contract).
  * ``physical_row``  1-based line (CSV) / Excel row number incl. title + header rows.
  * ``json_pointer``  RFC 6901 pointer for JSON sources; parquet uses 0-based ``row_index``.
"""
from __future__ import annotations

import json
import zlib
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from .model import FileSpec, VariantSpec
from .sim import SimState

XLSX_CREATED = datetime(2026, 11, 30, 23, 0, 0)


class AliasLog:
    """Collects every raw identifier string emitted for an entity, per source."""

    def __init__(self) -> None:
        self.items: dict[tuple[str, str], dict[str, Any]] = {}

    def add(self, entity_type: str, raw: Any, canonical: str, source: str) -> None:
        if raw is None or (isinstance(raw, float) and np.isnan(raw)):
            return
        key = (entity_type, str(raw))
        it = self.items.setdefault(key, dict(entity_type=entity_type, alias=str(raw), by_source={}))
        it["by_source"].setdefault(source, set()).add(canonical)


class Writer:
    def __init__(self, state: SimState, out_raw: Path):
        self.st = state
        self.spec: VariantSpec = state.spec
        self.out = out_raw
        self.issues: list[dict[str, Any]] = []
        self.locators: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
        self.aliases = AliasLog()
        self.sheets: dict[str, list[tuple[FileSpec, pd.DataFrame]]] = defaultdict(list)
        self._row_offset: dict[int, int] = {}   # id(FileSpec) -> rows of earlier specs in the same CSV/JSONL file

    # ------------------------------------------------------------ helpers
    def rng_for(self, key: str) -> np.random.Generator:
        return np.random.default_rng([self.spec.seed, zlib.crc32(key.encode())])

    def issue(self, issue_type: str, fs: FileSpec | None, detail: str, *, rows: list[dict[str, Any]] | None = None,
              scenario: str | None = None, severity: str = "medium", **extra: Any) -> None:
        self.issues.append(dict(
            issue_id=f"I{len(self.issues) + 1:03d}", issue_type=issue_type, file=fs.file if fs else None,
            sheet=fs.sheet if fs else None, detail=detail, rows=rows or [], scenario=scenario, severity=severity,
            **extra,
        ))

    def id_value(self, kind: str, canonical: Any, repr_key: str | None, rng: np.random.Generator | None = None) -> Any:
        spec = self.spec
        if canonical is None or (isinstance(canonical, float) and np.isnan(canonical)):
            return None
        repr_key = repr_key or "canonical"
        if repr_key == "canonical":
            return canonical
        if kind == "equipment":
            e = spec.eq(canonical)
            if repr_key == "cmms_code":
                return e.cmms_code
            if repr_key == "local_name":
                return e.local_name
            if repr_key == "mixed_local":
                if e.local_code and rng is not None and rng.random() < 0.4:
                    return e.local_code
                return e.local_name
        if kind == "line":
            ln = spec.line(canonical)
            if repr_key == "mes_code":
                return ln.mes_code or ln.line_id
            if repr_key == "line_name":
                return ln.name
            if repr_key.startswith("alias:"):
                i = int(repr_key.split(":")[1])
                return ln.aliases[i] if len(ln.aliases) > i else ln.line_id
        if kind == "site":
            s = spec.site(canonical)
            if repr_key == "site_name":
                return s.name
            if repr_key.startswith("alias:"):
                i = int(repr_key.split(":")[1])
                return s.aliases[i] if len(s.aliases) > i else s.site_id
        raise ValueError(f"unknown id repr {kind}/{repr_key}")

    # ------------------------------------------------------- datasets
    def dataset(self, key: str) -> pd.DataFrame:
        st, spec = self.st, self.spec
        if key == "site":
            return st.sites.assign(_key=st.sites.site_id)
        if key == "line":
            df = st.lines.copy()
            df["nominal_rate_per_hour"] = df["nominal_rate_per_hour"].astype(object).where(
                df["nominal_rate_per_hour"].notna(), None)
            return df.assign(_key=df.line_id)
        if key == "equipment":
            return st.equipment.assign(_key=st.equipment.equipment_id)
        if key == "dependency":
            df = st.dependencies.copy()
            return df.assign(_key=df.from_equipment_id + ">" + df.to_equipment_id)
        if key == "component":
            return st.components.assign(_key=st.components.component_id)
        if key == "sensor":
            return st.sensors.assign(_key=st.sensors.sensor_id)
        if key == "operator":
            return st.operators.assign(_key=st.operators.operator_id)
        if key == "product":
            return st.products.assign(_key=st.products.product_id)
        if key == "customer":
            return st.customers.assign(_key=st.customers.customer_id)
        if key == "financial":
            df = st.finance.copy()
            return df.assign(_key=df.parameter + "@" + df.scope)
        if key == "production_run":
            df = st.runs.copy()
            return df.assign(_key=df.run_id)
        if key == "inspection":
            df = st.inspections.copy()
            df["defect_pct"] = (df.defect_qty / df.inspected_qty * 100).round(2)
            df["inspected_date"] = df["local_date"]
            return df.assign(_key=df.inspection_id)
        if key == "inventory":
            df = st.inventory.copy()
            return df.assign(_key=df.product_id + "@" + df.snapshot_date.astype(str))
        if key == "sales_order":
            df = st.orders.copy()
            return df.assign(_key=df.order_id)
        if key == "downtime":
            df = st.downtime.copy()
            fk2wo = dict(zip(st.work_orders.failure_key.dropna().astype(int), st.work_orders.loc[
                st.work_orders.failure_key.notna(), "wo_id"]))
            df["wo_id"] = [fk2wo.get(int(k)) if k is not None and not pd.isna(k) else None for k in df.failure_key]
            return df.assign(_key=df.downtime_id)
        if key == "work_order":
            df = st.work_orders.copy()
            comp_names = dict(zip(st.components.component_id, st.components.name))
            df["component_name"] = df["component_id"].map(comp_names)
            df["equipment_name"] = df["equipment_id"].map(lambda x: spec.eq(x).name)
            df["equipment_location"] = df["equipment_id"].map(
                lambda x: f"{(spec.site_of_eq(x).aliases or (spec.site_of_eq(x).name,))[0]} / "
                          f"{spec.line(spec.eq(x).line_id).name}")
            return df.assign(_key=df.wo_id)
        if key == "sensor_reading":
            df = st.sensor_readings
            return df.assign(_key=np.arange(len(df)))
        raise KeyError(key)

    # ------------------------------------------------------- formatting
    def fmt_ts(self, series: pd.Series, offsets: pd.Series | None, tf) -> pd.Series:
        mode = tf.mode

        def one(v, off):
            if v is None or (isinstance(v, float) and np.isnan(v)) or v is pd.NaT:
                return None
            if isinstance(v, pd.Timestamp):
                v = v.to_pydatetime()
            if mode in ("date_text",):
                d = v if isinstance(v, date) and not isinstance(v, datetime) else v.date()
                return d.strftime(tf.fmt or "%Y-%m-%d")
            if mode == "excel_date":
                return v if isinstance(v, date) and not isinstance(v, datetime) else v.date()
            local = v + timedelta(hours=int(off)) if off is not None else v
            if mode == "iso_offset":
                sign = "+" if off >= 0 else "-"
                return local.strftime("%Y-%m-%dT%H:%M:%S") + f"{sign}{abs(int(off)):02d}:00"
            if mode == "iso_z":
                return v.strftime("%Y-%m-%dT%H:%M:%SZ")
            if mode == "excel_utc":
                return v
            if mode == "excel_local":
                return local
            if mode == "text_local":
                return local.strftime(tf.fmt)
            if mode == "text_utc":
                return v.strftime(tf.fmt)
            if mode == "epoch_ms":
                return int((v - datetime(1970, 1, 1)).total_seconds() * 1000)
            if mode == "arrow_utc":
                return v
            raise ValueError(mode)

        offs = offsets if offsets is not None else pd.Series([0] * len(series), index=series.index)
        return pd.Series([one(v, o) for v, o in zip(series.tolist(), offs.tolist())], index=series.index,
                         dtype=object)

    def render(self, fs: FileSpec) -> pd.DataFrame:
        """Canonical dataset -> source-shaped DataFrame (still with _key)."""
        df = self.dataset(fs.dataset)
        for k, v in fs.row_filter.items():
            df = df[df[k] == v]
        df = df.reset_index(drop=True)
        rng = self.rng_for(fs.file + (fs.sheet or "") + "ids")
        out = pd.DataFrame(index=df.index)
        out["_key"] = df["_key"].values
        for header, value in fs.const_columns.items():
            out[header] = value
        offsets = df["tz_offset_h"] if "tz_offset_h" in df.columns else None
        kind_of = {"equipment_id": "equipment", "from_equipment_id": "equipment", "to_equipment_id": "equipment",
                   "line_id": "line", "site_id": "site"}
        for field, header in fs.columns.items():
            if field not in df.columns:
                raise KeyError(f"{fs.file}: dataset {fs.dataset} has no field {field}")
            col = df[field]
            if field in fs.ts:
                col = self.fmt_ts(col, offsets, fs.ts[field])
            elif field in kind_of and fs.dataset not in ("sensor_reading",):
                kind = kind_of[field]
                rep = fs.id_repr.get(field)
                vals = [self.id_value(kind, v, rep, rng) for v in col.tolist()]
                canon = col.tolist()
                for raw, c in zip(vals, canon):
                    if c is not None and not (isinstance(c, float) and np.isnan(c)):
                        self.aliases.add(kind, raw, c, f"{fs.file}{'#' + fs.sheet if fs.sheet else ''}:{header}")
                col = pd.Series(vals, index=df.index, dtype=object)
            if field in fs.value_maps:
                vm = fs.value_maps[field]
                col = col.map(lambda v, vm=vm: vm.get(v, v) if v is not None and not (
                    isinstance(v, float) and np.isnan(v)) else v)
            if field in fs.float_decimals:
                col = col.astype(float).round(fs.float_decimals[field])
            out[header] = col.values
        return out

    # ------------------------------------------------------- injections
    def inject(self, fs: FileSpec, df: pd.DataFrame) -> pd.DataFrame:
        spec, st = self.spec, self.st
        rng = self.rng_for(fs.file + (fs.sheet or "") + "inject")
        hdr = fs.columns
        if fs.dataset == "work_order" and "completed" in hdr:
            blank = set(st.work_orders.loc[st.work_orders.completion_blanked, "wo_id"])
            m = df["_key"].isin(blank)
            df.loc[m, hdr["completed"]] = None
            self._pending_rows = ("wo_blank", fs, df.index[m].tolist())
        if fs.dataset == "inventory":
            for md in spec.scenarios.missing:
                if md.inventory_missing:
                    pid, d = md.inventory_missing
                    key = f"{pid}@{d}"
                    if key in set(df["_key"]):
                        df = df[df["_key"] != key].reset_index(drop=True)
                        self.issue("missing_record", fs, f"Daily inventory snapshot for {pid} on {d} is missing "
                                   f"(no row).", scenario=md.sid, missing_key={"product_id": pid, "date": str(d)})
        if fs.dataset == "sales_order" and spec.sales_code_noise_rows and "product_id" in hdr:
            col = hdr["product_id"]
            idx = sorted(rng.choice(len(df), size=spec.sales_code_noise_rows, replace=False).tolist())
            for i in idx:
                df.at[i, col] = f" {str(df.at[i, col]).lower()} "
            self._noise_rows = (fs, idx)
        if fs.dataset == "sensor_reading":
            st_r = st.sensor_readings
            keep = ~st_r["in_gap"].to_numpy()
            df = df[keep].reset_index(drop=True)
        if fs.duplicate_rows:
            n = len(df)
            idx = sorted(rng.choice(n, size=fs.duplicate_rows, replace=False).tolist())
            parts = []
            prev = 0
            for i in idx:
                parts.append(df.iloc[prev:i + 1])
                parts.append(df.iloc[i:i + 1])
                prev = i + 1
            parts.append(df.iloc[prev:])
            df = pd.concat(parts, ignore_index=True)
            dup_pos = [i + k + 1 for k, i in enumerate(idx)]  # 0-based positions of the duplicates
            self._dups = (fs, dup_pos)
        return df

    # ------------------------------------------------------- writing
    def write_all(self) -> None:
        self.out.mkdir(parents=True, exist_ok=True)
        by_file: dict[str, list[FileSpec]] = defaultdict(list)
        for fs in self.spec.files:
            by_file[fs.file].append(fs)
        for file, specs in by_file.items():
            rendered = []
            fmt = specs[0].fmt
            for fs in specs:
                self._pending_rows = None
                self._noise_rows = None
                self._dups = None
                if fmt == "csv" and rendered:
                    # several record types stacked in one CSV export (union of columns)
                    self._row_offset[id(fs)] = sum(len(d) for _, d in rendered)
                df = self.inject(fs, self.render(fs))
                rendered.append((fs, df))
                self._record_locators(fs, df)
                self._record_injected(fs, df)
            path = self.out / file
            path.parent.mkdir(parents=True, exist_ok=True)
            if fmt == "csv":
                if len(rendered) > 1:
                    self._write_csv_union(path, rendered)
                else:
                    self._write_csv(path, rendered[0][0], rendered[0][1])
            elif fmt == "xlsx":
                self._write_xlsx(path, rendered)
            elif fmt in ("json", "jsonl"):
                self._write_json(path, rendered[0][0], rendered[0][1])
            elif fmt == "parquet":
                self._write_parquet(path, rendered[0][0], rendered[0][1])
            else:
                raise ValueError(fmt)

    def _header_offset(self, fs: FileSpec) -> int:
        """Physical rows before the first data row: title rows, group-header row, header, unit row."""
        return len(fs.title_rows) + (1 if fs.header_groups else 0) + 1 + (1 if fs.unit_row else 0)

    def _loc(self, fs: FileSpec, pos: int) -> dict[str, Any]:
        pos += self._row_offset.get(id(fs), 0)
        loc: dict[str, Any] = dict(file=fs.file, sheet=fs.sheet, row=pos + 1)
        if fs.fmt in ("csv", "xlsx"):
            loc["physical_row"] = pos + 1 + self._header_offset(fs)
        elif fs.fmt == "json":
            root = "/" + fs.json_root.replace(".", "/") if fs.json_root else ""
            loc["json_pointer"] = f"{root}/{pos}"
        elif fs.fmt == "jsonl":
            loc["physical_row"] = pos + 1
        elif fs.fmt == "parquet":
            loc["row_index"] = pos
        return loc

    def _record_locators(self, fs: FileSpec, df: pd.DataFrame) -> None:
        if fs.dataset == "sensor_reading":
            return
        for pos, k in enumerate(df["_key"].tolist()):
            self.locators[fs.dataset][str(k)].append(self._loc(fs, pos))

    def _record_injected(self, fs: FileSpec, df: pd.DataFrame) -> None:
        st = self.st
        if self._pending_rows:
            _, f, rows = self._pending_rows
            for md in self.spec.scenarios.missing:
                self.issue("missing_value", f, "Work order has status COMPLETED but no completion timestamp.",
                           rows=[dict(self._loc(f, i), key=df.at[i, "_key"]) for i in rows], scenario=md.sid,
                           field=f.columns["completed"])
        if self._noise_rows:
            f, rows = self._noise_rows
            self.issue("format_inconsistency", f, "Material code written in lower case with surrounding spaces "
                       "(normalise with strip+upper).", rows=[dict(self._loc(f, i), key=df.at[i, "_key"],
                                                                     value=df.at[i, f.columns['product_id']])
                                                                for i in rows], severity="low",
                       field=f.columns["product_id"])
        if self._dups:
            f, pos = self._dups
            self.issue("exact_duplicate", f, "Exact duplicate row (same values in every column) directly below "
                       "its original; drop exact duplicates before aggregating.",
                       rows=[dict(self._loc(f, p), duplicate_of_row=p, key=df.at[p, "_key"]) for p in pos])
        if fs.dataset == "sensor_reading":
            g = df.index[df[fs.columns["value"]] >= 9999.0].tolist()
            self.issue("impossible_value", fs, "Sensor reading 9999.0 = historian error sentinel (physically "
                       "impossible); exclude.", rows=[dict(self._loc(fs, i), sensor=df.at[i, fs.columns['sensor_id']],
                                                           ts=str(df.at[i, fs.columns['ts']]))
                                                      for i in g], severity="low")
            for md in self.spec.scenarios.missing:
                gap = st.sensor_readings[st.sensor_readings.in_gap]
                self.issue("missing_records", fs, f"Sensor data gap: no readings for site {md.sensor_gap_site} "
                           f"sensors from {md.sensor_gap_start_utc:%Y-%m-%d %H:%M} to "
                           f"{md.sensor_gap_end_utc:%Y-%m-%d %H:%M} UTC (exclusive) - historian outage.",
                           scenario=md.sid, sensors=sorted(gap.sensor_id.unique().tolist()),
                           missing_hourly_readings=int(len(gap)))

    def _clean(self, df: pd.DataFrame) -> pd.DataFrame:
        return df.drop(columns=["_key"])

    def _write_csv(self, path: Path, fs: FileSpec, df: pd.DataFrame) -> None:
        clean = self._clean(df)
        body = clean.to_csv(index=False, sep=fs.sep, decimal=fs.decimal, lineterminator="\n")
        pre = "".join(t + "\n" for t in fs.title_rows)
        if fs.header_groups or fs.unit_row or fs.footer_rows:
            body = self._csv_extras(fs, list(clean.columns), body, len(clean))
        path.write_text(pre + body, encoding="utf-8")

    @staticmethod
    def _csv_line(cells: list[Any], sep: str) -> str:
        return pd.DataFrame([cells]).to_csv(index=False, header=False, sep=sep, lineterminator="\n")

    def _labels_by_header(self, fs: FileSpec, labels: dict[str, str], headers: list[str]) -> list[Any]:
        by_header = {fs.columns[f]: v for f, v in labels.items()}
        return [by_header.get(h, "") for h in headers]

    def _group_cells(self, fs: FileSpec, headers: list[str]) -> list[Any]:
        """Group label written above the FIRST column of each group (the rest of the group stays empty)."""
        cells = self._labels_by_header(fs, fs.header_groups, headers)
        out, prev = [], None
        for c in cells:
            out.append(c if c and c != prev else "")
            prev = c
        return out

    def _footer_cells(self, row: list[Any], n: int) -> list[Any]:
        return [c.replace("{n}", str(n)) if isinstance(c, str) and "{n}" in c else c for c in row]

    def _csv_extras(self, fs: FileSpec, headers: list[str], body: str, n: int) -> str:
        head, rest = body.split("\n", 1)
        out = ""
        if fs.header_groups:
            out += self._csv_line(self._group_cells(fs, headers), fs.sep)
        out += head + "\n"
        if fs.unit_row:
            out += self._csv_line(self._labels_by_header(fs, fs.unit_row, headers), fs.sep)
        out += rest
        for fr in fs.footer_rows:
            cells = self._footer_cells(list(fr), n)
            out += self._csv_line(cells + [""] * (len(headers) - len(cells)), fs.sep)
        return out

    def _write_csv_union(self, path: Path, rendered: list[tuple[FileSpec, pd.DataFrame]]) -> None:
        """Several record types stacked in one export; columns = union in first-seen order."""
        fs0 = rendered[0][0]
        if any(fs.sep != fs0.sep or fs.decimal != fs0.decimal or fs.title_rows or fs.header_groups or fs.unit_row
               or fs.footer_rows for fs, _ in rendered):
            raise ValueError(f"{fs0.file}: stacked CSV parts must share sep/decimal and have no extra header rows")
        parts = [self._clean(df).astype(object) for _, df in rendered]
        cols: list[str] = []
        for p in parts:
            cols += [c for c in p.columns if c not in cols]
        union = pd.concat([p.reindex(columns=cols) for p in parts], ignore_index=True)

        def cell(v: Any) -> str | None:   # strings only, so int columns with gaps never turn into floats
            if v is None or (isinstance(v, float) and np.isnan(v)):
                return None
            if isinstance(v, (float, np.floating)):
                return repr(float(v)).replace(".", fs0.decimal)
            return str(v)

        union = union.apply(lambda c: c.map(cell))
        path.write_text(union.to_csv(index=False, sep=fs0.sep, lineterminator="\n"), encoding="utf-8")

    def _write_xlsx(self, path: Path, rendered: list[tuple[FileSpec, pd.DataFrame]]) -> None:
        with pd.ExcelWriter(path, engine="xlsxwriter", datetime_format="yyyy-mm-dd hh:mm",
                            date_format="yyyy-mm-dd") as xw:
            xw.book.set_properties({"created": XLSX_CREATED, "author": "synthetic-generator",
                                    "comments": "SYNTHETIC DATA - generated, not real observations"})
            for fs, df in rendered:
                if fs.unit_row:
                    raise NotImplementedError("unit_row is only supported for CSV files")
                clean = self._clean(df)
                start = len(fs.title_rows) + (1 if fs.header_groups else 0)
                clean.to_excel(xw, sheet_name=fs.sheet, index=False, startrow=start)
                ws = xw.sheets[fs.sheet]
                for i, t in enumerate(fs.title_rows):
                    ws.write(i, 0, t)
                if fs.header_groups:
                    cells = self._labels_by_header(fs, fs.header_groups, list(clean.columns))
                    j = 0
                    while j < len(cells):
                        k = j
                        while k + 1 < len(cells) and cells[k + 1] == cells[j]:
                            k += 1
                        if cells[j]:
                            if k > j:
                                ws.merge_range(start - 1, j, start - 1, k, cells[j])
                            else:
                                ws.write(start - 1, j, cells[j])
                        j = k + 1
                for j, fr in enumerate(fs.footer_rows):
                    ws.write_row(start + 1 + len(clean) + j, 0, self._footer_cells(list(fr), len(clean)))
                for c, h in enumerate(clean.columns):
                    ws.set_column(c, c, max(10, min(40, len(str(h)) + 4)))

    def _write_json(self, path: Path, fs: FileSpec, df: pd.DataFrame) -> None:
        clean = self._clean(df)
        recs = []
        for row in clean.to_dict(orient="records"):
            obj: dict[str, Any] = {}
            for k, v in row.items():
                v = _py(v)
                cur = obj
                parts = k.split(".")
                for p in parts[:-1]:
                    cur = cur.setdefault(p, {})
                cur[parts[-1]] = v
            recs.append(obj)
        if fs.fmt == "jsonl":
            path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in recs), encoding="utf-8")
            return
        payload: Any = recs
        if fs.json_root:
            payload = {}
            # dotted keys / root path => nested objects ("export.daten.auftraege")
            for k, v in [*fs.json_meta.items(), (fs.json_root, recs)]:
                cur = payload
                parts = k.split(".")
                for p in parts[:-1]:
                    cur = cur.setdefault(p, {})
                cur[parts[-1]] = v
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")

    def _write_parquet(self, path: Path, fs: FileSpec, df: pd.DataFrame) -> None:
        clean = self._clean(df)
        cols = {}
        for c in clean.columns:
            s = clean[c]
            canon = next(k for k, v in fs.columns.items() if v == c)
            if canon in fs.ts and fs.ts[canon].mode == "arrow_utc":
                cols[c] = pa.array(pd.to_datetime(s).dt.tz_localize("UTC"), type=pa.timestamp("ms", tz="UTC"))
            elif s.dtype == object:
                cols[c] = pa.array(s.astype(str).tolist(), type=pa.string())
            else:
                cols[c] = pa.array(s.to_numpy())
        table = pa.table(cols)
        table = table.replace_schema_metadata({"synthetic": "true",
                                               "generator": "NexusFactory synthetic dataset generator"})
        pq.write_table(table, path, compression="zstd")


def _py(v: Any) -> Any:
    if v is None:
        return None
    if isinstance(v, float) and np.isnan(v):
        return None
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (np.floating,)):
        f = float(v)
        return None if np.isnan(f) else f
    if isinstance(v, (np.bool_,)):
        return bool(v)
    if isinstance(v, pd.Timestamp):
        return v.isoformat()
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    return v


def write_raw(state: SimState, out_raw: Path) -> Writer:
    w = Writer(state, out_raw)
    w.write_all()
    return w
