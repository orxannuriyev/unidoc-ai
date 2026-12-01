"""HELD-OUT variant (generalization test): fictional dairy cooperative with THREE sites in Kazakhstan.

Deliberately different from the demo variant: other industry, numeric SAP-style equipment numbers,
other file names/formats/column names (Russian + English), UTC+5, psi pressure units, a footer row,
JSON-lines CMMS export, CSV telemetry, Excel sales export, finance parameter names in Russian, a
different period (2025-02-01 .. 2025-05-31) and its own injected scenarios.  All names are invented.
"""
from __future__ import annotations

from datetime import date, datetime

import numpy as np

from ..model import (AmbiguousAlias, Bottleneck, Contradiction, CustomerSpec, EquipmentSpec, FileSpec, ForcedFailure,
                     LineSpec, LotDefectSpike, MissingData, ProductSpec, RecurringFailure, Scenarios, SiteSpec,
                     TsFormat, VariantSpec)
from .common import curr, fm, pres, temp, vib
from . import heldout_docs

ENT = "Altyn Dala Dairy Cooperative"
RU_REASONS = {"MECH": "Механическая неисправность", "ELEC": "Электрическая неисправность", "UTIL-STEAM": "Нет пара",
              "UTIL-COOL": "Нет холода", "UTIL-AIR": "Нет сжатого воздуха", "JAM": "Затор",
              "MAT": "Нехватка материала", "QA": "Контроль качества", "SENS": "Сбой датчика",
              "CIP": "Внеплановая мойка", "PM": "Плановое ТО"}
MINOR = (("JAM", "Затор упаковки"), ("MAT", "Нет упаковочного материала"), ("QA", "Отбор проб / контроль"),
         ("SENS", "Сбой датчика"), ("CIP", "Внеплановая мойка CIP"))

SITE_NUM = {"KST": "31", "PTR": "32", "KRG": "33"}


def _eid(site: str, line: int, step: int) -> str:
    return f"{SITE_NUM[site]}{line:02d}{step:02d}"


def _dairy_line(site: str, n: int, psi: bool, nominal: float, bottleneck_step: int | None = None
                ) -> list[EquipmentSpec]:
    L = f"{site}-L{n}"
    pu = "psi" if psi else "bar"
    steps = [
        ("separator", "Separator", "Сепаратор", "Westfalen Dairy Tech", "SX-30",
         (fm("Bowl seal leak", "BWL", 1, rep=120), fm("Drive belt break", "BLT", 1, rep=80)), (), ()),
        ("pasteurizer", "Plate Pasteurizer", "Пастеризатор", "Nordtherm", "PHE-12",
         (fm("Plate gasket leak", "GSK", 1, rep=180), fm("Flow diversion valve fault", "FDV", 1, rep=100)),
         (temp(76.0, 72.0, 80.0, idle=20.0, noise=0.4), pres(3.5, 2.5, 4.5, pu, idle=0.5, noise=0.08)),
         (("GSK", "Plate gaskets", "seal"), ("FDV", "Flow diversion valve", "valve"))),
        ("homogenizer", "Homogenizer", "Гомогенизатор", "Pressline", "HG-8",
         (fm("Homogenizing valve wear", "HV", 1, rep=110),
          fm("Crankshaft bearing failure", "BRG", 0.7, pre="vibration", days=2.5, gain=2.6, rep=280)),
         (pres(180.0, 150.0, 220.0, pu, idle=1.0, noise=2.5), vib(3.0, 7.1, 0.3)),
         (("HV", "Homogenizing valve", "valve"), ("BRG", "Crankshaft bearing", "bearing"))),
        ("filler", "Filling Machine", "Разливочный автомат", "Aseptica", "FM-6000" if site != "PTR" else "CF-12",
         (fm("Sealing jaw failure", "JAW", 1, rep=90), fm("Dosing pump fault", "DOS", 1, rep=110)), (), ()),
        ("case_packer", "Case Packer", "Упаковщик", "Boxline", "CP-60",
         (fm("Gripper fault", "GRP", 1, rep=70),), (), ()),
    ]
    out = []
    for k, (typ, nm, ru, oem, model, modes, sensors, comps) in enumerate(steps, start=1):
        bn = bottleneck_step == k
        out.append(EquipmentSpec(
            _eid(site, n, k), L, f"{nm} {site}-{n}", typ, oem, model, "A" if k in (2, 4) else "B",
            date(2018 + (k % 4), 1 + k, 10), k, nominal * (1.08 if bn else 1.3 + 0.05 * k), "",
            f"{ru} №{n}" if site == "KST" else f"{ru} {site} {n}",
            registry_aliases=((f"{ru} №{n}",) if site == "KST" and k in (2, 3) else ()),
            failure_rate_per_1000h=0.5 if not bn else 0.7, failure_modes=modes,
            minor_stop_per_day=0.5 if not bn else 3.8, minor_stop_median_min=11.0 if not bn else 14.0,
            minor_reasons=MINOR, sensors=sensors, components=comps or tuple((m.component, m.mode, "part")
                                                                             for m in modes)))
    return out


def _cheese_line(site: str, n: int) -> list[EquipmentSpec]:
    L = f"{site}-L{n}"
    steps = [
        ("pasteurizer", "Milk Pasteurizer", "Пастеризатор", (fm("Plate gasket leak", "GSK", 1, rep=160),),
         (temp(74.0, 72.0, 78.0, idle=20.0, noise=0.4),)),
        ("cheese_vat", "Cheese Vat", "Сыроизготовитель", (fm("Agitator gearbox failure", "AGB", 1, rep=240,
                                                               pre="vibration", days=2.0, gain=2.4),),
         (temp(32.0, 30.0, 36.0, noise=0.3), curr(45.0, 60.0, noise=1.0), vib(2.2, 7.1, 0.2))),
        ("press", "Cheese Press", "Пресс", (fm("Pneumatic cylinder failure", "CYL", 1, rep=90),), ()),
        ("brine", "Brining System", "Солильный бассейн", (fm("Brine pump failure", "BP", 1, rep=120),), ()),
        ("packer", "Vacuum Packer", "Вакуумный упаковщик", (fm("Seal bar failure", "SB", 1, rep=80),), ()),
    ]
    out = []
    for k, (typ, nm, ru, modes, sensors) in enumerate(steps, start=1):
        bn = k == 3
        out.append(EquipmentSpec(
            _eid(site, n, k), L, f"{nm} {site}-{n}", typ, "Caseus Machinery", f"CM-{k}0", "A" if k <= 2 else "B",
            date(2021, k, 1), k, 500.0 if bn else 620.0, "", f"{ru} {site}", f"K-{k:02d}",
            registry_aliases=(f"K-{k:02d}",) if k in (1, 2) else (),
            failure_rate_per_1000h=0.45, failure_modes=modes, minor_stop_per_day=3.6 if bn else 0.4,
            minor_stop_median_min=13.0 if bn else 10.0, minor_reasons=MINOR, sensors=sensors,
            components=tuple((m.component, m.mode, "part") for m in modes)))
    return out


def _utilities() -> list[EquipmentSpec]:
    boil_modes = (fm("Feedwater pump bearing failure", "FWP", 1, pre="vibration", days=2.5, gain=2.8, rep=300,
                     code="UTIL-STEAM"),
                  fm("Burner flame failure", "BRN", 1.5, rep=120, code="UTIL-STEAM"))
    comps = (("FWP", "Feedwater pump", "pump"), ("BRN", "Burner", "burner"), ("DRM", "Steam drum", "vessel"))
    return [
        EquipmentSpec("319001", "KST-UT", "Steam Boiler 1 KST", "steam_boiler", "Steppe Thermal", "SB-4", "A",
                      date(2016, 9, 1), None, None, "", "Котёл 1", registry_aliases=("Котёл 1", "Boiler 1"),
                      failure_rate_per_1000h=0.3, failure_modes=boil_modes,
                      sensors=(temp(185.0, 150.0, 220.0, idle=60.0, noise=2.0, seasonal=-4.0),
                               pres(10.0, 8.5, 11.5, idle=0.5, noise=0.12), vib(2.4, 7.1, 0.2), curr(60.0, 80.0)),
                      supplies=("310102", "310202"), components=comps),
        EquipmentSpec("319002", "KST-UT", "Ammonia Refrigeration KST", "refrigeration", "Polar Dynamics", "NH3-200",
                      "A", date(2016, 9, 1), None, None, "", "Аммиачная холодильная установка",
                      failure_rate_per_1000h=0.2,
                      failure_modes=(fm("Compressor trip", "RC", 1, rep=90, code="UTIL-COOL"),),
                      sensors=(temp(2.0, 0.0, 4.0, idle=9.0, noise=0.2, seasonal=0.6),),
                      supplies=("310104", "310204"), components=(("RC", "Refrigeration compressor", "compressor"),)),
        EquipmentSpec("319003", "KST-UT", "Air Compressor KST", "air_compressor", "Kaspi Aerotech", "RSC-22", "B",
                      date(2019, 2, 1), None, None, "", "Компрессор КСТ", failure_rate_per_1000h=0.25,
                      failure_modes=(fm("Inlet valve failure", "VLV", 1, rep=110, code="UTIL-AIR"),),
                      supplies=("310105", "310205"), components=(("VLV", "Inlet valve", "valve"),)),
        EquipmentSpec("329001", "PTR-UT", "Steam Boiler 1 PTR", "steam_boiler", "Steppe Thermal", "SB-2", "A",
                      date(2017, 4, 1), None, None, "", "Котёл 1", registry_aliases=("Котёл 1",),
                      failure_rate_per_1000h=0.3, failure_modes=boil_modes,
                      sensors=(temp(180.0, 150.0, 220.0, idle=60.0, noise=2.0),
                               pres(9.0, 7.5, 10.5, "psi", idle=0.5, noise=0.12), vib(2.3, 7.1, 0.2)),
                      supplies=("320102",), components=comps),
        EquipmentSpec("329002", "PTR-UT", "Chiller PTR", "chiller", "Polar Dynamics", "PCW-120", "A",
                      date(2017, 4, 1), None, None, "", "Чиллер ПТР", failure_rate_per_1000h=0.25,
                      failure_modes=(fm("Refrigerant leak", "CIRC", 1, pre="temperature", days=2.0, gain=1.5, rep=200,
                                        code="UTIL-COOL"),),
                      sensors=(temp(4.0, 2.0, 7.0, idle=12.0, noise=0.2),), supplies=("320104",),
                      components=(("CIRC", "Refrigerant circuit", "circuit"),)),
        EquipmentSpec("339001", "KRG-UT", "Steam Boiler KRG", "steam_boiler", "Steppe Thermal", "SB-2", "A",
                      date(2020, 10, 1), None, None, "", "Паровой котёл КРГ", failure_rate_per_1000h=0.3,
                      failure_modes=boil_modes, sensors=(temp(178.0, 150.0, 220.0, idle=60.0, noise=2.0),
                                                         pres(9.0, 7.5, 10.5, idle=0.5, noise=0.12)),
                      supplies=("330101",), components=comps),
    ]


def _equipment() -> list[EquipmentSpec]:
    eqs = (_dairy_line("KST", 1, False, 6000.0) + _dairy_line("KST", 2, False, 4000.0)
           + _dairy_line("PTR", 1, True, 12000.0) + _cheese_line("KRG", 1) + _utilities())
    perm = np.random.default_rng(777).permutation(len(eqs))
    for e, k in zip(eqs, perm):
        object.__setattr__(e, "cmms_code", f"EQ-{k + 1:04d}")
    for e in eqs:
        if e.equipment_id in {"310102", "319001", "320104", "330102"}:
            object.__setattr__(e, "registry_aliases", tuple(e.registry_aliases) + (e.cmms_code,))
    # chosen bottleneck: KRG press (step 3) via _cheese_line; S3 recurring on KST-1 homogenizer
    return eqs


def build() -> VariantSpec:
    equipment = _equipment()
    sites = [
        SiteSpec("KST", "Kostanay Dairy Plant", ENT, "Kostanay", "Kazakhstan", "Asia/Almaty", 5, "KST-SKL",
                 aliases=("Костанай", "Kostanay")),
        SiteSpec("PTR", "Petropavl Dairy Plant", ENT, "Petropavl", "Kazakhstan", "Asia/Almaty", 5, "PTR-SKL",
                 aliases=("Петропавловск", "Petropavl")),
        SiteSpec("KRG", "Karaganda Cheese Plant", ENT, "Karaganda", "Kazakhstan", "Asia/Almaty", 5, "KRG-SKL",
                 aliases=("Караганда", "Karaganda")),
    ]
    dairy_def = (("Seal leak", 0.3), ("Underfill", 0.3), ("Damaged pack", 0.25), ("Date code missing", 0.15))
    cup_def = (("Seal leak (lid)", 0.25), ("Underfill", 0.3), ("Cup deformation", 0.25), ("Date code missing", 0.2))
    chs_def = (("Shape defect", 0.4), ("Salt out of spec", 0.3), ("Vacuum leak", 0.3))
    lines = [
        LineSpec("KST-L1", "KST", "Kostanay Milk Line", "Pasteurized milk", 6000.0, "KST-MILK",
                 aliases=("KST-MILK", "Линия молока КСТ"), products=("MLK-25-1L", "MLK-32-1L"), block_days=2,
                 base_perf=0.88, base_defect=0.008, defect_types=dairy_def, sample_size=80, pm_interval_days=7,
                 pm_offset_days=2, pm_start_hour=6, pm_hours=3.0, pm_asset="310102", material_kind="Raw milk",
                 suppliers=("Farm group North", "Farm group South"), lot_prefix="RM1", lot_days=(1, 2)),
        LineSpec("KST-L2", "KST", "Kostanay Kefir Line", "Fermented milk", 4000.0, "KST-KEFR",
                 aliases=("KST-KEFR", "Линия кефира КСТ"), products=("KEF-25-1L", "KEF-10-05L"), block_days=2,
                 base_perf=0.87, base_defect=0.009, defect_types=dairy_def, sample_size=80, pm_interval_days=7,
                 pm_offset_days=4, pm_start_hour=6, pm_hours=3.0, pm_asset="310202", material_kind="Raw milk",
                 suppliers=("Farm group North", "Farm group South"), lot_prefix="RM2", lot_days=(1, 2)),
        LineSpec("KST-UT", "KST", "Kostanay Utilities", "Utilities", None, None, aliases=("KST utilities",),
                 is_utility=True),
        LineSpec("PTR-L1", "PTR", "Petropavl Yogurt Cup Line", "Yogurt", 12000.0, "PTR-YOG",
                 aliases=("PTR-YOG", "Линия йогурта ПТР"), products=("YOG-ST-150", "YOG-FR-150"), block_days=3,
                 base_perf=0.89, base_defect=0.011, defect_types=cup_def, sample_size=100, pm_interval_days=10,
                 pm_offset_days=3, pm_start_hour=7, pm_hours=4.0, pm_asset="320104",
                 material_kind="Lid film", suppliers=("Uralpack Film LLC", "Ishim Packaging LLP"), lot_prefix="FL"),
        LineSpec("PTR-UT", "PTR", "Petropavl Utilities", "Utilities", None, None, aliases=("PTR utilities",),
                 is_utility=True),
        LineSpec("KRG-L1", "KRG", "Karaganda Cheese Line", "Hard cheese", 450.0, "KRG-CHS",
                 aliases=("KRG-CHS", "Линия сыра КРГ"), products=("CHS-RUS-KG",), block_days=1, base_perf=0.85,
                 base_defect=0.02, defect_types=chs_def, sample_size=40, pm_interval_days=14, pm_offset_days=6,
                 pm_hours=5.0, pm_asset="330102", material_kind="Rennet", suppliers=("Enzyme Partners LLP",),
                 lot_prefix="RN", lot_days=(5, 9)),
        LineSpec("KRG-UT", "KRG", "Karaganda Utilities", "Utilities", None, None, aliases=("KRG utilities",),
                 is_utility=True),
    ]
    products = [
        ProductSpec("MLK-25-1L", "Milk 2.5% 1 L", "Milk", "L", 520.0, 390.0, "KZT", "KST-L1", "KST", (2000, 9000)),
        ProductSpec("MLK-32-1L", "Milk 3.2% 1 L", "Milk", "L", 560.0, 420.0, "KZT", "KST-L1", "KST", (2000, 9000)),
        ProductSpec("KEF-25-1L", "Kefir 2.5% 1 L", "Kefir", "L", 610.0, 450.0, "KZT", "KST-L2", "KST", (1500, 7000)),
        ProductSpec("KEF-10-05L", "Kefir 1% 0.5 L", "Kefir", "L", 680.0, 500.0, "KZT", "KST-L2", "KST", (1500, 7000)),
        ProductSpec("YOG-ST-150", "Yogurt plain 150 g cup", "Yogurt", "pcs", 290.0, 190.0, "KZT", "PTR-L1", "PTR",
                    (5000, 25000), target_days=4.5),
        ProductSpec("YOG-FR-150", "Yogurt fruit 150 g cup", "Yogurt", "pcs", 320.0, 215.0, "KZT", "PTR-L1", "PTR",
                    (5000, 25000), target_days=4.5),
        ProductSpec("CHS-RUS-KG", "Hard cheese 'Steppe' per kg", "Cheese", "kg", 3900.0, 2900.0, "KZT", "KRG-L1",
                    "KRG", (400, 1600)),
    ]
    customers = [
        CustomerSpec("KZ-0101", "Steppe Market LLP", "Retail chain", "Kostanay", "KZ", "KST", 3.0, 0.95),
        CustomerSpec("KZ-0102", "Tobol Distribution LLP", "Distributor", "Rudny", "KZ", "KST", 2.0, 0.93),
        CustomerSpec("KZ-0103", "Kostanay HoReCa Supply", "HoReCa", "Kostanay", "KZ", "KST", 1.0, 1.0),
        CustomerSpec("KZ-0104", "Arkalyk Food Trade", "Retail", "Arkalyk", "KZ", "KST", 1.0, 1.0),
        CustomerSpec("KZ-0201", "North Fresh Trade LLP", "Retail chain", "Petropavl", "KZ", "PTR", 2.5, 0.94),
        CustomerSpec("KZ-0202", "Yesil Food Service", "HoReCa", "Petropavl", "KZ", "PTR", 1.0, 1.0),
        CustomerSpec("KZ-0203", "Kokshe Wholesale LLP", "Distributor", "Kokshetau", "KZ", "PTR", 1.5, 0.95),
        CustomerSpec("KZ-0301", "Saryarka Cheese Traders", "Distributor", "Karaganda", "KZ", "KRG", 2.0, 0.95),
        CustomerSpec("KZ-0302", "Central Steppe Wholesale", "Distributor", "Temirtau", "KZ", "KRG", 1.5, 0.96),
        CustomerSpec("KZ-0303", "Nura Gourmet Shops", "Retail", "Karaganda", "KZ", "KRG", 1.0, 1.0),
    ]
    sc = Scenarios(
        forced=[
            ForcedFailure("H1", "Kostanay milk and kefir lines stopped by Steam Boiler 1 feedwater pump failure",
                          "319001", datetime(2025, 5, 30, 5, 20), 380, "Feedwater pump bearing failure", "FWP",
                          "UTIL-STEAM", description="Котёл 1 остановлен по низкому уровню воды - отказ питательного "
                                                    "насоса. Нет пара на пастеризаторы",
                          wo_notes=("Boiler 1 tripped on low drum level. Feedwater pump bearing seized; pump replaced "
                                    "with standby unit, bearing ordered. Vibration on pump had been increasing."),
                          documented_cause="Feedwater pump bearing seizure on Steam Boiler 1 (319001)",
                          precursor="vibration", precursor_days=2.6, precursor_gain=3.4, headline=True, shortage=True,
                          parts_cost=850000.0),
            ForcedFailure("H5", "Karaganda cheese vat agitator gearbox failure", "330102",
                          datetime(2025, 4, 17, 10, 30), 260, "Agitator gearbox failure", "AGB", "MECH",
                          description="Отказ редуктора мешалки сыроизготовителя",
                          wo_notes="Agitator gearbox of cheese vat failed; gearbox replaced from stock.",
                          documented_cause="Agitator gearbox failure (worn gears) on cheese vat 330102",
                          precursor="vibration", precursor_days=2.0, precursor_gain=2.4, parts_cost=1250000.0),
        ],
        recurring=[RecurringFailure("H3", "Recurring homogenizing-valve wear on Kostanay milk line", "310103",
                                    "Homogenizing valve wear", "HV", date(2025, 2, 9), (9, 16), (60, 140), "MECH",
                                    documented_cause="Homogenizing valve wear (abrasive milk solids)",
                                    wo_notes="Homogenizing valve seat and impact ring replaced.")],
        lot_spikes=[LotDefectSpike("H2", "Lid-film lot causes seal leaks on Petropavl yogurt line", "PTR-L1",
                                   date(2025, 3, 10), date(2025, 3, 14), "UPF-0225-88", "Uralpack Film LLC", 0.07,
                                   "Seal leak (lid)", "Lid film lot UPF-0225-88 with out-of-spec sealing lacquer "
                                   "(seal strength 2.1 N vs 3.5 N min)")],
        bottlenecks=[Bottleneck("H4", "Chronic bottleneck: Karaganda cheese press", "330103")],
        contradictions=[Contradiction("H5", "Investigation act states 2 h downtime, stoppage log shows 260 min",
                                      "H5", 120, "akt_rassledovaniya_KRG_2025-04-17.pdf")],
        missing=[MissingData("H6", "Missing maintenance completion times, telemetry outage and missing stock row",
                             4, "PTR", datetime(2025, 4, 2, 0), datetime(2025, 4, 3, 18),
                             ("YOG-FR-150", date(2025, 3, 21)))],
        ambiguous=[AmbiguousAlias("H7", "'Котёл 1' names a boiler at two sites", "Котёл 1", ("319001", "329001"))],
    )
    finance = [
        dict(parameter="downtime_cost_per_hour", scope="KST-MILK", value=980000.0, unit="KZT/h",
             note="Полная стоимость часа простоя линии"),
        dict(parameter="downtime_cost_per_hour", scope="KST-KEFR", value=760000.0, unit="KZT/h",
             note="Полная стоимость часа простоя линии"),
        dict(parameter="downtime_cost_per_hour", scope="PTR-YOG", value=820000.0, unit="KZT/h",
             note="Полная стоимость часа простоя линии"),
        dict(parameter="late_penalty_pct_per_day", scope="Костанай", value=0.3, unit="% в день",
             note="Договорной штраф за просрочку"),
        dict(parameter="late_penalty_pct_per_day", scope="Петропавловск", value=0.4, unit="% в день",
             note="Договорной штраф за просрочку"),
        dict(parameter="labor_rate_per_hour", scope="*", value=3200.0, unit="KZT/h", note="Средняя ставка"),
        dict(parameter="scrap_cost_basis", scope="*", value=1.0, unit="x unit_cost", note="Брак по себестоимости"),
    ]
    fin_names = {"downtime_cost_per_hour": "Стоимость простоя (час)", "late_penalty_pct_per_day": "Штраф за просрочку",
                 "labor_rate_per_hour": "Ставка оператора (час)", "scrap_cost_basis": "База оценки брака"}
    tsl = TsFormat("text_local", "%d.%m.%Y %H:%M")
    files = [
        FileSpec("site", "equipment_master.xlsx", "xlsx", sheet="Площадки", lang="ru", columns=dict(
            site_id="Код площадки", name="Наименование", enterprise="Предприятие", city="Город", country="Страна",
            timezone="Часовой пояс")),
        FileSpec("line", "equipment_master.xlsx", "xlsx", sheet="Линии", lang="ru", columns=dict(
            line_id="Код линии", site_id="Площадка", name="Наименование линии", product_family="Группа продукции",
            nominal_rate_per_hour="Номинальная производительность (ед/ч)", shifts_per_day="Смен в сутки",
            aliases="Другие коды")),
        FileSpec("equipment", "equipment_master.xlsx", "xlsx", sheet="Оборудование", lang="ru",
                 columns=dict(equipment_id="Номер оборудования", name="Наименование", equipment_type="Класс",
                              site_id="Площадка", line_id="Линия", process_step="Шаг процесса",
                              manufacturer="Производитель", model="Модель", criticality="Критичность",
                              install_date="Дата ввода", rated_rate="Паспортная производительность (ед/ч)",
                              aliases="Синонимы"),
                 ts=dict(install_date=TsFormat("excel_date")), footer_rows=[["Итого позиций:", len(equipment)]],
                 note="Russian headers; footer total row below the data; numeric SAP-style equipment numbers."),
        FileSpec("dependency", "equipment_master.xlsx", "xlsx", sheet="Связи", lang="ru", columns=dict(
            from_equipment_id="Источник", to_equipment_id="Потребитель", dependency_type="Тип связи"),
            value_maps=dict(dependency_type={"feeds": "поток продукта", "supplies_utility": "энергоноситель"})),
        FileSpec("component", "equipment_master.xlsx", "xlsx", sheet="Узлы", lang="ru", columns=dict(
            component_id="Код узла", equipment_id="Номер оборудования", name="Узел", component_type="Тип")),
        FileSpec("sensor", "equipment_master.xlsx", "xlsx", sheet="Датчики", lang="ru", columns=dict(
            sensor_id="Тег", equipment_id="Номер оборудования", measure="Величина", unit="Ед. изм.",
            normal_min="Мин", normal_max="Макс")),
        FileSpec("production_run", "production_orders.xlsx", "xlsx", sheet="MES export", columns=dict(
            run_id="Order No", line_id="Line code", product_id="Article", batch_id="Lot", shift="Shift",
            operator_id="Operator ID", start="Start (ISO)", end="Finish (ISO)", planned_time_min="Sched. min",
            run_time_min="Run min", planned_qty="Target qty", produced_qty="Output qty", good_qty="Good qty",
            scrap_qty="Rejects", material_lot="Input lot", supplier="Input supplier"),
            ts=dict(start=TsFormat("iso_z"), end=TsFormat("iso_z")), id_repr=dict(line_id="mes_code"),
            note="UTC ISO strings with Z suffix stored as text; line codes KST-MILK style."),
        FileSpec("downtime", "stoppages_2025.csv", "csv", lang="ru", columns=dict(
            site_id="Площадка", line_id="Линия", equipment_id="Оборудование", start="Начало (UTC+5)",
            end="Окончание (UTC+5)", duration_min="Длительность, мин", category="Тип", reason_code="Причина",
            description="Комментарий", wo_id="Наряд"),
            ts=dict(start=tsl, end=tsl), id_repr=dict(site_id="alias:0", line_id="mes_code", equipment_id="mixed_local"),
            value_maps=dict(category={"planned": "План", "unplanned": "Внеплан"}, reason_code=RU_REASONS),
            duplicate_rows=3, note="Russian; local time text (UTC+5 in header); free-text equipment names."),
        FileSpec("work_order", "maintenance_orders.jsonl", "jsonl", columns=dict(
            wo_id="order_no", wo_type="kind", priority="prio", status="state", created="opened", started="started",
            completed="closed_at", equipment_id="equipment_no", equipment_name="equipment_text",
            failure_mode="fault_code", component_name="component", technician="tech", labor_hours="hours",
            parts_cost="material_cost_kzt", notes="remark"),
            ts=dict(created=TsFormat("iso_offset"), started=TsFormat("iso_offset"), completed=TsFormat("iso_offset")),
            id_repr=dict(equipment_id="cmms_code"),
            value_maps=dict(wo_type={"corrective": "CORR", "preventive": "PREV", "inspection": "INSP"},
                            status={"completed": "closed", "in_progress": "in_work", "open": "new"}),
            note="JSON lines; ISO timestamps with +05:00 offset; CMMS codes EQ-NNNN."),
        FileSpec("sensor_reading", "telemetry.csv", "csv", columns=dict(
            sensor_id="Tag", ts="Время (UTC)", value="Значение", unit="Ед. изм."),
            ts=dict(ts=TsFormat("text_utc", "%Y-%m-%d %H:%M")),
            note="Hourly long format, UTC; Petropavl pressures in psi."),
        FileSpec("inspection", "lab_results.xlsx", "xlsx", sheet="Results", columns=dict(
            inspection_id="Lab ID", batch_id="Batch No", product_id="SKU", line_id="Line", inspected_date="Test date",
            inspected_qty="Sample n", defect_qty="Nonconforming", defect_pct="NC %", defect_type="Defect class",
            result="Verdict", inspector="Lab tech"),
            ts=dict(inspected_date=TsFormat("date_text", "%Y/%m/%d")), id_repr=dict(line_id="mes_code"),
            value_maps=dict(result={"pass": "OK", "conditional": "HOLD", "fail": "NOK"})),
        FileSpec("inventory", "stock_levels.csv", "csv", columns=dict(
            snapshot_date="date", product_id="sku", warehouse="warehouse", on_hand_qty="qty_on_hand",
            safety_stock="min_qty", uom="unit"), ts=dict(snapshot_date=TsFormat("date_text", "%Y-%m-%d"))),
        FileSpec("sales_order", "orders_export.xlsx", "xlsx", sheet="Orders", columns=dict(
            order_id="Order", customer_id="Customer", product_id="Article", qty="Quantity", uom="Unit",
            order_date="Created", due_date="Due", ship_date="Delivered", status="State", unit_price="Price (KZT)",
            currency="Curr."),
            ts=dict(order_date=TsFormat("excel_date"), due_date=TsFormat("excel_date"),
                    ship_date=TsFormat("excel_date")),
            value_maps=dict(status={"shipped": "Delivered", "backorder": "Overdue", "open": "Open"})),
        FileSpec("customer", "customers.csv", "csv", columns=dict(
            customer_id="client_id", name="client_name", segment="segment", city="city", country="country")),
        FileSpec("product", "products.json", "json", json_root="items", json_meta={"export": "PIM (SYNTHETIC)"},
                 columns=dict(product_id="sku", name="title", family="category", uom="unit", unit_price="price.list",
                              unit_cost="price.cost", currency="price.currency", site_id="plant"),
                 id_repr=dict(site_id="alias:0")),
        FileSpec("financial", "cost_parameters.xlsx", "xlsx", sheet="Params", lang="ru", columns=dict(
            parameter="Параметр", scope="Объект", value="Значение", unit="Ед.", note="Примечание"),
            value_maps=dict(parameter=fin_names),
            note="Russian parameter names; missing downtime cost for KRG-CHS and penalty for Karaganda."),
        FileSpec("operator", "staff.csv", "csv", lang="ru", columns=dict(
            operator_id="Таб. номер", name="ФИО", site_id="Площадка", role="Должность", shift="Смена"),
            id_repr=dict(site_id="alias:0")),
    ]
    return VariantSpec(
        name="heldout", seed=55501, enterprise=ENT, industry="Dairy processing (milk, kefir, yogurt, cheese)",
        currency="KZT", start=date(2025, 2, 1), end=date(2025, 5, 31), as_of=date(2025, 5, 31),
        sites=sites, lines=lines, equipment=equipment, products=products, customers=customers,
        relief_operators_per_site=1, shift_codes=("N", "D", "E"),
        first_names=("Aidar", "Dana", "Yerlan", "Saule", "Marat", "Aigerim", "Nurlan", "Zhanna", "Timur", "Gulnar",
                     "Askar", "Madina", "Ruslan", "Aliya", "Daulet", "Asel"),
        last_names=("Abenov", "Seitkali", "Nurlanuly", "Tokaev", "Bekov", "Zhaksylyk", "Ospan", "Kassym", "Utepov",
                    "Ermekuly", "Sadyk", "Omar"),
        technicians=("A. Bekov", "M. Ospan", "R. Kassym", "D. Utepov", "T. Sadyk"),
        inspectors=("Lab-1 S. Omar", "Lab-2 A. Ermekuly"),
        scenarios=sc, finance=finance, files=files, docs=heldout_docs.doc_specs(),
        id_formats=dict(operator="{site}-T{n:03d}", run="MO-25-{n:06d}", batch="{site}-{d:%y%m%d}-{line}{shift}",
                        inspection="LAB{n:07d}", order="ZO{n:07d}", wo="RM-25-{n:05d}", downtime="ST-{site}-{n:05d}",
                        failure="FX-{n:05d}"),
        sensor_glitches=4, sales_code_noise_rows=6,
        readme_title="Altyn Dala Dairy Cooperative - SYNTHETIC held-out dataset (generalization test)",
        extra=dict(doc_meta_date="D:20250531200000+05'00'", tz_label="UTC+5", cost_scale=480.0),
    )
