"""Document upload/list/get/delete endpoints (SPEC §11, subset built in M3)."""

import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, UploadFile
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_api_key
from app.config import Settings, get_settings
from app.database import get_async_session
from app.models import Document
from app.schemas import (
    DocumentDetail,
    DocumentListItem,
    DocumentListResponse,
    DocumentUploadResult,
    UploadBatchResponse,
)
from app.services.ingest import ingest_document
from app.workers.tasks import process_document

router = APIRouter(prefix="/api/documents", tags=["documents"], dependencies=[Depends(require_api_key)])


def _enqueue(document_id: str) -> None:
    process_document.delay(document_id)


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
async def upload_documents(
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
    for upload in files:
        doc = await ingest_document(session, upload, batch_id, settings, _enqueue)
        results.append(
            DocumentUploadResult(
                document_id=doc.id,
                filename=doc.filename,
                status=doc.status,
                duplicate_of=doc.duplicate_of,
                error_reason=doc.error_reason,
            )
        )
    await session.commit()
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
