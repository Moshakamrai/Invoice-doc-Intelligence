"""Invoice endpoints: list/get (M5), PATCH correction + audit history (M8).

PATCH re-validates synchronously (see validator.run_validation) rather
than dispatching a Celery task -- SPEC §11's own table reads "PATCH ...
audit diff + re-validate" as one synchronous operation, and the
validator's actual work (a handful of indexed point queries against one
invoice) is fast, not the slow OCR/LLM call the project's two-queue
split exists to isolate. Matches M6's own "don't add async complexity
for zero measured benefit" precedent.
"""

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import require_api_key
from app.constants import DOCUMENT_STATUSES, FILE_KINDS
from app.database import AsyncSessionLocal, SyncSessionLocal, get_async_session
from app.models import Document, ExtractedInvoice, ProcessingAuditLog
from app.schemas import (
    AuditLogEntry,
    AuditLogResponse,
    InvoiceCorrection,
    InvoiceDetail,
    InvoiceListResponse,
)
from app.services import validator
from app.services.export import fetch_invoice_export_rows, rows_to_csv, rows_to_json
from app.services.extraction.labels import normalize_supplier_name
from app.services.search_svc import SearchFilters

router = APIRouter(tags=["invoices"], dependencies=[Depends(require_api_key)])

_CORRECTABLE_HEADER_FIELDS = (
    "invoice_number",
    "invoice_date",
    "supplier_name",
    "customer_name",
    "currency",
    "subtotal",
    "tax",
    "total",
)


def _invoice_not_found(invoice_id: uuid.UUID) -> HTTPException:
    return HTTPException(
        status_code=404,
        detail={
            "code": "NOT_FOUND",
            "message": "Invoice not found",
            "details": {"invoice_id": str(invoice_id)},
        },
    )


def _document_not_found(document_id: uuid.UUID) -> HTTPException:
    return HTTPException(
        status_code=404,
        detail={
            "code": "NOT_FOUND",
            "message": "Document not found",
            "details": {"document_id": str(document_id)},
        },
    )


@router.get("/api/documents/{document_id}/invoices", response_model=InvoiceListResponse)
async def list_document_invoices(
    document_id: uuid.UUID, session: AsyncSession = Depends(get_async_session)
):
    document = await session.get(Document, document_id)
    if document is None:
        raise _document_not_found(document_id)

    stmt = (
        select(ExtractedInvoice)
        .where(ExtractedInvoice.document_id == document_id)
        .options(selectinload(ExtractedInvoice.line_items))
        .order_by(ExtractedInvoice.segment_index)
    )
    invoices = (await session.execute(stmt)).scalars().all()
    return InvoiceListResponse(items=[InvoiceDetail.model_validate(inv) for inv in invoices])


@router.get("/api/invoices/export")
async def export_invoices(
    format: str = "csv",
    supplier: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    min_total: Decimal | None = None,
    max_total: Decimal | None = None,
    status: str | None = None,
    requires_manual_review: bool | None = None,
    file_kind: str | None = None,
    session: AsyncSession = Depends(get_async_session),
):
    if format not in ("csv", "json"):
        raise HTTPException(
            status_code=422,
            detail={
                "code": "INVALID_FORMAT",
                "message": "format must be 'csv' or 'json'",
                "details": {"format": format},
            },
        )
    if status is not None and status not in DOCUMENT_STATUSES:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "INVALID_STATUS",
                "message": f"status must be one of {DOCUMENT_STATUSES}",
                "details": {"status": status},
            },
        )
    if file_kind is not None and file_kind not in FILE_KINDS:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "INVALID_FILE_KIND",
                "message": f"file_kind must be one of {FILE_KINDS}",
                "details": {"file_kind": file_kind},
            },
        )

    filters = SearchFilters(
        supplier=supplier,
        date_from=date_from,
        date_to=date_to,
        min_total=min_total,
        max_total=max_total,
        status=status,
        requires_manual_review=requires_manual_review,
        file_kind=file_kind,
    )
    rows = await fetch_invoice_export_rows(session, filters=filters)

    if format == "json":
        return rows_to_json(rows)

    csv_body = rows_to_csv(rows)
    return Response(
        content=csv_body,
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=invoices_export.csv"},
    )


@router.get("/api/invoices/{invoice_id}", response_model=InvoiceDetail)
async def get_invoice(invoice_id: uuid.UUID, session: AsyncSession = Depends(get_async_session)):
    stmt = (
        select(ExtractedInvoice)
        .where(ExtractedInvoice.id == invoice_id)
        .options(selectinload(ExtractedInvoice.line_items))
    )
    invoice = (await session.execute(stmt)).scalar_one_or_none()
    if invoice is None:
        raise _invoice_not_found(invoice_id)
    return InvoiceDetail.model_validate(invoice)


def _manual_field_metadata_entry() -> dict:
    """SPEC §8: 'Manual corrections set that field's method to MANUAL,
    confidence 1.0' -- clears any prior proposed/rejected/conflict state
    entirely, since a manual correction supersedes it."""
    return {
        "confidence": 1.0,
        "method": "MANUAL",
        "page": None,
        "bbox": None,
        "evidence": None,
        "status": "ok",
    }


@router.patch("/api/invoices/{invoice_id}", response_model=InvoiceDetail)
async def correct_invoice(
    invoice_id: uuid.UUID,
    correction: InvoiceCorrection,
    session: AsyncSession = Depends(get_async_session),
):
    stmt = (
        select(ExtractedInvoice)
        .where(ExtractedInvoice.id == invoice_id)
        .options(selectinload(ExtractedInvoice.line_items))
    )
    invoice = (await session.execute(stmt)).scalar_one_or_none()
    if invoice is None:
        raise _invoice_not_found(invoice_id)

    changes = correction.model_dump(exclude_unset=True, exclude={"line_items", "verify"})
    old_values = {name: _serialize_value(getattr(invoice, name)) for name in changes}
    field_metadata = dict(invoice.field_metadata or {})

    for name, value in changes.items():
        setattr(invoice, name, value)
        if name in _CORRECTABLE_HEADER_FIELDS:
            field_metadata[name] = _manual_field_metadata_entry()
    if "supplier_name" in changes:
        invoice.normalized_supplier = normalize_supplier_name(invoice.supplier_name)
    invoice.field_metadata = field_metadata

    line_item_changes: dict[int, dict] = {}
    if correction.line_items:
        line_items_by_order = {item.line_order: item for item in invoice.line_items}
        for item_correction in correction.line_items:
            line_item = line_items_by_order.get(item_correction.line_order)
            if line_item is None:
                continue
            item_changes = item_correction.model_dump(exclude_unset=True, exclude={"line_order"})
            line_item_changes[item_correction.line_order] = {
                name: _serialize_value(getattr(line_item, name)) for name in item_changes
            }
            for name, value in item_changes.items():
                setattr(line_item, name, value)
            line_item.confidence = 1.0

    actor = "API"
    if correction.verify:
        invoice.is_manually_verified = True
        invoice.verified_by = actor
        invoice.verified_at = datetime.now(UTC)

    new_values = {name: _serialize_value(getattr(invoice, name)) for name in changes}
    audit_old_values = (
        {"header": old_values, "line_items": line_item_changes} if line_item_changes else old_values
    )
    session.add(
        ProcessingAuditLog(
            document_id=invoice.document_id,
            invoice_id=invoice.id,
            event_type="FIELD_CORRECTED",
            actor=actor,
            old_values=audit_old_values,
            new_values=new_values,
        )
    )

    await session.flush()
    await session.commit()

    # run_validation needs a sync session (it's shared with the Celery
    # tasks that call it); a separate SyncSessionLocal() session only
    # sees committed data, which is why the commit above happens first --
    # same cross-connection-visibility rule M4 established for
    # process_document.delay() (never dispatch/read before the triggering
    # row's own transaction is visible to the other connection).
    with SyncSessionLocal() as sync_session:
        validator.run_validation(sync_session, invoice_id)
        sync_session.commit()

    async with AsyncSessionLocal() as fresh_session:
        stmt = (
            select(ExtractedInvoice)
            .where(ExtractedInvoice.id == invoice_id)
            .options(selectinload(ExtractedInvoice.line_items))
        )
        refreshed = (await fresh_session.execute(stmt)).scalar_one()
        return InvoiceDetail.model_validate(refreshed)


def _serialize_value(value) -> object:
    if isinstance(value, Decimal):
        return str(value)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


@router.get("/api/invoices/{invoice_id}/audit", response_model=AuditLogResponse)
async def get_invoice_audit(invoice_id: uuid.UUID, session: AsyncSession = Depends(get_async_session)):
    stmt = (
        select(ProcessingAuditLog)
        .where(ProcessingAuditLog.invoice_id == invoice_id)
        .order_by(ProcessingAuditLog.created_at.desc())
    )
    entries = (await session.execute(stmt)).scalars().all()
    return AuditLogResponse(items=[AuditLogEntry.model_validate(entry) for entry in entries])
