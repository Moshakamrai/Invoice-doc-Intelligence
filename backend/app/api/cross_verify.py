"""Cross-document invoice reconciliation endpoints (SPEC §9/§11).

run_cross_verification's core logic is synchronous (SPEC's own "300 vs
300 invoices must finish in under 2s" wording), same pattern validator.py
already established -- opens its own SyncSessionLocal() rather than
taking the request's AsyncSession.
"""

import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_api_key
from app.config import get_settings
from app.database import SyncSessionLocal, get_async_session
from app.models import CrossVerification, Document
from app.schemas import CrossVerifyDetail, CrossVerifyListResponse, CrossVerifyRequest
from app.services import cross_verify

router = APIRouter(prefix="/api/cross-verify", tags=["cross-verify"], dependencies=[Depends(require_api_key)])


def _run_not_found(run_id: uuid.UUID) -> HTTPException:
    return HTTPException(
        status_code=404,
        detail={
            "code": "NOT_FOUND",
            "message": "Cross-verification run not found",
            "details": {"id": str(run_id)},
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


@router.post("", response_model=CrossVerifyDetail)
async def run_cross_verify(
    request: CrossVerifyRequest, session: AsyncSession = Depends(get_async_session)
):
    if request.source_document_id == request.target_document_id:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "SAME_DOCUMENT",
                "message": "source_document_id and target_document_id must differ",
                "details": {"document_id": str(request.source_document_id)},
            },
        )

    source = await session.get(Document, request.source_document_id)
    if source is None:
        raise _document_not_found(request.source_document_id)
    target = await session.get(Document, request.target_document_id)
    if target is None:
        raise _document_not_found(request.target_document_id)

    settings = get_settings()
    date_tolerance_days = request.date_tolerance_days
    if date_tolerance_days is None:
        date_tolerance_days = settings.cross_verify_date_tolerance_days
    total_tolerance = request.total_tolerance
    if total_tolerance is None:
        total_tolerance = settings.cross_verify_total_tolerance

    # cross_verify's core logic is sync (validator.py's own precedent) --
    # a separate SyncSessionLocal() only sees committed data, which is why
    # this only reads already-committed documents/invoices (no write
    # happened earlier in this request to make visible).
    with SyncSessionLocal() as sync_session:
        run = cross_verify.run_cross_verification(
            sync_session,
            source_document_id=request.source_document_id,
            target_document_id=request.target_document_id,
            date_tolerance_days=date_tolerance_days,
            total_tolerance=total_tolerance,
        )
        sync_session.commit()
        return CrossVerifyDetail.model_validate(run)


@router.get("", response_model=CrossVerifyListResponse)
async def list_cross_verify_runs(
    document_id: uuid.UUID | None = None,
    limit: int = 50,
    offset: int = 0,
    session: AsyncSession = Depends(get_async_session),
):
    filters = []
    if document_id is not None:
        filters.append(
            (CrossVerification.source_document_id == document_id)
            | (CrossVerification.target_document_id == document_id)
        )

    count_stmt = select(func.count()).select_from(CrossVerification).where(*filters)
    total = (await session.execute(count_stmt)).scalar_one()

    stmt = (
        select(CrossVerification)
        .where(*filters)
        .order_by(CrossVerification.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    items = (await session.execute(stmt)).scalars().all()
    return CrossVerifyListResponse(
        items=[CrossVerifyDetail.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/{run_id}", response_model=CrossVerifyDetail)
async def get_cross_verify_run(run_id: uuid.UUID, session: AsyncSession = Depends(get_async_session)):
    run = await session.get(CrossVerification, run_id)
    if run is None:
        raise _run_not_found(run_id)
    return CrossVerifyDetail.model_validate(run)
