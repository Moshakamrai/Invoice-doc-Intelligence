"""Celery tasks.

`ping_cpu` / `ping_io` prove the queue round-trip works (M1). The pipeline
tasks below implement SPEC §2's page-extraction stage (M4); segmentation,
field extraction, validation, and indexing land in M5-M9.
"""

import math
import os
import uuid

import numpy as np
import pymupdf
import structlog
from celery import chord
from PIL import Image
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.config import get_settings
from app.database import SyncSessionLocal
from app.models import Document, DocumentPage, ProcessingAuditLog
from app.services import progress
from app.services.router_ocr import route_page
from app.workers.celery_app import celery_app

logger = structlog.get_logger()

PAGE_FAILURE_RATIO_FOR_OVERALL_FAILURE = 0.5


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
    Segmentation and field extraction land in M5+; M4 stops here with a
    final status computed from page success/failure only."""
    with SyncSessionLocal() as session:
        document = session.get(Document, uuid.UUID(document_id))
        if document is None:
            return

        total = document.total_pages or 1
        failed = document.failed_pages or 0
        failure_ratio = failed / total

        if failure_ratio > PAGE_FAILURE_RATIO_FOR_OVERALL_FAILURE:
            final_status = "FAILED"
        elif failed > 0:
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
                    f"Page extraction finished: {document.processed_pages}/{total} pages, "
                    f"{failed} failed. Segmentation and field extraction land in M5+."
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
