"""Cross-verification (SPEC §9): reconciles invoices across two documents
(any mix of PDF/image/spreadsheet). Pure matching/comparison functions
over plain snapshot dataclasses, mirroring validator.py's own shape;
run_cross_verification is the one impure entry point. Synchronous, no
Celery task -- SPEC's own wording ("Synchronous; 300 vs 300 invoices
must finish in under 2s") is explicit that this runs inside the request.
"""

import uuid
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from rapidfuzz import fuzz
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.models import CrossVerification, ExtractedInvoice

FUZZY_KEY_THRESHOLD = 90.0
SUPPLIER_FUZZY_THRESHOLD = 85.0
LINE_ITEM_DESCRIPTION_THRESHOLD = 80.0


@dataclass
class LineItemSnapshot:
    line_order: int
    description: str | None
    quantity: Decimal | None
    unit_price: Decimal | None
    line_total: Decimal | None


@dataclass
class InvoiceSnapshot:
    id: uuid.UUID
    invoice_number: str | None
    normalized_invoice_number: str | None
    supplier_name: str | None
    normalized_supplier: str | None
    invoice_date: date | None
    currency: str | None
    subtotal: Decimal | None
    tax: Decimal | None
    total: Decimal | None
    line_items: list[LineItemSnapshot] = field(default_factory=list)


@dataclass
class MatchedPair:
    source: InvoiceSnapshot
    target: InvoiceSnapshot
    matched_by_fuzzy_key: bool = False


@dataclass
class Discrepancy:
    invoice_number: str | None
    type: str  # VALUE_MISMATCH | MISSING_IN_TARGET | MISSING_IN_SOURCE | MATCHED_BY_FUZZY_KEY
    field: str | None
    line_order: int | None
    source_value: str | None
    target_value: str | None
    diff: str | None
    severity: str

    def to_dict(self) -> dict:
        return {
            "invoice_number": self.invoice_number,
            "type": self.type,
            "field": self.field,
            "line_order": self.line_order,
            "source_value": self.source_value,
            "target_value": self.target_value,
            "diff": self.diff,
            "severity": self.severity,
        }


def _serialize(value) -> str | None:
    if value is None:
        return None
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def _decimal_diff(a: Decimal | None, b: Decimal | None) -> str | None:
    if a is None or b is None:
        return None
    return str(a - b)


def snapshot_from_invoice(invoice: ExtractedInvoice) -> InvoiceSnapshot:
    return InvoiceSnapshot(
        id=invoice.id,
        invoice_number=invoice.invoice_number,
        normalized_invoice_number=invoice.normalized_invoice_number,
        supplier_name=invoice.supplier_name,
        normalized_supplier=invoice.normalized_supplier,
        invoice_date=invoice.invoice_date,
        currency=invoice.currency,
        subtotal=invoice.subtotal,
        tax=invoice.tax,
        total=invoice.total,
        line_items=[
            LineItemSnapshot(
                line_order=item.line_order,
                description=item.description,
                quantity=item.quantity,
                unit_price=item.unit_price,
                line_total=item.line_total,
            )
            for item in invoice.line_items
        ],
    )


def match_invoices(
    source: list[InvoiceSnapshot],
    target: list[InvoiceSnapshot],
    *,
    date_tolerance_days: int,
    total_tolerance: Decimal,
) -> tuple[list[MatchedPair], list[InvoiceSnapshot], list[InvoiceSnapshot]]:
    """SPEC §9 step 2's three ordered passes, each over the WHOLE
    remaining unclaimed set before the next pass starts (a stronger
    match must never be stolen by a weaker one evaluated out of order --
    documented judgment call, see PROGRESS.md's M9 decisions log)."""
    unclaimed_source = list(source)
    unclaimed_target = list(target)
    pairs: list[MatchedPair] = []

    # Pass 2a: exact normalized invoice number match.
    still_unclaimed_source = []
    for s in unclaimed_source:
        match = None
        if s.normalized_invoice_number is not None:
            for t in unclaimed_target:
                if t.normalized_invoice_number == s.normalized_invoice_number:
                    match = t
                    break
        if match is not None:
            pairs.append(MatchedPair(source=s, target=match))
            unclaimed_target.remove(match)
        else:
            still_unclaimed_source.append(s)
    unclaimed_source = still_unclaimed_source

    # Pass 2b: fuzzy match on normalized invoice number, ratio >= 90.
    still_unclaimed_source = []
    for s in unclaimed_source:
        best_match = None
        best_score = 0.0
        if s.normalized_invoice_number is not None:
            for t in unclaimed_target:
                if t.normalized_invoice_number is None:
                    continue
                score = fuzz.ratio(s.normalized_invoice_number, t.normalized_invoice_number)
                if score >= FUZZY_KEY_THRESHOLD and score > best_score:
                    best_match, best_score = t, score
        if best_match is not None:
            pairs.append(MatchedPair(source=s, target=best_match, matched_by_fuzzy_key=True))
            unclaimed_target.remove(best_match)
        else:
            still_unclaimed_source.append(s)
    unclaimed_source = still_unclaimed_source

    # Pass 2c: fallback -- supplier fuzzy >= 85, date within tolerance, total within tolerance.
    still_unclaimed_source = []
    for s in unclaimed_source:
        best_match = None
        best_score = 0.0
        if s.supplier_name and s.invoice_date is not None and s.total is not None:
            for t in unclaimed_target:
                if not t.supplier_name or t.invoice_date is None or t.total is None:
                    continue
                supplier_score = fuzz.ratio(s.supplier_name, t.supplier_name)
                date_ok = abs((s.invoice_date - t.invoice_date).days) <= date_tolerance_days
                total_ok = abs(s.total - t.total) <= total_tolerance
                is_better_match = (
                    supplier_score >= SUPPLIER_FUZZY_THRESHOLD
                    and date_ok
                    and total_ok
                    and supplier_score > best_score
                )
                if is_better_match:
                    best_match, best_score = t, supplier_score
        if best_match is not None:
            pairs.append(MatchedPair(source=s, target=best_match))
            unclaimed_target.remove(best_match)
        else:
            still_unclaimed_source.append(s)
    unclaimed_source = still_unclaimed_source

    return pairs, unclaimed_source, unclaimed_target


def pair_line_items(
    source_items: list[LineItemSnapshot], target_items: list[LineItemSnapshot]
) -> tuple[list[tuple[LineItemSnapshot, LineItemSnapshot]], list[LineItemSnapshot], list[LineItemSnapshot]]:
    """Greedy best-first pairing by description token_set_ratio >= 80
    (SPEC §9 step 3). All candidate pairs are scored, sorted by score
    descending, then claimed greedily -- the highest-scoring pair wins
    an ambiguous description, not whichever pair happened to be
    compared first."""
    candidates = []
    for s in source_items:
        for t in target_items:
            if not s.description or not t.description:
                continue
            score = fuzz.token_set_ratio(s.description, t.description)
            if score >= LINE_ITEM_DESCRIPTION_THRESHOLD:
                candidates.append((score, s, t))
    candidates.sort(key=lambda c: c[0], reverse=True)

    claimed_source: set[int] = set()
    claimed_target: set[int] = set()
    pairs: list[tuple[LineItemSnapshot, LineItemSnapshot]] = []
    for _score, s, t in candidates:
        if id(s) in claimed_source or id(t) in claimed_target:
            continue
        pairs.append((s, t))
        claimed_source.add(id(s))
        claimed_target.add(id(t))

    unpaired_source = [s for s in source_items if id(s) not in claimed_source]
    unpaired_target = [t for t in target_items if id(t) not in claimed_target]
    return pairs, unpaired_source, unpaired_target


_HEADER_COMPARE_FIELDS = ("currency", "subtotal", "tax", "total")


def compare_pair(pair: MatchedPair, *, total_tolerance: Decimal) -> list[Discrepancy]:
    """SPEC §9 step 3: supplier (fuzzy), date, currency, subtotal, tax,
    total, and line items."""
    discrepancies: list[Discrepancy] = []
    source, target = pair.source, pair.target
    invoice_number = source.invoice_number or target.invoice_number

    if pair.matched_by_fuzzy_key:
        discrepancies.append(
            Discrepancy(
                invoice_number=invoice_number,
                type="MATCHED_BY_FUZZY_KEY",
                field="invoice_number",
                line_order=None,
                source_value=source.invoice_number,
                target_value=target.invoice_number,
                diff=None,
                severity="INFO",
            )
        )

    supplier_names_differ = (
        source.supplier_name
        and target.supplier_name
        and fuzz.ratio(source.supplier_name, target.supplier_name) < 100.0
    )
    if supplier_names_differ:
        discrepancies.append(
            Discrepancy(
                invoice_number=invoice_number,
                type="VALUE_MISMATCH",
                field="supplier_name",
                line_order=None,
                source_value=source.supplier_name,
                target_value=target.supplier_name,
                diff=None,
                severity="WARNING",
            )
        )

    if source.invoice_date != target.invoice_date:
        discrepancies.append(
            Discrepancy(
                invoice_number=invoice_number,
                type="VALUE_MISMATCH",
                field="invoice_date",
                line_order=None,
                source_value=_serialize(source.invoice_date),
                target_value=_serialize(target.invoice_date),
                diff=None,
                severity="WARNING",
            )
        )

    for field_name in _HEADER_COMPARE_FIELDS:
        source_value = getattr(source, field_name)
        target_value = getattr(target, field_name)
        if field_name == "currency":
            mismatched = source_value != target_value
            diff = None
        else:
            mismatched = (
                source_value is not None
                and target_value is not None
                and abs(source_value - target_value) > total_tolerance
            ) or (source_value is None) != (target_value is None)
            diff = _decimal_diff(source_value, target_value)
        if mismatched:
            discrepancies.append(
                Discrepancy(
                    invoice_number=invoice_number,
                    type="VALUE_MISMATCH",
                    field=field_name,
                    line_order=None,
                    source_value=_serialize(source_value),
                    target_value=_serialize(target_value),
                    diff=diff,
                    severity="ERROR",
                )
            )

    line_pairs, unpaired_source, unpaired_target = pair_line_items(source.line_items, target.line_items)
    for s_item, t_item in line_pairs:
        for attr in ("quantity", "unit_price", "line_total"):
            s_val, t_val = getattr(s_item, attr), getattr(t_item, attr)
            if s_val is not None and t_val is not None and abs(s_val - t_val) > total_tolerance:
                discrepancies.append(
                    Discrepancy(
                        invoice_number=invoice_number,
                        type="VALUE_MISMATCH",
                        field=attr,
                        line_order=s_item.line_order,
                        source_value=_serialize(s_val),
                        target_value=_serialize(t_val),
                        diff=_decimal_diff(s_val, t_val),
                        severity="ERROR",
                    )
                )
    for s_item in unpaired_source:
        discrepancies.append(
            Discrepancy(
                invoice_number=invoice_number,
                type="MISSING_IN_TARGET",
                field="line_item",
                line_order=s_item.line_order,
                source_value=s_item.description,
                target_value=None,
                diff=None,
                severity="WARNING",
            )
        )
    for t_item in unpaired_target:
        discrepancies.append(
            Discrepancy(
                invoice_number=invoice_number,
                type="MISSING_IN_SOURCE",
                field="line_item",
                line_order=t_item.line_order,
                source_value=None,
                target_value=t_item.description,
                diff=None,
                severity="WARNING",
            )
        )

    return discrepancies


def determine_match_status(pairs: list[MatchedPair], discrepancies_by_pair: list[list[Discrepancy]]) -> str:
    if not pairs:
        return "NO_MATCH"
    pairs_with_real_discrepancy = [
        discs for discs in discrepancies_by_pair if any(d.type != "MATCHED_BY_FUZZY_KEY" for d in discs)
    ]
    if not pairs_with_real_discrepancy:
        return "MATCHED"
    if len(pairs_with_real_discrepancy) == len(pairs):
        return "MISMATCH"
    return "PARTIAL"


def run_cross_verification(
    session,
    *,
    source_document_id: uuid.UUID,
    target_document_id: uuid.UUID,
    date_tolerance_days: int,
    total_tolerance: Decimal,
) -> CrossVerification:
    """The one impure entry point. Synchronous -- SPEC's own wording."""
    source_invoices = session.scalars(
        select(ExtractedInvoice)
        .where(ExtractedInvoice.document_id == source_document_id)
        .options(selectinload(ExtractedInvoice.line_items))
    ).all()
    target_invoices = session.scalars(
        select(ExtractedInvoice)
        .where(ExtractedInvoice.document_id == target_document_id)
        .options(selectinload(ExtractedInvoice.line_items))
    ).all()

    source_snapshots = [snapshot_from_invoice(inv) for inv in source_invoices]
    target_snapshots = [snapshot_from_invoice(inv) for inv in target_invoices]

    pairs, unmatched_source, unmatched_target = match_invoices(
        source_snapshots,
        target_snapshots,
        date_tolerance_days=date_tolerance_days,
        total_tolerance=total_tolerance,
    )

    all_discrepancies: list[Discrepancy] = []
    discrepancies_by_pair: list[list[Discrepancy]] = []
    for pair in pairs:
        pair_discrepancies = compare_pair(pair, total_tolerance=total_tolerance)
        discrepancies_by_pair.append(pair_discrepancies)
        all_discrepancies.extend(pair_discrepancies)

    for s in unmatched_source:
        all_discrepancies.append(
            Discrepancy(
                invoice_number=s.invoice_number,
                type="MISSING_IN_TARGET",
                field=None,
                line_order=None,
                source_value=s.invoice_number,
                target_value=None,
                diff=None,
                severity="WARNING",
            )
        )
    for t in unmatched_target:
        all_discrepancies.append(
            Discrepancy(
                invoice_number=t.invoice_number,
                type="MISSING_IN_SOURCE",
                field=None,
                line_order=None,
                source_value=None,
                target_value=t.invoice_number,
                diff=None,
                severity="WARNING",
            )
        )

    match_status = determine_match_status(pairs, discrepancies_by_pair)
    real_discrepancies = [d for d in all_discrepancies if d.type != "MATCHED_BY_FUZZY_KEY"]

    run = CrossVerification(
        source_document_id=source_document_id,
        target_document_id=target_document_id,
        match_status=match_status,
        matched_count=len(pairs),
        discrepancy_count=len(real_discrepancies),
        parameters={
            "date_tolerance_days": date_tolerance_days,
            "total_tolerance": str(total_tolerance),
        },
        discrepancy_summary=[d.to_dict() for d in all_discrepancies],
    )
    session.add(run)
    session.flush()
    return run
