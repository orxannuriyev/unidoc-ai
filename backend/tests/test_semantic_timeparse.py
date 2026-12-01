"""Time expression resolution (EN + AZ) relative to as_of; intervals are half-open [start, end)."""
from __future__ import annotations

from datetime import date, datetime

import pytest

from nexus.semantic.timeparse import normalize_as_of, parse_time_expressions, resolve_time

AS_OF = datetime(2026, 11, 30, 23, 59, 59)  # a Monday


def D(*a: int) -> datetime:
    return datetime(*a)


CASES = [
    # (text, start, end)
    ("Why did production stop yesterday?", D(2026, 11, 29), D(2026, 11, 30)),
    ("Dünən niyə istehsal dayandı?", D(2026, 11, 29), D(2026, 11, 30)),
    ("today", D(2026, 11, 30), D(2026, 12, 1)),
    ("bu gün", D(2026, 11, 30), D(2026, 12, 1)),
    ("bugünkü dayanmalar", D(2026, 11, 30), D(2026, 12, 1)),
    ("srağagün", D(2026, 11, 28), D(2026, 11, 29)),
    ("last week", D(2026, 11, 23), D(2026, 11, 30)),
    ("ötən həftə", D(2026, 11, 23), D(2026, 11, 30)),
    ("keçən həftənin dayanmaları", D(2026, 11, 23), D(2026, 11, 30)),
    ("this week", D(2026, 11, 30), D(2026, 12, 7)),
    ("son həftə", D(2026, 11, 24), D(2026, 12, 1)),
    ("this month", D(2026, 11, 1), D(2026, 12, 1)),
    ("bu ay", D(2026, 11, 1), D(2026, 12, 1)),
    ("last month", D(2026, 10, 1), D(2026, 11, 1)),
    ("ötən ayın OEE-si", D(2026, 10, 1), D(2026, 11, 1)),
    ("last year", D(2025, 1, 1), D(2026, 1, 1)),
    ("bu il", D(2026, 1, 1), D(2027, 1, 1)),
    ("noyabrda", D(2026, 11, 1), D(2026, 12, 1)),
    ("oktyabr ayında", D(2026, 10, 1), D(2026, 11, 1)),
    ("oktyabrın", D(2026, 10, 1), D(2026, 11, 1)),
    ("in November", D(2026, 11, 1), D(2026, 12, 1)),
    ("dekabr", D(2025, 12, 1), D(2026, 1, 1)),  # most recent December not after as_of
    ("December 2026", D(2026, 12, 1), D(2027, 1, 1)),
    ("2026 noyabr", D(2026, 11, 1), D(2026, 12, 1)),
    ("in May", D(2026, 5, 1), D(2026, 6, 1)),
    ("mayda", D(2026, 5, 1), D(2026, 6, 1)),
    ("last 7 days", D(2026, 11, 24), D(2026, 12, 1)),
    ("son 30 gündə", D(2026, 11, 1), D(2026, 12, 1)),
    ("son 2 həftə", D(2026, 11, 17), D(2026, 12, 1)),
    ("past three months", D(2026, 9, 1), D(2026, 12, 1)),
    ("3 days ago", D(2026, 11, 27), D(2026, 11, 28)),
    ("2 həftə əvvəl", D(2026, 11, 16), D(2026, 11, 23)),
    ("2026-11-29", D(2026, 11, 29), D(2026, 11, 30)),
    ("29.11.2026", D(2026, 11, 29), D(2026, 11, 30)),
    ("29 November", D(2026, 11, 29), D(2026, 11, 30)),
    ("November 29, 2025", D(2025, 11, 29), D(2025, 11, 30)),
    ("29 noyabrda", D(2026, 11, 29), D(2026, 11, 30)),
    ("noyabrın 29-u", D(2026, 11, 29), D(2026, 11, 30)),
    ("Q3 2026", D(2026, 7, 1), D(2026, 10, 1)),
    ("3rd quarter", D(2026, 7, 1), D(2026, 10, 1)),
    ("3-cü rüb", D(2026, 7, 1), D(2026, 10, 1)),
    ("III rüb", D(2026, 7, 1), D(2026, 10, 1)),
    ("last quarter", D(2026, 7, 1), D(2026, 10, 1)),
    ("ötən rüb", D(2026, 7, 1), D(2026, 10, 1)),
    ("from 2026-11-01 to 2026-11-15", D(2026, 11, 1), D(2026, 11, 16)),
    ("between 1 November and 10 November", D(2026, 11, 1), D(2026, 11, 11)),
    ("1-5 noyabr", D(2026, 11, 1), D(2026, 11, 6)),
    ("1 noyabrdan 15 noyabradək", D(2026, 11, 1), D(2026, 11, 16)),
    ("2026-11-01-dən 2026-11-15-dək", D(2026, 11, 1), D(2026, 11, 16)),
    ("noyabrın 1-dən 10-dək", D(2026, 11, 1), D(2026, 11, 11)),
    ("since 2026-11-20", D(2026, 11, 20), D(2026, 12, 1)),
    ("2026-11-20-dən bəri", D(2026, 11, 20), D(2026, 12, 1)),
    ("in 2025", D(2025, 1, 1), D(2026, 1, 1)),
    ("2025-ci ildə", D(2025, 1, 1), D(2026, 1, 1)),
    ("last Monday", D(2026, 11, 23), D(2026, 11, 24)),
    ("on Friday", D(2026, 11, 27), D(2026, 11, 28)),
    ("cümə günü", D(2026, 11, 27), D(2026, 11, 28)),
    ("week 47", D(2026, 11, 16), D(2026, 11, 23)),
    ("47-ci həftə", D(2026, 11, 16), D(2026, 11, 23)),
]


@pytest.mark.parametrize("text,start,end", CASES, ids=[c[0] for c in CASES])
def test_time_expressions(text: str, start: datetime, end: datetime) -> None:
    tr = resolve_time(text, AS_OF)
    assert tr is not None, text
    assert (tr.start, tr.end) == (start, end), (text, tr)
    assert tr.label


def test_unpacks_as_triple() -> None:
    s, e, label = resolve_time("dünən", AS_OF)  # type: ignore[misc]
    assert (s, e) == (D(2026, 11, 29), D(2026, 11, 30)) and "2026-11-29" in label


def test_last_hours_uses_as_of_time() -> None:
    tr = resolve_time("son 24 saat", AS_OF)
    assert tr.end == AS_OF and (tr.end - tr.start).total_seconds() == 24 * 3600


@pytest.mark.parametrize("text", ["May I see the downtime list?", "OEE per line", "line 2 maybe", "Show 2026 units"])
def test_no_spurious_matches(text: str) -> None:
    assert resolve_time(text, AS_OF) is None


def test_multiple_expressions_in_order() -> None:
    found = parse_time_expressions("Compare last week with last month", AS_OF)
    assert [f.label.split(" (")[0] for f in found] == ["last week", "last month"]


def test_as_of_normalization() -> None:
    assert normalize_as_of(date(2026, 11, 30)) == AS_OF
    assert normalize_as_of("2026-11-30") == AS_OF
    assert normalize_as_of("2026-11-30T08:00:00") == D(2026, 11, 30, 8)
    with pytest.raises(ValueError):
        normalize_as_of("not a date")


def test_invalid_dates_ignored() -> None:
    assert resolve_time("2026-02-30", AS_OF) is None
