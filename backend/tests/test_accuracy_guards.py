"""Guards that keep findings accurate: documents are compared only with the event they are about, and
low-confidence table guesses never fill canonical tables."""
from datetime import date
from types import SimpleNamespace

from nexus.analytics.rca import _primary_day
from nexus.ingest.pipeline import _held_for_review


def test_document_primary_day_comes_from_its_name_or_first_date():
    assert _primary_day("IR-2026-1014_SMQ-L1_extruder_gearbox.pdf", "Earlier minor stop on 11.10.2026") == date(2026, 10, 14)
    assert _primary_day("shift_log_BKU_2026-11-29.md", "") == date(2026, 11, 29)
    assert _primary_day("Maintenance_notes_2026-11_BKU.pdf", "Entry 12.11.2026: bearing replaced") == date(2026, 11, 12)
    assert _primary_day("notes.pdf", "no dates here") is None


def test_low_confidence_table_guess_is_held_for_review():
    assert _held_for_review(SimpleNamespace(status="needs_review", score=0.57))
    assert not _held_for_review(SimpleNamespace(status="needs_review", score=0.91))   # only the margin was thin
    assert not _held_for_review(SimpleNamespace(status="auto", score=0.95))
    assert not _held_for_review(SimpleNamespace(status="confirmed", score=0.5))       # a person confirmed it
