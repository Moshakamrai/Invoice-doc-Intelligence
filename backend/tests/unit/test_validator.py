"""Unit tests for services/validator.py (SPEC §8). Pure per-invoice rule
functions are tested directly against constructed InvoiceSnapshot/
LineItemSnapshot data -- no DB, mirroring extraction/merge.py's own
test_merge.py pattern. The two cross-row rules (evaluate_duplicates,
evaluate_page_issues) and the impure run_validation entry point need a
real session and are covered by the integration tests instead.
"""

from datetime import date, timedelta
from decimal import Decimal

import pytest

from app.config import Settings
from app.services import validator as v


def _settings(**overrides) -> Settings:
    return Settings(_env_file=None, **overrides)


def _line(
    quantity=None, unit_price=None, line_total=None, description=None, line_order=0, item_id="li"
):
    return v.LineItemSnapshot(
        id=item_id,
        line_order=line_order,
        description=description,
        quantity=quantity,
        unit_price=unit_price,
        line_total=line_total,
    )


def _invoice(
    *,
    invoice_number="INV-1",
    normalized_invoice_number="INV1",
    supplier_name="Acme",
    normalized_supplier="acme",
    invoice_date=date(2026, 1, 1),
    customer_name="Beta",
    currency="USD",
    subtotal=None,
    tax=None,
    total=None,
    field_metadata=None,
    extraction_method="HEURISTIC",
    line_items=None,
) -> v.InvoiceSnapshot:
    return v.InvoiceSnapshot(
        id="inv-1",
        document_id="doc-1",
        segment_index=0,
        source_page_start=1,
        source_page_end=1,
        invoice_number=invoice_number,
        normalized_invoice_number=normalized_invoice_number,
        supplier_name=supplier_name,
        normalized_supplier=normalized_supplier,
        invoice_date=invoice_date,
        customer_name=customer_name,
        currency=currency,
        subtotal=subtotal,
        tax=tax,
        total=total,
        field_metadata=field_metadata or {},
        extraction_method=extraction_method,
        line_items=line_items or [],
    )


# --- MISSING_REQUIRED_FIELD / MISSING_OPTIONAL_FIELD ------------------------


@pytest.mark.parametrize(
    "field_name", ["invoice_number", "invoice_date", "supplier_name", "total"]
)
def test_missing_required_field_fires_for_each_required_field(field_name):
    snapshot = _invoice(**{field_name: None})
    issues = v._check_missing_required_field(snapshot)
    assert any(i.rule_code == "MISSING_REQUIRED_FIELD" and i.field_name == field_name for i in issues)
    assert all(i.severity == "ERROR" for i in issues)


def test_missing_required_field_absent_when_all_present():
    snapshot = _invoice(total=Decimal("100.00"))
    assert v._check_missing_required_field(snapshot) == []


@pytest.mark.parametrize("field_name", ["customer_name", "subtotal", "tax", "currency"])
def test_missing_optional_field_fires_as_info(field_name):
    snapshot = _invoice(**{field_name: None})
    issues = v._check_missing_optional_field(snapshot)
    assert any(i.rule_code == "MISSING_OPTIONAL_FIELD" and i.field_name == field_name for i in issues)
    assert all(i.severity == "INFO" for i in issues)


def test_synthetic_line_items_record_exempt_from_missing_field_rules():
    # M7's LINE_ITEMS_ONLY synthetic parent record (e.g. a timesheet
    # sheet's one per-sheet invoice) -- invoice_number=None by design,
    # not a real gap.
    snapshot = _invoice(
        invoice_number=None,
        normalized_invoice_number=None,
        invoice_date=None,
        total=None,
        customer_name=None,
        subtotal=None,
        tax=None,
        currency=None,
        extraction_method="SPREADSHEET",
    )
    assert v._check_missing_required_field(snapshot) == []
    assert v._check_missing_optional_field(snapshot) == []
    assert v._check_currency_unknown(snapshot) == []


def test_real_spreadsheet_invoice_with_missing_number_is_not_exempt():
    # A SPREADSHEET-sourced invoice that DOES have an invoice_number is a
    # real invoice (e.g. AP Ledger), not the synthetic case -- only the
    # combination of SPREADSHEET + invoice_number=None is exempt.
    snapshot = _invoice(
        invoice_number="INV-1", total=None, extraction_method="SPREADSHEET"
    )
    issues = v._check_missing_required_field(snapshot)
    assert any(i.field_name == "total" for i in issues)


# --- INVALID_NUMERIC ----------------------------------------------------------


def test_invalid_numeric_negative_total_on_non_credit_note():
    snapshot = _invoice(subtotal=Decimal("-10.00"), tax=Decimal("0"), total=Decimal("-10.00"))
    issues = v._check_invalid_numeric(snapshot, _settings())
    assert any(i.field_name == "subtotal" for i in issues)
    assert any(i.field_name == "total" for i in issues)


def test_invalid_numeric_negative_amounts_suppressed_on_credit_note():
    snapshot = _invoice(
        invoice_number="CREDIT-1", subtotal=Decimal("-10.00"), tax=Decimal("0"), total=Decimal("-10.00")
    )
    assert v._check_invalid_numeric(snapshot, _settings()) == []


def test_invalid_numeric_credit_note_detected_via_line_item_description():
    snapshot = _invoice(
        subtotal=Decimal("-10.00"),
        tax=Decimal("0"),
        total=Decimal("-10.00"),
        line_items=[_line(description="Credit for returned goods")],
    )
    assert v._is_credit_note(snapshot) is True
    assert v._check_invalid_numeric(snapshot, _settings()) == []


def test_invalid_numeric_line_item_quantity_must_be_positive():
    snapshot = _invoice(line_items=[_line(quantity=Decimal("0"))])
    issues = v._check_invalid_numeric(snapshot, _settings())
    assert any(i.field_name == "quantity" for i in issues)


def test_invalid_numeric_amount_exceeds_maximum():
    snapshot = _invoice(total=Decimal("2000000000"))
    issues = v._check_invalid_numeric(snapshot, _settings())
    assert any(i.field_name == "total" for i in issues)


# --- INVALID_DATE --------------------------------------------------------------


def test_invalid_date_before_minimum():
    snapshot = _invoice(invoice_date=date(1999, 12, 31))
    issues = v._check_invalid_date(snapshot, _settings())
    assert len(issues) == 1
    assert issues[0].rule_code == "INVALID_DATE"


def test_invalid_date_too_far_in_future():
    snapshot = _invoice(invoice_date=date.today() + timedelta(days=60))
    issues = v._check_invalid_date(snapshot, _settings())
    assert len(issues) == 1


def test_invalid_date_within_range_is_fine():
    snapshot = _invoice(invoice_date=date.today())
    assert v._check_invalid_date(snapshot, _settings()) == []


def test_invalid_date_none_is_not_flagged_here():
    # MISSING_REQUIRED_FIELD's job, not INVALID_DATE's.
    snapshot = _invoice(invoice_date=None)
    assert v._check_invalid_date(snapshot, _settings()) == []


# --- LINE_ITEM_MATH_MISMATCH / SUBTOTAL_MISMATCH / TOTAL_MISMATCH -----------


def test_line_item_math_mismatch():
    snapshot = _invoice(
        line_items=[_line(quantity=Decimal("2"), unit_price=Decimal("10.00"), line_total=Decimal("25.00"))]
    )
    issues = v._check_line_item_math(snapshot, _settings())
    assert len(issues) == 1
    assert issues[0].rule_code == "LINE_ITEM_MATH_MISMATCH"


def test_line_item_math_within_tolerance_is_fine():
    snapshot = _invoice(
        line_items=[_line(quantity=Decimal("2"), unit_price=Decimal("10.001"), line_total=Decimal("20.00"))]
    )
    assert v._check_line_item_math(snapshot, _settings()) == []


def test_line_item_math_skips_rows_with_missing_operand():
    snapshot = _invoice(
        line_items=[_line(quantity=Decimal("2"), unit_price=None, line_total=Decimal("20.00"))]
    )
    assert v._check_line_item_math(snapshot, _settings()) == []


def test_subtotal_mismatch():
    snapshot = _invoice(
        subtotal=Decimal("100.00"), line_items=[_line(line_total=Decimal("50.00"))]
    )
    issues = v._check_subtotal_mismatch(snapshot, _settings())
    assert len(issues) == 1
    assert issues[0].rule_code == "SUBTOTAL_MISMATCH"


def test_subtotal_mismatch_skipped_when_no_line_items():
    snapshot = _invoice(subtotal=Decimal("100.00"), line_items=[])
    assert v._check_subtotal_mismatch(snapshot, _settings()) == []


def test_total_mismatch():
    snapshot = _invoice(subtotal=Decimal("100.00"), tax=Decimal("10.00"), total=Decimal("150.00"))
    issues = v._check_total_mismatch(snapshot, _settings())
    assert len(issues) == 1
    assert issues[0].rule_code == "TOTAL_MISMATCH"
    assert issues[0].severity == "ERROR"


def test_total_mismatch_tax_missing_downgrades_to_warning():
    snapshot = _invoice(subtotal=Decimal("100.00"), tax=None, total=Decimal("150.00"))
    issues = v._check_total_mismatch(snapshot, _settings())
    assert len(issues) == 1
    assert issues[0].severity == "WARNING"
    assert "tax may be missing" in issues[0].message


def test_total_mismatch_tax_missing_but_totals_equal_is_fine():
    snapshot = _invoice(subtotal=Decimal("100.00"), tax=None, total=Decimal("100.00"))
    assert v._check_total_mismatch(snapshot, _settings()) == []


# --- TAX_RATE_ANOMALY ----------------------------------------------------------


def test_tax_rate_anomaly_above_max():
    snapshot = _invoice(subtotal=Decimal("100.00"), tax=Decimal("50.00"))
    issues = v._check_tax_rate_anomaly(snapshot, _settings())
    assert len(issues) == 1


def test_tax_rate_within_range_is_fine():
    snapshot = _invoice(subtotal=Decimal("100.00"), tax=Decimal("10.00"))
    assert v._check_tax_rate_anomaly(snapshot, _settings()) == []


def test_tax_rate_anomaly_skips_zero_subtotal():
    snapshot = _invoice(subtotal=Decimal("0"), tax=Decimal("10.00"))
    assert v._check_tax_rate_anomaly(snapshot, _settings()) == []


# --- CURRENCY_UNKNOWN ----------------------------------------------------------


def test_currency_unknown_when_none():
    snapshot = _invoice(currency=None)
    issues = v._check_currency_unknown(snapshot)
    assert len(issues) == 1


def test_currency_unknown_when_not_iso_4217():
    snapshot = _invoice(currency="XYZ")
    assert len(v._check_currency_unknown(snapshot)) == 1


def test_currency_unknown_when_inferred():
    snapshot = _invoice(currency="USD", field_metadata={"currency": {"inferred": True}})
    assert len(v._check_currency_unknown(snapshot)) == 1


def test_currency_known_and_not_inferred_is_fine():
    snapshot = _invoice(currency="USD", field_metadata={"currency": {"inferred": False}})
    assert v._check_currency_unknown(snapshot) == []


# --- field_metadata-derived warnings: UNGROUNDED_VALUE / LOW_CONFIDENCE / FIELD_CONFLICT


def test_ungrounded_value_from_rejected_status():
    snapshot = _invoice(
        field_metadata={"customer_name": {"status": "rejected_ungrounded", "proposed": "Fake Co"}}
    )
    issues = v._check_field_metadata_warnings(snapshot, _settings())
    assert any(i.rule_code == "UNGROUNDED_VALUE" and i.field_name == "customer_name" for i in issues)


def test_low_confidence_fires_when_value_present_and_confidence_below_threshold():
    snapshot = _invoice(
        total=Decimal("100.00"),
        field_metadata={"total": {"status": "ok", "confidence": 0.5}},
    )
    issues = v._check_field_metadata_warnings(snapshot, _settings())
    assert any(i.rule_code == "LOW_CONFIDENCE" and i.field_name == "total" for i in issues)


def test_low_confidence_does_not_fire_for_absent_field():
    # merge.py sets status="ok" + confidence=0.0 both for genuinely-low
    # confidence AND for "nothing was ever found" -- the invoice's own
    # None value is what tells these apart (verified live: this was a
    # real bug before this check was added).
    snapshot = _invoice(
        currency=None,
        field_metadata={"currency": {"status": "ok", "confidence": 0.0}},
    )
    issues = v._check_field_metadata_warnings(snapshot, _settings())
    assert not any(i.rule_code == "LOW_CONFIDENCE" for i in issues)


def test_field_conflict_from_conflict_values():
    snapshot = _invoice(
        total=Decimal("100.00"),
        field_metadata={"total": {"status": "ok", "confidence": 0.9, "conflict_values": ("100.00", "90.00")}},
    )
    issues = v._check_field_metadata_warnings(snapshot, _settings())
    assert any(i.rule_code == "FIELD_CONFLICT" and i.field_name == "total" for i in issues)


# --- FORMULA_NOT_CALCULATED ----------------------------------------------------


def test_formula_not_calculated_from_field_metadata():
    snapshot = _invoice(field_metadata={"formula_warnings": ["subtotal", "tax"]})
    issues = v._check_formula_not_calculated(snapshot)
    assert {i.field_name for i in issues} == {"subtotal", "tax"}
    assert all(i.severity == "WARNING" for i in issues)


def test_formula_not_calculated_absent_when_no_warnings():
    snapshot = _invoice(field_metadata={})
    assert v._check_formula_not_calculated(snapshot) == []


# --- requires_manual_review (SPEC §8's literal rule) ------------------------


def test_requires_manual_review_false_for_non_required_low_confidence():
    issues = [
        v.IssueDraft(rule_code="LOW_CONFIDENCE", severity="WARNING", message="x", field_name="customer_name")
    ]
    assert v._compute_requires_manual_review(issues) is False


def test_requires_manual_review_true_for_required_field_low_confidence():
    issues = [v.IssueDraft(rule_code="LOW_CONFIDENCE", severity="WARNING", message="x", field_name="total")]
    assert v._compute_requires_manual_review(issues) is True


def test_requires_manual_review_true_for_any_open_error():
    issues = [v.IssueDraft(rule_code="TOTAL_MISMATCH", severity="ERROR", message="x", field_name="total")]
    assert v._compute_requires_manual_review(issues) is True


def test_requires_manual_review_true_for_critical():
    issues = [v.IssueDraft(rule_code="CUSTOM", severity="CRITICAL", message="x")]
    assert v._compute_requires_manual_review(issues) is True


def test_requires_manual_review_false_when_only_info_and_warning_present():
    issues = [
        v.IssueDraft(rule_code="MISSING_OPTIONAL_FIELD", severity="INFO", message="x", field_name="currency"),
        v.IssueDraft(rule_code="CURRENCY_UNKNOWN", severity="WARNING", message="x", field_name="currency"),
    ]
    assert v._compute_requires_manual_review(issues) is False


def test_requires_manual_review_false_for_empty_issues():
    assert v._compute_requires_manual_review([]) is False
