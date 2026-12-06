"""Invoice read endpoints (M5): list extracted invoices for a document,
and get one invoice's full detail including field_metadata and line
items. Deliberately read-only -- a PATCH/correction endpoint needs M8's
audit-log model, and a cross-document endpoint is M9's job.
"""

import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import require_api_key
from app.database import get_async_session
from app.models import Document, ExtractedInvoice
from app.schemas import InvoiceDetail, InvoiceListResponse

router = APIRouter(tags=["invoices"], dependencies=[Depends(require_api_key)])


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
