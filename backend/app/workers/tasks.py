"""Celery tasks.

`ping_cpu` / `ping_io` prove the queue round-trip works (M1). SPEC §2's
page-extraction stage lands in M4; segmentation + heuristic field
extraction land in M5; the LLM cascade (Stage B) lands here in M6.
Validation and indexing land in M8-M9.
"""

import math
import os
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

import numpy as np
import pymupdf
import structlog
from celery import chord
from PIL import Image
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.config import get_settings
from app.constants import BLOCKING_SEVERITIES
from app.database import SyncSessionLocal
from app.models import (
    Document,
    DocumentPage,
    ExtractedInvoice,
    InvoiceLineItem,
    LlmCall,
    ProcessingAuditLog,
    ValidationIssue,
)
from app.services import embeddings, progress, segmenter, spreadsheet, validator
from app.services.extraction import grounding, heuristic, labels, llm, merge
from app.services.extraction import parsing as extraction_parsing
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
    """Parses an as-printed amount string ("4,817.87") into a Decimal.
    Must go through parse_amount, not a bare Decimal(value) -- the
    thousands-separator comma raises InvalidOperation, which the old
    bare-Decimal version's except silently swallowed, nulling every
    extracted amount >= 1000 at the final DB-persist step even after
    grounding had already verified it correctly (found live while
    verifying the M14 demo seed's clean_invoice_medsupply.pdf: its total
    showed status="ok" with the right evidence in field_metadata, yet
    persisted as NULL in extracted_invoices.total)."""
    if value is None:
        return None
    parsed, _ = extraction_parsing.parse_amount(value)
    return parsed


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

        heuristic_result = heuristic.extract(
            pages,
            document.storage_path,
            date_order=settings.date_order,
            dollar_sign_currency=settings.dollar_sign_currency,
        )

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
            # Placeholder -- validator.run_validation below is the single
            # authoritative writer of this flag (SPEC §8's literal rule),
            # replacing M5/M6's interim partial computation.
            requires_manual_review=False,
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

        outcome = validator.run_validation(session, invoice_id)
        session.commit()

    return {
        "status": "ok",
        "segment_index": segment_index,
        "requires_manual_review": outcome.requires_manual_review,
    }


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
        normalized_supplier=labels.normalize_supplier_name(fields["supplier_name"].value),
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
            "normalized_supplier": stmt.excluded.normalized_supplier,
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


def _document_has_open_blocking_issue(session, document_id) -> bool:
    """Any open (unresolved) ERROR/CRITICAL ValidationIssue for this
    document. Not perfectly redundant with any_needs_review: e.g.
    PAGE_EXTRACTION_FAILED is a document/page-level issue not necessarily
    tied to the one invoice whose requires_manual_review flag gets
    checked, so both checks matter (see PROGRESS.md's M8 decisions log)."""
    return (
        session.scalar(
            select(func.count())
            .select_from(ValidationIssue)
            .where(
                ValidationIssue.document_id == document_id,
                ValidationIssue.severity.in_(BLOCKING_SEVERITIES),
                ValidationIssue.is_resolved.is_(False),
            )
        )
        > 0
    )


def _finalize_document_status(
    session, document: Document, *, failure_ratio: float, any_needs_review: bool
) -> str:
    """Shared final-status decision for after_fields / after_spreadsheet_fields
    / after_reprocess_fields -- one place deciding COMPLETED vs
    NEEDS_REVIEW vs FAILED instead of three copies drifting apart."""
    has_open_issue = _document_has_open_blocking_issue(session, document.id)
    if failure_ratio > PAGE_FAILURE_RATIO_FOR_OVERALL_FAILURE:
        return "FAILED"
    if any_needs_review or has_open_issue:
        return "NEEDS_REVIEW"
    return "COMPLETED"


def _run_indexing_stage(session, document: Document, settings) -> None:
    """SPEC §2's pipeline_stage sequence names VALIDATION then INDEXING
    between FIELD_EXTRACTION and DONE. Real per-invoice validation
    already ran earlier (inside each extract_invoice call, via
    validator.run_validation) -- the VALIDATION stamp here is a brief,
    honest transition marker so a dashboard watching pipeline_stage
    doesn't see that stage silently skipped, not a new processing phase.

    Called as a plain function (not .delay()'d) from after_fields/
    after_spreadsheet_fields/after_reprocess_fields, mirroring M6's own
    precedent for the in-process LLM call: the caller can't proceed to
    finalize until this returns either way, so a second dispatched task
    would add a queue hop for zero concurrency benefit. Verified live
    that embedding a 100-page document takes ~1.3s wall time -- fast
    enough not to threaten "it runs."
    """
    document.pipeline_stage = "VALIDATION"
    session.commit()

    document.pipeline_stage = "INDEXING"
    session.commit()
    progress.set_stage(
        document_id=str(document.id),
        stage="INDEXING",
        message="Generating embeddings",
        batch_id=str(document.batch_id) if document.batch_id else None,
    )

    result = embeddings.index_document(session, document.id, settings)
    session.add(
        ProcessingAuditLog(
            document_id=document.id,
            event_type="INDEXING_COMPLETED",
            notes=(
                f"Embedded {result['pages_embedded']} pages "
                f"({result['pages_skipped']} skipped, empty text)."
            ),
        )
    )
    if settings.embedding_provider == "openai" and result["input_tokens"] > 0:
        cost_usd = embeddings.embedding_cost_usd(result["input_tokens"], settings)
        session.add(
            LlmCall(
                document_id=document.id,
                purpose="EMBEDDING",
                provider="openai",
                model=settings.embedding_model_openai,
                input_tokens=result["input_tokens"],
                output_tokens=0,
                latency_ms=result["latency_ms"],
                cost_usd=cost_usd,
                status="OK",
            )
        )
        document.estimated_cost_usd = (document.estimated_cost_usd or Decimal("0")) + cost_usd
    session.commit()


@celery_app.task(name="after_fields")
def after_fields(_segment_results: list[dict], document_id: str) -> None:
    """Chord callback after the extract_invoice fan-out. Final status
    combines the page-failure-ratio with whether any invoice needs review
    or has an open ERROR/CRITICAL validation issue (SPEC §8)."""
    settings = get_settings()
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

        _run_indexing_stage(session, document, settings)

        final_status = _finalize_document_status(
            session, document, failure_ratio=failure_ratio, any_needs_review=any_needs_review
        )

        document.status = final_status
        document.pipeline_stage = "DONE"
        session.add(
            ProcessingAuditLog(
                document_id=document.id,
                event_type="STAGE_COMPLETED",
                notes=(
                    f"Field extraction finished: {failed} pages failed, any_needs_review={any_needs_review}."
                ),
            )
        )
        session.commit()

        progress.finalize(document_id, final_status, batch_id=str(document.batch_id))


@celery_app.task(name="process_document")
def process_document(document_id: str) -> None:
    """Pipeline entry point (SPEC §2). PDF/IMAGE documents fan out across
    page batches; spreadsheets have no "page" concept so they get their
    own parse_spreadsheet entry point instead of being forced through the
    page-batch logic.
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
            session.commit()
            parse_spreadsheet.delay(document_id)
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


async def wipe_derived_data(session, document: Document) -> None:
    """full=true reprocess: deletes every row this document's own
    pipeline produced (document_pages, extracted_invoices -- cascading
    to invoice_line_items/validation_issues via the DB's own ON DELETE
    CASCADE FKs, no manual child-table deletes needed, mirroring
    DELETE /documents/{id}'s existing reliance on cascade), resets
    counters, and leaves the row ready for process_document to treat
    exactly like a fresh upload. Does not touch total_pages/file_kind/
    storage_path -- the underlying file never changed.

    async because its only caller (POST /documents/{id}/reprocess) runs
    on the async API session -- not a Celery task, which would use a sync
    SyncSessionLocal session instead. Found live: the first version called
    session.execute(...) without awaiting it against an AsyncSession,
    which silently no-ops (the DELETE never actually runs) instead of
    raising -- caught by an integration test asserting the rows were
    really gone, not by the missing await itself erroring loudly."""
    await session.execute(delete(DocumentPage).where(DocumentPage.document_id == document.id))
    await session.execute(delete(ExtractedInvoice).where(ExtractedInvoice.document_id == document.id))
    document.processed_pages = 0
    document.failed_pages = 0
    document.llm_input_tokens = 0
    document.llm_output_tokens = 0
    document.estimated_cost_usd = Decimal("0")
    document.pipeline_stage = None
    document.extraction_tier = None
    document.status = "QUEUED"
    document.error_reason = None
    document.started_at = None
    document.completed_at = None


def _contiguous_ranges(page_numbers: list[int]) -> list[tuple[int, int]]:
    """extract_page_batch takes a [start, end] range, not an arbitrary
    page list -- groups a sorted list of failed page numbers into the
    fewest contiguous runs so a reprocess dispatches one batch per run,
    not one per page."""
    if not page_numbers:
        return []
    ranges = []
    start = prev = page_numbers[0]
    for page_number in page_numbers[1:]:
        if page_number == prev + 1:
            prev = page_number
            continue
        ranges.append((start, prev))
        start = prev = page_number
    ranges.append((start, prev))
    return ranges


@celery_app.task(name="reprocess_failed_pages")
def reprocess_failed_pages(document_id: str) -> None:
    """Default-mode reprocess (SPEC §13): re-runs only FAILED
    document_pages + downstream stages, not the whole document.
    page-range-aware and segment-aware rather than "re-run
    process_document from scratch but skip DONE pages" -- process_document
    unconditionally rebuilds batch ranges from [1, total_pages], which
    would both re-process already-DONE pages for free (wasteful on a
    1,000-page bundle where 3 pages failed) and risk re-incrementing LLM
    cost counters a second time (M6's own flagged risk, see PROGRESS.md).
    """
    with SyncSessionLocal() as session:
        document = session.get(Document, uuid.UUID(document_id))
        if document is None:
            return

        failed_pages = session.scalars(
            select(DocumentPage.page_number)
            .where(DocumentPage.document_id == document.id, DocumentPage.status == "FAILED")
            .order_by(DocumentPage.page_number)
        ).all()

        if not failed_pages:
            # Nothing to do -- an idempotent no-op, not an error.
            return

        document.status = "PROCESSING"
        session.commit()
        batch_id = str(document.batch_id) if document.batch_id else None

    ranges = _contiguous_ranges(list(failed_pages))
    batch_tasks = [extract_page_batch.s(document_id, start, end) for start, end in ranges]

    progress.set_stage(document_id, "PAGE_EXTRACTION", message="Reprocessing failed pages", batch_id=batch_id)
    chord(batch_tasks)(after_reprocess_pages.s(document_id, [list(r) for r in ranges]))


@celery_app.task(name="after_reprocess_pages")
def after_reprocess_pages(
    _batch_results: list[dict], document_id: str, repaired_ranges: list[list[int]]
) -> None:
    """Chord callback: identifies which existing invoice segments overlap
    the just-repaired page ranges and re-dispatches extract_invoice for
    exactly those segments -- not a full re-segmentation. If a repaired
    page isn't covered by any existing segment at all (e.g. the original
    run bailed out before segmentation ever ran because >50% of pages
    failed), falls back to re-running the full after_pages
    segmentation+extraction chain, a documented limitation of default
    mode rather than silently patching a state that was never segmented."""
    with SyncSessionLocal() as session:
        document = session.get(Document, uuid.UUID(document_id))
        if document is None:
            return
        batch_id = str(document.batch_id) if document.batch_id else None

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

        existing_segments = session.scalars(
            select(ExtractedInvoice).where(ExtractedInvoice.document_id == document.id)
        ).all()

        affected_segments = []
        covered_pages: set[int] = set()
        for start, end in repaired_ranges:
            for seg in existing_segments:
                if seg.source_page_start <= end and seg.source_page_end >= start:
                    affected_segments.append(seg)
                    covered_pages.update(range(seg.source_page_start, seg.source_page_end + 1))
            covered_pages.update(range(start, end + 1))

        any_uncovered = any(
            page not in covered_pages
            for start, end in repaired_ranges
            for page in range(start, end + 1)
        )
        session.commit()

    if any_uncovered or not existing_segments:
        # The original run never finished segmenting this document (e.g.
        # it bailed out on >50% page failure) -- re-run the standard
        # post-page-extraction chain instead of patching a partial state.
        after_pages([], document_id)
        return

    segment_tasks = [
        extract_invoice.s(document_id, seg.source_page_start, seg.source_page_end)
        for seg in {seg.id: seg for seg in affected_segments}.values()
    ]
    if not segment_tasks:
        _finalize_no_invoices(document_id, batch_id)
        return

    progress.set_stage(
        document_id, "FIELD_EXTRACTION", message="Re-extracting affected invoices", batch_id=batch_id
    )
    chord(segment_tasks)(after_reprocess_fields.s(document_id))


@celery_app.task(name="after_reprocess_fields")
def after_reprocess_fields(_segment_results: list[dict], document_id: str) -> None:
    """Chord callback after the reprocess extract_invoice fan-out --
    reuses after_fields's exact final-status decision via the shared
    _finalize_document_status helper."""
    settings = get_settings()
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

        # Repaired pages' text changes, so their embeddings need
        # regenerating too -- re-indexing the whole document is simplest
        # and correct (index_document re-embeds every page, overwriting
        # stale vectors for ones that didn't change with an identical
        # result, which is harmless).
        _run_indexing_stage(session, document, settings)

        final_status = _finalize_document_status(
            session, document, failure_ratio=failure_ratio, any_needs_review=any_needs_review
        )
        document.status = final_status
        document.pipeline_stage = "DONE"
        session.add(
            ProcessingAuditLog(
                document_id=document.id,
                event_type="STAGE_COMPLETED",
                notes=f"Reprocess finished: {failed} pages failed, any_needs_review={any_needs_review}.",
            )
        )
        session.commit()

        progress.finalize(document_id, final_status, batch_id=str(document.batch_id))


def _cell_to_json(value) -> object:
    """Celery/Redis serialize task args as JSON -- a raw cell can be a
    date/datetime/Decimal (from openpyxl/xlrd), none of which are
    JSON-native, so every cell is stringified before crossing the task
    boundary. extract_spreadsheet_invoice re-parses strings back via
    spreadsheet.cell_to_date/cell_to_decimal exactly like it would for an
    original string cell -- no information is lost since ISO-format
    dates and plain decimal strings round-trip exactly."""
    if value is None:
        return None
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


def _upsert_spreadsheet_page(
    session, *, document_id, page_number: int, sheet_name: str, window: "spreadsheet.RowWindow"
) -> None:
    stmt = pg_insert(DocumentPage).values(
        document_id=document_id,
        page_number=page_number,
        sheet_name=sheet_name,
        row_start=window.row_start,
        row_end=window.row_end,
        extraction_tier="SPREADSHEET",
        raw_text=window.raw_text,
        layout_blocks=[],
        status="DONE",
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=["document_id", "page_number"],
        set_={
            "sheet_name": stmt.excluded.sheet_name,
            "row_start": stmt.excluded.row_start,
            "row_end": stmt.excluded.row_end,
            "extraction_tier": stmt.excluded.extraction_tier,
            "raw_text": stmt.excluded.raw_text,
            "status": stmt.excluded.status,
        },
    )
    session.execute(stmt)


@celery_app.task(
    name="parse_spreadsheet",
    bind=True,
    autoretry_for=(ConnectionError, OSError),
    retry_backoff=True,
    retry_kwargs={"max_retries": 3},
)
def parse_spreadsheet(self, document_id: str) -> None:
    """XLSX/XLS/CSV entry point (SPEC §7), mirroring process_document's
    PDF/image shape with the page-batch fan-out replaced by a single
    single-threaded pass (spreadsheet parsing is fast; grouping by
    invoice number inherently requires seeing every row of a sheet
    first, so there's no useful unit to fan out at the parse stage --
    only the per-group extraction stage below fans out).

    page_number (document_pages) and segment_index (extracted_invoices)
    are both synthesized as single global sequential counters assigned
    in this one pre-pass, in a fixed deterministic order (sheets in
    workbook order, windows/groups in row order within a sheet) -- never
    computed inside the parallel per-group task, so a retry always
    recomputes the same indices and the upsert-by-(document_id, index)
    pattern stays idempotent. See PROGRESS.md's M7 decisions #1/#2.
    """
    settings = get_settings()
    with SyncSessionLocal() as session:
        document = session.get(Document, uuid.UUID(document_id))
        if document is None:
            return
        batch_id = str(document.batch_id) if document.batch_id else None

        try:
            parsed = spreadsheet.parse_workbook(document.storage_path, document.file_kind)
        except (ConnectionError, OSError):
            raise
        except Exception as exc:
            document.status = "FAILED"
            document.pipeline_stage = "DONE"
            document.error_reason = str(exc)
            session.add(
                ProcessingAuditLog(
                    document_id=document.id,
                    event_type="STAGE_COMPLETED",
                    notes=f"Spreadsheet parsing failed: {exc}",
                )
            )
            session.commit()
            progress.finalize(document_id, "FAILED", batch_id=batch_id)
            return

        page_number = 0
        segment_index = 0
        work_items: list[dict] = []

        for sheet in parsed.sheets:
            for window in spreadsheet.build_row_windows(sheet):
                page_number += 1
                _upsert_spreadsheet_page(
                    session,
                    document_id=document.id,
                    page_number=page_number,
                    sheet_name=sheet.name,
                    window=window,
                )
            sheet_page_number = page_number  # every window of this sheet collapses to its last page_number

            if sheet.header_row is None:
                continue
            mapping = spreadsheet.map_columns(sheet.header_row)
            role = spreadsheet.classify_sheet(mapping)
            required_mapped = _required_columns_mapped(role, mapping)
            if not required_mapped and settings.llm_provider != "none":
                mapping = _maybe_llm_map_headers(sheet, mapping, settings, session, document.id)
                role = spreadsheet.classify_sheet(mapping)

            if role == "INVOICE_HEADER":
                groups = spreadsheet.group_invoice_rows(sheet.rows, mapping)
            elif role == "LINE_ITEMS_ONLY":
                groups = [spreadsheet.build_line_items_only_group(sheet.rows, mapping)]
            else:
                continue

            for group in groups:
                work_items.append(
                    {
                        "segment_index": segment_index,
                        "sheet_name": sheet.name,
                        "page_number": sheet_page_number,
                        "mapping_columns": mapping.columns,
                        "mapping_header_text": mapping.mapped_header_text,
                        "invoice_number": group.invoice_number,
                        "header_row": [
                            [_cell_to_json(c) for c in row.cells]
                            for row in sheet.rows
                            if row.row_index in group.header_row_indices
                        ],
                        "line_items": [
                            {"row_index": r.row_index, "cells": [_cell_to_json(c) for c in r.cells]}
                            for r in group.line_item_rows
                        ],
                        "formula_warnings": group.formula_warnings,
                        "used_llm_fallback": mapping.used_llm_fallback,
                    }
                )
                segment_index += 1

        document.total_pages = page_number
        document.extraction_tier = "SPREADSHEET"
        document.pipeline_stage = "FIELD_EXTRACTION"
        session.commit()

    progress.set_stage(
        document_id, "FIELD_EXTRACTION", message="Extracting invoice fields", batch_id=batch_id
    )

    if not work_items:
        _finalize_no_invoices(document_id, batch_id)
        return

    group_tasks = [
        extract_spreadsheet_invoice.s(document_id, item) for item in work_items
    ]
    chord(group_tasks)(after_spreadsheet_fields.s(document_id))


def _required_columns_mapped(role: str, mapping: "spreadsheet.ColumnMapping") -> bool:
    if role == "INVOICE_HEADER":
        return mapping.columns["invoice_number"] is not None
    if role == "LINE_ITEMS_ONLY":
        return all(mapping.columns[f] is not None for f in ("quantity", "unit_price", "line_total"))
    return True


def _maybe_llm_map_headers(
    sheet: "spreadsheet.ParsedSheet", mapping: "spreadsheet.ColumnMapping", settings, session, document_id
) -> "spreadsheet.ColumnMapping":
    """SPEC §7's LLM column-mapping fallback: called only when the
    synonym+rapidfuzz mapping left a required column unmapped. Merges
    any newly-resolved columns into the existing mapping rather than
    replacing it outright, so a column the cheap path already mapped
    correctly is never second-guessed by a weaker local model."""
    sample_rows = [[_cell_to_json(c) for c in r.cells] for r in sheet.rows[:3]]
    outcome = llm.map_headers_with_llm(sheet.header_row, sample_rows, settings)

    session.add(
        LlmCall(
            document_id=document_id,
            purpose="HEADER_MAPPING",
            provider=settings.llm_provider,
            model=settings.llm_model,
            prompt_version=llm.HEADER_MAPPING_PROMPT_VERSION,
            input_tokens=outcome.input_tokens,
            output_tokens=outcome.output_tokens,
            latency_ms=outcome.latency_ms,
            status=outcome.status,
            error=outcome.error,
        )
    )

    if outcome.extraction is None:
        return mapping

    merged_columns = dict(mapping.columns)
    merged_header_text = dict(mapping.mapped_header_text)
    for field_name in spreadsheet.TARGET_FIELDS:
        if merged_columns.get(field_name) is not None:
            continue
        header_text = getattr(outcome.extraction, field_name, None)
        if not header_text or header_text not in sheet.header_row:
            continue
        merged_columns[field_name] = sheet.header_row.index(header_text)
        merged_header_text[field_name] = header_text

    return spreadsheet.ColumnMapping(
        columns=merged_columns, mapped_header_text=merged_header_text, used_llm_fallback=True
    )


def _spreadsheet_field_from_cells(header_row: list[list], mapping_columns: dict, field_name: str):
    """header_row here is the group's header-field source row(s) (usually
    exactly one, SPEC's summary-ledger shape) -- the first row that has a
    value in the mapped column wins."""
    col = mapping_columns.get(field_name)
    if col is None:
        return None
    for row in header_row:
        if col < len(row) and row[col] not in (None, ""):
            return row[col]
    return None


@celery_app.task(name="extract_spreadsheet_invoice")
def extract_spreadsheet_invoice(document_id: str, work_item: dict) -> dict:
    """Builds one extracted_invoices row directly from already-mapped
    spreadsheet columns -- no grounding/heuristic search pass, since a
    mapped cell's value already *is* the evidence (SPEC §7 doesn't ask
    for §6.4's grounding pass over spreadsheet cells). overall_confidence
    is 1.0 for a cleanly synonym/rapidfuzz-mapped sheet, lowered to a
    documented constant when the LLM fallback had to resolve a column,
    so an LLM-assisted spreadsheet mapping isn't silently treated as more
    confident than a heuristic PDF extraction for no reason."""
    settings = get_settings()
    mapping_columns = work_item["mapping_columns"]
    date_order = settings.date_order

    with SyncSessionLocal() as session:
        document = session.get(Document, uuid.UUID(document_id))
        if document is None:
            return {"status": "document_missing"}

        header_rows = work_item["header_row"]
        invoice_number = work_item["invoice_number"]
        invoice_date = spreadsheet.cell_to_date(
            _spreadsheet_field_from_cells(header_rows, mapping_columns, "invoice_date"), date_order
        )
        supplier_name = spreadsheet.cell_to_str(
            _spreadsheet_field_from_cells(header_rows, mapping_columns, "supplier_name")
        )
        customer_name = spreadsheet.cell_to_str(
            _spreadsheet_field_from_cells(header_rows, mapping_columns, "customer_name")
        )
        currency = spreadsheet.cell_to_str(
            _spreadsheet_field_from_cells(header_rows, mapping_columns, "currency")
        )
        subtotal = spreadsheet.cell_to_decimal(
            _spreadsheet_field_from_cells(header_rows, mapping_columns, "subtotal")
        )
        tax = spreadsheet.cell_to_decimal(_spreadsheet_field_from_cells(header_rows, mapping_columns, "tax"))
        total = spreadsheet.cell_to_decimal(
            _spreadsheet_field_from_cells(header_rows, mapping_columns, "total")
        )

        overall_confidence = Decimal("0.75") if _used_llm_fallback(work_item) else Decimal("1.0")

        field_metadata = {
            "mapped_columns": work_item["mapping_header_text"],
            "used_llm_fallback": _used_llm_fallback(work_item),
            "formula_warnings": work_item["formula_warnings"],
        }

        stmt = pg_insert(ExtractedInvoice).values(
            document_id=document.id,
            segment_index=work_item["segment_index"],
            source_page_start=work_item["page_number"],
            source_page_end=work_item["page_number"],
            source_sheet=work_item["sheet_name"],
            invoice_number=invoice_number,
            invoice_date=invoice_date,
            supplier_name=supplier_name,
            normalized_supplier=labels.normalize_supplier_name(supplier_name),
            customer_name=customer_name,
            currency=currency,
            subtotal=subtotal,
            tax=tax,
            total=total,
            extraction_method="SPREADSHEET",
            overall_confidence=overall_confidence,
            field_metadata=field_metadata,
            # Placeholder -- validator.run_validation below is the single
            # authoritative writer of this flag (SPEC §8's literal rule).
            requires_manual_review=False,
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=["document_id", "segment_index"],
            set_={
                "source_page_start": stmt.excluded.source_page_start,
                "source_page_end": stmt.excluded.source_page_end,
                "source_sheet": stmt.excluded.source_sheet,
                "invoice_number": stmt.excluded.invoice_number,
                "invoice_date": stmt.excluded.invoice_date,
                "supplier_name": stmt.excluded.supplier_name,
                "normalized_supplier": stmt.excluded.normalized_supplier,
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
        invoice_id = session.execute(stmt).scalar_one()

        _replace_spreadsheet_line_items(
            session,
            invoice_id=invoice_id,
            sheet_name=work_item["sheet_name"],
            line_items=work_item["line_items"],
            mapping_columns=mapping_columns,
        )

        outcome = validator.run_validation(session, invoice_id)
        session.commit()

    return {
        "status": "ok",
        "segment_index": work_item["segment_index"],
        "requires_manual_review": outcome.requires_manual_review,
    }


def _used_llm_fallback(work_item: dict) -> bool:
    return bool(work_item.get("used_llm_fallback", False))


def _cell_at(cells: list, col: int | None):
    return cells[col] if col is not None and col < len(cells) else None


def _replace_spreadsheet_line_items(
    session, *, invoice_id: uuid.UUID, sheet_name: str, line_items: list[dict], mapping_columns: dict
) -> None:
    session.query(InvoiceLineItem).filter(InvoiceLineItem.invoice_id == invoice_id).delete()
    desc_col = mapping_columns.get("description")
    qty_col = mapping_columns.get("quantity")
    price_col = mapping_columns.get("unit_price")
    total_col = mapping_columns.get("line_total")

    for i, item in enumerate(line_items):
        cells = item["cells"]
        session.add(
            InvoiceLineItem(
                invoice_id=invoice_id,
                line_order=i,
                description=spreadsheet.cell_to_str(_cell_at(cells, desc_col)),
                quantity=spreadsheet.cell_to_decimal(_cell_at(cells, qty_col)),
                unit_price=spreadsheet.cell_to_decimal(_cell_at(cells, price_col)),
                line_total=spreadsheet.cell_to_decimal(_cell_at(cells, total_col)),
                source_page=None,
                confidence=None,
                bbox={"sheet": sheet_name, "row": item["row_index"], "col": desc_col},
            )
        )


@celery_app.task(name="after_spreadsheet_fields")
def after_spreadsheet_fields(_group_results: list[dict], document_id: str) -> None:
    """Chord callback after the extract_spreadsheet_invoice fan-out.
    Simpler than after_fields: no page-failure-ratio concept for
    spreadsheets, just whether any invoice needs manual review or has an
    open ERROR/CRITICAL validation issue."""
    settings = get_settings()
    with SyncSessionLocal() as session:
        document = session.get(Document, uuid.UUID(document_id))
        if document is None:
            return

        any_needs_review = (
            session.scalar(
                select(func.count())
                .select_from(ExtractedInvoice)
                .where(ExtractedInvoice.document_id == document.id, ExtractedInvoice.requires_manual_review)
            )
            > 0
        )

        _run_indexing_stage(session, document, settings)

        final_status = _finalize_document_status(
            session, document, failure_ratio=0.0, any_needs_review=any_needs_review
        )
        document.status = final_status
        document.pipeline_stage = "DONE"
        session.add(
            ProcessingAuditLog(
                document_id=document.id,
                event_type="STAGE_COMPLETED",
                notes=f"Spreadsheet field extraction finished: any_needs_review={any_needs_review}.",
            )
        )
        session.commit()

        progress.finalize(document_id, final_status, batch_id=str(document.batch_id))


@celery_app.task(name="watchdog_timeout_check")
def watchdog_timeout_check() -> dict:
    """SPEC §13: every 5 minutes (Celery Beat, see celery_app.py), any
    PROCESSING document with no update for watchdog_timeout_minutes (30
    by default) is marked FAILED with a retryable reason. One bulk
    UPDATE, not a per-row Python loop -- a stuck 1,000-document batch
    should be one statement. Relies on schema.sql's trg_documents_updated
    trigger keeping updated_at current at the DB level on every real
    UPDATE to this row (confirmed live: a backdated updated_at set only
    at INSERT time survives until the row is next touched)."""
    settings = get_settings()
    cutoff = datetime.now(UTC) - timedelta(minutes=settings.watchdog_timeout_minutes)

    with SyncSessionLocal() as session:
        stmt = (
            update(Document)
            .where(Document.status == "PROCESSING", Document.updated_at < cutoff)
            .values(status="FAILED", pipeline_stage="DONE", error_reason="Processing timed out")
            .returning(Document.id, Document.batch_id)
        )
        rows = session.execute(stmt).all()
        for document_id, _batch_id in rows:
            session.add(
                ProcessingAuditLog(
                    document_id=document_id,
                    event_type="WATCHDOG_TIMEOUT",
                    notes=(
                        f"No update for {settings.watchdog_timeout_minutes}+ minutes; marked FAILED. "
                        "Retryable via POST /documents/{id}/reprocess."
                    ),
                )
            )
        session.commit()

        for document_id, batch_id in rows:
            progress.finalize(str(document_id), "FAILED", batch_id=str(batch_id) if batch_id else None)

    return {"timed_out": len(rows)}
