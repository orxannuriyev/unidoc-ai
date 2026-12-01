"""Normalization: numbers, timestamps (offsets, epochs, day/month order), units, categories."""
from __future__ import annotations

from datetime import datetime

import pytest

from nexus.ingest.normalize import (
    canonical_unit,
    convert,
    detect_measure,
    normalize_category,
    parse_bool,
    parse_number,
    parse_timestamps,
    strip_unit_tokens,
    unit_from_header,
)


@pytest.mark.parametrize("raw,expected", [
    ("12,5", 12.5), ("1.234,5", 1234.5), ("1,234,567.5", 1234567.5), ("9 120,0", 9120.0), ("€ 1,200.00", 1200.0),
    ("45%", 45.0), ("-3", -3.0), ("(12)", -12.0), ("1e3", 1000.0), ("12.5 °C", 12.5), (7, 7.0), (2.5, 2.5),
    ("15.03.2019", None), ("abc", None), ("", None), ("N/A", None), (None, None), (float("nan"), None),
])
def test_parse_number(raw, expected):
    assert parse_number(raw) == expected


def test_parse_number_column_hint_for_ambiguous_grouping():
    assert parse_number("1,234") == 1234.0
    assert parse_number("1,234", decimal_comma=True) == pytest.approx(1.234)


def test_parse_bool():
    assert parse_bool("Bəli") is True and parse_bool("xeyr") is False and parse_bool("maybe") is None


def test_offsets_converted_to_utc_naive():
    r = parse_timestamps(["2024-03-04T08:00:00+04:00", "2024-03-04T08:00:00Z", "2024-03-04 08:00:00-05:00"])
    assert r.values == [datetime(2024, 3, 4, 4), datetime(2024, 3, 4, 8), datetime(2024, 3, 4, 13)]
    assert r.had_offsets == 3 and r.failures == []


def test_epoch_seconds_and_millis():
    r = parse_timestamps([1709539200000, "1709539200", 1709539200.0])
    assert all(v == datetime(2024, 3, 4, 8) for v in r.values)
    assert r.kinds["epoch_ms"] == 1 and r.kinds["epoch_s"] == 2


def test_day_first_detected_from_data():
    r = parse_timestamps(["03.04.2024", "13.04.2024 08:30"])
    assert r.dayfirst is True and not r.order_ambiguous
    assert r.values[0] == datetime(2024, 4, 3) and r.values[1] == datetime(2024, 4, 13, 8, 30)


def test_month_first_detected_from_data():
    r = parse_timestamps(["03/04/2024", "04/13/2024"])
    assert r.dayfirst is False and r.values[0] == datetime(2024, 3, 4) and r.values[1] == datetime(2024, 4, 13)


def test_ambiguous_order_is_flagged():
    r = parse_timestamps(["03.04.2024", "05.06.2024"])
    assert r.order_ambiguous and r.dayfirst is True


def test_naive_values_use_declared_timezone_and_mixed_formats():
    r = parse_timestamps(["2024-03-04 08:00", "04.03.2024 09:00", None, "garbage"], naive_tz="Asia/Baku")
    assert r.values[0] == datetime(2024, 3, 4, 4) and r.values[1] == datetime(2024, 3, 4, 5)
    assert r.failures == [3] and r.tz_assumed == "Asia/Baku" and r.n_values == 3


def test_excel_serial_only_when_allowed():
    assert parse_timestamps([45355]).values == [None]
    assert parse_timestamps([45355], allow_excel_serial=True).values == [datetime(2024, 3, 4)]


@pytest.mark.parametrize("header,unit", [
    ("Temperature (°F)", "degF"), ("temp_F", "degF"), ("temp_degc", "degC"), ("pressure_psi", "psi"),
    ("vib [in/s]", "in/s"), ("vibration_mm_s", "mm/s"), ("Duration (h)", "h"), ("downtime_minutes", "min"),
    ("Müddət (dəq)", "min"), ("labor_hrs", "h"), ("machine_id", None), ("asset", None),
])
def test_unit_from_header(header, unit):
    assert unit_from_header(header) == unit


def test_unit_conversions_explicit_table():
    assert convert(212.0, "degF", "degC") == pytest.approx(100.0)
    assert convert(300.15, "K", "degC") == pytest.approx(27.0)
    assert convert(14.5038, "psi", "bar") == pytest.approx(1.0, rel=1e-4)
    assert convert(1.0, "in/s", "mm/s") == pytest.approx(25.4)
    assert convert(2.0, "h", "min") == 120.0 and convert(90.0, "min", "h") == 1.5
    with pytest.raises(KeyError):
        convert(1.0, "degC", "bar")
    assert canonical_unit("°F") == "degF" and canonical_unit("℃") == "degC" and canonical_unit("saat") == "h"


def test_measure_and_strip_units():
    assert detect_measure("Temperatur_C") == "temperature" and detect_measure("titrəmə") == "vibration"
    assert strip_unit_tokens("temp_deg_f") == "temp" and strip_unit_tokens("pressure_psi") == "pressure"


@pytest.mark.parametrize("raw,allowed,expected,ok", [
    ("Planlı", ("planned", "unplanned"), "planned", True),
    ("UNPLANNED", ("planned", "unplanned"), "unplanned", True),
    ("Qəza", ("planned", "unplanned"), "unplanned", True),
    ("PM", ("corrective", "preventive", "predictive", "inspection"), "preventive", True),
    ("NOK", ("pass", "fail", "conditional"), "fail", True),
    ("Kritik", ("low", "medium", "high", "critical"), "critical", True),
    ("weird", ("planned", "unplanned"), "weird", False),
    ("anything", (), "anything", True),
])
def test_categories(raw, allowed, expected, ok):
    assert normalize_category(raw, allowed) == (expected, ok)
