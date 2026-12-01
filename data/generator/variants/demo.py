"""DEMO variant: fictional beverage + polymer-pipe enterprise with two sites in Azerbaijan.

All names (enterprise, customers, suppliers, OEMs, people) are invented.
"""
from __future__ import annotations

from datetime import date, datetime

import numpy as np

from ..model import (AmbiguousAlias, Bottleneck, Contradiction, CustomerSpec, DocSpec, EquipmentSpec, FileSpec,
                     ForcedFailure, LineSpec, LotDefectSpike, MissingData, ProductSpec, RecurringFailure, Scenarios,
                     SiteSpec, TsFormat, VariantSpec)
from .common import curr, fm, pres, temp, vib
from . import demo_docs

ENT = "NovaKhazar Industrial Group"
AZ_REASONS = {"MECH": "Mexaniki nasazlıq", "ELEC": "Elektrik nasazlığı", "UTIL-AIR": "Sıxılmış hava yoxdur",
              "UTIL-COOL": "Soyutma suyu yoxdur", "JAM": "Qısa dayanma (sıxışma)", "MAT": "Material çatışmazlığı",
              "QA": "Keyfiyyət dayanması", "SENS": "Sensor nasazlığı", "PM": "Planlı texniki xidmət"}


def _equipment() -> list[EquipmentSpec]:
    eqs: list[EquipmentSpec] = []
    # ---------------- Baku bottling lines -----------------------------------
    for n in (1, 2):
        L = f"BKU-L{n}"
        bottleneck = n == 2
        eqs += [
            EquipmentSpec(f"{L}-BM01", L, f"Stretch Blow Moulder L{n}", "blow_molder", "Vertex Blowtech", "SBM-12",
                          "A", date(2019, 4, 15 + n), 1, 1200.0, "", f"Üfürmə maşını {n}",
                          registry_aliases=(f"SBM L{n}",) if n == 1 else (),
                          failure_rate_per_1000h=0.5,
                          failure_modes=(fm("Heater lamp failure", "OVEN", 2, rep=90),
                                         fm("Blow valve block failure", "VLV", 1.5, rep=160),
                                         fm("Mould misalignment", "MLD", 1, rep=200)),
                          minor_stop_per_day=0.5, minor_reasons=(("JAM", "Preform jam"), ("SENS", "Sensor fault")),
                          sensors=(pres(36.0, 30.0, 40.0, idle=0.0, noise=0.5), temp(108.0, 95.0, 120.0, idle=40.0,
                                                                                    noise=1.2)),
                          components=(("OVEN", "Preform oven lamp bank", "heater"), ("VLV", "Blow valve block", "valve"),
                                      ("MLD", "Mould carrier", "mechanical"))),
            EquipmentSpec(f"{L}-FL01", L, f"Rotary Filler L{n}", "filler", "Aquaflux Systems", "RF-60", "A",
                          date(2019, 5, 2), 2, 1250.0, "", f"Doldurma maşını {n}",
                          registry_aliases=(f"Filler {n}", f"Doldurucu {n}") if n == 2 else (),
                          failure_rate_per_1000h=0.45,
                          failure_modes=(fm("CIP valve failure", "CIPV", 1, rep=120),
                                         fm("Servo drive fault", "SRV", 1, rep=140, code="ELEC")),
                          minor_stop_per_day=0.6, minor_reasons=(("JAM", "Bottle jam at infeed"),
                                                                 ("QA", "Fill level check stop")),
                          sensors=(temp(6.0, 3.0, 9.0, noise=0.3, seasonal=1.0),
                                   pres(2.4, 2.0, 2.8, idle=0.3, noise=0.06)),
                          components=(("SEAL", "Filling valve seal kit", "seal"), ("CIPV", "CIP valve", "valve"),
                                      ("SRV", "Main servo drive", "drive"))),
            EquipmentSpec(f"{L}-CP01", L, f"Capper L{n}", "capper", "Aquaflux Systems", "CP-24", "B",
                          date(2019, 5, 2), 3, 1300.0, "", f"Qapaqlama maşını {n}",
                          failure_rate_per_1000h=0.4,
                          failure_modes=(fm("Capping chuck wear", "CHK", 1, rep=100),
                                         fm("Torque head failure", "TRQ", 1, rep=150)),
                          minor_stop_per_day=0.5, minor_reasons=(("JAM", "Cap chute jam"),),
                          components=(("CHK", "Capping chucks", "tooling"), ("TRQ", "Torque head", "mechanical"))),
            EquipmentSpec(f"{L}-LB01", L, f"Labeler L{n}", "labeler", "Etiketa Tech", "LX-8" if n == 1 else "LX-6",
                          "B", date(2020, 2, 10) if n == 1 else date(2016, 8, 22), 4,
                          1250.0 if n == 1 else 950.0, "", f"Etiketləmə maşını {n}",
                          registry_aliases=("Labeller 2", "Etiketləyici 2") if n == 2 else (),
                          failure_rate_per_1000h=0.45 if n == 1 else 0.8,
                          failure_modes=(fm("Vacuum drum fault", "VAC", 1, rep=110),
                                         fm("Glue pump failure", "GLU", 1, rep=90)),
                          minor_stop_per_day=0.6 if not bottleneck else 4.2,
                          minor_stop_median_min=12.0 if not bottleneck else 15.0,
                          minor_reasons=(("JAM", "Label misfeed"), ("JAM", "Label web break"),
                                         ("SENS", "Label sensor fault")),
                          components=(("VAC", "Vacuum drum", "mechanical"), ("GLU", "Glue pump", "pump"))),
            EquipmentSpec(f"{L}-PL01", L, f"Palletizer L{n}", "palletizer", "Stackline", "PZ-4", "C",
                          date(2018, 11, 5), 5, 1400.0, "", f"Paletləmə maşını {n}",
                          failure_rate_per_1000h=0.35,
                          failure_modes=(fm("Gripper fault", "GRP", 1, rep=100),
                                         fm("Conveyor chain break", "CHN", 1, rep=180)),
                          minor_stop_per_day=0.4, minor_reasons=(("JAM", "Pallet jam"),
                                                                 ("MAT", "Empty pallet shortage")),
                          components=(("GRP", "Layer gripper", "mechanical"), ("CHN", "Infeed chain", "mechanical"))),
        ]
    comp_cmp = (("BRG-DE", "Drive-end bearing", "bearing"), ("BRG-NDE", "Non-drive-end bearing", "bearing"),
                ("VLV-IN", "Inlet valve", "valve"), ("MOT", "Main motor", "motor"))
    eqs += [
        EquipmentSpec("BKU-UT-CMP01", "BKU-UT", "HP Air Compressor A", "air_compressor", "Kaspi Aerotech", "RSC-90",
                      "A", date(2017, 9, 1), None, None, "", "Kompressor A",
                      registry_aliases=("Compressor A", "Kompressor A"), failure_rate_per_1000h=0.25,
                      failure_modes=(fm("Inlet valve failure", "VLV-IN", 1, rep=150, code="UTIL-AIR"),
                                     fm("Motor overheating", "MOT", 1, pre="temperature", days=1.5, gain=1.25,
                                        rep=200, code="UTIL-AIR")),
                      sensors=(vib(2.6, 7.1, 0.3), temp(82.0, 60.0, 98.0, idle=35.0, noise=1.2, daily=2.0, seasonal=3.0),
                               pres(38.0, 32.0, 42.0, idle=2.0, noise=0.4), curr(215.0, 260.0, noise=4.0)),
                      supplies=("BKU-L1-BM01", "BKU-L1-FL01", "BKU-L1-CP01"), components=comp_cmp),
        EquipmentSpec("BKU-UT-CMP02", "BKU-UT", "HP Air Compressor B", "air_compressor", "Kaspi Aerotech", "RSC-90",
                      "A", date(2018, 3, 12), None, None, "", "Kompressor B",
                      registry_aliases=("Compressor B",), failure_rate_per_1000h=0.25,
                      failure_modes=(fm("Inlet valve failure", "VLV-IN", 1, rep=150, code="UTIL-AIR"),
                                     fm("Bearing failure", "BRG-DE", 1, pre="vibration", days=3.0, gain=2.8, rep=300,
                                        code="UTIL-AIR")),
                      sensors=(vib(2.5, 7.1, 0.3), temp(80.0, 60.0, 98.0, idle=35.0, noise=1.2, daily=2.0, seasonal=3.0),
                               pres(38.0, 32.0, 42.0, idle=2.0, noise=0.4), curr(210.0, 260.0, noise=4.0)),
                      supplies=("BKU-L2-BM01", "BKU-L2-FL01", "BKU-L2-CP01"), components=comp_cmp),
        EquipmentSpec("BKU-UT-CH01", "BKU-UT", "Process Chiller", "chiller", "Polar Dynamics", "PCW-400", "A",
                      date(2017, 6, 20), None, None, "", "Soyuducu (çiller)", registry_aliases=("Chiller 1",),
                      failure_rate_per_1000h=0.2,
                      failure_modes=(fm("Refrigerant leak", "CIRC", 1, pre="temperature", days=2.0, gain=1.6, rep=240,
                                        code="UTIL-COOL"),
                                     fm("Compressor trip", "RCMP", 1, rep=90, code="UTIL-COOL")),
                      sensors=(temp(7.0, 5.0, 10.0, idle=18.0, noise=0.25, daily=0.3, seasonal=0.8),
                               curr(120.0, 160.0, noise=2.5)),
                      supplies=("BKU-L1-FL01", "BKU-L2-FL01"),
                      components=(("CIRC", "Refrigerant circuit", "circuit"), ("RCMP", "Refrigeration compressor",
                                                                                "compressor"))),
    ]
    # ---------------- Sumgait extrusion lines -------------------------------
    mc = 0
    for n in (1, 2):
        L = f"SMQ-L{n}"
        codes = [f"M-{mc + k:03d}" for k in range(1, 6)]
        mc += 5
        eqs += [
            EquipmentSpec(f"{L}-DR01", L, f"Resin Dryer L{n}", "dryer", "Thermoplast Engineering", "DH-300", "B",
                          date(2020, 7, 1), 1, None, "", f"Qurutma qurğusu {n}", codes[0],
                          registry_aliases=(codes[0],) if n == 1 else (),
                          failure_rate_per_1000h=0.35,
                          failure_modes=(fm("Heater element failure", "HTR", 1, rep=120),
                                         fm("Blower bearing failure", "BLW", 1, rep=180)),
                          minor_stop_per_day=0.2, minor_reasons=(("MAT", "Qatran bunkeri boşdur"),),
                          sensors=(temp(80.0, 70.0, 90.0, unit="°F", idle=35.0, noise=1.0),),
                          components=(("HTR", "Heater element", "heater"), ("BLW", "Process air blower", "fan"))),
            EquipmentSpec(f"{L}-EX01", L, f"Extruder L{n}", "extruder", "Danube Extrusion Works", "SE-90/33" if n == 1
                          else "SE-75/33", "A", date(2020, 7, 1), 2, 260.0 if n == 1 else 360.0, "",
                          f"Ekstruder {n}", codes[1], registry_aliases=(codes[1], f"Ekstruder {n}"),
                          failure_rate_per_1000h=0.45,
                          failure_modes=(fm("Gearbox bearing failure", "GBX", 1, pre="vibration", days=3.0, gain=2.6,
                                            rep=330, cost=(2000, 6500)),
                                         fm("Heater band failure", "HB", 1.5, pre="temperature", days=1.0, gain=0.93,
                                            rep=110),
                                         fm("Motor overload trip", "MOT", 1, rep=80, code="ELEC")),
                          minor_stop_per_day=0.4, minor_reasons=(("QA", "Ərinti təzyiqi sapması"),
                                                                 ("MAT", "Qatran verilişi kəsildi")),
                          sensors=(temp(205.0, 190.0, 225.0, unit="°F", idle=150.0, noise=1.5),
                                   pres(175.0, 140.0, 210.0, idle=5.0, noise=3.0),
                                   curr(310.0, 380.0, noise=5.0), vib(2.8, 7.1, 0.4)),
                          components=(("GBX", "Gearbox", "gearbox"), ("HB", "Barrel heater bands", "heater"),
                                      ("MOT", "Main drive motor", "motor"), ("SCR", "Screw and barrel", "mechanical"))),
            EquipmentSpec(f"{L}-CB01", L, f"Vacuum Cooling Bath L{n}", "cooling_bath", "Danube Extrusion Works",
                          "VT-6", "B", date(2020, 7, 1), 3, None, "", f"Soyutma vannası {n}", codes[2],
                          failure_rate_per_1000h=0.3,
                          failure_modes=(fm("Vacuum pump failure", "VP", 1, rep=140),
                                         fm("Spray nozzle clogging", "NZ", 1, rep=70)),
                          minor_stop_per_day=0.3, minor_reasons=(("QA", "Vakuum səviyyəsi aşağıdır"),),
                          components=(("VP", "Vacuum pump", "pump"), ("NZ", "Spray nozzles", "nozzle"))),
            EquipmentSpec(f"{L}-CT01", L, f"Planetary Cutter L{n}", "cutter", "Danube Extrusion Works", "PC-160",
                          "B", date(2020, 7, 1), 4, None, "", f"Kəsici {n}", codes[3],
                          registry_aliases=(codes[3],) if n == 2 else (),
                          failure_rate_per_1000h=0.35,
                          failure_modes=(fm("Saw blade breakage", "BLD", 1, rep=60),
                                         fm("Encoder fault", "ENC", 1, rep=90, code="ELEC")),
                          minor_stop_per_day=0.5, minor_reasons=(("JAM", "Kəsmə uzunluğu sapması"),
                                                                 ("JAM", "Yonqar sorma tıxanıb")),
                          components=(("BLD", "Saw blade", "tooling"), ("ENC", "Length encoder", "sensor"))),
            EquipmentSpec(f"{L}-PK01", L, f"Coiler / Packer L{n}", "packer", "Stackline", "CP-2", "C",
                          date(2021, 1, 15), 5, None, "", f"Qablaşdırıcı {n}", codes[4],
                          failure_rate_per_1000h=0.3,
                          failure_modes=(fm("Drive fault", "DRV", 1, rep=90, code="ELEC"),),
                          minor_stop_per_day=0.4, minor_reasons=(("MAT", "Bağlama materialı bitib"),
                                                                 ("JAM", "Bağlama sıxışması")),
                          components=(("DRV", "Coiler drive", "drive"),)),
        ]
    eqs += [
        EquipmentSpec("SMQ-UT-CMP01", "SMQ-UT", "Air Compressor A", "air_compressor", "Kaspi Aerotech", "RSC-37",
                      "A", date(2020, 6, 1), None, None, "", "Compressor A", "M-011",
                      registry_aliases=("Compressor A", "M-011"), failure_rate_per_1000h=0.3,
                      failure_modes=(fm("Bearing failure", "BRG-DE", 1, pre="vibration", days=3.0, gain=2.7, rep=260,
                                        code="UTIL-AIR"),
                                     fm("Inlet valve failure", "VLV-IN", 1, rep=120, code="UTIL-AIR")),
                      sensors=(vib(2.4, 7.1, 0.3), temp(78.0, 60.0, 98.0, unit="°F", idle=35.0, noise=1.2, daily=2.0,
                                                        seasonal=3.0),
                               pres(7.5, 6.5, 8.5, idle=1.0, noise=0.08), curr(95.0, 125.0, noise=2.0)),
                      supplies=("SMQ-L1-CT01", "SMQ-L2-CT01", "SMQ-L1-PK01", "SMQ-L2-PK01"), components=comp_cmp),
        EquipmentSpec("SMQ-UT-CH01", "SMQ-UT", "Process Chiller", "chiller", "Polar Dynamics", "PCW-250", "A",
                      date(2020, 6, 1), None, None, "", "Soyuducu", "M-012", failure_rate_per_1000h=0.25,
                      failure_modes=(fm("Refrigerant leak", "CIRC", 1, pre="temperature", days=2.0, gain=1.5, rep=240,
                                        code="UTIL-COOL"),
                                     fm("Compressor trip", "RCMP", 1, rep=90, code="UTIL-COOL")),
                      sensors=(temp(12.0, 8.0, 16.0, unit="°F", idle=24.0, noise=0.3, daily=0.3, seasonal=0.8),),
                      supplies=("SMQ-L1-CB01", "SMQ-L2-CB01", "SMQ-L1-EX01", "SMQ-L2-EX01"),
                      components=(("CIRC", "Refrigerant circuit", "circuit"), ("RCMP", "Refrigeration compressor",
                                                                                "compressor"))),
    ]
    # deterministic CMMS numbering (Machine_01..), unrelated to registry order
    perm = np.random.default_rng(424242).permutation(len(eqs))
    out = []
    for e, k in zip(eqs, perm):
        object.__setattr__(e, "cmms_code", f"Machine_{k + 1:02d}")
        out.append(e)
    # some registry aliases list the CMMS code (partial coverage on purpose)
    with_cmms = {"BKU-L1-FL01", "BKU-UT-CMP02", "SMQ-L1-EX01", "SMQ-UT-CH01", "BKU-L2-PL01", "SMQ-L2-PK01"}
    for e in out:
        if e.equipment_id in with_cmms:
            object.__setattr__(e, "registry_aliases", tuple(e.registry_aliases) + (e.cmms_code,))
    return out


def build() -> VariantSpec:
    sites = [
        SiteSpec("BKU", "Baku Bottling Plant", ENT, "Baku", "Azerbaijan", "Asia/Baku", 4, "BKU-FG01",
                 aliases=("Baku", "Bakı")),
        SiteSpec("SMQ", "Sumgait Pipe Plant", ENT, "Sumgait", "Azerbaijan", "Asia/Baku", 4, "SMQ-FG01",
                 aliases=("Sumgait", "Sumqayıt")),
    ]
    bev_defects = (("Underfill", 0.35), ("Cap misapplied", 0.25), ("Label skew", 0.2), ("Bottle deformation", 0.2))
    pipe_defects = (("Wall thickness out of tolerance", 0.35), ("Surface roughness", 0.3), ("Ovality", 0.25),
                    ("Voids / bubbles", 0.1))
    lines = [
        LineSpec("BKU-L1", "BKU", "Baku Line 1 - Still water", "Bottled water", 1000.0, "BAK-LN01",
                 aliases=("BAK-LN01", "Baku Line 1"), products=("BK-SW05", "BK-SW15"), block_days=2, base_perf=0.9,
                 base_defect=0.010, defect_types=bev_defects, sample_size=120, pm_interval_days=14, pm_offset_days=3,
                 pm_asset="BKU-L1-FL01", material_kind="PET preforms",
                 suppliers=("Sahil Preform MMC", "Kür PET Packaging"), lot_prefix="PF1"),
        LineSpec("BKU-L2", "BKU", "Baku Line 2 - Soft drinks", "Soft drinks", 900.0, "BAK-LN02",
                 aliases=("BAK-LN02", "Baku Line 2"), products=("BK-LM05", "BK-CL33"), block_days=2, base_perf=0.86,
                 base_defect=0.012, defect_types=bev_defects, sample_size=120, pm_interval_days=14, pm_offset_days=10,
                 pm_asset="BKU-L2-FL01", material_kind="PET preforms",
                 suppliers=("Sahil Preform MMC", "Kür PET Packaging"), lot_prefix="PF2"),
        LineSpec("BKU-UT", "BKU", "Baku Utilities", "Utilities", None, None, aliases=("Baku Utilities",),
                 is_utility=True),
        LineSpec("SMQ-L1", "SMQ", "Sumgait Extrusion Line 1 - large bore PE", "PE pipes", 220.0, "SUM-LN01",
                 aliases=("SUM-LN01", "Xətt 1"), products=("SP-PE110", "SP-PE160"), block_days=3, base_perf=0.88,
                 base_defect=0.015, defect_types=pipe_defects, sample_size=50, pm_interval_days=21, pm_offset_days=5,
                 pm_hours=6.0, pm_asset="SMQ-L1-EX01", material_kind="PE100 resin",
                 suppliers=("Abşeron Polimer Təchizat MMC", "Volga-Kaspi Resins LLC"), lot_prefix="RZ1"),
        LineSpec("SMQ-L2", "SMQ", "Sumgait Extrusion Line 2 - small bore PE/PP", "PE/PP pipes", 300.0, "SUM-LN02",
                 aliases=("SUM-LN02", "Xətt 2"), products=("SP-PE063", "SP-PP032"), block_days=3, base_perf=0.89,
                 base_defect=0.014, defect_types=pipe_defects, sample_size=50, pm_interval_days=21, pm_offset_days=12,
                 pm_hours=6.0, pm_asset="SMQ-L2-EX01", material_kind="PE100 / PP-R resin",
                 suppliers=("Abşeron Polimer Təchizat MMC", "Volga-Kaspi Resins LLC"), lot_prefix="RZ2"),
        LineSpec("SMQ-UT", "SMQ", "Sumgait Utilities", "Utilities", None, None, aliases=("Sumgait Utilities",),
                 is_utility=True),
    ]
    products = [
        ProductSpec("BK-SW05", "Still Water 0.5 L x12", "Water", "case", 4.80, 3.05, "AZN", "BKU-L1", "BKU",
                    (600, 2400)),
        ProductSpec("BK-SW15", "Still Water 1.5 L x6", "Water", "case", 4.20, 2.70, "AZN", "BKU-L1", "BKU",
                    (600, 2400)),
        ProductSpec("BK-LM05", "Sparkling Lemonade 0.5 L x12", "Soft drinks", "case", 9.60, 5.90, "AZN", "BKU-L2",
                    "BKU", (500, 2200)),
        ProductSpec("BK-CL33", "Cola-type Soft Drink 0.33 L x24", "Soft drinks", "case", 13.20, 8.10, "AZN",
                    "BKU-L2", "BKU", (500, 2200)),
        ProductSpec("SP-PE110", "PE100 Pipe 110 mm SDR11", "PE pressure pipe", "m", 11.40, 7.60, "AZN", "SMQ-L1",
                    "SMQ", (300, 1500), target_days=4.5),
        ProductSpec("SP-PE160", "PE100 Pipe 160 mm SDR17", "PE pressure pipe", "m", 17.90, 12.30, "AZN", "SMQ-L1",
                    "SMQ", (300, 1500), target_days=4.5),
        ProductSpec("SP-PE063", "PE100 Pipe 63 mm SDR11", "PE pressure pipe", "m", 4.10, 2.65, "AZN", "SMQ-L2",
                    "SMQ", (500, 2200), target_days=4.5),
        ProductSpec("SP-PP032", "PP-R Pipe 32 mm PN20", "PP-R pipe", "m", 2.30, 1.40, "AZN", "SMQ-L2", "SMQ",
                    (500, 2200), target_days=4.5),
    ]
    customers = [
        CustomerSpec("C-1001", "Xəzər Ulduzu Retail", "Retail chain", "Baku", "AZ", "BKU", 3.0, 1.0),
        CustomerSpec("C-1002", "Qala Wholesale MMC", "Distributor", "Sumgait", "AZ", "BKU", 2.0, 0.95),
        CustomerSpec("C-1003", "Mərcan Horeca Supply", "HoReCa", "Baku", "AZ", "BKU", 1.0, 1.0),
        CustomerSpec("C-1004", "Novtrade Logistics", "Distributor", "Ganja", "AZ", "BKU", 1.5, 0.95),
        CustomerSpec("C-1005", "Şəlalə Market Chain", "Key account", "Baku", "AZ", "BKU", 2.5, 0.93),
        CustomerSpec("C-1006", "Lənkəran Food Distribution", "Distributor", "Lankaran", "AZ", "BKU", 1.0, 0.95),
        CustomerSpec("C-2001", "Kür Infrastructure Projects", "Construction", "Baku", "AZ", "SMQ", 2.0, 0.94),
        CustomerSpec("C-2002", "Arpa Irrigation Systems", "Agriculture", "Nakhchivan", "AZ", "SMQ", 1.5, 1.0),
        CustomerSpec("C-2003", "Abşeron Utility Contractors", "Utilities", "Sumgait", "AZ", "SMQ", 2.0, 0.96),
        CustomerSpec("C-2004", "Şirvan Building Materials", "Distributor", "Shirvan", "AZ", "SMQ", 2.5, 0.95),
        CustomerSpec("C-2005", "Mingəçevir Su Layihə MMC", "Construction", "Mingachevir", "AZ", "SMQ", 1.0, 1.0),
    ]
    sc = Scenarios(
        forced=[
            ForcedFailure(
                "S1", "Baku Line 1 stopped by HP Air Compressor A drive-end bearing failure", "BKU-UT-CMP01",
                datetime(2026, 11, 29, 6, 40), 455, "Bearing failure", "BRG-DE", "UTIL-AIR",
                description="Compressor A tripped on vibration HH - no HP air, line stopped",
                wo_notes=("EMERGENCY. HP Air Compressor A tripped on vibration high-high at 06:40. Drive-end bearing "
                          "found seized; bearing 6316-C3 and coupling insert replaced, alignment checked. Vibration "
                          "trend had been rising since 26-Nov (no work request raised). Line 1 restarted 14:15."),
                documented_cause="Drive-end bearing seizure of HP Air Compressor A (BKU-UT-CMP01)",
                precursor="vibration", precursor_days=3.2, precursor_gain=3.8, headline=True, shortage=True,
                parts_cost=2350.0),
            ForcedFailure(
                "S5", "Sumgait Line 1 extruder gearbox bearing failure", "SMQ-L1-EX01",
                datetime(2026, 10, 14, 9, 10), 395, "Gearbox bearing failure", "GBX", "MECH",
                description="Ekstruder 1 reduktorunda yataq nasazlığı; ehtiyat reduktor quraşdırıldı",
                wo_notes=("Extruder L1 gearbox output-shaft bearing failed (noise + vibration). Gearbox exchanged "
                          "with spare unit, oil flushed. Line restarted after heat-up and first-off inspection."),
                documented_cause="Gearbox output-shaft bearing failure on Extruder L1",
                precursor="vibration", precursor_days=2.5, precursor_gain=2.6, parts_cost=6400.0),
        ],
        recurring=[RecurringFailure(
            "S3", "Recurring filling-valve seal leaks on Baku Line 1 filler", "BKU-L1-FL01", "Seal leak", "SEAL",
            date(2026, 6, 9), (14, 28), (55, 130), "MECH",
            documented_cause="Filling valve seal wear (recurring)",
            wo_notes="Filling valve seal leaking - seal kit replaced on affected valves.")],
        lot_spikes=[LotDefectSpike(
            "S2", "Supplier resin lot causes a void/bubble defect spike on Sumgait Line 2", "SMQ-L2",
            date(2026, 9, 14), date(2026, 9, 19), "VKR-260911-03", "Volga-Kaspi Resins LLC", 0.085,
            "Voids / bubbles",
            "Resin lot VKR-260911-03 (Volga-Kaspi Resins LLC) delivered with excess moisture (0.06 % vs 0.02 % max)")],
        bottlenecks=[Bottleneck("S4", "Chronic bottleneck: Baku Line 2 labeler (frequent label jams)",
                                "BKU-L2-LB01")],
        contradictions=[Contradiction("S5", "Incident report downtime (4 h) contradicts the downtime log (395 min)",
                                      "S5", 240, "IR-2026-1014_SMQ-L1_extruder_gearbox.pdf")],
        missing=[MissingData("S6", "Missing work-order completion times, a sensor data gap and a missing stock "
                             "snapshot", 5, "SMQ", datetime(2026, 10, 3, 6), datetime(2026, 10, 5, 13),
                             ("SP-PE063", date(2026, 8, 15)))],
        ambiguous=[AmbiguousAlias("S7", "'Compressor A' names an asset at both sites", "Compressor A",
                                  ("BKU-UT-CMP01", "SMQ-UT-CMP01"))],
    )
    finance = [
        dict(parameter="downtime_cost_per_hour", scope="BAK-LN01", value=4200.0, unit="AZN/h",
             note="Fully loaded cost of an idle line (labour + fixed overhead), 2026 budget"),
        dict(parameter="downtime_cost_per_hour", scope="BAK-LN02", value=3900.0, unit="AZN/h",
             note="Fully loaded cost of an idle line (labour + fixed overhead), 2026 budget"),
        dict(parameter="downtime_cost_per_hour", scope="SUM-LN01", value=2600.0, unit="AZN/h",
             note="Fully loaded cost of an idle line, 2026 budget"),
        dict(parameter="labor_rate_per_hour", scope="Baku", value=14.5, unit="AZN/h", note="Blended operator rate"),
        dict(parameter="labor_rate_per_hour", scope="Sumgait", value=13.0, unit="AZN/h", note="Blended operator rate"),
        dict(parameter="late_penalty_pct_per_day", scope="Baku", value=0.5, unit="% of order value per day",
             note="Standard retail delivery contract, applied per calendar day late"),
        dict(parameter="scrap_cost_basis", scope="*", value=1.0, unit="x unit_cost",
             note="Scrap valued at standard unit cost (products.csv Std Cost)"),
        dict(parameter="maintenance_labor_rate_per_hour", scope="*", value=22.0, unit="AZN/h",
             note="Internal maintenance technician rate"),
    ]
    ts_iso = TsFormat("iso_offset")
    files = [
        # ---- asset registry (master data) ------------------------------------------------------
        FileSpec("site", "asset_registry.xlsx", "xlsx", sheet="Sites", columns=dict(
            site_id="Site Code", name="Site Name", enterprise="Company", city="City", country="Country",
            timezone="Time Zone")),
        FileSpec("line", "asset_registry.xlsx", "xlsx", sheet="Lines", columns=dict(
            line_id="Line Code", site_id="Site", name="Line Name", product_family="Product Family",
            nominal_rate_per_hour="Nominal Rate (units/h)", shifts_per_day="Shifts/Day", aliases="Other Codes")),
        FileSpec("equipment", "asset_registry.xlsx", "xlsx", sheet="Equipment",
                 title_rows=[f"{ENT} - Asset Register (SYNTHETIC export, status 30.11.2026)"],
                 columns=dict(equipment_id="Asset Tag", name="Description", equipment_type="Asset Class",
                              site_id="Site", line_id="Line", process_step="Process Step",
                              manufacturer="Manufacturer", model="Model", criticality="Criticality",
                              install_date="Commissioned", rated_rate="Rated Speed (units/h)", aliases="Aliases"),
                 ts=dict(install_date=TsFormat("excel_date")),
                 note="Title row above the header; Aliases only partially filled."),
        FileSpec("dependency", "asset_registry.xlsx", "xlsx", sheet="Dependencies", columns=dict(
            from_equipment_id="From Asset", to_equipment_id="To Asset", dependency_type="Relation"),
            value_maps=dict(dependency_type={"feeds": "feeds", "supplies_utility": "supplies utility"})),
        FileSpec("component", "asset_registry.xlsx", "xlsx", sheet="Components", columns=dict(
            component_id="Component ID", equipment_id="Asset Tag", name="Component", component_type="Type")),
        FileSpec("sensor", "asset_registry.xlsx", "xlsx", sheet="Sensors", columns=dict(
            sensor_id="Tag", equipment_id="Asset Tag", measure="Measurement", unit="Unit", normal_min="Low Limit",
            normal_max="High Limit")),
        # ---- MES ---------------------------------------------------------------------------------
        FileSpec("production_run", "mes_production_runs.csv", "csv", columns=dict(
            run_id="RunID", line_id="Line", product_id="SKU", batch_id="Batch", shift="Shift", operator_id="Operator",
            start="Start", end="End", planned_time_min="PlannedMin", run_time_min="RunMin",
            planned_qty="PlannedQty", produced_qty="TotalCount", good_qty="GoodCount", scrap_qty="RejectCount",
            material_lot="MaterialLot", supplier="Supplier"),
            ts=dict(start=ts_iso, end=ts_iso), id_repr=dict(line_id="mes_code"),
            note="Local Baku wall time with explicit +04:00 offset; line codes in MES style (BAK-LN01)."),
        # ---- downtime log (one sheet per site) ----------------------------------------------------
        FileSpec("downtime", "downtime_log.xlsx", "xlsx", sheet="Baku", row_filter=dict(site_id="BKU"),
                 columns=dict(downtime_id="Event ID", line_id="Line", equipment_id="Equipment", start="Start (UTC)",
                              end="End (UTC)", duration_min="Duration (min)", category="Type",
                              reason_code="Reason Code", description="Description", wo_id="WO Ref"),
                 ts=dict(start=TsFormat("excel_utc"), end=TsFormat("excel_utc")),
                 value_maps=dict(category={"planned": "Planned", "unplanned": "Unplanned"}),
                 note="Excel datetimes in UTC (header says UTC)."),
        FileSpec("downtime", "downtime_log.xlsx", "xlsx", sheet="Sumqayıt", row_filter=dict(site_id="SMQ"),
                 columns=dict(line_id="Xətt", equipment_id="Avadanlıq", start="Başlama vaxtı (UTC+4)",
                              duration_min="Müddət (dəq)", category="Növ", reason_code="Səbəb",
                              description="Qeyd", wo_id="İş sifarişi"),
                 ts=dict(start=TsFormat("text_local", "%d.%m.%Y %H:%M")),
                 id_repr=dict(line_id="alias:1", equipment_id="mixed_local"),
                 value_maps=dict(category={"planned": "Planlı", "unplanned": "Plansız"},
                                 reason_code=AZ_REASONS),
                 duplicate_rows=4, lang="az",
                 note="Azerbaijani headers; local time text dd.mm.yyyy HH:MM (UTC+4 stated in header); free-text "
                      "equipment names / plant tags; no end time; exact duplicate rows."),
        # ---- CMMS ----------------------------------------------------------------------------------
        FileSpec("work_order", "cmms_work_orders.json", "json", json_root="workOrders",
                 json_meta={"source": "CMMS export (SYNTHETIC)", "exportedAt": "2026-11-30T20:00:00Z",
                            "timestampFormat": "epoch milliseconds, UTC"},
                 columns=dict(wo_id="woNumber", wo_type="type", priority="priority", status="status",
                              created="createdAt", started="startedAt", completed="completedAt",
                              equipment_id="asset.code", equipment_name="asset.name",
                              equipment_location="asset.location", failure_mode="failure.mode",
                              component_name="failure.component", technician="technician",
                              labor_hours="laborHours", parts_cost="partsCostAZN", notes="notes"),
                 ts=dict(created=TsFormat("epoch_ms"), started=TsFormat("epoch_ms"), completed=TsFormat("epoch_ms")),
                 id_repr=dict(equipment_id="cmms_code"),
                 value_maps=dict(wo_type={"corrective": "CM", "preventive": "PM", "inspection": "INSP"},
                                 status={"completed": "COMPLETED", "in_progress": "IN_PROGRESS", "open": "OPEN"}),
                 note="Nested JSON; epoch-ms UTC timestamps; CMMS asset codes Machine_NN."),
        # ---- sensors -------------------------------------------------------------------------------
        FileSpec("sensor_reading", "sensor_readings.parquet", "parquet",
                 columns=dict(sensor_id="tag", ts="timestamp", value="value", unit="unit"),
                 ts=dict(ts=TsFormat("arrow_utc")),
                 note="Hourly; tz-aware UTC timestamps; Sumgait temperatures in °F (unit column)."),
        # ---- quality LIMS ----------------------------------------------------------------------------
        FileSpec("inspection", "lims_quality_results.csv", "csv", sep=";", decimal=",", columns=dict(
            inspection_id="Sample ID", batch_id="Batch", product_id="Product", line_id="Line",
            inspected_date="Date", inspected_qty="Sample size", defect_qty="Defects", defect_pct="Defect %",
            defect_type="Main defect", result="Result", inspector="Analyst"),
            ts=dict(inspected_date=TsFormat("date_text", "%d.%m.%Y")), id_repr=dict(line_id="line_name"),
            value_maps=dict(result={"pass": "PASS", "conditional": "COND", "fail": "FAIL"}),
            note="Semicolon delimiter, decimal comma, dd.mm.yyyy dates, line written as line name."),
        # ---- inventory / ERP -----------------------------------------------------------------------
        FileSpec("inventory", "inventory_snapshots.xlsx", "xlsx", sheet="Daily stock", columns=dict(
            snapshot_date="Date", product_id="Material No.", warehouse="Storage Location", on_hand_qty="On Hand",
            safety_stock="Safety Stock", uom="UoM"), ts=dict(snapshot_date=TsFormat("excel_date")),
            note="End-of-day stock per product and finished-goods warehouse."),
        FileSpec("sales_order", "erp_sales_orders.csv", "csv", columns=dict(
            order_id="SO Number", customer_id="Sold-To", product_id="Material", qty="Order Qty", uom="UoM",
            order_date="Order Date", due_date="Requested Delivery", ship_date="Actual Ship Date", status="Status",
            unit_price="Net Price", currency="Currency"),
            ts=dict(order_date=TsFormat("date_text", "%Y-%m-%d"), due_date=TsFormat("date_text", "%Y-%m-%d"),
                    ship_date=TsFormat("date_text", "%Y-%m-%d")),
            value_maps=dict(status={"shipped": "Shipped", "backorder": "Backorder", "open": "Open"}),
            note="Status as of 2026-11-30 end of day. Net Price per unit (AZN)."),
        FileSpec("customer", "customers.json", "json", json_root="customers",
                 json_meta={"source": "CRM export (SYNTHETIC)"},
                 columns=dict(customer_id="customerId", name="name", segment="segment", city="address.city",
                              country="address.country")),
        FileSpec("product", "products.csv", "csv", columns=dict(
            product_id="Material", name="Description", family="Family", uom="UoM", unit_price="List Price",
            unit_cost="Std Cost", currency="Currency", site_id="Plant"), id_repr=dict(site_id="alias:0")),
        FileSpec("financial", "finance_parameters.csv", "csv", columns=dict(
            parameter="parameter", scope="scope", value="value", unit="unit", note="note"),
            note="Scopes use MES line codes or plant names. Deliberately missing: downtime cost for SUM-LN02 and "
                 "late-penalty rate for Sumgait."),
        FileSpec("operator", "operators.csv", "csv", columns=dict(
            operator_id="Employee ID", name="Full Name", site_id="Plant", role="Role", shift="Crew"),
            id_repr=dict(site_id="alias:0")),
    ]
    docs = demo_docs.doc_specs()
    return VariantSpec(
        name="demo", seed=20261129, enterprise=ENT, industry="Beverage bottling + polymer pipe extrusion",
        currency="AZN", start=date(2026, 6, 1), end=date(2026, 11, 30), as_of=date(2026, 11, 30),
        sites=sites, lines=lines, equipment=_equipment(), products=products, customers=customers,
        first_names=("Elvin", "Rauf", "Nigar", "Aysel", "Kamran", "Tural", "Leyla", "Samir", "Günel", "Fərid",
                     "Zaur", "Səbinə", "Emin", "Lalə", "Vüsal", "Aynur", "Nicat", "Ramil", "Fidan", "Cavid"),
        last_names=("Hüseynli", "Əlizadə", "Rzazadə", "Nəbili", "Kərimli", "Səfərli", "Abbaslı", "Cəfərli",
                    "Hacızadə", "Məmmədli", "Tağızadə", "Bağırlı"),
        technicians=("T. Kərimli", "R. Abbaslı", "E. Səfərli", "Z. Cəfərli", "N. Bağırlı", "V. Tağızadə"),
        inspectors=("A. Nəbili", "G. Hacızadə", "L. Rzazadə"),
        scenarios=sc, finance=finance, files=files, docs=docs,
        id_formats=dict(operator="OP-{site[0]}-{n:03d}", run="R-26-{n:05d}", batch="{site}{d:%y%m%d}-{line}{shift}",
                        inspection="LIMS-{n:06d}", order="45{n:08d}", wo="WO-26-{n:05d}",
                        downtime="DT-{site}-{n:05d}", failure="FL-{n:05d}"),
        readme_title="NovaKhazar Industrial Group - SYNTHETIC demo dataset",
        extra=dict(doc_meta_date="D:20261130180000+04'00'", tz_label="UTC+4",
                   site_lang={"BKU": "en", "SMQ": "az"}),
    )
