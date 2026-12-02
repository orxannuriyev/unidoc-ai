"""Business rules: privacy masking never touches ids/dates/quantities; personal columns are masked."""
from nexus.core import rules as R


def _rules():
    return R.DEFAULTS


def test_email_and_phone_masked():
    t = R.mask_text("call +994 50 123 45 67 or mail jane.doe@plant.az", _rules())
    assert "jane.doe" not in t and "j***@plant.az" in t
    assert "123 45" not in t


def test_ids_dates_numbers_untouched():
    for s in ["SO-100234", "2026-11-29", "order 4500012345", "qty 1 200 pcs", "BKU-L1-BM01", "10 000"]:
        assert R.mask_text(s, _rules()) == s


def test_sensitive_column_and_same_value_elsewhere():
    rules = {**_rules(), "privacy": {**_rules()["privacy"], "sensitive_columns": ["operator.name"]}}
    row = R.redact_row({"name": "Gunel Karimova", "raw_name": "Gunel Karimova", "shift": "A"}, "operator", rules)
    assert row["name"] == "G*** K***" and row["raw_name"] == "G*** K***" and row["shift"] == "A"
    assert R.redact_row({"name": "Line 1"}, "line", rules)["name"] == "Line 1"


def test_save_and_load_roundtrip(tmp_path):
    class S:
        data_dir = tmp_path
    out = R.save_rules({"freshness": {"warn_after_days": 5}}, S())
    assert out["freshness"]["warn_after_days"] == 5
    assert out["kpi_targets"]["oee"]["target"] == 0.85   # defaults kept
