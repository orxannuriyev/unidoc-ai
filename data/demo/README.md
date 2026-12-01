# NovaKhazar Industrial Group - SYNTHETIC demo dataset

> **Everything in this folder is SYNTHETIC.** It was produced by `data/generator/generate.py` (variant `demo`, seed 20261129). The enterprise (NovaKhazar Industrial Group), its sites, assets, customers, suppliers, people, documents, events and all numbers are fictional and must never be presented as real industrial observations.

* Industry: Beverage bottling + polymer pipe extrusion
* Period (local time): 2026-06-01 - 2026-11-30; data as-of 2026-11-30
* Sites: Baku Bottling Plant (BKU, Asia/Baku, UTC+4), Sumgait Pipe Plant (SMQ, Asia/Baku, UTC+4)
* Raw files: 22 (2.9 MB) in `raw/` (see `raw/_SYNTHETIC_MANIFEST.json`)
* Ground truth: `ground_truth/` - 8 scenarios, 366 facts, 72 alias mappings, 22 injected data issues

## Files

| File | Sheet | Source system / content | Conventions |
|---|---|---|---|
| `raw/asset_registry.xlsx` | Sites | site |  |
| `raw/asset_registry.xlsx` | Lines | line |  |
| `raw/asset_registry.xlsx` | Equipment | equipment | Title row above the header; Aliases only partially filled. |
| `raw/asset_registry.xlsx` | Dependencies | dependency |  |
| `raw/asset_registry.xlsx` | Components | component |  |
| `raw/asset_registry.xlsx` | Sensors | sensor |  |
| `raw/mes_production_runs.csv` |  | production_run | Local Baku wall time with explicit +04:00 offset; line codes in MES style (BAK-LN01). |
| `raw/downtime_log.xlsx` | Baku | downtime | Excel datetimes in UTC (header says UTC). |
| `raw/downtime_log.xlsx` | Sumqayıt | downtime | Azerbaijani headers; local time text dd.mm.yyyy HH:MM (UTC+4 stated in header); free-text equipment names / plant tags; no end time; exact duplicate rows. |
| `raw/cmms_work_orders.json` |  | work_order | Nested JSON; epoch-ms UTC timestamps; CMMS asset codes Machine_NN. |
| `raw/sensor_readings.parquet` |  | sensor_reading | Hourly; tz-aware UTC timestamps; Sumgait temperatures in °F (unit column). |
| `raw/lims_quality_results.csv` |  | inspection | Semicolon delimiter, decimal comma, dd.mm.yyyy dates, line written as line name. |
| `raw/inventory_snapshots.xlsx` | Daily stock | inventory | End-of-day stock per product and finished-goods warehouse. |
| `raw/erp_sales_orders.csv` |  | sales_order | Status as of 2026-11-30 end of day. Net Price per unit (AZN). |
| `raw/customers.json` |  | customer |  |
| `raw/products.csv` |  | product |  |
| `raw/finance_parameters.csv` |  | financial | Scopes use MES line codes or plant names. Deliberately missing: downtime cost for SUM-LN02 and late-penalty rate for Sumgait. |
| `raw/operators.csv` |  | operator |  |
| `raw/docs/IR-2026-1129_BKU-L1_compressor_A.pdf` | | incident_report (en) | Incident Report IR-2026-1129 - Baku Line 1 stop (HP Air Compressor A) |
| `raw/docs/IR-2026-1014_SMQ-L1_extruder_gearbox.pdf` | | incident_report (en) | Incident Report IR-2026-1014 - Sumgait Line 1 extruder gearbox |
| `raw/docs/Hadise_hesabati_2026-09_SMQ-L2_keyfiyyet.pdf` | | incident_report (az) | Keyfiyyət hadisəsi hesabatı QH-2026-09 - Sumqayıt xətt 2 |
| `raw/docs/Manual_RSC-90_rotary_screw_compressor.pdf` | | manual (en) | Maintenance Manual - Rotary Screw Compressor RSC-90 (Kaspi Aerotech) |
| `raw/docs/Manual_RF-60_rotary_filler.pdf` | | manual (en) | Maintenance Manual - Rotary Filler RF-60 (Aquaflux Systems) |
| `raw/docs/SOP_ekstruziya_xetti_ise_salinma.pdf` | | sop (az) | SOP-EXT-02 - Ekstruziya xəttinin işə salınması və xammalın qurudulması |
| `raw/docs/SOP-LOTO-01_lockout_tagout.pdf` | | sop (en) | SOP-LOTO-01 - Lockout / Tagout |
| `raw/docs/Maintenance_notes_2026-11_BKU.pdf` | | maintenance_note (en) | Maintenance Notes - Baku Plant - November 2026 |
| `raw/docs/shift_log_BKU_2026-11-29.md` | | shift_log (en) | Shift log - Baku Plant - 29.11.2026 |
| `raw/docs/novbe_jurnali_SMQ_2026-10-14.md` | | shift_log (az) | Növbə jurnalı - Sumqayıt - 14.10.2026 |

## Scenarios

* **S1** - Baku Line 1 stopped by HP Air Compressor A drive-end bearing failure
* **S5** - Sumgait Line 1 extruder gearbox bearing failure
* **S3** - Recurring filling-valve seal leaks on Baku Line 1 filler
* **S2** - Supplier resin lot causes a void/bubble defect spike on Sumgait Line 2
* **S4** - Chronic bottleneck: Baku Line 2 labeler (frequent label jams)
* **S5-contradiction** - Incident report downtime (4 h) contradicts the downtime log (395 min)
* **S6** - Missing work-order completion times, a sensor data gap and a missing stock snapshot
* **S7** - 'Compressor A' names an asset at both sites

Regenerate (deterministic):

```
.venv/bin/python data/generator/generate.py --variant demo --out data/demo
.venv/bin/python data/generator/verify_ground_truth.py --data data/demo
```
