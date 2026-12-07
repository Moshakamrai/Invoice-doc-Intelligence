"""Validation (SPEC §8): runs after extraction, after every manual
correction, and on demand. Mirrors extraction/merge.py and
extraction/grounding.py's existing shape -- pure functions over plain
snapshot data for the per-invoice rules, with the handful of rules that
genuinely need a cross-row query (duplicates, page-level issues) taking
a session explicitly. `run_validation` is the one impure entry point:
it loads an invoice, runs every rule, replaces that invoice's unresolved
ValidationIssue rows (resolved issues are kept, per SPEC §8), and
recomputes requires_manual_review as the single authoritative writer of
that flag.
"""

import re
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import or_, select

from app.config import Settings, get_settings
from app.constants import (
    BLOCKING_SEVERITIES,
    ISO_4217_CODES,
    REQUIRED_INVOICE_FIELDS,
    RULE_SEVERITIES,
)
from app.models import DocumentPage, ExtractedInvoice, ValidationIssue
from app.services.extraction.labels import HEADER_SIGNAL_LABELS

# "Credit note" detection has no dedicated DB field -- SPEC's INVALID_NUMERIC
# rule needs to know whether negative amounts are expected (a credit note)
# or a real error. Reuses the same CREDIT NOTE/CREDIT MEMO vocabulary
# labels.py already searches for as a page header signal, rather than
# inventing a second word list for the same concept.
_CREDIT_NOTE_WORDS = tuple(w.lower() for w in HEADER_SIGNAL_LABELS if "CREDIT" in w)
_CREDIT_WORD_RE = re.compile(r"credit", re.IGNORECASE)


@dataclass
class LineItemSnapshot:
    id: object
    line_order: int
    description: str | None
    quantity: Decimal | None
    unit_price: Decimal | None
    line_total: Decimal | None


@dataclass
class InvoiceSnapshot:
    id: object
    document_id: object
    segment_index: int
    source_page_start: int
    source_page_end: int
    invoice_number: str | None
    normalized_invoice_number: str | None
    supplier_name: str | None
    normalized_supplier: str | None
    invoice_date: date | None
    customer_name: str | None
    currency: str | None
    subtotal: Decimal | None
    tax: Decimal | None
    total: Decimal | None
    field_metadata: dict
    extraction_method: str | None
    line_items: list[LineItemSnapshot]


@dataclass
class IssueDraft:
    rule_code: str
    severity: str
    message: str
    field_name: str | None = None
    line_item_id: object | None = None
    expected_value: str | None = None
    actual_value: str | None = None


def snapshot_from_invoice(invoice: ExtractedInvoice) -> InvoiceSnapshot:
    return InvoiceSnapshot(
        id=invoice.id,
        document_id=invoice.document_id,
        segment_index=invoice.segment_index,
        source_page_start=invoice.source_page_start,
        source_page_end=invoice.source_page_end,
        invoice_number=invoice.invoice_number,
        normalized_invoice_number=invoice.normalized_invoice_number,
        supplier_name=invoice.supplier_name,
        normalized_supplier=invoice.normalized_supplier,
        invoice_date=invoice.invoice_date,
        customer_name=invoice.customer_name,
        currency=invoice.currency,
        subtotal=invoice.subtotal,
        tax=invoice.tax,
        total=invoice.total,
        field_metadata=invoice.field_metadata or {},
        extraction_method=invoice.extraction_method,
        line_items=[
            LineItemSnapshot(
                id=item.id,
                line_order=item.line_order,
                description=item.description,
                quantity=item.quantity,
                unit_price=item.unit_price,
                line_total=item.line_total,
            )
            for item in invoice.line_items
        ],
    )


def _is_credit_note(snapshot: InvoiceSnapshot) -> bool:
    """Judgment call, not a literal SPEC field (see PROGRESS.md's M8
    decisions log): an invoice is treated as a credit note if its own
    invoice_number or any line item's description mentions "credit"."""
    if snapshot.invoice_number and _CREDIT_WORD_RE.search(snapshot.invoice_number):
        return True
    return any(
        item.description and _CREDIT_WORD_RE.search(item.description) for item in snapshot.line_items
    )


def _quantize_cents(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"))


# --- Per-invoice rules (pure, no DB) -----------------------------------------


def _is_synthetic_line_items_record(snapshot: InvoiceSnapshot) -> bool:
    """A SPREADSHEET-sourced record with no invoice_number is M7's
    LINE_ITEMS_ONLY synthetic parent (e.g. a timesheet sheet's one
    per-sheet record created purely so cross-verification has something
    to anchor its line items to, per SPEC §7's own "so cross-verification
    works on them too" requirement) -- it was never supposed to have an
    invoice_number/invoice_date/supplier_name/total in the first place,
    so MISSING_REQUIRED_FIELD does not apply to it the way it does to a
    real invoice that is genuinely missing data."""
    return snapshot.extraction_method == "SPREADSHEET" and snapshot.invoice_number is None


def _check_missing_required_field(snapshot: InvoiceSnapshot) -> list[IssueDraft]:
    if _is_synthetic_line_items_record(snapshot):
        return []
    issues = []
    for field_name in REQUIRED_INVOICE_FIELDS:
        if getattr(snapshot, field_name) is None:
            issues.append(
                IssueDraft(
                    rule_code="MISSING_REQUIRED_FIELD",
                    severity=RULE_SEVERITIES["MISSING_REQUIRED_FIELD"],
                    field_name=field_name,
                    message=f"Required field '{field_name}' is missing.",
                )
            )
    return issues


_OPTIONAL_FIELDS = ("customer_name", "subtotal", "tax", "currency")


def _check_missing_optional_field(snapshot: InvoiceSnapshot) -> list[IssueDraft]:
    if _is_synthetic_line_items_record(snapshot):
        return []
    issues = []
    for field_name in _OPTIONAL_FIELDS:
        if getattr(snapshot, field_name) is None:
            issues.append(
                IssueDraft(
                    rule_code="MISSING_OPTIONAL_FIELD",
                    severity=RULE_SEVERITIES["MISSING_OPTIONAL_FIELD"],
                    field_name=field_name,
                    message=f"Optional field '{field_name}' is missing.",
                )
            )
    return issues


def _check_invalid_numeric(snapshot: InvoiceSnapshot, settings: Settings) -> list[IssueDraft]:
    issues = []
    is_credit_note = _is_credit_note(snapshot)
    header_amounts = {"subtotal": snapshot.subtotal, "tax": snapshot.tax, "total": snapshot.total}
    for name, value in header_amounts.items():
        if value is None:
            continue
        if not is_credit_note and value < 0:
            issues.append(
                IssueDraft(
                    rule_code="INVALID_NUMERIC",
                    severity=RULE_SEVERITIES["INVALID_NUMERIC"],
                    field_name=name,
                    message=f"'{name}' is negative ({value}) on a non-credit-note invoice.",
                    actual_value=str(value),
                )
            )
        if abs(value) > settings.max_amount:
            issues.append(
                IssueDraft(
                    rule_code="INVALID_NUMERIC",
                    severity=RULE_SEVERITIES["INVALID_NUMERIC"],
                    field_name=name,
                    message=f"'{name}' ({value}) exceeds the maximum plausible amount.",
                    actual_value=str(value),
                )
            )
    for item in snapshot.line_items:
        if item.quantity is not None and item.quantity <= 0:
            issues.append(
                IssueDraft(
                    rule_code="INVALID_NUMERIC",
                    severity=RULE_SEVERITIES["INVALID_NUMERIC"],
                    field_name="quantity",
                    line_item_id=item.id,
                    message=f"Line item quantity ({item.quantity}) must be positive.",
                    actual_value=str(item.quantity),
                )
            )
        if item.line_total is not None and not is_credit_note and item.line_total < 0:
            issues.append(
                IssueDraft(
                    rule_code="INVALID_NUMERIC",
                    severity=RULE_SEVERITIES["INVALID_NUMERIC"],
                    field_name="line_total",
                    line_item_id=item.id,
                    message=f"Line item total ({item.line_total}) is negative on a non-credit-note invoice.",
                    actual_value=str(item.line_total),
                )
            )
        for name, value in (("quantity", item.quantity), ("line_total", item.line_total)):
            if value is not None and abs(value) > settings.max_amount:
                issues.append(
                    IssueDraft(
                        rule_code="INVALID_NUMERIC",
                        severity=RULE_SEVERITIES["INVALID_NUMERIC"],
                        field_name=name,
                        line_item_id=item.id,
                        message=f"Line item '{name}' ({value}) exceeds the maximum plausible amount.",
                        actual_value=str(value),
                    )
                )
    return issues


def _check_invalid_date(snapshot: InvoiceSnapshot, settings: Settings) -> list[IssueDraft]:
    if snapshot.invoice_date is None:
        return []
    max_date = date.today() + timedelta(days=settings.max_future_days)
    if snapshot.invoice_date < settings.min_valid_date or snapshot.invoice_date > max_date:
        return [
            IssueDraft(
                rule_code="INVALID_DATE",
                severity=RULE_SEVERITIES["INVALID_DATE"],
                field_name="invoice_date",
                message=f"invoice_date ({snapshot.invoice_date}) is outside the plausible range.",
                actual_value=str(snapshot.invoice_date),
            )
        ]
    return []


def _check_line_item_math(snapshot: InvoiceSnapshot, settings: Settings) -> list[IssueDraft]:
    issues = []
    for item in snapshot.line_items:
        if item.quantity is None or item.unit_price is None or item.line_total is None:
            continue
        computed = _quantize_cents(item.quantity * item.unit_price)
        actual = _quantize_cents(item.line_total)
        if abs(computed - actual) > settings.line_item_math_tolerance:
            issues.append(
                IssueDraft(
                    rule_code="LINE_ITEM_MATH_MISMATCH",
                    severity=RULE_SEVERITIES["LINE_ITEM_MATH_MISMATCH"],
                    field_name="line_total",
                    line_item_id=item.id,
                    message=f"quantity * unit_price ({computed}) does not match line_total ({actual}).",
                    expected_value=str(computed),
                    actual_value=str(actual),
                )
            )
    return issues


def _check_subtotal_mismatch(snapshot: InvoiceSnapshot, settings: Settings) -> list[IssueDraft]:
    if snapshot.subtotal is None or not snapshot.line_items:
        return []
    totals = [item.line_total for item in snapshot.line_items if item.line_total is not None]
    if not totals:
        return []
    computed = sum(totals)
    tolerance = settings.line_item_math_tolerance * max(1, len(snapshot.line_items))
    if abs(computed - snapshot.subtotal) > tolerance:
        return [
            IssueDraft(
                rule_code="SUBTOTAL_MISMATCH",
                severity=RULE_SEVERITIES["SUBTOTAL_MISMATCH"],
                field_name="subtotal",
                message=f"Sum of line totals ({computed}) does not match subtotal ({snapshot.subtotal}).",
                expected_value=str(computed),
                actual_value=str(snapshot.subtotal),
            )
        ]
    return []


def _check_total_mismatch(snapshot: InvoiceSnapshot, settings: Settings) -> list[IssueDraft]:
    if snapshot.subtotal is None or snapshot.total is None:
        return []
    if snapshot.tax is None:
        if snapshot.subtotal != snapshot.total:
            return [
                IssueDraft(
                    rule_code="TOTAL_MISMATCH",
                    severity="WARNING",
                    field_name="total",
                    message="tax may be missing: subtotal and total differ with no tax recorded.",
                    expected_value=str(snapshot.subtotal),
                    actual_value=str(snapshot.total),
                )
            ]
        return []
    computed = snapshot.subtotal + snapshot.tax
    if abs(computed - snapshot.total) > settings.total_mismatch_tolerance:
        return [
            IssueDraft(
                rule_code="TOTAL_MISMATCH",
                severity=RULE_SEVERITIES["TOTAL_MISMATCH"],
                field_name="total",
                message=f"subtotal + tax ({computed}) does not match total ({snapshot.total}).",
                expected_value=str(computed),
                actual_value=str(snapshot.total),
            )
        ]
    return []


def _check_tax_rate_anomaly(snapshot: InvoiceSnapshot, settings: Settings) -> list[IssueDraft]:
    if snapshot.subtotal is None or snapshot.subtotal == 0 or snapshot.tax is None:
        return []
    rate = snapshot.tax / snapshot.subtotal
    if rate < settings.tax_rate_min or rate > settings.tax_rate_max:
        return [
            IssueDraft(
                rule_code="TAX_RATE_ANOMALY",
                severity=RULE_SEVERITIES["TAX_RATE_ANOMALY"],
                field_name="tax",
                message=f"tax/subtotal rate ({rate:.2%}) is outside the plausible range.",
                actual_value=str(rate),
            )
        ]
    return []


def _check_currency_unknown(snapshot: InvoiceSnapshot) -> list[IssueDraft]:
    if _is_synthetic_line_items_record(snapshot):
        return []
    currency = snapshot.currency
    currency_meta = snapshot.field_metadata.get("currency") or {}
    if currency is None:
        return [
            IssueDraft(
                rule_code="CURRENCY_UNKNOWN",
                severity=RULE_SEVERITIES["CURRENCY_UNKNOWN"],
                field_name="currency",
                message="Currency is not stated.",
            )
        ]
    if currency not in ISO_4217_CODES or currency_meta.get("inferred"):
        return [
            IssueDraft(
                rule_code="CURRENCY_UNKNOWN",
                severity=RULE_SEVERITIES["CURRENCY_UNKNOWN"],
                field_name="currency",
                message=(
                    f"Currency '{currency}' is not a recognized ISO 4217 code or was inferred, not stated."
                ),
                actual_value=currency,
            )
        ]
    return []


def _check_field_metadata_warnings(snapshot: InvoiceSnapshot, settings: Settings) -> list[IssueDraft]:
    """UNGROUNDED_VALUE / LOW_CONFIDENCE / FIELD_CONFLICT -- all three are
    already decided at merge time (extraction/merge.py) and persisted into
    field_metadata; this just re-derives ValidationIssue rows from that
    existing record rather than re-running merge logic."""
    issues = []
    for field_name, meta in snapshot.field_metadata.items():
        if not isinstance(meta, dict):
            continue
        if meta.get("status") == "rejected_ungrounded":
            issues.append(
                IssueDraft(
                    rule_code="UNGROUNDED_VALUE",
                    severity=RULE_SEVERITIES["UNGROUNDED_VALUE"],
                    field_name=field_name,
                    message=f"A proposed value for '{field_name}' was not found in the source text.",
                    actual_value=meta.get("proposed"),
                )
            )
        confidence = meta.get("confidence")
        # merge.py sets status="ok" + confidence=0.0 both when a field is
        # genuinely low-confidence AND when nothing was ever found for it
        # at all ("absent, not a rejection") -- field_metadata alone can't
        # tell those apart, so the invoice's own current field value is
        # the real signal: a None value has nothing to be "low confidence"
        # about (that's MISSING_REQUIRED_FIELD/MISSING_OPTIONAL_FIELD's
        # job, not this rule's).
        has_value = getattr(snapshot, field_name, None) is not None
        is_low_confidence = (
            has_value
            and confidence is not None
            and meta.get("status") == "ok"
            and confidence < settings.review_confidence_threshold
        )
        if is_low_confidence:
            issues.append(
                IssueDraft(
                    rule_code="LOW_CONFIDENCE",
                    severity=RULE_SEVERITIES["LOW_CONFIDENCE"],
                    field_name=field_name,
                    message=f"'{field_name}' confidence ({confidence:.2f}) is below the review threshold.",
                    actual_value=str(confidence),
                )
            )
        if meta.get("conflict_values"):
            issues.append(
                IssueDraft(
                    rule_code="FIELD_CONFLICT",
                    severity=RULE_SEVERITIES["FIELD_CONFLICT"],
                    field_name=field_name,
                    message=f"Extraction stages disagreed on '{field_name}', both grounded.",
                    actual_value=str(meta.get("conflict_values")),
                )
            )
    return issues


_FORMULA_FIELD_LABELS = {
    "subtotal": "Field",
    "tax": "Field",
    "total": "Field",
    "description": "Line item field",
    "quantity": "Line item field",
    "unit_price": "Line item field",
    "line_total": "Line item field",
}


def _check_formula_not_calculated(snapshot: InvoiceSnapshot) -> list[IssueDraft]:
    """SPEC §7's row-handling warning, now owned by the validator (moved
    out of extract_spreadsheet_invoice's own hand-written loop) so there is
    exactly one place that writes ValidationIssue rows for an invoice."""
    formula_fields = snapshot.field_metadata.get("formula_warnings") or []
    issues = []
    for field_name in formula_fields:
        label = _FORMULA_FIELD_LABELS.get(field_name, "Field")
        issues.append(
            IssueDraft(
                rule_code="FORMULA_NOT_CALCULATED",
                severity=RULE_SEVERITIES["FORMULA_NOT_CALCULATED"],
                field_name=field_name,
                message=(
                    f"{label} '{field_name}' comes from a formula cell with no cached value "
                    "(the workbook was saved without Excel recalculating it)."
                ),
            )
        )
    return issues


def evaluate_invoice(snapshot: InvoiceSnapshot, settings: Settings) -> list[IssueDraft]:
    """Every per-invoice rule that needs only this invoice's own data --
    no cross-document query, no document_pages read."""
    issues: list[IssueDraft] = []
    issues += _check_missing_required_field(snapshot)
    issues += _check_missing_optional_field(snapshot)
    issues += _check_invalid_numeric(snapshot, settings)
    issues += _check_invalid_date(snapshot, settings)
    issues += _check_line_item_math(snapshot, settings)
    issues += _check_subtotal_mismatch(snapshot, settings)
    issues += _check_total_mismatch(snapshot, settings)
    issues += _check_tax_rate_anomaly(snapshot, settings)
    issues += _check_currency_unknown(snapshot)
    issues += _check_field_metadata_warnings(snapshot, settings)
    issues += _check_formula_not_calculated(snapshot)
    return issues


# --- Cross-row rules (need a session) ----------------------------------------


def evaluate_duplicates(snapshot: InvoiceSnapshot, session, settings: Settings) -> list[IssueDraft]:
    """DUPLICATE_INVOICE / POSSIBLE_DUPLICATE: both need to compare this
    invoice against other extracted_invoices rows, including across
    documents (SPEC's literal "any document" scope) -- the only reason
    this function needs a session at all."""
    issues: list[IssueDraft] = []
    if snapshot.normalized_invoice_number and snapshot.normalized_supplier:
        stmt = select(ExtractedInvoice.id).where(
            ExtractedInvoice.normalized_invoice_number == snapshot.normalized_invoice_number,
            ExtractedInvoice.normalized_supplier == snapshot.normalized_supplier,
            ExtractedInvoice.id != snapshot.id,
        )
        duplicate = session.execute(stmt).first()
        if duplicate is not None:
            issues.append(
                IssueDraft(
                    rule_code="DUPLICATE_INVOICE",
                    severity=RULE_SEVERITIES["DUPLICATE_INVOICE"],
                    field_name="invoice_number",
                    message=(
                        f"Invoice number '{snapshot.invoice_number}' for supplier "
                        f"'{snapshot.supplier_name}' already exists in another record."
                    ),
                )
            )

    if snapshot.normalized_supplier and snapshot.total is not None and snapshot.invoice_date is not None:
        date_low = snapshot.invoice_date - timedelta(days=settings.duplicate_date_tolerance_days)
        date_high = snapshot.invoice_date + timedelta(days=settings.duplicate_date_tolerance_days)
        # "different invoice number" -- if this invoice's own number is
        # unknown (None), there is nothing to compare against, so any
        # other matching-supplier/total/date row counts as "different."
        # Otherwise exclude rows sharing this exact normalized number
        # (those belong to DUPLICATE_INVOICE's own check above, not this
        # one).
        if snapshot.normalized_invoice_number is None:
            different_number_clause = True
        else:
            different_number_clause = or_(
                ExtractedInvoice.normalized_invoice_number != snapshot.normalized_invoice_number,
                ExtractedInvoice.normalized_invoice_number.is_(None),
            )
        stmt = select(ExtractedInvoice.id).where(
            ExtractedInvoice.normalized_supplier == snapshot.normalized_supplier,
            ExtractedInvoice.total == snapshot.total,
            ExtractedInvoice.invoice_date.between(date_low, date_high),
            ExtractedInvoice.id != snapshot.id,
            different_number_clause,
        )
        possible = session.execute(stmt).first()
        if possible is not None:
            issues.append(
                IssueDraft(
                    rule_code="POSSIBLE_DUPLICATE",
                    severity=RULE_SEVERITIES["POSSIBLE_DUPLICATE"],
                    message=(
                        f"Another invoice from '{snapshot.supplier_name}' with the same total "
                        f"({snapshot.total}) and date ({snapshot.invoice_date}) but a different "
                        "invoice number exists."
                    ),
                )
            )
    return issues


def evaluate_page_issues(snapshot: InvoiceSnapshot, session) -> list[IssueDraft]:
    """PAGE_EXTRACTION_FAILED / LOW_OCR_QUALITY: document_pages-level
    facts joined onto this invoice's page range, the same containment
    join SPEC §10's search query uses (p.page_number BETWEEN
    source_page_start AND source_page_end)."""
    stmt = select(DocumentPage).where(
        DocumentPage.document_id == snapshot.document_id,
        DocumentPage.page_number.between(snapshot.source_page_start, snapshot.source_page_end),
    )
    pages = session.execute(stmt).scalars().all()

    issues: list[IssueDraft] = []
    for page in pages:
        if page.status == "FAILED":
            issues.append(
                IssueDraft(
                    rule_code="PAGE_EXTRACTION_FAILED",
                    severity=RULE_SEVERITIES["PAGE_EXTRACTION_FAILED"],
                    message=f"Page {page.page_number} failed extraction after retries.",
                    actual_value=str(page.page_number),
                )
            )
        if (
            page.extraction_tier == "OCR"
            and page.ocr_confidence is not None
            and page.ocr_confidence < Decimal("0.6")
        ):
            issues.append(
                IssueDraft(
                    rule_code="LOW_OCR_QUALITY",
                    severity=RULE_SEVERITIES["LOW_OCR_QUALITY"],
                    message=f"Page {page.page_number} OCR confidence ({page.ocr_confidence}) is below 0.6.",
                    actual_value=str(page.ocr_confidence),
                )
            )
    return issues


@dataclass
class ValidationOutcome:
    issues: list[IssueDraft]
    requires_manual_review: bool


def _compute_requires_manual_review(issues: list[IssueDraft]) -> bool:
    """SPEC §8's literal rule: any open ERROR/CRITICAL exists, or
    LOW_CONFIDENCE hits a required field."""
    for issue in issues:
        if issue.severity in BLOCKING_SEVERITIES:
            return True
        if issue.rule_code == "LOW_CONFIDENCE" and issue.field_name in REQUIRED_INVOICE_FIELDS:
            return True
    return False


def run_validation(session, invoice_id) -> ValidationOutcome:
    """The one impure entry point. Loads the invoice + line items, runs
    every rule, replaces this invoice's unresolved ValidationIssue rows
    (resolved issues are kept, per SPEC §8), recomputes and writes
    requires_manual_review, flushes (does not commit -- the caller owns
    the transaction boundary, matching tasks.py's existing per-task
    commit pattern)."""
    settings = get_settings()
    invoice = session.get(ExtractedInvoice, invoice_id)
    if invoice is None:
        return ValidationOutcome(issues=[], requires_manual_review=False)

    snapshot = snapshot_from_invoice(invoice)

    drafts = evaluate_invoice(snapshot, settings)
    drafts += evaluate_duplicates(snapshot, session, settings)
    drafts += evaluate_page_issues(snapshot, session)

    session.query(ValidationIssue).filter(
        ValidationIssue.invoice_id == invoice_id,
        ValidationIssue.is_resolved.is_(False),
    ).delete(synchronize_session=False)

    for draft in drafts:
        session.add(
            ValidationIssue(
                document_id=invoice.document_id,
                invoice_id=invoice_id,
                line_item_id=draft.line_item_id,
                rule_code=draft.rule_code,
                severity=draft.severity,
                field_name=draft.field_name,
                expected_value=draft.expected_value,
                actual_value=draft.actual_value,
                message=draft.message,
            )
        )

    requires_manual_review = _compute_requires_manual_review(drafts)
    invoice.requires_manual_review = requires_manual_review
    session.flush()

    return ValidationOutcome(issues=drafts, requires_manual_review=requires_manual_review)
