"""BLIND variant (never-tuned generalization test): fictional automotive body-parts supplier
(stamping + spot welding) with TWO plants in Türkiye and a German parent company.

Nobody may tune ``backend/nexus`` against this variant: no vocabulary, header, id or file name from
here may be copied into synonym lists, semantic-layer labels or code.  It is measured, never fixed
directly (see ``eval/blind_report.md`` and ``data/blind/measure_blind.py``).

Deliberately different from demo and held-out on every axis:
* industry: sheet-metal stamping (press lines) and robotic spot welding;
* languages: German (SAP-style master data incl. technical field names such as ``EQUNR``/``WERKS``,
  combined PM export, finance), Turkish (MES, LIMS, stock, staff), English camelCase (historian, CRM);
* ids: dotted functional locations (``BUR.P1.030``), 8-digit SAP equipment numbers, dashed material
  numbers, ``TR-BUR`` plant codes;
* layouts: an XLSX sheet with a two-row header (group band + sub-header), a CSV with a unit row
  under the header and a footer row, ONE combined downtime + work-order CSV (record type column
  ``Satzart``), a deeply nested JSON sales export (root ``export.daten.kundenauftraege``);
* units: hydraulic/air pressures in MPa at the Gebze plant; GMT offsets in German headers;
* its own injected scenarios (utility outage, hydraulic seal failure, coil-lot defect spike, ...).
All names are invented.
"""
from __future__ import annotations

from datetime import date, datetime

import numpy as np

from ..model import (AmbiguousAlias, Bottleneck, Contradiction, CustomerSpec, EquipmentSpec, FileSpec, ForcedFailure,
                     LineSpec, LotDefectSpike, MissingData, ProductSpec, RecurringFailure, Scenarios, SiteSpec,
                     TsFormat, VariantSpec)
from . import blind_docs
from .common import curr, fm, pres, temp, vib

ENT = "Kemerli Karosser Systeme A.Ş."
DE_REASONS = {"MECH": "Mechanischer Schaden", "ELEC": "Elektrischer Fehler", "UTIL-AIR": "Druckluftausfall",
              "UTIL-COOL": "Kühlwasserausfall", "JAM": "Teilestau", "MAT": "Materialmangel",
              "QA": "Qualitätsprüfung", "SENS": "Sensorstörung", "TOOL": "Werkzeugwechsel ungeplant",
              "PM": "Geplante Instandhaltung"}
MINOR = (("JAM", "Teilestau Transferband"), ("MAT", "Coil bzw. Einzelteile fehlen"), ("QA", "Erstteilprüfung"),
         ("SENS", "Lichtschranke gestört"), ("TOOL", "Werkzeugwechsel ungeplant"))

SITE_SHORT = {"TR-BUR": "BUR", "TR-GEB": "GEB"}


def _eid(site: str, line: str, k: int) -> str:
    return f"{SITE_SHORT[site]}.{line}.{k * 10:03d}"


def _press_line(site: str, n: int, pu: str, nominal: float, bottleneck_step: int | None = None
                ) -> list[EquipmentSpec]:
    L = f"P{n}"
    line_id = f"{SITE_SHORT[site]}-PRS{n}"
    steps = [
        ("coil_feeder", "Coil Feeder", "Bobin Besleme", "Rheinform Feed Systems", "CF-1600",
         (fm("Straightener roll bearing failure", "SRB", 1, rep=140), fm("Feed servo fault", "SRV", 1, rep=90,
                                                                         code="ELEC")), (),
         (("SRB", "Straightener rolls", "roll set"), ("SRV", "Feed servo drive", "drive"))),
        ("blanking_press", "Blanking Press", "Kesme Presi", "Anadolu Hidrolik Makina", "BP-400",
         (fm("Die chipping", "DIE", 1, rep=180), fm("Clutch-brake wear", "CLB", 0.8, rep=200)),
         (vib(2.6, 7.1, 0.3), curr(140.0, 190.0, noise=4.0)),
         (("DIE", "Blanking die", "tool"), ("CLB", "Clutch-brake unit", "brake"))),
        ("draw_press", "Hydraulic Draw Press", "Çekme Presi", "Rheinform Pressen", "HDP-1200",
         (fm("Main cylinder seal leak", "CYL", 1, rep=260, pre="temperature", days=2.0, gain=1.3),
          fm("Proportional valve fault", "PVL", 1, rep=120, code="ELEC")),
         (pres(250.0, 200.0, 300.0, pu, idle=20.0, noise=4.0), temp(45.0, 35.0, 60.0, idle=25.0, noise=0.6),
          vib(2.8, 7.1, 0.3)),
         (("CYL", "Main ram cylinder", "cylinder"), ("PVL", "Proportional valve", "valve"))),
        ("trim_press", "Trim Press", "Kırpma Presi", "Anadolu Hidrolik Makina", "TP-250",
         (fm("Trim steel breakage", "TRS", 1, rep=150), fm("Scrap chute jam", "SCJ", 1, rep=40, code="JAM")),
         (vib(2.4, 7.1, 0.3),), (("TRS", "Trim steels", "tool"), ("SCJ", "Scrap chute", "chute"))),
        ("stacking_robot", "End-of-line Stacking Robot", "İstifleme Robotu", "Robotek Otomasyon", "SR-210",
         (fm("Gripper vacuum loss", "VAC", 1, rep=60),), (), (("VAC", "Vacuum gripper", "gripper"),)),
    ]
    out = []
    for k, (typ, nm, tr, oem, model, modes, sensors, comps) in enumerate(steps, start=1):
        bn = bottleneck_step == k
        local = f"{tr} {n}"
        out.append(EquipmentSpec(
            _eid(site, L, k), line_id, f"{nm} {SITE_SHORT[site]}-{n}", typ, oem, model, "A" if k in (2, 3) else "B",
            date(2017 + (k % 5), 1 + 2 * k, 15), k, nominal * (1.06 if bn else 1.25 + 0.04 * k), "", local,
            f"P{n}-{k:02d}", registry_aliases=((local,) if k in (2, 3) else ()),
            failure_rate_per_1000h=0.5 if not bn else 0.7, failure_modes=modes,
            minor_stop_per_day=0.5 if not bn else 3.6, minor_stop_median_min=10.0 if not bn else 13.0,
            minor_reasons=MINOR, sensors=sensors, components=comps))
    return out


def _weld_line(site: str, n: int, nominal: float) -> list[EquipmentSpec]:
    L = f"K{n}"
    line_id = f"{SITE_SHORT[site]}-KAY{n}"
    steps = [
        ("loading_robot", "Loading Robot", "Yükleme Robotu", "Robotek Otomasyon", "LR-120",
         (fm("Gripper fault", "GRP", 1, rep=70),), ()),
        ("spot_welding_cell", "Spot Welding Cell", "Punta Kaynak Hücresi", "Schweisstechnik Lenz", "SWC-4",
         (fm("Servo gun cable break", "SGC", 1, rep=90),
          fm("Weld transformer failure", "TRF", 0.6, rep=240, code="ELEC", pre="temperature", days=2.0, gain=1.6)),
         (temp(28.0, 20.0, 35.0, idle=22.0, noise=0.4), curr(85.0, 120.0, noise=2.0))),
        ("sealer", "Sealer Application", "Mastik Uygulama", "Adhesa Dosiertechnik", "SA-2",
         (fm("Dosing pump blockage", "DOS", 1, rep=80),), ()),
        ("vision", "Vision Inspection", "Görüntü Kontrol", "Optivis", "VI-9",
         (fm("Camera calibration drift", "CAM", 1, rep=45, code="SENS"),), ()),
        ("unloading", "Unloading Conveyor", "Boşaltma Konveyörü", "Bandtec", "UC-30",
         (fm("Belt drive failure", "BLT", 1, rep=70),), ()),
    ]
    out = []
    for k, (typ, nm, tr, oem, model, modes, sensors) in enumerate(steps, start=1):
        local = f"{tr} {n}"
        out.append(EquipmentSpec(
            _eid(site, L, k), line_id, f"{nm} {SITE_SHORT[site]}-{n}", typ, oem, model, "A" if k == 2 else "B",
            date(2019 + (k % 3), 2 + k, 1), k, nominal * (1.25 + 0.04 * k), "", local, f"K{n}-{k:02d}",
            registry_aliases=((local,) if k == 2 else ()), failure_rate_per_1000h=0.45, failure_modes=modes,
            minor_stop_per_day=0.6, minor_stop_median_min=9.0, minor_reasons=MINOR, sensors=sensors,
            components=tuple((m.component, m.mode, "part") for m in modes)))
    return out


def _utilities(site: str, pu: str, press: str, weld: str, model: str) -> list[EquipmentSpec]:
    s = SITE_SHORT[site]
    pneumatic = tuple(f"{s}.{press}.{k * 10:03d}" for k in (2, 3, 4)) + tuple(f"{s}.{weld}.{k * 10:03d}"
                                                                            for k in (2, 3))
    return [
        EquipmentSpec(f"{s}.UT.910", f"{s}-UTIL", f"Screw Compressor 1 {s}", "air_compressor",
                      "Kompressorenbau Weser", model, "A", date(2016 if s == "BUR" else 2018, 6, 1), None, None, "",
                      "Kompresör 1", registry_aliases=("Kompresör 1",), failure_rate_per_1000h=0.3,
                      failure_modes=(fm("Screw element bearing failure", "SCR", 1, pre="vibration", days=2.5, gain=2.8,
                                        rep=300, code="UTIL-AIR"),
                                     fm("Inlet valve failure", "VLV", 1.2, rep=100, code="UTIL-AIR")),
                      sensors=(vib(2.5, 7.1, 0.2), temp(82.0, 70.0, 100.0, idle=30.0, noise=1.2, seasonal=-2.0),
                               pres(7.5, 6.5, 8.5, pu, idle=0.5, noise=0.08), curr(110.0, 140.0)),
                      supplies=pneumatic, components=(("SCR", "Screw element", "airend"), ("VLV", "Inlet valve", "valve"),
                                                      ("MOT", "Drive motor", "motor"))),
        EquipmentSpec(f"{s}.UT.920", f"{s}-UTIL", f"Cooling Water Chiller {s}", "chiller", "Frigotherm", "CW-300",
                      "A", date(2018, 3, 1), None, None, "", f"Soğutma Grubu {s}", failure_rate_per_1000h=0.2,
                      failure_modes=(fm("Refrigerant compressor trip", "RCP", 1, rep=110, code="UTIL-COOL"),),
                      sensors=(temp(18.0, 14.0, 22.0, idle=24.0, noise=0.3, seasonal=0.5),),
                      supplies=(f"{s}.{weld}.020",), components=(("RCP", "Refrigerant compressor", "compressor"),)),
    ]


def _equipment() -> list[EquipmentSpec]:
    eqs = (_press_line("TR-BUR", 1, "bar", 520.0, bottleneck_step=4) + _weld_line("TR-BUR", 1, 55.0)
           + _utilities("TR-BUR", "bar", "P1", "K1", "SK-75")
           + _press_line("TR-GEB", 2, "MPa", 600.0) + _weld_line("TR-GEB", 2, 40.0)
           + _utilities("TR-GEB", "MPa", "P2", "K2", "SK-55"))
    perm = np.random.default_rng(4242).permutation(len(eqs))
    for e, k in zip(eqs, perm):
        object.__setattr__(e, "cmms_code", f"1000{k + 17:04d}")
    return eqs


def build() -> VariantSpec:
    equipment = _equipment()
    sites = [
        SiteSpec("TR-BUR", "Werk Bursa-Nilüfer", ENT, "Bursa", "Türkiye", "Europe/Istanbul", 3, "BUR-FG",
                 aliases=("Bursa", "Bursa Fabrikası")),
        SiteSpec("TR-GEB", "Werk Gebze", ENT, "Gebze", "Türkiye", "Europe/Istanbul", 3, "GEB-FG",
                 aliases=("Gebze", "Gebze Fabrikası")),
    ]
    press_def = (("Yırtılma", 0.3), ("Kırışma", 0.3), ("Çizik", 0.25), ("Çapak", 0.15))
    weld_def = (("Eksik punta", 0.35), ("Kaynak sıçrantısı", 0.25), ("Ölçü sapması", 0.25), ("Mastik boşluğu", 0.15))
    coil_sup = ("Marmara Coil Service A.Ş.", "Ostsee Stahlhandel GmbH")
    lines = [
        LineSpec("BUR-PRS1", "TR-BUR", "Bursa Press Line 1", "Stamped panels", 520.0, "P-HAT-01",
                 aliases=("P-HAT-01", "Pres Hattı 1", "Pressenlinie 1"), products=("71-0410-L", "71-0410-R"),
                 block_days=2, base_perf=0.86, base_defect=0.012, defect_types=press_def, sample_size=60,
                 pm_interval_days=14, pm_offset_days=5, pm_start_hour=6, pm_hours=6.0, pm_asset="BUR.P1.030",
                 material_kind="Steel coil", suppliers=coil_sup, lot_prefix="CL", lot_days=(2, 4)),
        LineSpec("BUR-KAY1", "TR-BUR", "Bursa Body Welding Line 1", "Welded assemblies", 55.0, "K-HAT-01",
                 aliases=("K-HAT-01", "Kaynak Hattı 1", "Schweißlinie 1"), products=("72-0520-L", "72-0520-R"),
                 block_days=3, base_perf=0.88, base_defect=0.009, defect_types=weld_def, sample_size=20,
                 pm_interval_days=7, pm_offset_days=3, pm_start_hour=6, pm_hours=3.0, pm_asset="BUR.K1.020",
                 material_kind="Sealer", suppliers=("Adhesa Kimya A.Ş.",), lot_prefix="SL", lot_days=(5, 8)),
        LineSpec("BUR-UTIL", "TR-BUR", "Bursa Utilities", "Utilities", None, None,
                 aliases=("BUR-MEDIEN", "Bursa Yardımcı Tesisler"), is_utility=True),
        LineSpec("GEB-PRS2", "TR-GEB", "Gebze Press Line 2", "Stamped panels", 600.0, "P-HAT-02",
                 aliases=("P-HAT-02", "Pres Hattı 2", "Pressenlinie 2"), products=("73-0130", "73-0145"),
                 block_days=2, base_perf=0.87, base_defect=0.011, defect_types=press_def, sample_size=60,
                 pm_interval_days=14, pm_offset_days=9, pm_start_hour=7, pm_hours=6.0, pm_asset="GEB.P2.030",
                 material_kind="Steel coil", suppliers=coil_sup, lot_prefix="CL", lot_days=(2, 4)),
        LineSpec("GEB-KAY2", "TR-GEB", "Gebze Body Welding Line 2", "Welded assemblies", 40.0, "K-HAT-02",
                 aliases=("K-HAT-02", "Kaynak Hattı 2", "Schweißlinie 2"), products=("74-0610",), block_days=1,
                 base_perf=0.87, base_defect=0.01, defect_types=weld_def, sample_size=15, pm_interval_days=7,
                 pm_offset_days=5, pm_start_hour=6, pm_hours=3.0, pm_asset="GEB.K2.020", material_kind="Sealer",
                 suppliers=("Adhesa Kimya A.Ş.",), lot_prefix="SL", lot_days=(5, 8)),
        LineSpec("GEB-UTIL", "TR-GEB", "Gebze Utilities", "Utilities", None, None,
                 aliases=("GEB-MEDIEN", "Gebze Yardımcı Tesisler"), is_utility=True),
    ]
    products = [
        ProductSpec("71-0410-L", "Door inner panel LH", "Stamped panel", "ST", 21.5, 15.8, "EUR", "BUR-PRS1",
                    "TR-BUR", (800, 3500)),
        ProductSpec("71-0410-R", "Door inner panel RH", "Stamped panel", "ST", 21.5, 15.8, "EUR", "BUR-PRS1",
                    "TR-BUR", (800, 3500)),
        ProductSpec("72-0520-L", "Front door assembly LH", "Welded assembly", "ST", 168.0, 121.0, "EUR", "BUR-KAY1",
                    "TR-BUR", (80, 350)),
        ProductSpec("72-0520-R", "Front door assembly RH", "Welded assembly", "ST", 182.0, 130.0, "EUR", "BUR-KAY1",
                    "TR-BUR", (80, 350)),
        ProductSpec("73-0130", "Roof panel", "Stamped panel", "ST", 34.0, 25.5, "EUR", "GEB-PRS2", "TR-GEB",
                    (900, 4000)),
        ProductSpec("73-0145", "Hood outer panel", "Stamped panel", "ST", 29.0, 21.0, "EUR", "GEB-PRS2", "TR-GEB",
                    (900, 4000)),
        ProductSpec("74-0610", "Tailgate assembly", "Welded assembly", "ST", 245.0, 178.0, "EUR", "GEB-KAY2",
                    "TR-GEB", (60, 260)),
    ]
    customers = [
        CustomerSpec("C-40017", "Ostwerk Fahrzeugbau AG", "OEM", "Kassel", "DE", "TR-BUR", 3.0, 0.96),
        CustomerSpec("C-40022", "Marmara Otomotiv Montaj A.Ş.", "OEM", "İzmit", "TR", "TR-BUR", 2.0, 0.97),
        CustomerSpec("C-40031", "Karpat Automotive SRL", "Tier-1", "Pitești", "RO", "TR-BUR", 1.0, 1.0),
        CustomerSpec("C-40045", "Egeyol Araç Sanayi A.Ş.", "OEM", "Manisa", "TR", "TR-GEB", 2.5, 0.95),
        CustomerSpec("C-40052", "Nordachse Komponenten GmbH", "Tier-1", "Bremen", "DE", "TR-GEB", 1.5, 0.98),
        CustomerSpec("C-40068", "Trakya Service Parts Ltd.", "Aftermarket", "Çorlu", "TR", "TR-GEB", 1.0, 1.05),
    ]
    sc = Scenarios(
        forced=[
            ForcedFailure("B1", "Bursa press and welding lines stopped by screw compressor 1 bearing failure",
                          "BUR.UT.910", datetime(2025, 11, 26, 6, 10), 330, "Screw element bearing failure", "SCR",
                          "UTIL-AIR", description="Druckluftausfall: Kompressor 1 Schraubenblock Lagerschaden, "
                                                  "Pressen- und Schweißlinie stehen",
                          wo_notes=("Kompressor 1 wegen Lagerschaden am Schraubenblock ausgefallen. Schraubenblock "
                                    "getauscht, Ersatzkompressor angemietet. Schwingung war seit Tagen steigend."),
                          documented_cause="Bearing failure of the screw element of compressor 1 (BUR.UT.910)",
                          precursor="vibration", precursor_days=2.5, precursor_gain=3.2, headline=True,
                          shortage=True, parts_cost=21500.0),
            ForcedFailure("B2", "Gebze draw press main cylinder seal failure", "GEB.P2.030",
                          datetime(2025, 10, 22, 13, 40), 250, "Main cylinder seal leak", "CYL", "MECH",
                          description="Hauptzylinder Dichtung undicht, Ölverlust Ziehpresse",
                          wo_notes="Dichtungssatz Hauptzylinder getauscht, Hydrauliköl nachgefüllt und gefiltert.",
                          documented_cause="Worn main cylinder seal on hydraulic draw press GEB.P2.030 "
                                           "(oil temperature above limit for two days)",
                          precursor="temperature", precursor_days=2.0, precursor_gain=1.3, parts_cost=18500.0),
        ],
        recurring=[RecurringFailure("B3", "Recurring servo gun cable breaks on Bursa spot welding cell", "BUR.K1.020",
                                    "Servo gun cable break", "SGC", date(2025, 9, 6), (8, 14), (50, 120), "MECH",
                                    documented_cause="Servo gun cable fatigue at the dress pack (wrong cable routing)",
                                    wo_notes="Servokabel Schweißzange erneuert, Schlauchpaket neu verlegt.")],
        lot_spikes=[LotDefectSpike("B4", "Coil lot causes splits on Gebze press line", "GEB-PRS2",
                                   date(2025, 10, 13), date(2025, 10, 17), "CL-2510-117", "Marmara Coil Service A.Ş.",
                                   0.06, "Yırtılma", "Coil lot CL-2510-117 below minimum elongation "
                                                     "(A80 31 % vs 36 % min) - splits in the draw stage")],
        bottlenecks=[Bottleneck("B5", "Chronic bottleneck: Bursa trim press", "BUR.P1.040")],
        contradictions=[Contradiction("B2", "8D report states 3 h downtime, PM export shows 250 min", "B2", 180,
                                      "8D_Bericht_GEB_Ziehpresse_2025-10-22.pdf")],
        missing=[MissingData("B6", "Missing work-order completion times, historian outage and missing stock row",
                             5, "TR-GEB", datetime(2025, 10, 5, 0), datetime(2025, 10, 6, 12),
                             ("73-0145", date(2025, 10, 9)))],
        ambiguous=[AmbiguousAlias("B7", "'Kompresör 1' names an air compressor at both plants", "Kompresör 1",
                                  ("BUR.UT.910", "GEB.UT.910"))],
    )
    finance = [
        dict(parameter="downtime_cost_per_hour", scope="P-HAT-01", value=9400.0, unit="EUR/h",
             note="Deckungsbeitragsverlust je Stillstandsstunde"),
        dict(parameter="downtime_cost_per_hour", scope="K-HAT-01", value=12800.0, unit="EUR/h",
             note="Deckungsbeitragsverlust je Stillstandsstunde"),
        dict(parameter="downtime_cost_per_hour", scope="P-HAT-02", value=8700.0, unit="EUR/h",
             note="Deckungsbeitragsverlust je Stillstandsstunde"),
        dict(parameter="late_penalty_pct_per_day", scope="Werk Bursa-Nilüfer", value=0.5, unit="% / Tag",
             note="Vertragsstrafe laut Rahmenvertrag"),
        dict(parameter="labor_rate_per_hour", scope="*", value=38.0, unit="EUR/h", note="Mischsatz"),
        dict(parameter="scrap_cost_basis", scope="*", value=1.0, unit="x Herstellkosten",
             note="Ausschuss zu Herstellkosten"),
    ]
    fin_names = {"downtime_cost_per_hour": "Stillstandskostensatz je Std.",
                 "late_penalty_pct_per_day": "Vertragsstrafe Lieferverzug",
                 "labor_rate_per_hour": "Stundensatz Instandhaltung", "scrap_cost_basis": "Ausschussbewertung"}
    gmt = TsFormat("text_local", "%d.%m.%Y %H:%M:%S")
    xl_local = TsFormat("excel_local")
    files = [
        # --- SAP-style master data workbook (German + SAP technical field names)
        FileSpec("site", "SAP_Stammdaten_Anlagen.xlsx", "xlsx", sheet="T001W Werke", lang="de", columns=dict(
            site_id="WERKS", name="NAME1", enterprise="Gesellschaft", city="ORT01", country="LAND1",
            timezone="Zeitzone")),
        FileSpec("line", "SAP_Stammdaten_Anlagen.xlsx", "xlsx", sheet="Linien", lang="de", columns=dict(
            line_id="Linie", site_id="Werk", name="Linienbezeichnung", product_family="Produktgruppe",
            nominal_rate_per_hour="Nenntakt [Stk/h]", shifts_per_day="Schichtmodell", aliases="Weitere Kennungen")),
        FileSpec("equipment", "SAP_Stammdaten_Anlagen.xlsx", "xlsx", sheet="Equipment", lang="de",
                 title_rows=["Equipmentliste Technische Plätze (SYNTHETIC) - Stand 30.11.2025"],
                 columns=dict(equipment_id="Techn. Platz", cmms_code="EQUNR", name="Bezeichnung (EQKTX)",
                              equipment_type="Anlagenart", site_id="Werk", line_id="Linie",
                              process_step="Prozessschritt", manufacturer="Hersteller", model="Typbez.",
                              criticality="ABC-Kz.", install_date="Inbetriebnahme",
                              rated_rate="Nennleistung [Stk/h]", aliases="Kurzbez. / Alias"),
                 ts=dict(install_date=TsFormat("excel_date")), footer_rows=[["Summe Equipments:", "{n}"]],
                 note="German + SAP field names; title row; footer row; dotted functional locations as ids; "
                      "EQUNR (8-digit SAP equipment number) as an extra id column."),
        FileSpec("dependency", "SAP_Stammdaten_Anlagen.xlsx", "xlsx", sheet="Abhängigkeiten", lang="de",
                 columns=dict(from_equipment_id="Von Techn. Platz", to_equipment_id="Nach Techn. Platz",
                              dependency_type="Beziehungsart"),
                 value_maps=dict(dependency_type={"feeds": "Materialfluss", "supplies_utility": "Medienversorgung"})),
        FileSpec("component", "SAP_Stammdaten_Anlagen.xlsx", "xlsx", sheet="Baugruppen", lang="de", columns=dict(
            component_id="Baugruppe", equipment_id="Techn. Platz", name="Bezeichnung", component_type="Art")),
        FileSpec("sensor", "SAP_Stammdaten_Anlagen.xlsx", "xlsx", sheet="Messpunkte", lang="de", columns=dict(
            sensor_id="Messpunkt", equipment_id="Techn. Platz", measure="Messgröße", unit="ME", normal_min="UGW",
            normal_max="OGW"),
            value_maps=dict(measure={"temperature": "Temperatur", "vibration": "Schwingung", "pressure": "Druck",
                                     "current": "Strom"})),
        # --- Turkish MES export with a two-row header (group band + sub-header)
        FileSpec("production_run", "MES_uretim_raporu.xlsx", "xlsx", sheet="Üretim Emirleri", lang="tr",
                 title_rows=["MES Üretim Raporu (SYNTHETIC) 01.09.2025 - 30.11.2025"],
                 columns=dict(run_id="İş Emri", line_id="Hat Kodu", product_id="Malzeme", batch_id="Parti No",
                              shift="Vardiya", operator_id="Sicil", start="Başlangıç (UTC+3)",
                              end="Bitiş (UTC+3)", planned_time_min="Plan", run_time_min="Gerçekleşen",
                              planned_qty="Hedef", produced_qty="Üretilen", good_qty="Sağlam", scrap_qty="Hurda",
                              material_lot="Lot", supplier="Tedarikçi"),
                 header_groups=dict(start="Zaman", end="Zaman", planned_time_min="Süre (dk)",
                                    run_time_min="Süre (dk)", planned_qty="Miktar (adet)",
                                    produced_qty="Miktar (adet)", good_qty="Miktar (adet)",
                                    scrap_qty="Miktar (adet)", material_lot="Malzeme Girdisi",
                                    supplier="Malzeme Girdisi"),
                 ts=dict(start=xl_local, end=xl_local), id_repr=dict(line_id="mes_code"),
                 note="Turkish; title row + two-row header (group band 'Süre (dk)' / 'Miktar (adet)' over "
                      "ambiguous sub-headers 'Plan', 'Gerçekleşen', 'Hedef'); Excel local datetimes (UTC+3)."),
        # --- ONE combined SAP-PM export: downtime notifications + maintenance orders (record type 'Satzart')
        FileSpec("downtime", "SAP_PM_Stoerungen_Auftraege.csv", "csv", sep=";", decimal=",", lang="de",
                 const_columns={"Satzart": "STÖR"},
                 columns=dict(site_id="Werk", line_id="Linie", equipment_id="Equipment", start="Beginn (GMT+03:00)",
                              end="Ende (GMT+03:00)", duration_min="Dauer [min]", category="Stillstandsart",
                              reason_code="Ursache", description="Text", wo_id="Auftrag"),
                 ts=dict(start=gmt, end=gmt), id_repr=dict(site_id="alias:0", line_id="alias:2",
                                                           equipment_id="cmms_code"),
                 value_maps=dict(category={"planned": "geplant", "unplanned": "ungeplant"}, reason_code=DE_REASONS),
                 duplicate_rows=4,
                 note="Combined export: rows with Satzart=STÖR are line stoppages (one row per stopped line); "
                      "German; ';' separator, decimal comma; local time with GMT+03:00 in the header; "
                      "SAP equipment numbers."),
        FileSpec("work_order", "SAP_PM_Stoerungen_Auftraege.csv", "csv", sep=";", decimal=",", lang="de",
                 const_columns={"Satzart": "AUFTR"},
                 columns=dict(wo_id="Auftrag", wo_type="Auftragsart", priority="Prio", status="Systemstatus",
                              created="Angelegt (GMT+03:00)", started="Arbeitsbeginn (GMT+03:00)",
                              completed="Techn. Abschluss (GMT+03:00)", site_id="Werk", equipment_id="Equipment",
                              equipment_name="Equipment-Bez.", failure_mode="Schadensbild",
                              component_name="Baugruppe", technician="Techniker", labor_hours="Ist-Arbeit [h]",
                              parts_cost="Materialkosten [EUR]", notes="Text"),
                 ts=dict(created=gmt, started=gmt, completed=gmt),
                 id_repr=dict(site_id="alias:0", equipment_id="cmms_code"),
                 value_maps=dict(wo_type={"corrective": "PM01", "preventive": "PM02", "inspection": "PM03"},
                                 status={"completed": "TABG", "in_progress": "FREI", "open": "EROF"},
                                 priority={"P1": "1-sehr hoch", "P2": "2-hoch", "P3": "3-mittel", "P4": "4-niedrig"}),
                 note="Same file as the stoppages: rows with Satzart=AUFTR are PM orders (PM01 corrective, PM02 "
                      "preventive, PM03 inspection); status TABG = technically completed."),
        # --- historian (English camelCase)
        FileSpec("sensor_reading", "historian_export.csv", "csv", columns=dict(
            sensor_id="tagName", ts="sampleTime", value="pv", unit="engUnit"),
            ts=dict(ts=TsFormat("iso_z")),
            note="Hourly long format, ISO-8601 UTC (Z); Gebze pressures in MPa."),
        # --- Turkish LIMS CSV with a unit row under the header and a footer row
        FileSpec("inspection", "kalite_muayene.csv", "csv", sep=";", decimal=",", lang="tr", columns=dict(
            inspection_id="Muayene No", batch_id="Parti", product_id="Malzeme Kodu", line_id="Hat",
            inspected_date="Muayene Tarihi", inspected_qty="Numune", defect_qty="Hatalı", defect_pct="Hata Oranı",
            defect_type="Hata Türü", result="Karar", inspector="Kontrolör"),
            unit_row=dict(inspected_date="gg.aa.yyyy", inspected_qty="adet", defect_qty="adet", defect_pct="%"),
            footer_rows=[["TOPLAM", "{n} kayıt"]],
            ts=dict(inspected_date=TsFormat("date_text", "%d.%m.%Y")), id_repr=dict(line_id="alias:1"),
            value_maps=dict(result={"pass": "UYGUN", "conditional": "ŞARTLI", "fail": "RET"}),
            note="Turkish; ';' + decimal comma; unit row directly under the header; footer row; line names."),
        FileSpec("inventory", "stok_durumu.xlsx", "xlsx", sheet="Günlük Stok", lang="tr",
                 title_rows=["Günlük stok raporu (SYNTHETIC)", "Kaynak: depo yönetim sistemi"], columns=dict(
                     snapshot_date="Tarih", product_id="Malzeme", warehouse="Depo", on_hand_qty="Eldeki Miktar",
                     safety_stock="Emniyet Stoğu", uom="Birim"),
                 ts=dict(snapshot_date=TsFormat("excel_date")), value_maps=dict(uom={"ST": "adet"})),
        # --- deeply nested ERP sales export (German camelCase keys)
        FileSpec("sales_order", "erp/sd_auftraege_export.json", "json", json_root="export.daten.kundenauftraege",
                 json_meta={"export.kopf.system": "ERP SD (SYNTHETIC)", "export.kopf.mandant": "100",
                            "export.kopf.stichtag": "2025-11-30"},
                 columns=dict(order_id="belegNr", customer_id="partner.auftraggeber.kdNr",
                              product_id="position.material.matNr", qty="position.menge.wert",
                              uom="position.menge.me", order_date="termine.belegDatum",
                              due_date="termine.wunschLieferDatum", ship_date="termine.warenausgang.istDatum",
                              status="status.lieferStatus", unit_price="position.preis.netto",
                              currency="position.preis.waehrung"),
                 ts=dict(order_date=TsFormat("date_text", "%Y-%m-%d"), due_date=TsFormat("date_text", "%Y-%m-%d"),
                         ship_date=TsFormat("date_text", "%Y-%m-%d")),
                 value_maps=dict(status={"shipped": "geliefert", "backorder": "Rückstand", "open": "offen"}),
                 note="Records 3 levels deep; fields nested up to 4 levels (dotted after flattening)."),
        FileSpec("customer", "crm_accounts.csv", "csv", columns=dict(
            customer_id="accountNo", name="accountName", segment="custSegment", city="billingCity",
            country="countryIso")),
        FileSpec("product", "Materialstamm.xlsx", "xlsx", sheet="MARA", lang="de", columns=dict(
            product_id="MATNR", name="MAKTX", family="MATKL", uom="MEINS", unit_price="VK-Preis",
            unit_cost="Std.-Preis", currency="Waehrung", site_id="WERKS")),
        FileSpec("financial", "Kalkulationsparameter.xlsx", "xlsx", sheet="Parameter", lang="de", columns=dict(
            parameter="Kennzahl", scope="Bezugsobjekt", value="Wert", unit="Einheit", note="Bemerkung"),
            value_maps=dict(parameter=fin_names),
            note="German parameter names; no downtime cost for K-HAT-02, no penalty for Gebze."),
        FileSpec("operator", "personel_listesi.csv", "csv", lang="tr", columns=dict(
            operator_id="Sicil No", name="Adı Soyadı", site_id="Fabrika", role="Görevi", shift="Vardiya"),
            id_repr=dict(site_id="alias:1"),
            value_maps=dict(role={"Line lead": "Hat Şefi", "Relief operator": "Yedek Operatör"})),
    ]
    return VariantSpec(
        name="blind", seed=90210, enterprise=ENT,
        industry="Automotive body parts (sheet-metal stamping and robotic spot welding)",
        currency="EUR", start=date(2025, 9, 1), end=date(2025, 11, 30), as_of=date(2025, 11, 30),
        sites=sites, lines=lines, equipment=equipment, products=products, customers=customers,
        relief_operators_per_site=2, shift_codes=("S1", "S2", "S3"),
        first_names=("Emre", "Elif", "Burak", "Zeynep", "Murat", "Ayşe", "Can", "Merve", "Hakan", "Selin", "Oğuz",
                     "Derya", "Kerem", "Ebru", "Tolga", "Gizem"),
        last_names=("Yılmaz", "Kaya", "Demir", "Şahin", "Çelik", "Öztürk", "Aydın", "Arslan", "Doğan", "Koç",
                    "Kurt", "Polat"),
        technicians=("M. Kaya", "S. Demir", "J. Becker", "O. Arslan", "T. Koç"),
        inspectors=("QS-1 E. Doğan", "QS-2 H. Polat"),
        scenarios=sc, finance=finance, files=files, docs=blind_docs.doc_specs(),
        id_formats=dict(operator="{site}-{n:04d}", run="AE{n:07d}", batch="CH{d:%y%m%d}-{line}-{shift}",
                        inspection="MK-{n:06d}", order="KA{n:08d}", wo="4{n:07d}", downtime="M{n:07d}",
                        failure="SM-{n:05d}"),
        sensor_glitches=4, sales_code_noise_rows=5,
        readme_title="Kemerli Karosser Systeme A.Ş. - SYNTHETIC blind dataset (never-tuned generalization test)",
        extra=dict(doc_meta_date="D:20251130200000+03'00'", tz_label="UTC+3", cost_scale=1.0),
    )
