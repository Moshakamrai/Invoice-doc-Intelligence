"""Celery tasks.

`ping_cpu` / `ping_io` prove the queue round-trip works (M1). SPEC §2's
page-extraction stage lands in M4; segmentation + heuristic field
extraction land in M5; the LLM cascade (Stage B) lands here in M6.
Validation and indexing land in M8-M9.
"""

import math
import os
import uuid
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

import numpy as np
import pymupdf
import structlog
from celery import chord
from PIL import Image
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.config import get_settings
from app.constants import REQUIRED_INVOICE_FIELDS
from app.database import SyncSessionLocal
from app.models import (
    Document,
    DocumentPage,
    ExtractedInvoice,
    InvoiceLineItem,
    LlmCall,
    ProcessingAuditLog,
)
from app.services import progress, segmenter
from app.services.extraction import grounding, heuristic, llm, merge
from app.services.router_ocr import route_page
from app.workers.celery_app import celery_app

logger = structlog.get_logger()

PAGE_FAILURE_RATIO_FOR_OVERALL_FAILURE = 0.5
HEADER_FIELD_NAMES = (
    "invoice_number",
    "invoice_date",
    "supplier_name",
    "customer_name",
    "currency",
    "subtotal",
    "tax",
    "total",
)


@celery_app.task(name="ping_cpu")
def ping_cpu() -> str:
    return "pong_cpu"


@celery_app.task(name="ping_io")
def ping_io() -> str:
    return "pong_io"


def _open_page_source(document: Document):
    """Returns (kind, source) where kind is 'pdf' or 'image' and source is
    the opened PyMuPDF document or PIL image, depending on file_kind."""
    if document.file_kind == "PDF":
        return "pdf", pymupdf.open(document.storage_path)
    return "image", Image.open(document.storage_path)


def _render_pdf_page(
    pdf_doc: pymupdf.Document, page_number: int, dpi: int
) -> tuple[pymupdf.Page, np.ndarray]:
    page = pdf_doc[page_number - 1]
    pix = page.get_pixmap(dpi=dpi)
    image = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
    if pix.n == 4:
        image = image[:, :, :3]
    return page, image


def _load_image_frame(pil_image: Image.Image, page_number: int) -> np.ndarray:
    if getattr(pil_image, "n_frames", 1) > 1:
        pil_image.seek(page_number - 1)
    return np.array(pil_image.convert("RGB"))


def _save_display_image(image: np.ndarray, document_id: str, page_number: int) -> str:
    render_dir = f"/data/renders/{document_id}"
    os.makedirs(render_dir, exist_ok=True)
    path = f"{render_dir}/{page_number}.png"
    Image.fromarray(image).save(path)
    return path


@celery_app.task(
    name="extract_page_batch",
    bind=True,
    autoretry_for=(ConnectionError, OSError),
    retry_backoff=True,
    retry_kwargs={"max_retries": 3},
)
def extract_page_batch(self, document_id: str, start_page: int, end_page: int) -> dict:
    """Processes pages [start_page, end_page] (inclusive, 1-based) of one
    document. Opens the source file once for the whole batch and touches
    only these pages, per SPEC §4 ("open the PDF inside the task, touch
    only those pages") -- keeps memory bounded regardless of document size.
    A single bad page is marked FAILED and does not fail the batch; only
    infrastructure errors (caught by autoretry_for above) propagate.
    """
    settings = get_settings()
    with SyncSessionLocal() as session:
        document = session.get(Document, uuid.UUID(document_id))
        if document is None:
            return {"processed": 0, "failed": 0}

        kind, source = _open_page_source(document)
        processed = 0
        failed = 0
        try:
            for page_number in range(start_page, end_page + 1):
                try:
                    if kind == "pdf":
                        pdf_page, image = _render_pdf_page(source, page_number, settings.ocr_dpi)
                        result = route_page(pdf_page, image, document.file_kind)
                    else:
                        image = _load_image_frame(source, page_number)
                        result = route_page(None, image, document.file_kind)

                    display_image_path = None
                    if result.display_image is not None:
                        display_image_path = _save_display_image(
                            result.display_image, document_id, page_number
                        )

                    _upsert_page(
                        session,
                        document_id=document.id,
                        page_number=page_number,
                        extraction_tier=result.extraction_tier,
                        raw_text=result.raw_text,
                        layout_blocks=result.layout_blocks,
                        ocr_confidence=result.ocr_confidence,
                        deskew_angle=result.deskew_angle,
                        display_image_path=display_image_path,
                        status=result.status,
                        error_reason=result.error_reason,
                    )
                    processed += 1
                    if result.status == "FAILED":
                        failed += 1
                    progress.increment_page(
                        document_id, failed=(result.status == "FAILED"), batch_id=str(document.batch_id)
                    )
                except (ConnectionError, OSError):
                    raise
                except Exception as exc:
                    _upsert_page(
                        session,
                        document_id=document.id,
                        page_number=page_number,
                        extraction_tier=None,
                        raw_text=None,
                        layout_blocks=[],
                        ocr_confidence=None,
                        deskew_angle=None,
                        display_image_path=None,
                        status="FAILED",
                        error_reason=str(exc),
                    )
                    processed += 1
                    failed += 1
                    progress.increment_page(document_id, failed=True, batch_id=str(document.batch_id))
            session.commit()
        finally:
            if kind == "pdf":
                source.close()

        # Derived from the real document_pages rows (an idempotent upsert
        # target), not accumulated per-attempt: if this batch was killed
        # and redelivered, a simple += would double-count pages whose
        # upsert from the dead attempt had already committed.
        total_done = session.scalar(
            select(func.count())
            .select_from(DocumentPage)
            .where(DocumentPage.document_id == document.id, DocumentPage.status.in_(["DONE", "FAILED"]))
        )
        total_failed = session.scalar(
            select(func.count())
            .select_from(DocumentPage)
            .where(DocumentPage.document_id == document.id, DocumentPage.status == "FAILED")
        )
        document.processed_pages = total_done
        document.failed_pages = total_failed
        session.commit()

    return {"processed": processed, "failed": failed}


def _upsert_page(
    session,
    *,
    document_id,
    page_number: int,
    extraction_tier: str | None,
    raw_text: str | None,
    layout_blocks: list,
    ocr_confidence: float | None,
    deskew_angle: float | None,
    display_image_path: str | None,
    status: str,
    error_reason: str | None,
) -> None:
    stmt = pg_insert(DocumentPage).values(
        document_id=document_id,
        page_number=page_number,
        extraction_tier=extraction_tier,
        raw_text=raw_text,
        layout_blocks=layout_blocks,
        ocr_confidence=ocr_confidence,
        deskew_angle=deskew_angle,
        display_image_path=display_image_path,
        status=status,
        error_reason=error_reason,
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=["document_id", "page_number"],
        set_={
            "extraction_tier": stmt.excluded.extraction_tier,
            "raw_text": stmt.excluded.raw_text,
            "layout_blocks": stmt.excluded.layout_blocks,
            "ocr_confidence": stmt.excluded.ocr_confidence,
            "deskew_angle": stmt.excluded.deskew_angle,
            "display_image_path": stmt.excluded.display_image_path,
            "status": stmt.excluded.status,
            "error_reason": stmt.excluded.error_reason,
        },
    )
    session.execute(stmt)


@celery_app.task(name="after_pages")
def after_pages(_batch_results: list[dict], document_id: str) -> None:
    """Chord callback: runs once all page batches for a document finish.
    If page extraction failed badly enough that there's nothing usable to
    segment, stops here with FAILED (matching M4's behavior). Otherwise
    segments the document and dispatches one extract_invoice task per
    segment, with after_fields as the real callback SPEC §2 describes.
    """
    with SyncSessionLocal() as session:
        document = session.get(Document, uuid.UUID(document_id))
        if document is None:
            return

        total = document.total_pages or 1
        failed = document.failed_pages or 0
        failure_ratio = failed / total

        if failure_ratio > PAGE_FAILURE_RATIO_FOR_OVERALL_FAILURE:
            document.status = "FAILED"
            document.pipeline_stage = "DONE"
            session.add(
                ProcessingAuditLog(
                    document_id=document.id,
                    event_type="STAGE_COMPLETED",
                    notes=f"Page extraction failed: {failed}/{total} pages failed (>50%).",
                )
            )
            session.commit()
            progress.finalize(document_id, "FAILED", batch_id=str(document.batch_id))
            return

        document.pipeline_stage = "SEGMENTATION"
        batch_id = str(document.batch_id) if document.batch_id else None
        pages = session.scalars(
            select(DocumentPage)
            .where(DocumentPage.document_id == document.id, DocumentPage.status == "DONE")
            .order_by(DocumentPage.page_number)
        ).all()
        session.commit()

    if not pages:
        # Every page failed but not above the 50% threshold (e.g. a
        # 1-page document whose only page failed) -- nothing to segment.
        _finalize_no_invoices(document_id, batch_id)
        return

    segments = segmenter.segment_document(pages)
    segment_tasks = [
        extract_invoice.s(document_id, s.start_page, s.end_page) for s in segments
    ]

    progress.set_stage(
        document_id, "FIELD_EXTRACTION", message="Extracting invoice fields", batch_id=batch_id
    )
    chord(segment_tasks)(after_fields.s(document_id))


def _finalize_no_invoices(document_id: str, batch_id: str | None) -> None:
    with SyncSessionLocal() as session:
        document = session.get(Document, uuid.UUID(document_id))
        if document is None:
            return
        document.status = "NEEDS_REVIEW"
        document.pipeline_stage = "DONE"
        session.add(
            ProcessingAuditLog(
                document_id=document.id,
                event_type="STAGE_COMPLETED",
                notes="No successfully extracted pages to segment or extract invoices from.",
            )
        )
        session.commit()
    progress.finalize(document_id, "NEEDS_REVIEW", batch_id=batch_id)


def _decimal_or_none(value: str | None) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(value)
    except InvalidOperation:
        return None


def _date_or_none(value: str | None) -> date | None:
    if value is None:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


@celery_app.task(name="extract_invoice")
def extract_invoice(document_id: str, start_page: int, end_page: int) -> dict:
    """Runs the heuristic extractor + grounding for one invoice segment,
    calls the LLM stage only if SPEC §6.3's gate fires, merges, and
    upserts the resulting extracted_invoices row (idempotent on
    document_id+segment_index, matching the page-upsert pattern from
    M4). segment_index is derived from start_page so re-running the same
    segment bounds always targets the same row.

    The LLM call runs synchronously, in-process, still on the cpu queue
    -- extract_invoice can't proceed to merge until it returns either
    way, so a separate dispatched Celery task on io would add a second
    result-backend round trip and idempotency key for no concurrency
    gain. See PROGRESS.md's M6 decisions log.
    """
    settings = get_settings()
    with SyncSessionLocal() as session:
        document = session.get(Document, uuid.UUID(document_id))
        if document is None:
            return {"status": "document_missing"}

        pages = session.scalars(
            select(DocumentPage)
            .where(
                DocumentPage.document_id == document.id,
                DocumentPage.page_number >= start_page,
                DocumentPage.page_number <= end_page,
            )
            .order_by(DocumentPage.page_number)
        ).all()
        if not pages:
            return {"status": "no_pages"}

        heuristic_result = heuristic.extract(pages, document.storage_path)

        heuristic_verified: dict[str, grounding.VerifiedField] = {}
        for field_name in HEADER_FIELD_NAMES:
            field = getattr(heuristic_result.extraction, field_name)
            heuristic_verified[field_name] = grounding.verify_field(field_name, field, pages, settings)

        llm_verified: dict[str, grounding.VerifiedField] | None = None
        llm_outcome: llm.LlmExtractionOutcome | None = None
        if llm.should_call_llm(settings, heuristic_result, heuristic_verified):
            llm_outcome = llm.extract_with_llm(pages, heuristic_result, settings)
            if llm_outcome.extraction is not None:
                llm_verified = {
                    field_name: grounding.verify_field(
                        field_name, getattr(llm_outcome.extraction, field_name), pages, settings
                    )
                    for field_name in HEADER_FIELD_NAMES
                }

        merge_result = merge.merge_fields(heuristic_verified, heuristic_result.field_methods, llm_verified)

        required_present = all(
            merge_result.fields[name].value is not None for name in REQUIRED_INVOICE_FIELDS
        )
        requires_manual_review = (
            merge_result.overall_confidence < settings.review_confidence_threshold
            or not required_present
            or "UNGROUNDED_VALUE" in merge_result.warnings
            or "FIELD_CONFLICT" in merge_result.warnings
        )
        extraction_method = _derive_extraction_method(merge_result)

        segment_index = start_page - 1
        invoice_id = _upsert_invoice(
            session,
            document_id=document.id,
            segment_index=segment_index,
            source_page_start=start_page,
            source_page_end=end_page,
            merge_result=merge_result,
            extraction_method=extraction_method,
            requires_manual_review=requires_manual_review,
        )
        llm_extraction = llm_outcome.extraction if llm_outcome is not None else None
        line_items = (
            llm_extraction.line_items
            if llm_extraction is not None and llm_extraction.line_items
            else heuristic_result.extraction.line_items
        )
        _replace_line_items(session, invoice_id=invoice_id, line_items=line_items)

        if llm_outcome is not None:
            _record_llm_call(
                session, document=document, invoice_id=invoice_id, outcome=llm_outcome, settings=settings
            )

        session.commit()

    return {"status": "ok", "segment_index": segment_index, "requires_manual_review": requires_manual_review}


def _derive_extraction_method(merge_result: merge.MergeResult) -> str:
    methods = {f.method for f in merge_result.fields.values() if f.method is not None}
    if "HYBRID" in methods:
        return "HYBRID"
    if "LLM" in methods:
        return "LLM"
    return "HEURISTIC"


def _record_llm_call(
    session, *, document: Document, invoice_id: uuid.UUID, outcome: "llm.LlmExtractionOutcome", settings
) -> None:
    """Writes one llm_calls row and accumulates the document's running
    token/cost totals. += accumulation is safe here (unlike M4's page
    counter bug) since extract_invoice makes at most one LLM call per
    segment per run -- re-examine once M8 builds reprocess semantics, so
    a future reprocess doesn't silently double-count prior attempts.
    """
    cost_usd = (
        (Decimal(outcome.input_tokens) / Decimal(1_000_000)) * settings.llm_price_input_per_m
        + (Decimal(outcome.output_tokens) / Decimal(1_000_000)) * settings.llm_price_output_per_m
    ).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)

    session.add(
        LlmCall(
            document_id=document.id,
            invoice_id=invoice_id,
            purpose="INVOICE_EXTRACTION",
            provider=settings.llm_provider,
            model=settings.llm_model,
            prompt_version=llm.PROMPT_VERSION,
            input_tokens=outcome.input_tokens,
            output_tokens=outcome.output_tokens,
            latency_ms=outcome.latency_ms,
            cost_usd=cost_usd,
            status=outcome.status,
            error=outcome.error,
        )
    )
    document.llm_input_tokens = (document.llm_input_tokens or 0) + outcome.input_tokens
    document.llm_output_tokens = (document.llm_output_tokens or 0) + outcome.output_tokens
    document.estimated_cost_usd = (document.estimated_cost_usd or Decimal("0")) + cost_usd


def _upsert_invoice(
    session,
    *,
    document_id,
    segment_index: int,
    source_page_start: int,
    source_page_end: int,
    merge_result: merge.MergeResult,
    extraction_method: str,
    requires_manual_review: bool,
) -> uuid.UUID:
    fields = merge_result.fields
    field_metadata = {
        name: {
            "confidence": fields[name].confidence,
            "method": fields[name].method,
            "page": fields[name].page,
            "bbox": list(fields[name].bbox) if fields[name].bbox else None,
            "evidence": fields[name].evidence,
            "status": fields[name].status,
            **({"proposed": fields[name].proposed} if fields[name].proposed else {}),
        }
        for name in HEADER_FIELD_NAMES
        if name in fields
    }

    stmt = pg_insert(ExtractedInvoice).values(
        document_id=document_id,
        segment_index=segment_index,
        source_page_start=source_page_start,
        source_page_end=source_page_end,
        invoice_number=fields["invoice_number"].value,
        invoice_date=_date_or_none(fields["invoice_date"].value),
        supplier_name=fields["supplier_name"].value,
        customer_name=fields["customer_name"].value,
        currency=fields["currency"].value,
        subtotal=_decimal_or_none(fields["subtotal"].value),
        tax=_decimal_or_none(fields["tax"].value),
        total=_decimal_or_none(fields["total"].value),
        extraction_method=extraction_method,
        overall_confidence=Decimal(str(round(merge_result.overall_confidence, 4))),
        field_metadata=field_metadata,
        requires_manual_review=requires_manual_review,
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=["document_id", "segment_index"],
        set_={
            "source_page_start": stmt.excluded.source_page_start,
            "source_page_end": stmt.excluded.source_page_end,
            "invoice_number": stmt.excluded.invoice_number,
            "invoice_date": stmt.excluded.invoice_date,
            "supplier_name": stmt.excluded.supplier_name,
            "customer_name": stmt.excluded.customer_name,
            "currency": stmt.excluded.currency,
            "subtotal": stmt.excluded.subtotal,
            "tax": stmt.excluded.tax,
            "total": stmt.excluded.total,
            "extraction_method": stmt.excluded.extraction_method,
            "overall_confidence": stmt.excluded.overall_confidence,
            "field_metadata": stmt.excluded.field_metadata,
            "requires_manual_review": stmt.excluded.requires_manual_review,
        },
    ).returning(ExtractedInvoice.id)
    return session.execute(stmt).scalar_one()


def _replace_line_items(session, *, invoice_id: uuid.UUID, line_items: list) -> None:
    """Delete-and-reinsert by invoice_id: line items have no independent
    identity across reprocessing (no natural key of their own beyond
    their position), so this is simpler and just as safe as a per-row
    upsert for this table."""
    session.query(InvoiceLineItem).filter(InvoiceLineItem.invoice_id == invoice_id).delete()
    for i, item in enumerate(line_items):
        session.add(
            InvoiceLineItem(
                invoice_id=invoice_id,
                line_order=i,
                description=item.description,
                quantity=_decimal_or_none(item.quantity),
                unit_price=_decimal_or_none(item.unit_price),
                line_total=_decimal_or_none(item.line_total),
                source_page=item.page,
                confidence=None,
                bbox={"page": item.page} if item.page else None,
            )
        )


@celery_app.task(name="after_fields")
def after_fields(_segment_results: list[dict], document_id: str) -> None:
    """Chord callback after the extract_invoice fan-out. M5 has no
    validator yet (M8), so the final status combines the existing
    page-failure-ratio logic with whether any invoice needs review --
    an honest, documented interim rule (PROGRESS.md "Known limitations")."""
    with SyncSessionLocal() as session:
        document = session.get(Document, uuid.UUID(document_id))
        if document is None:
            return

        total = document.total_pages or 1
        failed = document.failed_pages or 0
        failure_ratio = failed / total

        any_needs_review = (
            session.scalar(
                select(func.count())
                .select_from(ExtractedInvoice)
                .where(ExtractedInvoice.document_id == document.id, ExtractedInvoice.requires_manual_review)
            )
            > 0
        )

        if failure_ratio > PAGE_FAILURE_RATIO_FOR_OVERALL_FAILURE:
            final_status = "FAILED"
        elif failed > 0 or any_needs_review:
            final_status = "NEEDS_REVIEW"
        else:
            final_status = "COMPLETED"

        document.status = final_status
        document.pipeline_stage = "DONE"
        session.add(
            ProcessingAuditLog(
                document_id=document.id,
                event_type="STAGE_COMPLETED",
                notes=(
                    f"Field extraction finished: {failed} pages failed, "
                    f"any_needs_review={any_needs_review}. Validation lands in M8."
                ),
            )
        )
        session.commit()

        progress.finalize(document_id, final_status, batch_id=str(document.batch_id))


@celery_app.task(name="process_document")
def process_document(document_id: str) -> None:
    """Pipeline entry point (SPEC §2). PDF/IMAGE documents fan out across
    page batches; spreadsheets get an honestly-scoped stub until M7 builds
    the real parse_spreadsheet path (there is no "page" concept for them,
    so forcing them through the page-batch logic would be actively wrong,
    not just incomplete).
    """
    settings = get_settings()
    with SyncSessionLocal() as session:
        document = session.get(Document, uuid.UUID(document_id))
        if document is None:
            return
        file_kind = document.file_kind
        total_pages = document.total_pages
        batch_id = str(document.batch_id) if document.batch_id else None

        if file_kind in ("XLSX", "XLS", "CSV"):
            document.status = "PROCESSING"
            document.pipeline_stage = "INGEST"
            session.add(
                ProcessingAuditLog(
                    document_id=document.id,
                    event_type="SPREADSHEET_PIPELINE_NOT_YET_IMPLEMENTED",
                    notes="Spreadsheet parsing lands in M7.",
                )
            )
            session.commit()
            return

        document.status = "PROCESSING"
        document.pipeline_stage = "PAGE_EXTRACTION"
        session.commit()

    progress.init_progress(document_id, total_pages, batch_id=batch_id)

    batch_size = settings.page_batch_size
    num_batches = math.ceil(total_pages / batch_size)
    batch_tasks = [
        extract_page_batch.s(
            document_id,
            (i * batch_size) + 1,
            min((i + 1) * batch_size, total_pages),
        )
        for i in range(num_batches)
    ]

    try:
        chord_result = chord(batch_tasks)(after_pages.s(document_id))
    except Exception:
        logger.exception("chord_dispatch_failed", document_id=document_id, num_batches=num_batches)
        raise
    logger.info(
        "chord_dispatched",
        document_id=document_id,
        num_batches=num_batches,
        chord_id=getattr(chord_result, "id", None),
    )
