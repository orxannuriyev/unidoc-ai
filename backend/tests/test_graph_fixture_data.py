"""Canonical DuckDB fixture for the knowledge-graph tests (a small, fully synthetic plant).

All canonical tables are created from ``canonical_schema.yaml`` (+ lineage columns),
so the fixture follows the CONTRACT exactly. The ids below exist ONLY in tests.

Plant (site PLT1, two lines):
  LN-A: CMP-01 (utility compressor) -SUPPLIES_UTILITY-> BLW-01 -FEEDS-> FIL-01 -FEEDS-> CAP-01 -FEEDS-> LBL-01
  LN-B: CAN-01 (can filler); CMP-01 also SUPPLIES_UTILITY CAN-01 (cross-line utility)
Failure F1 on CMP-01 (valve CMP-01-VLV) at 2026-03-10 09:30 caused downtime D1 (09:30-11:00), WO1.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import duckdb
import yaml

SCHEMA_PATH = Path(__file__).resolve().parents[1] / "nexus" / "semantic" / "canonical_schema.yaml"
_SQL_TYPES = {"id": "VARCHAR", "text": "VARCHAR", "category": "VARCHAR", "int": "BIGINT", "float": "DOUBLE",
              "ts": "TIMESTAMP", "date": "DATE", "bool": "BOOLEAN"}
LINEAGE = [("_record_id", "VARCHAR"), ("_source_id", "VARCHAR"), ("_source_file", "VARCHAR"),
           ("_source_sheet", "VARCHAR"), ("_source_row", "INTEGER")]


def create_canonical_tables(con: duckdb.DuckDBPyConnection, *, with_dup_flag: bool = True) -> dict[str, list[str]]:
    text = SCHEMA_PATH.read_text(encoding="utf-8")
    # tolerate "key:{...}" (missing space) which strict YAML rejects; reported as a contract fix request
    text = re.sub(r"^(\s+\w+):\{", r"\1: {", text, flags=re.M)
    spec = yaml.safe_load(text)
    cols_by_table: dict[str, list[str]] = {}
    for table, ent in spec["entities"].items():
        cols = [(c, _SQL_TYPES[d["type"]]) for c, d in ent["columns"].items()]
        cols += LINEAGE
        if with_dup_flag:
            cols.append(("_is_duplicate", "BOOLEAN"))
        con.execute(f'CREATE TABLE main."{table}" (' + ", ".join(f'"{c}" {t}' for c, t in cols) + ")")
        cols_by_table[table] = [c for c, _ in cols]
    return cols_by_table


def insert(con: duckdb.DuckDBPyConnection, table: str, rows: list[dict[str, Any]], *, file: str | None = None,
           sheet: str = "-") -> None:
    """Insert rows, generating lineage columns (record id = '<source>:<sheet>:<row>')."""
    src = f"src_{table}"
    for i, r in enumerate(rows, start=1):
        full = {"_record_id": f"{src}:{sheet}:{i}", "_source_id": src, "_source_file": file or f"{table}.csv",
                "_source_sheet": sheet, "_source_row": i, **r}
        cols = list(full)
        con.execute(f'INSERT INTO main."{table}" (' + ", ".join(f'"{c}"' for c in cols) + ") VALUES ("
                    + ", ".join("?" for _ in cols) + ")", [full[c] for c in cols])


def make_plant_db() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(":memory:")
    create_canonical_tables(con)
    insert(con, "site", [{"site_id": "PLT1", "name": "Plant One", "enterprise": "Example Holding", "country": "AZ", "city": "Sumqayit"}])
    insert(con, "line", [
        {"line_id": "LN-A", "site_id": "PLT1", "name": "PET Line A", "product_family": "water", "nominal_rate_per_hour": 6000},
        {"line_id": "LN-B", "site_id": "PLT1", "name": "Can Line B", "product_family": "soda", "nominal_rate_per_hour": 9000},
    ])
    insert(con, "equipment", [
        {"equipment_id": "CMP-01", "line_id": "LN-A", "name": "Air Compressor 1", "equipment_type": "compressor",
         "criticality": "A", "process_step": 0, "aliases": "Kompressor Ə-1|Compressor A"},
        {"equipment_id": "BLW-01", "line_id": "LN-A", "name": "Blow Molder", "equipment_type": "blow_molder",
         "criticality": "A", "process_step": 1, "aliases": "Şüşə Üfürmə"},
        {"equipment_id": "FIL-01", "line_id": "LN-A", "name": "Filler", "equipment_type": "filler",
         "criticality": "A", "process_step": 2, "aliases": "Filler A, Doldurucu 1"},
        {"equipment_id": "CAP-01", "line_id": "LN-A", "name": "Capper", "equipment_type": "capper", "process_step": 3},
        {"equipment_id": "LBL-01", "line_id": "LN-A", "name": "Labeler", "equipment_type": "labeler", "process_step": 4,
         "install_date": "2020-01-15"},
        {"equipment_id": "CAN-01", "line_id": "LN-B", "name": "Can Filler", "equipment_type": "filler", "process_step": 1},
        {"equipment_id": "CMP-02", "line_id": "LN-A", "name": "Standby Compressor", "equipment_type": "compressor", "process_step": 0},
    ])
    insert(con, "equipment_dependency", [
        {"from_equipment_id": "CMP-01", "to_equipment_id": "BLW-01", "dependency_type": "supplies_utility"},
        {"from_equipment_id": "CMP-01", "to_equipment_id": "CAN-01", "dependency_type": "Supplies Utility"},
        {"from_equipment_id": "BLW-01", "to_equipment_id": "FIL-01", "dependency_type": "feeds"},
        {"from_equipment_id": "FIL-01", "to_equipment_id": "CAP-01", "dependency_type": "feeds"},
        {"from_equipment_id": "CAP-01", "to_equipment_id": "LBL-01", "dependency_type": "FEEDS"},
        {"from_equipment_id": "CMP-02", "to_equipment_id": "CMP-01", "dependency_type": "backup_for"},
        {"from_equipment_id": "LBL-01", "to_equipment_id": None, "dependency_type": "feeds"},          # NULL FK gap
        {"from_equipment_id": "LBL-01", "to_equipment_id": "GHOST-9", "dependency_type": "feeds"},     # dangling
        {"from_equipment_id": "FIL-01", "to_equipment_id": "LBL-01", "dependency_type": "mystery"},    # unmatched type
    ])
    insert(con, "component", [{"component_id": "CMP-01-VLV", "equipment_id": "CMP-01", "name": "Inlet valve", "component_type": "valve"}])
    insert(con, "sensor", [{"sensor_id": "CMP-01-T", "equipment_id": "CMP-01", "measure": "temperature", "unit": "degC",
                            "normal_min": 20.0, "normal_max": 90.0}])
    insert(con, "operator", [{"operator_id": "OP1", "name": "Operator One", "site_id": "PLT1", "role": "operator", "shift": "A"}])
    insert(con, "product", [
        {"product_id": "P-500", "name": "Water 0.5L", "family": "water", "unit_price": 0.4, "currency": "AZN"},
        {"product_id": "P-CAN", "name": "Soda Can", "family": "soda", "unit_price": 0.8, "currency": "AZN"},
    ])
    insert(con, "production_run", [
        {"run_id": "R1", "line_id": "LN-A", "product_id": "P-500", "batch_id": "B1", "operator_id": "OP1", "shift": "A",
         "start_ts": "2026-03-10 06:00:00", "end_ts": "2026-03-10 14:00:00", "planned_qty": 40000, "produced_qty": 31000, "good_qty": 30500},
        {"run_id": "R2", "line_id": "LN-A", "product_id": "P-500", "batch_id": "B2", "operator_id": "OP1", "shift": "B",
         "start_ts": "2026-03-10 14:00:00", "end_ts": "2026-03-10 22:00:00", "planned_qty": 40000, "produced_qty": 39000, "good_qty": 38900},
        {"run_id": "R3", "line_id": "LN-B", "product_id": "P-CAN", "batch_id": "B3", "shift": "A",
         "start_ts": "2026-03-10 06:00:00", "end_ts": "2026-03-10 14:00:00", "planned_qty": 60000, "produced_qty": 52000, "good_qty": 51800},
        {"run_id": "R4", "line_id": "LN-A", "product_id": "P-500", "batch_id": "B4", "shift": "A",
         "start_ts": "2026-03-12 06:00:00", "end_ts": "2026-03-12 14:00:00", "planned_qty": 40000, "produced_qty": 40000, "good_qty": 39900},
    ])
    insert(con, "failure", [
        {"failure_id": "F1", "equipment_id": "CMP-01", "component_id": "CMP-01-VLV", "failure_mode": "valve_leak",
         "detected_ts": "2026-03-10 09:30:00", "severity": "high", "documented_cause": "worn valve seat"},
    ])
    insert(con, "downtime_event", [
        {"downtime_id": "D1", "equipment_id": "CMP-01", "line_id": "LN-A", "start_ts": "2026-03-10 09:30:00",
         "end_ts": "2026-03-10 11:00:00", "duration_min": 90, "category": "unplanned", "reason_code": "AIR_PRESSURE", "failure_id": "F1"},
        {"downtime_id": "D2", "equipment_id": "FIL-01", "line_id": "LN-A", "start_ts": "2026-03-10 15:00:00",
         "end_ts": None, "duration_min": 30, "category": "unplanned", "reason_code": "JAM"},
        {"downtime_id": "D3", "equipment_id": None, "line_id": "LN-B", "start_ts": "2026-03-10 10:00:00",
         "end_ts": "2026-03-10 10:20:00", "duration_min": 20, "category": "unplanned", "reason_code": "AIR_PRESSURE"},
        {"downtime_id": "D4", "equipment_id": "CAP-01", "line_id": "LN-A", "start_ts": "2026-03-12 08:00:00",
         "end_ts": "2026-03-12 08:10:00", "duration_min": 10, "category": "planned", "reason_code": "CHANGEOVER"},
    ])
    insert(con, "maintenance_work_order", [
        {"wo_id": "WO1", "equipment_id": "CMP-01", "failure_id": "F1", "wo_type": "corrective", "priority": "high",
         "status": "closed", "created_ts": "2026-03-10 09:45:00", "started_ts": "2026-03-10 10:00:00",
         "completed_ts": "2026-03-10 12:00:00", "technician": "T. One", "labor_hours": 2.0, "parts_cost": 150.0},
        {"wo_id": "WO2", "equipment_id": "CMP-01", "failure_id": None, "wo_type": "preventive",
         "status": "open", "created_ts": "2026-03-01 08:00:00"},
    ])
    insert(con, "product_batch", [
        {"batch_id": "B1", "product_id": "P-500", "line_id": "LN-A", "run_id": "R1", "produced_ts": "2026-03-10 14:00:00",
         "qty": 30500, "material_lot": "ML-77", "supplier": "Resin Co"},
        {"batch_id": "B2", "product_id": "P-500", "line_id": "LN-A", "run_id": "R2", "produced_ts": "2026-03-10 22:00:00",
         "qty": 38900, "material_lot": "ML-77", "supplier": "Resin Co"},
        {"batch_id": "B3", "product_id": "P-CAN", "line_id": "LN-B", "run_id": "R3", "produced_ts": "2026-03-10 14:00:00",
         "qty": 51800, "material_lot": "ML-90", "supplier": "Can Co"},
        {"batch_id": "B4", "product_id": "P-500", "line_id": "LN-A", "run_id": "R4", "produced_ts": "2026-03-12 14:00:00",
         "qty": 39900, "material_lot": None},
    ])
    insert(con, "quality_inspection", [
        {"inspection_id": "QI1", "batch_id": "B1", "inspected_ts": "2026-03-10 15:00:00", "inspected_qty": 200,
         "defect_qty": 9, "result": "fail", "inspector": "Q. One"},
        {"inspection_id": "QI2", "batch_id": "B2", "inspected_ts": "2026-03-11 07:00:00", "inspected_qty": 200,
         "defect_qty": 0, "result": "pass"},
    ])
    insert(con, "defect", [{"defect_id": "DF1", "inspection_id": "QI1", "defect_type": "underfill", "count": 9, "severity": "major"}])
    insert(con, "inventory_snapshot", [
        {"product_id": "P-500", "warehouse": "WH1", "snapshot_date": "2026-03-09", "on_hand_qty": 1000, "safety_stock": 800},
        {"product_id": "P-500", "warehouse": "WH1", "snapshot_date": "2026-03-10", "on_hand_qty": 600, "safety_stock": 800},
        {"product_id": "P-CAN", "warehouse": "WH1", "snapshot_date": "2026-03-10", "on_hand_qty": 5000, "safety_stock": 1000},
    ])
    insert(con, "customer", [
        {"customer_id": "C1", "name": "Retail One", "segment": "key"},
        {"customer_id": "C2", "name": "Distributor Two", "segment": "standard"},
    ])
    insert(con, "sales_order", [
        {"order_id": "SO1", "customer_id": "C1", "product_id": "P-500", "qty": 20000, "order_date": "2026-03-01",
         "due_date": "2026-03-11", "status": "open"},
        {"order_id": "SO2", "customer_id": "C2", "product_id": "P-500", "qty": 5000, "order_date": "2026-02-20",
         "due_date": "2026-03-01", "ship_date": "2026-03-01", "status": "shipped"},
        {"order_id": "SO3", "customer_id": "C2", "product_id": "P-CAN", "qty": 30000, "order_date": "2026-03-05",
         "due_date": "2026-03-15", "status": "open"},
        {"order_id": "SO4", "customer_id": None, "product_id": "P-500", "qty": 100, "order_date": "2026-03-05",
         "due_date": "2026-03-20", "status": "open"},
        {"order_id": "SO5", "customer_id": "C1", "product_id": "P-500", "qty": 700, "order_date": "2026-03-05",
         "due_date": "2026-03-12", "status": "cancelled"},
    ])
    # a duplicate flagged by ingestion must be excluded from the graph
    insert(con, "customer", [{"customer_id": "C9", "name": "Dup Customer", "_is_duplicate": True}], sheet="dup")
    return con


def plant_mentions() -> list[dict[str, Any]]:
    return [
        {"chunk_id": "CH1", "doc_id": "DOC1", "source_file": "incident_report.pdf", "page": 3, "section": "Findings",
         "node_id": "Equipment:CMP-01", "method": "dictionary"},
        {"chunk_id": "CH2", "doc_id": "DOC1", "source_file": "incident_report.pdf", "page": 4, "text": "Filler A"},
        {"chunk_id": "CH2", "doc_id": "DOC1", "source_file": "incident_report.pdf", "page": 4, "text": "unknown widget"},
        {"chunk_id": "CH3", "doc_id": "DOC2", "source_file": "manual.md", "page": 1, "entity_type": "equipment",
         "entity_id": "fil-01"},
    ]
