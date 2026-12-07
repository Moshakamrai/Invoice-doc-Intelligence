"""Document upload/list/get/delete/pages/stream endpoints (SPEC §11)."""

import uuid
from pathlib import Path

import pymupdf
from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sse_starlette.sse import EventSourceResponse

from app.api.deps import require_api_key
from app.config import Settings, get_settings
from app.database import AsyncSessionLocal, get_async_session
from app.models import Document, DocumentPage, ProcessingAuditLog
from app.schemas import (
    DocumentDetail,
    DocumentListItem,
    DocumentListResponse,
    DocumentPageDetail,
    DocumentUploadResult,
    ReprocessResponse,
    UploadBatchResponse,
)
from app.services.ingest import ingest_document
from app.services.progress import get_snapshot
from app.services.rate_limit import get_limiter
from app.services.sse import document_progress_events
from app.workers.tasks import process_document, reprocess_failed_pages, wipe_derived_data

router = APIRouter(prefix="/api/documents", tags=["documents"], dependencies=[Depends(require_api_key)])

# slowapi's @limiter.limit(...) decorator needs a concrete Limiter at
# import time (it can't go through FastAPI's Depends chain the way the
# rest of this app gets its Settings) -- get_limiter() returns the exact
# same singleton main.py registers as app.state.limiter, confirmed
# necessary by reading slowapi's own source: the decorator checks limits
# against whichever Limiter instance it was called on, not app.state.
_limiter = get_limiter(get_settings())


def _not_found(document_id: uuid.UUID) -> HTTPException:
    return HTTPException(
        status_code=404,
        detail={
            "code": "NOT_FOUND",
            "message": "Document not found",
            "details": {"document_id": str(document_id)},
        },
    )


@router.post("/upload", response_model=UploadBatchResponse, status_code=202)
@_limiter.limit(lambda: get_settings().upload_rate_limit)
async def upload_documents(
    request: Request,
    files: list[UploadFile],
    session: AsyncSession = Depends(get_async_session),
    settings: Settings = Depends(get_settings),
):
    if len(files) > settings.max_files_per_request:
        raise HTTPException(
            status_code=413,
            detail={
                "code": "TOO_MANY_FILES",
                "message": f"A single request may include at most {settings.max_files_per_request} files",
                "details": {"count": len(files)},
            },
        )

    batch_id = uuid.uuid4()
    results: list[DocumentUploadResult] = []
    to_enqueue: list[str] = []
    for upload in files:
        doc = await ingest_document(session, upload, batch_id, settings)
        results.append(
            DocumentUploadResult(
                document_id=doc.id,
                filename=doc.filename,
                status=doc.status,
                duplicate_of=doc.duplicate_of,
                error_reason=doc.error_reason,
            )
        )
        if doc.status == "QUEUED":
            to_enqueue.append(str(doc.id))
    await session.commit()

    # Dispatch only after commit: the worker reads via a separate sync
    # connection and must not see a document_id before Postgres does.
    for document_id in to_enqueue:
        process_document.delay(document_id)

    return UploadBatchResponse(batch_id=batch_id, results=results)


@router.get("", response_model=DocumentListResponse)
async def list_documents(
    status: str | None = None,
    batch_id: uuid.UUID | None = None,
    file_kind: str | None = None,
    limit: int = 50,
    offset: int = 0,
    session: AsyncSession = Depends(get_async_session),
):
    filters = []
    if status:
        filters.append(Document.status == status)
    if batch_id:
        filters.append(Document.batch_id == batch_id)
    if file_kind:
        filters.append(Document.file_kind == file_kind)

    count_stmt = select(func.count()).select_from(Document).where(*filters)
    total = (await session.execute(count_stmt)).scalar_one()

    stmt = (
        select(Document)
        .where(*filters)
        .order_by(Document.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    items = (await session.execute(stmt)).scalars().all()

    return DocumentListResponse(
        items=[DocumentListItem.model_validate(doc) for doc in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/{document_id}", response_model=DocumentDetail)
async def get_document(document_id: uuid.UUID, session: AsyncSession = Depends(get_async_session)):
    doc = await session.get(Document, document_id)
    if doc is None:
        raise _not_found(document_id)
    return DocumentDetail.model_validate(doc)


@router.delete("/{document_id}", status_code=204)
async def delete_document(document_id: uuid.UUID, session: AsyncSession = Depends(get_async_session)):
    doc = await session.get(Document, document_id)
    if doc is None:
        raise _not_found(document_id)

    storage_path = doc.storage_path
    await session.delete(doc)
    await session.flush()

    if storage_path:
        other_refs_stmt = (
            select(func.count()).select_from(Document).where(Document.storage_path == storage_path)
        )
        other_refs = (await session.execute(other_refs_stmt)).scalar_one()
        if other_refs == 0:
            Path(storage_path).unlink(missing_ok=True)

    await session.commit()


@router.post("/{document_id}/reprocess", response_model=ReprocessResponse, status_code=202)
async def reprocess_document(
    document_id: uuid.UUID, full: bool = False, session: AsyncSession = Depends(get_async_session)
):
    """SPEC §13: default re-runs only FAILED pages + downstream stages;
    full=true wipes all derived rows and restarts from scratch, exactly
    as if newly uploaded."""
    document = await session.get(Document, document_id)
    if document is None:
        raise _not_found(document_id)

    if document.status == "PROCESSING":
        raise HTTPException(
            status_code=409,
            detail={
                "code": "ALREADY_PROCESSING",
                "message": "Document is already being processed; wait for it to finish before reprocessing.",
                "details": {"document_id": str(document_id)},
            },
        )

    document.attempt_count += 1
    session.add(
        ProcessingAuditLog(
            document_id=document.id,
            event_type="REPROCESS_REQUESTED",
            actor="API",
            notes=f"mode={'full' if full else 'default'}",
        )
    )

    if full:
        await wipe_derived_data(session, document)
        await session.commit()
        # Commit before dispatch: the worker reads via a separate sync
        # connection and must not see this row before Postgres does
        # (same ordering bug class M4 fixed for the initial upload path).
        process_document.delay(str(document_id))
        return ReprocessResponse(document_id=document_id, mode="full", attempt_count=document.attempt_count)

    failed_count_stmt = select(func.count()).select_from(DocumentPage).where(
        DocumentPage.document_id == document_id, DocumentPage.status == "FAILED"
    )
    failed_count = (await session.execute(failed_count_stmt)).scalar_one()
    await session.commit()

    if failed_count == 0:
        return ReprocessResponse(
            document_id=document_id,
            mode="default",
            attempt_count=document.attempt_count,
            message="No failed pages to reprocess.",
        )

    reprocess_failed_pages.delay(str(document_id))
    return ReprocessResponse(document_id=document_id, mode="default", attempt_count=document.attempt_count)


async def _get_document_or_404(document_id: uuid.UUID, session: AsyncSession) -> Document:
    doc = await session.get(Document, document_id)
    if doc is None:
        raise _not_found(document_id)
    return doc


async def _get_page_or_404(
    document_id: uuid.UUID, page_number: int, session: AsyncSession
) -> DocumentPage:
    stmt = select(DocumentPage).where(
        DocumentPage.document_id == document_id, DocumentPage.page_number == page_number
    )
    page = (await session.execute(stmt)).scalar_one_or_none()
    if page is None:
        raise HTTPException(
            status_code=404,
            detail={
                "code": "NOT_FOUND",
                "message": "Page not found",
                "details": {"document_id": str(document_id), "page_number": page_number},
            },
        )
    return page


@router.get("/{document_id}/pages/{page_number}", response_model=DocumentPageDetail)
async def get_page(
    document_id: uuid.UUID, page_number: int, session: AsyncSession = Depends(get_async_session)
):
    await _get_document_or_404(document_id, session)
    page = await _get_page_or_404(document_id, page_number, session)
    return DocumentPageDetail.model_validate(page)


@router.get("/{document_id}/pages/{page_number}/image")
async def get_page_image(
    document_id: uuid.UUID, page_number: int, session: AsyncSession = Depends(get_async_session)
):
    document = await _get_document_or_404(document_id, session)
    page = await _get_page_or_404(document_id, page_number, session)

    if page.display_image_path and Path(page.display_image_path).exists():
        return FileResponse(page.display_image_path, media_type="image/png")

    # Digital pages have no preprocessed image yet -- render on first
    # request and cache it so subsequent requests are free.
    render_dir = Path(f"/data/renders/{document_id}")
    render_dir.mkdir(parents=True, exist_ok=True)
    render_path = render_dir / f"{page_number}.png"
    if not render_path.exists():
        pdf_doc = pymupdf.open(document.storage_path)
        try:
            pix = pdf_doc[page_number - 1].get_pixmap(dpi=150)
            pix.save(str(render_path))
        finally:
            pdf_doc.close()
    return FileResponse(render_path, media_type="image/png")


@router.get("/{document_id}/stream")
async def stream_document_progress(document_id: uuid.UUID):
    # Deliberately not using the Depends(get_async_session) request-scoped
    # session here: FastAPI keeps a yield-dependency's session open for the
    # full response lifetime, and an SSE response can stay open for minutes.
    # That held a DB transaction (and a pooled connection) open for the
    # entire stream -- verified live (see PROGRESS.md M4 notes: a long-held
    # "idle in transaction" session blocked other queries and looked like a
    # stuck worker). Use a short-lived session that closes immediately
    # after the one lookup, before the long-lived streaming phase begins.
    async with AsyncSessionLocal() as session:
        await _get_document_or_404(document_id, session)

    settings = get_settings()
    redis_client = Redis.from_url(settings.redis_url, decode_responses=True)
    snapshot = get_snapshot(str(document_id))
    return EventSourceResponse(document_progress_events(str(document_id), redis_client, snapshot))
