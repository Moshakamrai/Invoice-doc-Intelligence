"""Unit tests for services/export.py: CSV formula-injection escaping
(SPEC §14) and cell serialization. fetch_invoice_export_rows needs a
live DB -- exercised in the integration suite, not here.
"""

from datetime import date
from decimal import Decimal

from app.services.export import (
    EXPORT_COLUMNS,
    _serialize_cell,
    escape_csv_formula_cell,
    rows_to_csv,
    rows_to_json,
)


def test_escape_equals_prefix():
    assert escape_csv_formula_cell("=cmd|' /c calc'!A0") == "'=cmd|' /c calc'!A0"


def test_escape_plus_prefix():
    assert escape_csv_formula_cell("+1234") == "'+1234"


def test_escape_minus_prefix():
    assert escape_csv_formula_cell("-1234") == "'-1234"


def test_escape_at_prefix():
    assert escape_csv_formula_cell("@SUM(A1:A10)") == "'@SUM(A1:A10)"


def test_escape_normal_string_unchanged():
    assert escape_csv_formula_cell("Acme Corp") == "Acme Corp"


def test_escape_already_quote_prefixed_not_double_escaped():
    # A value that already starts with a leading apostrophe (e.g. a
    # supplier literally named "'Twas Industries") must pass through
    # unchanged, not gain a second quote.
    assert escape_csv_formula_cell("'Twas Industries") == "'Twas Industries"


def test_escape_empty_string():
    assert escape_csv_formula_cell("") == ""


def test_serialize_cell_none_is_empty_string():
    assert _serialize_cell(None) == ""


def test_serialize_cell_decimal_as_plain_string():
    assert _serialize_cell(Decimal("123.45")) == "123.45"


def test_serialize_cell_date_as_isoformat():
    assert _serialize_cell(date(2026, 3, 4)) == "2026-03-04"


def test_serialize_cell_bool_as_lowercase_string():
    assert _serialize_cell(True) == "true"
    assert _serialize_cell(False) == "false"


def test_serialize_cell_passthrough_string():
    assert _serialize_cell("Acme Corp") == "Acme Corp"


def _row(**overrides) -> dict:
    row = dict.fromkeys(EXPORT_COLUMNS)
    row.update(overrides)
    return row


def test_rows_to_csv_escapes_malicious_supplier_name():
    rows = [_row(supplier_name="=cmd|' /c calc'!A0", invoice_number="INV-1")]
    csv_text = rows_to_csv(rows)
    assert "'=cmd|' /c calc'!A0" in csv_text


def test_rows_to_csv_header_matches_export_columns():
    csv_text = rows_to_csv([])
    header_line = csv_text.splitlines()[0]
    assert header_line == ",".join(EXPORT_COLUMNS)


def test_rows_to_json_leaves_value_unescaped():
    # JSON has no formula-injection surface -- the same malicious-looking
    # string must come back verbatim, not quote-prefixed.
    rows = [_row(supplier_name="=cmd|' /c calc'!A0", invoice_number="INV-1")]
    json_rows = rows_to_json(rows)
    assert json_rows[0]["supplier_name"] == "=cmd|' /c calc'!A0"


def test_rows_to_json_serializes_decimal_and_date():
    rows = [_row(total=Decimal("99.99"), invoice_date=date(2026, 1, 1))]
    json_rows = rows_to_json(rows)
    assert json_rows[0]["total"] == "99.99"
    assert json_rows[0]["invoice_date"] == "2026-01-01"
