"""Small, deliberately messy multi-system fixtures for ingestion tests.

Run directly to (re)materialize the files next to this script:
    ../.venv/bin/python tests/fixtures/ingest/build_fixtures.py

Patterns covered
* XLSX with title rows above the header, Azerbaijani headers, several sheets, a vertically
  merged cell, a "Cəmi" (total) row, a blank row.
* CSV (comma, UTF-8) with +04:00 offsets, durations in hours, name/alias/code variants of
  equipment ids, an ambiguous reference, an exact duplicate row, end < start.
* ;-delimited CSV, UTF-8 with BOM and CRLF, dd.mm.yyyy dates, comma decimals, summary row.
* Nested JSON with epoch-ms timestamps, camelCase keys, nested objects and a nested array.
* JSONL customers; TSV long sensor readings with per-row units (°F/°C) and epoch seconds.
* Parquet wide sensor table with °F / psi / mm/s columns and tz-aware timestamps.
* Markdown maintenance note (document), an unmappable CSV, and _SYNTHETIC_MANIFEST.json.

Everything here is synthetic test data.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent

EQUIPMENT_ROWS = [
    # code, name, line, type, maker, crit, installed (dd.mm.yyyy), aliases
    ("BKU-L1-CMP01", "Compressor A", "L1", "compressor", "Atlas", "A", "15.03.2019", "Machine_01|M-001"),
    ("BKU-L1-CMP02", "Compressor B", "L1", "compressor", "Atlas", "B", "20.03.2019", ""),
    ("BKU-L1-FIL01", "Filler 1", "L1", "filler", "Krones", "A", "01.06.2020", ""),
    ("BKU-L2-CMP01", "Compressor C", "L2", "compressor", "Kaeser", "B", "11.11.2021", ""),
    ("BKU-L2-PKG01", "Packer 2", "L2", "packer", "Bosch", "C", "05.01.2022", ""),
]


def write_xlsx(path: Path) -> None:
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Avadanlıqlar"
    ws["A1"] = "Avadanlıq reyestri — Zavod BKU (sintetik)"
    ws["A2"] = None
    headers = ["Avadanlıq kodu", "Avadanlığın adı", "Xətt", "Növ", "İstehsalçı", "Kritiklik",
               "Quraşdırılma tarixi", "Alternativ adlar"]
    for j, h in enumerate(headers, start=1):
        ws.cell(row=3, column=j, value=h)
    r = 4
    for row in EQUIPMENT_ROWS:
        for j, v in enumerate(row, start=1):
            ws.cell(row=r, column=j, value=v if v != "" else None)
        r += 1
    # rows 4..6 are L1: merge the line cells vertically (only top-left keeps the value)
    ws.cell(row=5, column=3, value=None)
    ws.cell(row=6, column=3, value=None)
    ws.merge_cells(start_row=4, start_column=3, end_row=6, end_column=3)

    ws2 = wb.create_sheet("Xətlər")
    ws2["A1"] = "İstehsal xətləri"
    ws2.append([])
    ws2.append(["Xətt kodu", "Xəttin adı", "Zavod", "Nominal sürət (ədəd/saat)", "Növbə sayı"])
    ws2.append(["L1", "Bottling line 1", "BKU", 1200, 3])
    ws2.append([None, None, None, None, None])
    ws2.append(["L2", "Packaging line 2", "BKU", 800, 2])
    ws2.append(["Cəmi", None, None, 2000, 5])

    ws3 = wb.create_sheet("Zavodlar")
    ws3.append(["Zavod", "Ad", "Ölkə", "Şəhər", "Saat qurşağı"])
    ws3.append(["BKU", "Baku plant", "Azerbaijan", "Baku", "Asia/Baku"])
    wb.save(path)


DOWNTIME_CSV = """Event ID,Machine,Line,Start Time,End Time,Duration (h),Type,Reason,Comment
DT-001,Machine_01,L1,2024-03-04T08:00:00+04:00,2024-03-04T10:30:00+04:00,2.5,Unplanned,BEARING,bearing noise on compressor
DT-002,M-001,L1,2024-03-05T09:00:00+04:00,2024-03-05T10:00:00+04:00,1,Unplanned,BEARING,repeat
DT-003,Compressor A,L1,2024-03-06T07:15:00+04:00,2024-03-06T07:45:00+04:00,0.5,Planlı,PM,planned check
DT-004,CMP01,L2,2024-03-06T11:00:00+04:00,2024-03-06T12:00:00+04:00,1,Unplanned,ELEC,line 2 compressor trip
DT-005,Compressor,L1,2024-03-07T13:00:00+04:00,2024-03-07T13:30:00+04:00,0.5,Unplanned,UNKNOWN,which compressor?
DT-006,CMP01,L1,2024-03-08T06:00:00+04:00,2024-03-08T06:20:00+04:00,0.33,Unplanned,AIR,
DT-002,M-001,L1,2024-03-05T09:00:00+04:00,2024-03-05T10:00:00+04:00,1,Unplanned,BEARING,repeat
DT-008,BKU-L1-FIL01,L1,2024-03-09T10:00:00+04:00,2024-03-09T09:00:00+04:00,1,unplanned,JAM,end before start
DT-009,Filler 1,L1,2024-03-10T22:00:00+04:00,2024-03-11T00:00:00+04:00,2,Planned,CIP,cleaning
"""

PRODUCTION_ROWS = [
    # run, line, product, start, end, plan, produced, good, scrap
    ("R-1001", "L1", "P-100", "13.03.2024 08:00", "13.03.2024 16:00", "9600", "9 120,0", "9000", "120,0"),
    ("R-1002", "L1", "P-200", "14.03.2024 08:00", "14.03.2024 16:00", "9600", "8 400,5", "8300", "100,5"),
    ("R-1003", "L2", "P-100", "14.03.2024 06:00", "14.03.2024 14:00", "6400", "6 000,0", "5900", "100,0"),
    ("R-1004", "L2", "P-300", "15.03.2024 06:00", "15.03.2024 14:00", "6400", "-50", "0", "0"),
]


def write_production(path: Path) -> None:
    lines = ["Sifariş №;Xətt;Məhsul kodu;Başlama vaxtı;Bitmə vaxtı;Plan miqdarı;İstehsal olunan;Yararlı;Brak"]
    for r in PRODUCTION_ROWS:
        lines.append(";".join(r))
    lines.append("Cəmi;;;;;32000;23470,5;23200;320,5")
    path.write_bytes(("\r\n".join(lines) + "\r\n").encode("utf-8-sig"))


def _ms(dt: datetime) -> int:
    return int(dt.replace(tzinfo=timezone.utc).timestamp() * 1000)


def write_maintenance_json(path: Path) -> None:
    base = datetime(2024, 3, 4, 6, 0)
    doc = {
        "export": {
            "system": "CMMS-X",
            "generatedAt": _ms(datetime(2024, 3, 20)),
            "workOrders": [
                {"woNumber": "WO-5001", "asset": {"code": "M-001", "site": "BKU"}, "type": "Corrective",
                 "priority": "High", "status": "Closed", "createdAt": _ms(base), "completedAt": _ms(base + timedelta(hours=5)),
                 "laborHours": 3.5, "notes": "replaced bearing", "parts": [{"partNo": "BRG-6205", "qty": 2},
                                                                         {"partNo": "SEAL-12", "qty": 1}]},
                {"woNumber": "WO-5002", "asset": {"code": "BKU-L1-FIL01", "site": "BKU"}, "type": "PM",
                 "priority": "Low", "status": "Closed", "createdAt": _ms(base + timedelta(days=2)),
                 "completedAt": _ms(base + timedelta(days=2, hours=2)), "laborHours": 1.0, "notes": "lubrication",
                 "parts": []},
                {"woNumber": "WO-5003", "asset": {"code": "Packer 2", "site": "BKU"}, "type": "inspection",
                 "priority": "Medium", "status": "Open", "createdAt": _ms(base + timedelta(days=4)),
                 "completedAt": None, "laborHours": None, "notes": None, "parts": []},
            ],
        }
    }
    path.write_text(json.dumps(doc, indent=2), encoding="utf-8")


def write_products_json(path: Path) -> None:
    doc = {"meta": {"source": "ERP"}, "data": {"products": [
        {"sku": "P-100", "details": {"name": "Still water 0.5L", "family": "water"}, "pricing": {"price": 0.6, "currency": "AZN"}},
        {"sku": "P-200", "details": {"name": "Sparkling water 1L", "family": "water"}, "pricing": {"price": 0.9, "currency": "AZN"}},
        {"sku": "P-300", "details": {"name": "Lemonade 0.33L", "family": "soft drinks"}, "pricing": {"price": 1.1, "currency": "AZN"}},
    ]}}
    path.write_text(json.dumps(doc, indent=2), encoding="utf-8")


def write_customers_jsonl(path: Path) -> None:
    rows = [{"customer": "C-01", "name": "Retail Chain One", "tier": "key"},
            {"customer": "C-02", "name": "Horeca Partner", "tier": "standard"}]
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")


def write_sensor_long(path: Path) -> None:
    t0 = int(datetime(2024, 3, 4, 0, 0, tzinfo=timezone.utc).timestamp())
    lines = ["tag\ttime\treading\tunit"]
    for i in range(6):
        if i % 2 == 0:
            lines.append(f"TT-901\t{t0 + i * 600}\t{68.0 + i:.1f}\t°F")
        else:
            lines.append(f"TT-901\t{t0 + i * 600}\t{20.0 + i:.1f}\t°C")
    lines.append(f"TT-901\t{t0 + 6 * 600}\t9999.0\t°F")     # historian "no value" placeholder
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_sensors_parquet(path: Path) -> None:
    import pyarrow as pa
    import pyarrow.parquet as pq

    ts, asset, temp_f, vib, psi = [], [], [], [], []
    start = datetime(2024, 3, 4, 0, 0, tzinfo=timezone.utc)
    for i in range(30):
        ts.append(start + timedelta(minutes=10 * i))
        asset.append("Machine_01")
        temp_f.append(158.0 + (i % 5) * 0.9)          # ~70 °C
        vib.append(2.0 + (i % 3) * 0.1)
        psi.append(100.0 + (i % 4))
    temp_f[17] = 400.0                                  # an obvious outlier
    tbl = pa.table({
        "ts": pa.array(ts, type=pa.timestamp("ms", tz="UTC")),
        "asset": asset,
        "temp_F": temp_f,
        "vibration_mm_s": vib,
        "pressure_psi": psi,
    })
    pq.write_table(tbl, path)


NOTE_MD = """# Maintenance note — compressor bearing

Shift report for line L1. Compressor BKU-L1-CMP01 (also called Machine_01) showed bearing noise.
The bearing was replaced under work order WO-5001.

## Follow-up

Check vibration on BKU-L1-CMP01 weekly.
"""

UNMAPPABLE_CSV = "foo,bar,baz\nalpha,1,x\nbeta,2,y\ngamma,3,z\n"


def build(out_dir: Path) -> dict[str, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    files = {
        "xlsx": out_dir / "Avadanliq_reyestri.xlsx",
        "downtime": out_dir / "downtime_log.csv",
        "production": out_dir / "mes_production_export.csv",
        "maintenance": out_dir / "cmms_export.json",
        "products": out_dir / "erp_products.json",
        "customers": out_dir / "customers.jsonl",
        "sensor_long": out_dir / "historian_long.tsv",
        "sensors": out_dir / "sensor_wide.parquet",
        "note": out_dir / "maintenance_note.md",
        "unmappable": out_dir / "misc_notes.csv",
    }
    write_xlsx(files["xlsx"])
    files["downtime"].write_text(DOWNTIME_CSV, encoding="utf-8")
    write_production(files["production"])
    write_maintenance_json(files["maintenance"])
    write_products_json(files["products"])
    write_customers_jsonl(files["customers"])
    write_sensor_long(files["sensor_long"])
    write_sensors_parquet(files["sensors"])
    files["note"].write_text(NOTE_MD, encoding="utf-8")
    files["unmappable"].write_text(UNMAPPABLE_CSV, encoding="utf-8")
    (out_dir / "_SYNTHETIC_MANIFEST.json").write_text(json.dumps({
        "synthetic": True, "generator": "tests/fixtures/ingest/build_fixtures.py",
        "files": [{"name": p.name, "synthetic": True} for p in files.values()]}, indent=2), encoding="utf-8")
    return files


def make_settings(var_dir: Path):
    """Isolated Settings rooted at ``var_dir`` (tests never touch the real var/)."""
    from nexus.core.config import Settings

    s = Settings(data_dir=var_dir)
    for p in (s.data_dir, s.warehouse_dir, s.uploads_dir, s.index_dir):
        p.mkdir(parents=True, exist_ok=True)
    return s


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "data"
    for k, p in build(target).items():
        print(f"{k:12s} {p}")
