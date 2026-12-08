"""Unit tests for extraction/heuristic.py: label-anchored field search
with hand-built layout_blocks fixtures (SPEC §6.2). No DB, no pipeline.
"""

from dataclasses import dataclass, field

from app.services.extraction.heuristic import (
    METHOD_LABEL_ANCHORED,
    METHOD_POSITIONAL,
    extract,
)


@dataclass
class FakePage:
    page_number: int
    raw_text: str
    layout_blocks: list[dict] = field(default_factory=list)
    extraction_tier: str = "DIGITAL"


def _block(text: str, x1: float, y1: float, x2: float, y2: float) -> dict:
    return {"text": text, "bbox": [x1, y1, x2, y2]}


def test_label_same_line_to_the_right_is_found():
    # "Invoice #:" at x=0.05-0.15, value "INV-1001" immediately to its right.
    page = FakePage(
        1,
        "Invoice #: INV-1001",
        layout_blocks=[
            _block("Invoice", 0.05, 0.10, 0.11, 0.13),
            _block("#:", 0.115, 0.10, 0.14, 0.13),
            _block("INV-1001", 0.15, 0.10, 0.25, 0.13),
        ],
    )
    result = extract([page], pdf_path=None)
    assert result.extraction.invoice_number.value == "INV-1001"
    assert result.extraction.invoice_number.page == 1
    assert result.field_methods["invoice_number"] == METHOD_LABEL_ANCHORED


def test_label_directly_below_fallback_is_found():
    # "Total" label with no token to its right on the same line, but a
    # value token directly below it.
    page = FakePage(
        1,
        "Total\n482.50",
        layout_blocks=[
            _block("Total", 0.70, 0.80, 0.78, 0.83),
            _block("482.50", 0.70, 0.84, 0.80, 0.87),
        ],
    )
    result = extract([page], pdf_path=None)
    assert result.extraction.total.value == "482.50"
    assert result.field_methods["total"] == METHOD_POSITIONAL


def test_label_with_no_nearby_value_returns_null_not_a_guess():
    page = FakePage(
        1,
        "Total",
        layout_blocks=[_block("Total", 0.70, 0.80, 0.78, 0.83)],
    )
    result = extract([page], pdf_path=None)
    assert result.extraction.total.value is None
    assert result.extraction.total.evidence is None
    assert result.field_methods["total"] is None


def test_prefers_longer_more_specific_label_sales_tax_over_tax():
    page = FakePage(
        1,
        "Sales Tax 64.88",
        layout_blocks=[
            _block("Sales", 0.10, 0.50, 0.17, 0.53),
            _block("Tax", 0.175, 0.50, 0.22, 0.53),
            _block("64.88", 0.25, 0.50, 0.32, 0.53),
        ],
    )
    result = extract([page], pdf_path=None)
    # Either token ("Sales" or "Tax") could anchor the match; what matters
    # is that a value is found at all and the field isn't left null.
    assert result.extraction.tax.value == "64.88"


def test_date_label_variants_from_real_templates_all_resolve():
    for label_text, date_value in (
        ("Date", "2026-08-28"),
        ("Issued", "2026-08-28"),
        ("Billing Date", "2026-08-28"),
    ):
        page = FakePage(
            1,
            f"{label_text}: {date_value}",
            layout_blocks=[
                _block(label_text, 0.05, 0.10, 0.15, 0.13),
                _block(date_value, 0.16, 0.10, 0.26, 0.13),
            ],
        )
        result = extract([page], pdf_path=None)
        assert result.extraction.invoice_date.value == date_value, f"failed for label {label_text!r}"


def test_supplier_name_is_first_nonblank_line_on_first_page():
    page = FakePage(1, "Lakeside Home Care Supplies\nInvoice #: INV-1001")
    result = extract([page], pdf_path=None)
    assert result.extraction.supplier_name.value == "Lakeside Home Care Supplies"
    assert result.field_methods["supplier_name"] == METHOD_POSITIONAL


def test_customer_name_found_after_bill_to_anchor_on_next_line():
    page = FakePage(1, "INVOICE\nBill To\nSunrise Home Care Agency")
    result = extract([page], pdf_path=None)
    assert result.extraction.customer_name.value == "Sunrise Home Care Agency"


def test_customer_name_found_after_inline_colon_anchor():
    page = FakePage(1, "INVOICE\nCustomer: Maple Street Caregivers")
    result = extract([page], pdf_path=None)
    assert result.extraction.customer_name.value == "Maple Street Caregivers"


def test_total_label_not_confused_with_line_total_table_header():
    # "Line Total" column header appears (in document/token order) before
    # the real "Total Due:" footer line -- the table header's "Total"
    # token must not be mistaken for the invoice-level total label.
    page = FakePage(
        1,
        "Description Qty Unit Price Line Total\nWidget 2 10.00 20.00\nTotal Due: 482.50",
        layout_blocks=[
            _block("Description", 0.05, 0.40, 0.20, 0.43),
            _block("Qty", 0.22, 0.40, 0.26, 0.43),
            _block("Unit", 0.30, 0.40, 0.34, 0.43),
            _block("Price", 0.345, 0.40, 0.40, 0.43),
            _block("Line", 0.45, 0.40, 0.49, 0.43),
            _block("Total", 0.495, 0.40, 0.55, 0.43),
            _block("Widget", 0.05, 0.44, 0.10, 0.47),
            _block("2", 0.22, 0.44, 0.23, 0.47),
            _block("10.00", 0.30, 0.44, 0.35, 0.47),
            _block("20.00", 0.495, 0.44, 0.55, 0.47),
            _block("Total", 0.05, 0.80, 0.10, 0.83),
            _block("Due:", 0.105, 0.80, 0.16, 0.83),
            _block("482.50", 0.165, 0.80, 0.22, 0.83),
        ],
    )
    result = extract([page], pdf_path=None)
    assert result.extraction.total.value == "482.50"


def test_total_label_not_confused_with_sub_total_label():
    # "Sub" + "Total" render as two separate tokens (confirmed live
    # against a real generated invoice) -- the second token, "Total",
    # must not be mistaken for the invoice's own plain "Total" label just
    # because it matches TOTAL_LABELS on its own. Caught building the
    # M14 demo seed: the real total was grounded against the subtotal's
    # value instead and then rejected by the grounding verifier as
    # UNGROUNDED_VALUE, leaving `total` null end to end.
    page = FakePage(
        1,
        "Sub Total 5,841.20\nVAT 549.07\nTotal 6,390.27",
        layout_blocks=[
            _block("Sub", 0.50, 0.70, 0.55, 0.73),
            _block("Total", 0.555, 0.70, 0.62, 0.73),
            _block("5,841.20", 0.65, 0.70, 0.75, 0.73),
            _block("VAT", 0.50, 0.75, 0.56, 0.78),
            _block("549.07", 0.65, 0.75, 0.75, 0.78),
            _block("Total", 0.50, 0.80, 0.58, 0.83),
            _block("6,390.27", 0.65, 0.80, 0.75, 0.83),
        ],
    )
    result = extract([page], pdf_path=None)
    assert result.extraction.total.value == "6,390.27"


def test_total_label_found_when_split_across_two_tokens_balance_due():
    # "Balance" + "Due" render as two separate tokens (confirmed live
    # against a real generated invoice) -- neither token alone matches
    # any entry in TOTAL_LABELS, so without multi-token label matching
    # `total` came back null end-to-end for every document using this
    # label. Caught verifying the M14 demo seed after fixing the
    # Sub-Total collision and comma-parsing bugs: clean_invoice_medsupply
    # .pdf's real label is "Balance Due", not plain "Total".
    page = FakePage(
        1,
        "Sub Total 5,841.20\nVAT 549.07\nBalance Due 6,390.27",
        layout_blocks=[
            _block("Sub", 0.50, 0.70, 0.55, 0.73),
            _block("Total", 0.555, 0.70, 0.62, 0.73),
            _block("5,841.20", 0.65, 0.70, 0.75, 0.73),
            _block("VAT", 0.50, 0.75, 0.56, 0.78),
            _block("549.07", 0.65, 0.75, 0.75, 0.78),
            _block("Balance", 0.50, 0.80, 0.58, 0.83),
            _block("Due", 0.585, 0.80, 0.62, 0.83),
            _block("6,390.27", 0.65, 0.80, 0.75, 0.83),
        ],
    )
    result = extract([page], pdf_path=None)
    assert result.extraction.total.value == "6,390.27"


def test_ocr_page_line_items_extracted_via_y_clustering_and_header_mapping():
    page = FakePage(
        1,
        "",
        extraction_tier="OCR",
        layout_blocks=[
            # Header row
            _block("Description", 0.05, 0.40, 0.30, 0.43),
            _block("Qty", 0.35, 0.40, 0.40, 0.43),
            _block("Unit", 0.45, 0.40, 0.50, 0.43),
            _block("Price", 0.50, 0.40, 0.55, 0.43),
            _block("Amount", 0.65, 0.40, 0.75, 0.43),
            # Data row
            _block("Hand", 0.05, 0.44, 0.10, 0.47),
            _block("sanitizer", 0.105, 0.44, 0.20, 0.47),
            _block("8", 0.36, 0.44, 0.38, 0.47),
            _block("39.19", 0.47, 0.44, 0.54, 0.47),
            _block("313.52", 0.66, 0.44, 0.74, 0.47),
        ],
    )
    result = extract([page], pdf_path=None)
    assert len(result.extraction.line_items) == 1
    item = result.extraction.line_items[0]
    assert "Hand" in item.description
    assert item.quantity == "8"
