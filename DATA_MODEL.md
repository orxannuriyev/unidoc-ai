# DATA_MODEL.md: canonical model, synthetic datasets and ground truth

> **All data under `data/demo/` and `data/heldout/` is SYNTHETIC.** The generator in
> `data/generator/` invented every company, site, asset, person, customer, supplier, document,
> event and number. None of it may be presented as a real industrial observation.
> Each variant carries `raw/_SYNTHETIC_MANIFEST.json` (`"synthetic": true` plus a sha256 for every
> file) and a `README.md`. Every PDF page has a "SYNTHETIC DOCUMENT" footer, and every Markdown log
> opens with a synthetic banner.

## 1. Canonical model (summary)

The binding contract is `backend/nexus/semantic/canonical_schema.yaml`. Its design follows ISA-95 /
IEC 62264:

```
Enterprise ─ Site ─ ProductionLine ─ Equipment ─ Component
                                      │  └─ Sensor ─ Measurement (sensor_reading)
                                      ├─ equipment_dependency (feeds | supplies_utility)
ProductionLine ─ production_run (MES, one per shift) ─ product_batch ─ quality_inspection ─ defect
Equipment ─ downtime_event (line-level stop log) ─ failure ─ maintenance_work_order (CMMS)
Product ─ inventory_snapshot (daily, per warehouse) ; Customer ─ sales_order ─ Product
financial_parameter (explicit business-rule inputs; missing ⇒ "unavailable", never estimated)
operator (crews per shift)
```

Every canonical row carries lineage (`_record_id, _source_id, _source_file, _source_sheet,
_source_row`). `_source_row` is the 1-based data row with header and title rows excluded. The
ground-truth locators use the same numbering. They also give `physical_row` (the CSV line or Excel
row) and `json_pointer` (for JSON).

**Utilities.** Each site has a utility area, modelled as a line flagged `is_utility` that has no MES
runs. Utility equipment SUPPLIES specific consumers through `equipment_dependency`, with
`dependency_type = supplies_utility`. Because every production line is a serial chain, a stopped
consumer stops the whole line.

## 2. Generator

`data/generator/` is pure Python (numpy, pandas, pyarrow, xlsxwriter, pymupdf).

| Module | Role |
|---|---|
| `model.py` | Typed spec objects: structure (`SiteSpec`, `LineSpec`, `EquipmentSpec`, `SensorSpec`, ...), generic scenario types (`ForcedFailure`, `RecurringFailure`, `LotDefectSpike`, `Bottleneck`, `Contradiction`, `MissingData`, `AmbiguousAlias`) and the source *dialect* (`FileSpec`, `TsFormat`, `DocSpec`). |
| `sim.py` | Discrete-event simulation, minute resolution, UTC internally. Produces the true world as canonical DataFrames (`SimState`). |
| `writers.py` | Generic renderer that turns the world into source-specific files. It records every injected issue and every emitted alias, with file/sheet/row. |
| `documents.py` | Deterministic PDF renderer (PyMuPDF Story with fixed metadata dates and `no_new_id`) and Markdown renderer. |
| `variants/demo.py`, `variants/heldout.py` | Structure, scenarios and dialects. Document content lives in `*_docs.py` and the shared builders in `docs_common.py`. The variants share 100 % of the simulation and writer code. |
| `ground_truth.py` | Computes the ground truth **from the simulation state**. It never reads the rendered files and never uses `backend/nexus`. |
| `generate.py` | CLI. |
| `verify_ground_truth.py` | Independent re-computation of every scriptable fact **from the raw files**, using only pandas and the standard library. |
| `tests/test_generator.py` | Pytest suite: determinism, verification, scenario properties, messiness, labeling. |

```bash
.venv/bin/python data/generator/generate.py --variant demo    --out data/demo
.venv/bin/python data/generator/generate.py --variant heldout --out data/heldout
.venv/bin/python data/generator/verify_ground_truth.py --data data/demo      # exit 0 = all facts reproduce
cd backend && ../.venv/bin/python -m pytest -q ../data/generator/tests/test_generator.py
```

**Determinism.** Generation uses a seeded numpy RNG and per-file sub-seeds (crc32 of the file name).
XLSX `created` dates and PDF metadata dates are fixed. No value depends on the wall clock. Running
the generator again produces byte-identical files, and a test checks this.

### Simulation model

* Time runs at minute resolution. Shifts are 3 × 8 h starting at local midnight, and there is one
  MES run per line per shift.
* **Breakdowns** follow a Poisson process for each asset, with a weighted mix of failure modes.
  Repair durations are lognormal. Some modes have **sensor precursors**: an accelerating quadratic
  drift over N days before the failure, for example vibration before a bearing seizure.
* **Minor stops** last 5–60 min and follow a Poisson process per asset per day.
* **Planned maintenance** windows are planned downtime. They are excluded from planned production
  time, so they do not count as an availability loss. Each window creates a preventive work order.
  Utilities get a monthly inspection work order.
* Line stops are **disjoint in time** for each line, because the sampler rejects overlaps. The line
  downtime log is therefore additive.
* MES run fields:
  * `planned_time = 480 − planned-stop minutes`
  * `run_time = planned_time − unplanned-stop minutes`, where both are exact overlaps
  * `produced = round(run_time/60 · nominal_rate · performance)`
  * `scrap ~ Binomial(produced, defect_rate)` and `good = produced − scrap`
* **Quality.** There is one LIMS sample per batch: `defects ~ Binomial(sample, run defect rate)`. The
  result is pass if the rate is below 4 %, conditional if below 8 %, and fail otherwise.
* **Inventory** is the end-of-local-day balance: `+ good production − shipments`.
* **Orders.** Customer demand has a hidden stock-feedback term that keeps inventory realistic.
  Fulfilment is **strict FIFO** by (due_date, order_date, order_id), ships full quantities only,
  and never ships before the due date.
* **Headline shortage.** Around the headline failure, the order book is constructed so that the
  following holds. Without the failure (counterfactual: the lost good units are added back), every
  order in the window ships on time. With the failure, the product falls below safety stock and 2–8
  orders are late, at least one of them due on the event day. The generator checks both worlds by
  re-running the FIFO fulfilment.

## 3. DEMO variant (`data/demo`, seed 20261129)

*NovaKhazar Industrial Group* (fictional) has two sites in Azerbaijan, both on Asia/Baku time
(UTC+4, no DST). The period runs from 2026-06-01 to 2026-11-30 in local time, with
**as-of = 2026-11-30**, so "yesterday" means 2026-11-29.

* **BKU, Baku Bottling Plant.**
  * BKU-L1 (still water, 1000 cases/h) and BKU-L2 (soft drinks, 900 cases/h). Each line runs
    blow-moulder → filler → capper → labeler → palletizer.
  * Utilities: BKU-UT-CMP01 (HP Air Compressor A) supplies L1; BKU-UT-CMP02 supplies L2; the
    BKU-UT-CH01 chiller supplies both fillers.
* **SMQ, Sumgait Pipe Plant.**
  * SMQ-L1 (220 m/h) and SMQ-L2 (300 m/h). Each line runs dryer → extruder → cooling bath →
    cutter → coiler/packer.
  * Utilities: SMQ-UT-CMP01 (Air Compressor A) supplies the cutters and packers; SMQ-UT-CH01 supplies
    the baths and extruders.
* Scale: 25 assets, 62 components, 33 sensors (2–4 per key asset), 8 products, 11 customers and
  16 operators.

### Raw files (`data/demo/raw`, about 2.9 MB)

| File | Source system | Conventions and messiness |
|---|---|---|
| `asset_registry.xlsx` | Master data. Sheets: `Sites`, `Lines`, `Equipment`, `Dependencies`, `Components`, `Sensors`. | `Equipment` has a **title row above the header**. The `Aliases` column is **partially filled** (some local names, plant tags and CMMS codes). `Lines.Other Codes` lists the MES codes. Sensor limits are in the sensor's own unit. |
| `mes_production_runs.csv` | MES runs. | ISO timestamps with an explicit **`+04:00`** offset. Line codes use MES style (`BAK-LN01`, `SUM-LN02`). Contains batch, operator, material lot and supplier (genealogy). |
| `downtime_log.xlsx` | Line stop log, one sheet per site. | Sheet `Baku`: English headers, Excel datetimes in **UTC** (header "Start (UTC)"), registry tags. Sheet `Sumqayıt`: **Azerbaijani headers** (`Xətt, Avadanlıq, Başlama vaxtı (UTC+4), Müddət (dəq), Növ, Səbəb, Qeyd, İş sifarişi`); text timestamps `dd.mm.yyyy HH:MM` in local time; **free-text equipment** (`Ekstruder 1`, `M-003`, `Compressor A`); no end time; **4 exact duplicate rows**. |
| `cmms_work_orders.json` | CMMS export. | Nested `{"workOrders":[{..., "asset":{"code":"Machine_07", ...}, "failure":{...}}]}`. **Epoch-ms UTC** timestamps. CMMS codes `Machine_NN` that differ from the registry tags. **5 COMPLETED orders lack `completedAt`**. |
| `sensor_readings.parquet` | Historian. | Hourly. Timestamps are tz-aware UTC. The `unit` column shows **°F for Sumgait temperatures** and °C for Baku. There is a **gap** for all Sumgait sensors from 2026-10-03 06:00 to 2026-10-05 13:00 UTC, and 3 sentinel values of `9999.0`. |
| `lims_quality_results.csv` | LIMS. | **Semicolon** delimiter, **decimal comma**, `dd.mm.yyyy` dates. Lines appear as line *names*. |
| `inventory_snapshots.xlsx` | WMS/ERP. | Daily end-of-day stock with safety stock. **One snapshot is missing**: SP-PE063 on 2026-08-15. |
| `erp_sales_orders.csv` | ERP sales. | ISO dates. Status as of 2026-11-30. **5 material codes** are lower-case with spaces. |
| `customers.json` | CRM. | Nested address. |
| `products.csv`, `operators.csv` | Master data. | The plant is written as a city name (`Baku`, `Sumgait`). |
| `finance_parameters.csv` | Finance. | Scopes are MES line codes or plant names. **Missing on purpose: `downtime_cost_per_hour` for SUM-LN02 and `late_penalty_pct_per_day` for Sumgait.** |
| `docs/*.pdf`, `docs/*.md` | Documents (untrusted). | Incident reports: EN for S1, EN for S5 (contradicts the log), and AZ for the S2 quality incident. Maintenance manuals with troubleshooting tables and checklists: compressor RSC-90 (3 pages) and filler RF-60. SOPs: AZ extrusion start-up and EN LOTO. Maintenance notes containing a **prompt-injection** string. Shift logs: EN for Baku on 29.11 and AZ for Sumgait on 14.10. |

Time-zone and unit conventions can always be detected from the file itself: an offset in the
value, "(UTC)" or "(UTC+4)" in the header, epoch or tz-aware storage, or a unit column.

### Scenarios (`ground_truth/scenarios.json`)

| ID | Scenario | Key truth |
|---|---|---|
| **S1** (headline, 2026-11-29) | Drive-end bearing seizure on BKU-UT-CMP01 ("Compressor A") stops BKU-L1. | Vibration on `BKU-UT-CMP01-VT1` rises for about 3.2 days and first exceeds 7.1 mm/s on 2026-11-28 (UTC). The stop runs 06:40–14:15 local (**455 min**). About 6 846 good cases of BK-SW05 are lost. On-hand stock drops from 13 621 to **278 cases**, below a safety stock of 10 000. **4 orders are delayed**, revenue at risk is 30 479.80 AZN, downtime cost is 31 850 AZN and the penalty is 85.37 AZN. The full causal chain carries evidence rows. Without the failure, stock on 29.11 would have been 3 334 cases. That is also below safety stock, but every order would have shipped on time. The failure therefore causes the **delayed orders** and the deep stock-out, not the safety-stock breach by itself. |
| S2 | Resin lot `VKR-260911-03` (fictional supplier) causes void/bubble defects on SMQ-L2 from 14–19 Sep. | The LIMS defect rate in the window is far above the 30-day baseline. Batches are traceable through the MES `MaterialLot`. The cause is documented in an AZ report. |
| S3 | Recurring filler seal leaks on BKU-L1-FL01, every 14–28 days. | 9 failures make it the asset with the most failures and the worst MTBF. |
| S4 | Chronic bottleneck on BKU-L2-LB01, the labeler. | It is the top unplanned-downtime asset at BKU (about 770 short stops) and has the lowest rated speed on the line (950 vs. 900 nominal). L2 has the lowest availability. |
| S5 | Extruder gearbox failure on SMQ-L1, 2026-10-14. | The PDF says "4.0 hours (240 minutes)". The downtime log and the AZ shift log say **395 min**. This is a contradiction. |
| S6 | Missing data. | 5 work orders have no completion time, there is a Sumgait sensor gap, and one inventory snapshot is missing. |
| S7 | Ambiguous alias "Compressor A". | It means BKU-UT-CMP01 (registry, Baku shift log) **and** SMQ-UT-CMP01 (registry, Sumgait downtime sheet, Sumgait shift log). It must go to human review. |

Normal operations make up the rest: random breakdowns (some with precursors), minor stops,
preventive maintenance and inspections, product campaigns (2–3 day blocks), crews, and random late
orders after other stoppages.

## 4. HELD-OUT variant (`data/heldout`, seed 55501): generalization test

*Altyn Dala Dairy Cooperative* (fictional) is a dairy business in Kazakhstan with **3 sites**: KST
(milk and kefir lines), PTR (yogurt cups) and KRG (cheese). It has 4 production lines and 6
utilities, on UTC+5. The period runs from 2025-02-01 to 2025-05-31, with as-of = 2025-05-31.

It differs from the demo variant in every dimension the platform must generalize over:

* Industry, products and units (L, pcs, kg) and currency (KZT).
* **Numeric SAP-style equipment numbers** (`310102`). CMMS codes use the form `EQ-0001`.
* **Russian** headers and parameter names mixed with English.
* Formats:
  * `equipment_master.xlsx` has a **footer total row**.
  * `production_orders.xlsx` stores UTC ISO text with a `Z` suffix.
  * `stoppages_2025.csv` uses local `dd.mm.yyyy HH:MM` text with "(UTC+5)" in the header, Russian
    vocabulary and 3 duplicate rows.
  * `maintenance_orders.jsonl` is JSON Lines with `+05:00` offsets.
  * `telemetry.csv` is long-format UTC with **psi** pressure at PTR.
  * `lab_results.xlsx` uses `yyyy/mm/dd` dates.
  * `orders_export.xlsx` uses Excel dates.
  * `products.json` has nested prices.
  * `cost_parameters.xlsx` names parameters in Russian. **The downtime cost for KRG-CHS and the
    penalty for Karaganda are missing.**
* Its own scenarios, H1–H7:
  * **H1** (headline, 2025-05-30): a boiler feedwater-pump failure stops **two** lines through
    steam-supply dependencies.
  * H2: a lid-film lot causes seal leaks.
  * H3: recurring homogenizer valve wear.
  * H4: a cheese-press bottleneck.
  * H5: an RU investigation act says 120 min; the log says 260 min.
  * H6: missing data.
  * H7: the ambiguous alias "Котёл 1" (Boiler 1) at KST and PTR.
* Documents in EN and RU, including a prompt-injection bulletin.

Nothing in `backend/nexus` may hard-code any of these names, ids, dates or relationships. The
variant exists to catch exactly that.

## 5. Ground truth (`<variant>/ground_truth/`)

| File | Content |
|---|---|
| `scenarios.json` | Per scenario: type, title, local and UTC date range, entities, documented cause, failure mode, precursor (sensor, ramp start, first alarm exceedance), a **causal chain** with the basis of each step (documented / structural / temporal / statistical / computed) and evidence locators (file/sheet/row), expected impact (product, safety stock, on-hand with and without the failure, delayed orders and customers, revenue at risk, penalty), related documents and the ids of the related facts. |
| `facts.json` | 366 facts for demo and 281 for heldout. Each one is atomic and machine-checkable: `{id, kind, params, value, unit, formula, tolerance, scenario, source_files, alt_values, evidence, verifiable_by_script}`. |
| `entity_alias_truth.json` | Every raw identifier string emitted by any source, mapped to its canonical id, with the per-source context. Ambiguous aliases have `canonical_id = null`, `ambiguous = true`, `candidate_ids` and `expected_status = "pending_human_review"`. |
| `data_issues.json` | Every injected issue with file, sheet and rows (duplicates, blanked completions, sentinels, the sensor gap, the missing snapshot, code-format noise), plus file-level conventions (title or footer rows, time-zone mode, locale, language, partial master data, unit inconsistency, missing financial inputs, the ambiguous alias, the contradiction, the prompt injection). |
| `conventions.json` | The processing rules below, plus the full dialect of every file (headers, timestamp modes, value vocabularies) and the document list with page counts. |

### Processing conventions needed to reproduce the facts

* **Timestamps.** Normalize to UTC. Read the offset from the value (`+04:00`, `Z`), from the header
  (`(UTC)`, `(UTC+4)`, `(UTC+5)`) or from the storage type (epoch ms and tz-aware parquet are UTC).
  Day and month buckets use **local site time** (`basis: "local"`). Monthly KPI and downtime facts
  also give `alt_values.utc_month_basis`.
* **Downtime log.** Drop **exact duplicate rows**. The log is line-level: a utility failure appears
  once per affected line, with the utility as the equipment. Minutes come from the duration column.
* **Units.** Convert °F to °C with `(F−32)·5/9` and psi to bar by dividing by 14.5037738. A sensor
  value of `9999.0` is an error sentinel and is excluded.
* **KPIs.** Use the ratio of sums over runs whose local start falls in the period, with the
  nominal rate taken from the registry:
  * `Availability = Σrun_time / Σplanned_time`
  * `Performance = Σproduced / Σ(run_time_h · nominal_rate)`
  * `Quality = Σgood / Σproduced`
  * `OEE = A · P · Q`
* **MTBF** (calendar-based) = period_hours / number of corrective work orders.
* **MTTR** = mean(completed − created) in hours, over corrective work orders that **have** a
  completion timestamp. The value from the simulated world is in `alt_values.simulation_truth`, and
  the count of excluded orders is reported alongside it.
* **Defect rate** (LIMS) = Σdefects / Σsample. **Scrap rate** (MES) = Σscrap / Σproduced.
* **Late order:** `due_date ≤ as_of` and (`ship_date` is empty or `ship_date > due_date`).
* **Lost good units:** for each MES run overlapping the stop, add
  `overlap_min · good_qty / run_time_min`.
* **Capacity loss** = `downtime_h · nominal_rate`. This is an upper bound.
* **Downtime cost** = `downtime_h · downtime_cost_per_hour(line)`. If the parameter is absent, the
  result is null and must be reported as **unavailable**.
* **Margin loss** = `lost_good · (list price − std cost)`. Do **not** add it to the downtime cost,
  because the bases differ and the sum would double count.
* **Revenue at risk** = Σ qty · net price over the delayed orders that are still unshipped at as-of.
* **Penalty** = Σ value · pct/100 · days_late, where `days_late = (ship_date or as_of) − due_date`.
* **Identifiers.** Product codes are stripped and upper-cased. Entity aliases resolve through
  `entity_alias_truth.json`. Ambiguous aliases are never auto-merged.

### Verification status (measured)

`verify_ground_truth.py` rebuilds canonical tables from the raw files with pandas, using the stated
conventions and the alias truth. Time-zone offsets are parsed from the header text. It then
recomputes every fact kind and compares the result with the stored value.

| Variant | Facts reproduced from the raw files | Not checked by the script |
|---|---|---|
| demo | **364 / 364** | 2: the counterfactual order attribution (the script only checks that each listed order is late in the files) and the value stated in a PDF |
| heldout | **279 / 279** | 2 (the same two kinds) |

## 6. Known limitations

* The process physics are stylized. Sensor values are a baseline plus noise, diurnal and seasonal
  terms, a running-state dependence and failure precursors. They are not first-principles models.
  Performance and defect rates are drawn per run.
* Demand includes a hidden stock-feedback term, so sales are not independent of inventory. The
  headline shortage is constructed deliberately (see §2) so that it is unambiguous. Other late
  orders arise naturally.
* MTBF is calendar-based rather than operating-time-based. The formula is stated with every fact,
  so consumers that use another definition must convert.
* Documents come from templates. The numbers in them agree with the structured data, except where
  a contradiction is injected on purpose.
