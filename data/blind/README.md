# Kemerli Karosser Systeme A.Ş. - SYNTHETIC blind dataset (never-tuned generalization test)

> **Everything in this folder is SYNTHETIC.** It was produced by `data/generator/generate.py` (variant `blind`, seed 90210). The enterprise (Kemerli Karosser Systeme A.Ş.), its sites, assets, customers, suppliers, people, documents, events and all numbers are fictional and must never be presented as real industrial observations.

* Industry: Automotive body parts (sheet-metal stamping and robotic spot welding)
* Period (local time): 2025-09-01 - 2025-11-30; data as-of 2025-11-30
* Sites: Werk Bursa-Nilüfer (TR-BUR, Europe/Istanbul, UTC+3), Werk Gebze (TR-GEB, Europe/Istanbul, UTC+3)
* Raw files: 19 (4.7 MB) in `raw/` (see `raw/_SYNTHETIC_MANIFEST.json`)
* Ground truth: `ground_truth/` - 8 scenarios, 241 facts, 52 alias mappings, 42 injected data issues

## Files

| File | Sheet | Source system / content | Conventions |
|---|---|---|---|
| `raw/SAP_Stammdaten_Anlagen.xlsx` | T001W Werke | site |  |
| `raw/SAP_Stammdaten_Anlagen.xlsx` | Linien | line |  |
| `raw/SAP_Stammdaten_Anlagen.xlsx` | Equipment | equipment | German + SAP field names; title row; footer row; dotted functional locations as ids; EQUNR (8-digit SAP equipment number) as an extra id column. |
| `raw/SAP_Stammdaten_Anlagen.xlsx` | Abhängigkeiten | dependency |  |
| `raw/SAP_Stammdaten_Anlagen.xlsx` | Baugruppen | component |  |
| `raw/SAP_Stammdaten_Anlagen.xlsx` | Messpunkte | sensor |  |
| `raw/MES_uretim_raporu.xlsx` | Üretim Emirleri | production_run | Turkish; title row + two-row header (group band 'Süre (dk)' / 'Miktar (adet)' over ambiguous sub-headers 'Plan', 'Gerçekleşen', 'Hedef'); Excel local datetimes (UTC+3). |
| `raw/SAP_PM_Stoerungen_Auftraege.csv` |  | downtime | Combined export: rows with Satzart=STÖR are line stoppages (one row per stopped line); German; ';' separator, decimal comma; local time with GMT+03:00 in the header; SAP equipment numbers. |
| `raw/SAP_PM_Stoerungen_Auftraege.csv` |  | work_order | Same file as the stoppages: rows with Satzart=AUFTR are PM orders (PM01 corrective, PM02 preventive, PM03 inspection); status TABG = technically completed. |
| `raw/historian_export.csv` |  | sensor_reading | Hourly long format, ISO-8601 UTC (Z); Gebze pressures in MPa. |
| `raw/kalite_muayene.csv` |  | inspection | Turkish; ';' + decimal comma; unit row directly under the header; footer row; line names. |
| `raw/stok_durumu.xlsx` | Günlük Stok | inventory |  |
| `raw/erp/sd_auftraege_export.json` |  | sales_order | Records 3 levels deep; fields nested up to 4 levels (dotted after flattening). |
| `raw/crm_accounts.csv` |  | customer |  |
| `raw/Materialstamm.xlsx` | MARA | product |  |
| `raw/Kalkulationsparameter.xlsx` | Parameter | financial | German parameter names; no downtime cost for K-HAT-02, no penalty for Gebze. |
| `raw/personel_listesi.csv` |  | operator |  |
| `raw/docs/Olay_Raporu_BUR_Kompresor_2025-11-26.pdf` | | incident_report (tr) | Olay Raporu OR-BUR-1126 - Kompresör 1 arızası, Bursa |
| `raw/docs/8D_Bericht_GEB_Ziehpresse_2025-10-22.pdf` | | incident_report (de) | 8D-Bericht 8D-GEB-1022 - Hauptzylinder Ziehpresse Gebze |
| `raw/docs/Quality_Deviation_GEB_coil_lot_2025-10.pdf` | | incident_report (en) | Quality Deviation QD-GEB-2510 - splits on press line 2 |
| `raw/docs/Betriebsanleitung_Schraubenkompressor_SK.pdf` | | manual (de) | Betriebsanleitung Schraubenkompressoren SK-Baureihe |
| `raw/docs/Servo_Gun_Service_Notes.pdf` | | manual (en) | Service Notes - Servo welding guns SWC-4 |
| `raw/docs/SOP_Werkzeugwechsel_Pressen.pdf` | | sop (de) | SOP-PW-07 Werkzeugwechsel an Pressenlinien |
| `raw/docs/Bakim_Bulteni_2025-11.pdf` | | maintenance_note (tr) | Bakım Bülteni - Kasım 2025 |
| `raw/docs/vardiya_defteri_BUR_2025-11-26.md` | | shift_log (tr) | Vardiya Defteri BUR 26.11.2025 |

## Scenarios

* **B1** - Bursa press and welding lines stopped by screw compressor 1 bearing failure
* **B2** - Gebze draw press main cylinder seal failure
* **B3** - Recurring servo gun cable breaks on Bursa spot welding cell
* **B4** - Coil lot causes splits on Gebze press line
* **B5** - Chronic bottleneck: Bursa trim press
* **B2-contradiction** - 8D report states 3 h downtime, PM export shows 250 min
* **B6** - Missing work-order completion times, historian outage and missing stock row
* **B7** - 'Kompresör 1' names an air compressor at both plants

Regenerate (deterministic):

```
.venv/bin/python data/generator/generate.py --variant blind --out data/blind
.venv/bin/python data/generator/verify_ground_truth.py --data data/blind
```
