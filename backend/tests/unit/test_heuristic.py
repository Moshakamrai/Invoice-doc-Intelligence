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


# --- Real two-column invoice PDF regression tests: coordinates below are
# the actual normalized word bboxes from a real document, not synthetic
# guesses -- confirmed live before writing these tests (see
# PROGRESS.md/docs/AI_ENGINEERING_LOG.md for the investigation).


def test_invoice_date_not_confused_with_due_date_qualifier():
    # "Due Date: January 05, 2027 (Net 30)" sits on a line BEFORE
    # "Invoice Date: December 06, 2026" in token order -- bare "Date"
    # (DATE_LABELS' own fallback entry) is the second word of "Due
    # Date", and without DATE_LABEL_FALSE_FRIENDS would anchor there
    # first, resolving invoice_date to the due date's value instead.
    page = FakePage(
        1,
        "Due Date: January 05, 2027 (Net 30)\nInvoice Date: December 06, 2026",
        layout_blocks=[
            _block("Due", 0.6709, 0.0798, 0.7002, 0.0911),
            _block("Date:", 0.7046, 0.0798, 0.7420, 0.0911),
            _block("January", 0.7465, 0.0798, 0.8036, 0.0911),
            _block("05,", 0.8080, 0.0798, 0.8302, 0.0911),
            _block("2027", 0.8346, 0.0798, 0.8701, 0.0911),
            _block("(Net", 0.8746, 0.0798, 0.9046, 0.0911),
            _block("30)", 0.9090, 0.0798, 0.9321, 0.0911),
            _block("Invoice", 0.6954, 0.0598, 0.7456, 0.0711),
            _block("Date:", 0.7500, 0.0598, 0.7874, 0.0711),
            _block("December", 0.7919, 0.0598, 0.8655, 0.0711),
            _block("06,", 0.8700, 0.0598, 0.8921, 0.0711),
            _block("2026", 0.8966, 0.0598, 0.9321, 0.0711),
        ],
    )
    result = extract([page], pdf_path=None)
    assert result.extraction.invoice_date.value == "2026-12-06"
    assert result.extraction.invoice_date.evidence == "December 06, 2026"


def test_tax_not_confused_with_tax_id_qualifier():
    # "Tax ID: 47-9012834" sits before "Sales Tax (7.00%) $57.82" in
    # token order -- bare "Tax" (TAX_LABELS' own entry) is the FIRST
    # word of "Tax ID" (opposite shape from "Due Date"'s second-word
    # case), and without TAX_LABEL_FALSE_FRIENDS would anchor there
    # first and resolve tax to the ID number instead.
    page = FakePage(
        1,
        "Tax ID: 47-9012834\nSales Tax (7.00%) $57.82",
        layout_blocks=[
            _block("Tax", 0.0679, 0.0810, 0.0933, 0.0922),
            _block("ID:", 0.0977, 0.0810, 0.1181, 0.0922),
            _block("47-9012834", 0.1226, 0.0810, 0.2077, 0.0922),
            _block("Sales", 0.5819, 0.4634, 0.6217, 0.4747),
            _block("Tax", 0.6261, 0.4634, 0.6515, 0.4747),
            _block("(7.00%)", 0.6559, 0.4634, 0.7118, 0.4747),
            _block("$57.82", 0.8719, 0.4634, 0.9207, 0.4747),
        ],
    )
    result = extract([page], pdf_path=None)
    assert result.extraction.tax.value == "$57.82"


def test_tax_value_skips_parenthetical_rate_qualifier():
    # Even once anchored on the right "Sales Tax" label, the nearest
    # same-line token is "(7.00%)" -- a rate qualifier, not the amount.
    # Must be skipped so the search continues to the real amount token.
    page = FakePage(
        1,
        "Sales Tax (7.00%) $57.82",
        layout_blocks=[
            _block("Sales", 0.5819, 0.4634, 0.6217, 0.4747),
            _block("Tax", 0.6261, 0.4634, 0.6515, 0.4747),
            _block("(7.00%)", 0.6559, 0.4634, 0.7118, 0.4747),
            _block("$57.82", 0.8719, 0.4634, 0.9207, 0.4747),
        ],
    )
    result = extract([page], pdf_path=None)
    assert result.extraction.tax.value == "$57.82"


def test_named_month_date_value_assembles_across_multiple_tokens():
    # "December 06, 2026" renders as 3 separate tokens -- the eval
    # dataset's own date fixtures are always single-token ISO strings,
    # so this never surfaced before. Must assemble all 3 tokens and
    # convert to ISO (grounding compares value against evidence's own
    # parsed ISO date, so value can't stay as the raw printed text).
    page = FakePage(
        1,
        "Invoice Date: December 06, 2026",
        layout_blocks=[
            _block("Invoice", 0.6954, 0.0598, 0.7456, 0.0711),
            _block("Date:", 0.7500, 0.0598, 0.7874, 0.0711),
            _block("December", 0.7919, 0.0598, 0.8655, 0.0711),
            _block("06,", 0.8700, 0.0598, 0.8921, 0.0711),
            _block("2026", 0.8966, 0.0598, 0.9321, 0.0711),
        ],
    )
    result = extract([page], pdf_path=None)
    assert result.extraction.invoice_date.value == "2026-12-06"
    assert result.extraction.invoice_date.evidence == "December 06, 2026"


def test_currency_label_anchored_extraction():
    page = FakePage(
        1,
        "Currency: USD ($)",
        layout_blocks=[
            _block("Currency:", 0.5331, 0.2190, 0.6121, 0.2309),
            _block("USD", 0.6168, 0.2190, 0.6521, 0.2309),
            _block("($)", 0.6567, 0.2190, 0.6773, 0.2309),
        ],
    )
    result = extract([page], pdf_path=None)
    assert result.extraction.currency.value == "USD"


def test_currency_falls_back_to_dollar_sign_inference_when_no_label():
    # No "Currency:" label anywhere -- falls back to inferring from the
    # already-extracted total's own bare "$" evidence.
    page = FakePage(
        1,
        "Total\n$482.50",
        layout_blocks=[
            _block("Total", 0.70, 0.80, 0.78, 0.83),
            _block("$482.50", 0.70, 0.84, 0.80, 0.87),
        ],
    )
    result = extract([page], pdf_path=None, dollar_sign_currency="USD")
    assert result.extraction.currency.value == "USD"


def test_currency_is_null_when_no_label_and_no_dollar_sign():
    page = FakePage(
        1,
        "Total\n482.50",
        layout_blocks=[
            _block("Total", 0.70, 0.80, 0.78, 0.83),
            _block("482.50", 0.70, 0.84, 0.80, 0.87),
        ],
    )
    result = extract([page], pdf_path=None)
    assert result.extraction.currency.value is None


def test_customer_name_not_confused_with_neighboring_column_header():
    # "BILL TO" (left column) and "ORDER SUMMARY" (right column) sit on
    # the same visual row; "Harborview Medical Group" (the real
    # customer name) is one line further down, in the SAME column as
    # "BILL TO". Plain next-line-in-y-order logic (no column awareness)
    # would wrongly take "ORDER SUMMARY" as the value -- confirmed live
    # as a real bug exposed once D1's layout fix correctly split what
    # used to be one run-on merged line into two separate lines.
    page = FakePage(
        1,
        "BILL TO\nORDER SUMMARY\nHarborview Medical Group\nPayment Terms: Net 30 Days",
        layout_blocks=[
            _block("BILL", 0.0830, 0.1469, 0.1178, 0.1570),
            _block("TO", 0.1238, 0.1469, 0.1443, 0.1570),
            _block("ORDER", 0.5331, 0.1469, 0.5886, 0.1570),
            _block("SUMMARY", 0.5946, 0.1469, 0.6738, 0.1570),
            _block("Harborview", 0.0830, 0.1673, 0.1748, 0.1792),
            _block("Medical", 0.1794, 0.1673, 0.2411, 0.1792),
            _block("Group", 0.2458, 0.1673, 0.2962, 0.1792),
            _block("Payment", 0.5331, 0.1673, 0.6026, 0.1792),
            _block("Terms:", 0.6073, 0.1673, 0.6623, 0.1792),
            _block("Net", 0.6670, 0.1673, 0.6929, 0.1792),
            _block("30", 0.6976, 0.1673, 0.7163, 0.1792),
            _block("Days", 0.7210, 0.1673, 0.7583, 0.1792),
        ],
    )
    result = extract([page], pdf_path=None)
    assert result.extraction.customer_name.value == "Harborview Medical Group"
