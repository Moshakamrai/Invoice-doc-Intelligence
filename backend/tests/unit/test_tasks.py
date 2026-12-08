"""Unit tests for pure helpers in workers/tasks.py. No DB/Celery -- the
task functions themselves need a live pipeline (covered in
tests/integration/), but _decimal_or_none has no such dependency.
"""

from decimal import Decimal

from app.workers.tasks import _decimal_or_none


def test_decimal_or_none_parses_plain_amount():
    assert _decimal_or_none("482.50") == Decimal("482.50")


def test_decimal_or_none_parses_amount_with_thousands_separator():
    # A bare Decimal("4,817.87") raises InvalidOperation on the comma --
    # previously caught and silently returned None, nulling every
    # extracted amount >= 1000 at the final DB-persist step even after
    # grounding had already verified it correctly. Found live verifying
    # the M14 demo seed: field_metadata.total showed status="ok" with
    # evidence "6,390.27", yet extracted_invoices.total persisted NULL.
    assert _decimal_or_none("6,390.27") == Decimal("6390.27")


def test_decimal_or_none_returns_none_for_none():
    assert _decimal_or_none(None) is None


def test_decimal_or_none_returns_none_for_unparseable_text():
    assert _decimal_or_none("not an amount") is None
