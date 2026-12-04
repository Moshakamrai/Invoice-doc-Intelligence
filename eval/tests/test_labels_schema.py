"""labels_schema round-trips valid data and rejects invalid data."""

from decimal import Decimal

import pytest
from pydantic import ValidationError

from eval.labels_schema import InvoiceLabel, LineItemLabel


def _valid_label(**overrides) -> dict:
    base = dict(
        record_id="r1",
        template_id="A",
        split="dev",
        variant="digital",
        file_format="pdf",
        relative_path="invoices/digital/invoice_0001.pdf",
        invoice_number="INV-1001",
        invoice_date="2026-01-15",
        supplier_name="Acme Supplies",
        customer_name="Acme Customer",
        currency="USD",
        subtotal=Decimal("100.00"),
        tax=Decimal("8.00"),
        total=Decimal("108.00"),
        line_items=[
            LineItemLabel(
                description="Widget",
                quantity=Decimal("2"),
                unit_price=Decimal("50.00"),
                line_total=Decimal("100.00"),
            )
        ],
    )
    base.update(overrides)
    return base


def test_valid_label_round_trips():
    label = InvoiceLabel(**_valid_label())
    restored = InvoiceLabel.model_validate_json(label.model_dump_json())
    assert restored == label


def test_null_fields_are_allowed():
    label = InvoiceLabel(**_valid_label(invoice_number=None, customer_name=None, tax=None))
    assert label.invoice_number is None
    assert label.tax is None


def test_negative_quantity_is_rejected():
    bad_line_item = LineItemLabel(
        description="Widget",
        quantity=Decimal("-1"),
        unit_price=Decimal("50.00"),
        line_total=Decimal("-50.00"),
    )
    with pytest.raises(ValidationError):
        InvoiceLabel(**_valid_label(line_items=[bad_line_item]))


def test_unknown_template_id_is_rejected():
    with pytest.raises(ValidationError):
        InvoiceLabel(**_valid_label(template_id="Z"))


def test_extra_field_is_rejected():
    with pytest.raises(ValidationError):
        InvoiceLabel(**_valid_label(), unexpected_field="nope")
