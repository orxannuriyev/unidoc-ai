"""Typed specification objects for the synthetic industrial dataset generator.

A *variant* (``demo`` / ``heldout``) is fully described by a :class:`VariantSpec`:
the enterprise structure (sites, lines, equipment, sensors, products, customers),
the stochastic process parameters, the injected ground-truth scenarios and the
*dialect* -- i.e. how every source system serialises its data (file names,
column headers, timestamp conventions, id styles, value vocabularies).

The simulation (``sim.py``) only consumes the structural/scenario part, the
writers (``writers.py``) only consume the dialect part.  This separation is what
lets the held-out variant reuse 100 % of the simulation and writer code with a
different industry, language mix and file layout.

Everything here is SYNTHETIC. No real company, site record or measurement.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Callable

# --------------------------------------------------------------------------
# Structure
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class SiteSpec:
    site_id: str
    name: str
    enterprise: str
    city: str
    country: str
    tz_name: str
    tz_offset_h: int                 # fixed offset (no DST in the modelled regions)
    warehouse: str                   # finished-goods warehouse code
    aliases: tuple[str, ...] = ()    # other spellings used by source systems


@dataclass(frozen=True)
class FailureMode:
    mode: str                        # e.g. "Bearing failure"
    component: str                   # component suffix (see EquipmentSpec.components)
    weight: float = 1.0
    precursor: str | None = None     # sensor measure that drifts before the failure
    precursor_days: float = 3.0      # length of the drift ramp
    precursor_gain: float = 2.5      # value at failure = baseline * gain (for that measure)
    repair_median_min: float = 150.0
    repair_sigma: float = 0.45
    reason_code: str = "MECH"
    parts_cost: tuple[float, float] = (150.0, 900.0)


@dataclass(frozen=True)
class SensorSpec:
    suffix: str                      # sensor id = f"{equipment_id}-{suffix}"
    measure: str                     # temperature | vibration | pressure | current
    base: float                      # canonical-unit baseline while running
    noise: float                     # gaussian sd (canonical units)
    normal_min: float | None
    normal_max: float | None
    source_unit: str                 # unit string written by the historian (°C, °F, bar, psi, mm/s, A)
    idle: float | None = None        # value while the asset is stopped (None => unaffected)
    daily_amp: float = 0.0           # diurnal swing (ambient influence)
    seasonal_amp: float = 0.0        # summer/winter swing over the period


@dataclass(frozen=True)
class EquipmentSpec:
    equipment_id: str
    line_id: str                     # utilities belong to a site "utility area" line
    name: str
    eq_type: str
    manufacturer: str
    model: str
    criticality: str
    install_date: date
    step: int | None
    rated_rate: float | None
    cmms_code: str                   # id used by the CMMS export
    local_name: str                  # name used on the shop floor / local-language logs
    local_code: str | None = None    # plant-floor tag (e.g. "M-003")
    registry_aliases: tuple[str, ...] = ()   # what the asset registry "Aliases" column lists
    failure_rate_per_1000h: float = 0.5
    failure_modes: tuple[FailureMode, ...] = ()
    minor_stop_per_day: float = 0.0
    minor_stop_median_min: float = 12.0
    minor_reasons: tuple[tuple[str, str], ...] = ()   # (reason_code, text)
    sensors: tuple[SensorSpec, ...] = ()
    supplies: tuple[str, ...] = ()   # equipment ids supplied (utility -> consumer)
    components: tuple[tuple[str, str, str], ...] = ()  # (suffix, name, type)


@dataclass(frozen=True)
class LineSpec:
    line_id: str
    site_id: str
    name: str
    family: str
    nominal_rate: float | None       # units/h (None for utility areas)
    mes_code: str | None
    aliases: tuple[str, ...] = ()
    products: tuple[str, ...] = ()
    block_days: int = 2              # product campaign length (days)
    base_perf: float = 0.9
    perf_sd: float = 0.025
    base_defect: float = 0.012
    defect_types: tuple[tuple[str, float], ...] = ()
    sample_size: int = 100
    pm_interval_days: int = 14
    pm_offset_days: int = 3
    pm_start_hour: int = 8
    pm_hours: float = 4.0
    pm_asset: str | None = None
    is_utility: bool = False
    material_kind: str = "Raw material"
    suppliers: tuple[str, ...] = ()
    lot_prefix: str = "LOT"
    lot_days: tuple[int, int] = (3, 6)
    target_perf: float = 0.92        # used for MES planned quantity


@dataclass(frozen=True)
class ProductSpec:
    product_id: str
    name: str
    family: str
    uom: str
    unit_price: float
    unit_cost: float
    currency: str
    line_id: str
    site_id: str
    order_size: tuple[int, int]
    safety_stock_days: float = 1.0
    target_days: float = 3.0


@dataclass(frozen=True)
class CustomerSpec:
    customer_id: str
    name: str
    segment: str
    city: str
    country: str
    site_id: str                     # the plant whose products this customer buys
    weight: float = 1.0
    price_factor: float = 1.0


# --------------------------------------------------------------------------
# Scenarios (generic, parameterised)
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class ForcedFailure:
    sid: str
    title: str
    equipment_id: str
    start_local: datetime
    duration_min: int
    mode: str
    component: str
    reason_code: str
    description: str                  # text written into the downtime log
    wo_notes: str                     # text written into the CMMS work order
    documented_cause: str
    precursor: str | None = None
    precursor_days: float = 3.0
    precursor_gain: float = 3.5
    headline: bool = False
    shortage: bool = False            # shape the order book so the loss creates a shortage
    parts_cost: float = 1200.0


@dataclass(frozen=True)
class RecurringFailure:
    sid: str
    title: str
    equipment_id: str
    mode: str
    component: str
    first: date
    interval_days: tuple[int, int]
    repair_min: tuple[int, int]
    reason_code: str = "MECH"
    documented_cause: str = ""
    wo_notes: str = ""


@dataclass(frozen=True)
class LotDefectSpike:
    sid: str
    title: str
    line_id: str
    start: date                       # local dates, inclusive
    end: date
    lot_id: str
    supplier: str
    defect_rate: float
    defect_type: str
    documented_cause: str


@dataclass(frozen=True)
class Bottleneck:
    sid: str
    title: str
    equipment_id: str


@dataclass(frozen=True)
class Contradiction:
    sid: str
    title: str
    failure_sid: str                  # ForcedFailure whose duration is misreported
    stated_duration_min: int
    doc_file: str


@dataclass(frozen=True)
class MissingData:
    sid: str
    title: str
    wo_missing_completion: int
    sensor_gap_site: str
    sensor_gap_start_utc: datetime
    sensor_gap_end_utc: datetime     # exclusive
    inventory_missing: tuple[str, date] | None = None


@dataclass(frozen=True)
class AmbiguousAlias:
    sid: str
    title: str
    alias: str
    equipment_ids: tuple[str, ...]


@dataclass
class Scenarios:
    forced: list[ForcedFailure] = field(default_factory=list)
    recurring: list[RecurringFailure] = field(default_factory=list)
    lot_spikes: list[LotDefectSpike] = field(default_factory=list)
    bottlenecks: list[Bottleneck] = field(default_factory=list)
    contradictions: list[Contradiction] = field(default_factory=list)
    missing: list[MissingData] = field(default_factory=list)
    ambiguous: list[AmbiguousAlias] = field(default_factory=list)


# --------------------------------------------------------------------------
# Dialect: how each source system writes its data
# --------------------------------------------------------------------------


@dataclass
class TsFormat:
    """Serialization of one timestamp/date field.

    mode:
      iso_offset  -> "2026-11-29T06:40:00+04:00" (local wall time + offset)
      iso_z       -> "2026-11-29T02:40:00Z"     (UTC)
      excel_utc   -> native Excel datetime holding UTC (header says so)
      excel_local -> native Excel datetime holding local wall time (header says so)
      text_local  -> strftime(fmt) of local wall time (header says so)
      text_utc    -> strftime(fmt) of UTC
      epoch_ms    -> integer milliseconds since 1970-01-01 UTC
      arrow_utc   -> tz-aware UTC timestamp column (parquet)
      date_text   -> strftime(fmt) of a calendar date (no time zone semantics)
      excel_date  -> native Excel date
    """
    mode: str
    fmt: str | None = None


@dataclass
class FileSpec:
    dataset: str                      # canonical dataset key (see writers.DATASETS)
    file: str                         # path relative to raw/
    fmt: str                          # csv | xlsx | json | jsonl | parquet
    columns: dict[str, str]           # canonical field -> source header (output order)
    sheet: str | None = None
    title_rows: list[str] = field(default_factory=list)
    footer_rows: list[list[Any]] = field(default_factory=list)
    sep: str = ","
    decimal: str = "."
    ts: dict[str, TsFormat] = field(default_factory=dict)
    value_maps: dict[str, dict[str, str]] = field(default_factory=dict)
    id_repr: dict[str, str] = field(default_factory=dict)   # field -> representation key
    row_filter: dict[str, Any] = field(default_factory=dict)
    json_root: str | None = None      # e.g. "workOrders"
    json_meta: dict[str, Any] = field(default_factory=dict)
    float_decimals: dict[str, int] = field(default_factory=dict)
    duplicate_rows: int = 0           # exact duplicate rows injected (data issue)
    lang: str = "en"                  # language of free-text values written by this source
    note: str = ""                    # human description of conventions for DATA_MODEL.md
    # optional layout features (omitted from conventions.json while empty, so older variants are unchanged)
    header_groups: dict[str, str] = field(default_factory=dict)  # field -> group label (extra header row above)
    unit_row: dict[str, str] = field(default_factory=dict)       # field -> unit label (row directly under header)
    const_columns: dict[str, str] = field(default_factory=dict)  # header -> constant (record-type discriminator)


@dataclass
class DocSpec:
    file: str                         # relative to raw/docs/
    kind: str                         # incident_report | manual | sop | maintenance_note | shift_log
    lang: str                         # en | az | ru
    title: str
    builder: Callable[..., list[tuple[str, str]]]   # (sim) -> [(heading, html_or_md_body)]
    fmt: str = "pdf"                  # pdf | md
    mentions: tuple[str, ...] = ()    # canonical ids the document is about (ground truth)
    scenario: str | None = None
    contains_injection: bool = False


@dataclass
class VariantSpec:
    name: str
    seed: int
    enterprise: str
    industry: str
    currency: str
    start: date                       # first local day (inclusive)
    end: date                         # last local day (inclusive)
    as_of: date
    sites: list[SiteSpec]
    lines: list[LineSpec]
    equipment: list[EquipmentSpec]
    products: list[ProductSpec]
    customers: list[CustomerSpec]
    operators_per_line_shift: int = 1
    relief_operators_per_site: int = 2
    shift_codes: tuple[str, str, str] = ("A", "B", "C")
    first_names: tuple[str, ...] = ()
    last_names: tuple[str, ...] = ()
    technicians: tuple[str, ...] = ()
    inspectors: tuple[str, ...] = ()
    scenarios: Scenarios = field(default_factory=Scenarios)
    finance: list[dict[str, Any]] = field(default_factory=list)
    files: list[FileSpec] = field(default_factory=list)
    docs: list[DocSpec] = field(default_factory=list)
    id_formats: dict[str, str] = field(default_factory=dict)
    reason_texts: dict[str, dict[str, str]] = field(default_factory=dict)  # lang -> code -> text
    wo_type_codes: dict[str, str] = field(default_factory=dict)
    sensor_glitches: int = 3
    sales_code_noise_rows: int = 5
    pm_wo_asset_note: str = ""
    readme_title: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    # convenience lookups -------------------------------------------------
    def site(self, site_id: str) -> SiteSpec:
        return next(s for s in self.sites if s.site_id == site_id)

    def line(self, line_id: str) -> LineSpec:
        return next(ln for ln in self.lines if ln.line_id == line_id)

    def eq(self, equipment_id: str) -> EquipmentSpec:
        return next(e for e in self.equipment if e.equipment_id == equipment_id)

    def product(self, product_id: str) -> ProductSpec:
        return next(p for p in self.products if p.product_id == product_id)

    def site_of_line(self, line_id: str) -> SiteSpec:
        return self.site(self.line(line_id).site_id)

    def site_of_eq(self, equipment_id: str) -> SiteSpec:
        return self.site_of_line(self.eq(equipment_id).line_id)
