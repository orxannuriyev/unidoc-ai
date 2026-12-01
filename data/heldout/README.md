# Altyn Dala Dairy Cooperative - SYNTHETIC held-out dataset (generalization test)

> **Everything in this folder is SYNTHETIC.** It was produced by `data/generator/generate.py` (variant `heldout`, seed 55501). The enterprise (Altyn Dala Dairy Cooperative), its sites, assets, customers, suppliers, people, documents, events and all numbers are fictional and must never be presented as real industrial observations.

* Industry: Dairy processing (milk, kefir, yogurt, cheese)
* Period (local time): 2025-02-01 - 2025-05-31; data as-of 2025-05-31
* Sites: Kostanay Dairy Plant (KST, Asia/Almaty, UTC+5), Petropavl Dairy Plant (PTR, Asia/Almaty, UTC+5), Karaganda Cheese Plant (KRG, Asia/Almaty, UTC+5)
* Raw files: 20 (4.4 MB) in `raw/` (see `raw/_SYNTHETIC_MANIFEST.json`)
* Ground truth: `ground_truth/` - 8 scenarios, 281 facts, 68 alias mappings, 28 injected data issues

## Files

| File | Sheet | Source system / content | Conventions |
|---|---|---|---|
| `raw/equipment_master.xlsx` | Площадки | site |  |
| `raw/equipment_master.xlsx` | Линии | line |  |
| `raw/equipment_master.xlsx` | Оборудование | equipment | Russian headers; footer total row below the data; numeric SAP-style equipment numbers. |
| `raw/equipment_master.xlsx` | Связи | dependency |  |
| `raw/equipment_master.xlsx` | Узлы | component |  |
| `raw/equipment_master.xlsx` | Датчики | sensor |  |
| `raw/production_orders.xlsx` | MES export | production_run | UTC ISO strings with Z suffix stored as text; line codes KST-MILK style. |
| `raw/stoppages_2025.csv` |  | downtime | Russian; local time text (UTC+5 in header); free-text equipment names. |
| `raw/maintenance_orders.jsonl` |  | work_order | JSON lines; ISO timestamps with +05:00 offset; CMMS codes EQ-NNNN. |
| `raw/telemetry.csv` |  | sensor_reading | Hourly long format, UTC; Petropavl pressures in psi. |
| `raw/lab_results.xlsx` | Results | inspection |  |
| `raw/stock_levels.csv` |  | inventory |  |
| `raw/orders_export.xlsx` | Orders | sales_order |  |
| `raw/customers.csv` |  | customer |  |
| `raw/products.json` |  | product |  |
| `raw/cost_parameters.xlsx` | Params | financial | Russian parameter names; missing downtime cost for KRG-CHS and penalty for Karaganda. |
| `raw/staff.csv` |  | operator |  |
| `raw/docs/incident_KST_2025-05-30_boiler.pdf` | | incident_report (en) | Incident Report INC-KST-0530 - Steam Boiler 1 trip, Kostanay |
| `raw/docs/akt_rassledovaniya_KRG_2025-04-17.pdf` | | incident_report (ru) | Акт расследования отказа АР-КРГ-0417 - сыроизготовитель |
| `raw/docs/quality_deviation_PTR_2025-03.pdf` | | incident_report (en) | Quality Deviation Report QD-PTR-2503 - lid seal leaks |
| `raw/docs/Boiler_manual_SB-series.pdf` | | manual (en) | Operation & Maintenance Manual - SB-series steam boiler |
| `raw/docs/Homogenizer_HG-8_service_notes.pdf` | | manual (en) | Service Notes - Homogenizer HG-8 |
| `raw/docs/SOP_pasterizaciya.pdf` | | sop (ru) | СОП-ПАС-01 Пастеризация молока |
| `raw/docs/maintenance_bulletin_2025-05.pdf` | | maintenance_note (en) | Maintenance Bulletin - May 2025 |
| `raw/docs/smennyi_zhurnal_KST_2025-05-30.md` | | shift_log (ru) | Сменный журнал КСТ 30.05.2025 |

## Scenarios

* **H1** - Kostanay milk and kefir lines stopped by Steam Boiler 1 feedwater pump failure
* **H5** - Karaganda cheese vat agitator gearbox failure
* **H3** - Recurring homogenizing-valve wear on Kostanay milk line
* **H2** - Lid-film lot causes seal leaks on Petropavl yogurt line
* **H4** - Chronic bottleneck: Karaganda cheese press
* **H5-contradiction** - Investigation act states 2 h downtime, stoppage log shows 260 min
* **H6** - Missing maintenance completion times, telemetry outage and missing stock row
* **H7** - 'Котёл 1' names a boiler at two sites

Regenerate (deterministic):

```
.venv/bin/python data/generator/generate.py --variant heldout --out data/heldout
.venv/bin/python data/generator/verify_ground_truth.py --data data/heldout
```
