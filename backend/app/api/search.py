"""Hybrid search endpoint (SPEC §10/§11)."""

from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_api_key
from app.config import get_settings
from app.constants import DOCUMENT_STATUSES, FILE_KINDS
from app.database import get_async_session
from app.schemas import SearchResponse, SearchResultOut
from app.services.search_svc import SEARCH_MODES, SearchFilters, run_search

router = APIRouter(prefix="/api", tags=["search"], dependencies=[Depends(require_api_key)])


@router.get("/search", response_model=SearchResponse)
async def search(
    q: str = "",
    mode: str = "hybrid",
    supplier: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    min_total: Decimal | None = None,
    max_total: Decimal | None = None,
    status: str | None = None,
    requires_manual_review: bool | None = None,
    file_kind: str | None = None,
    limit: int = 20,
    offset: int = 0,
    session: AsyncSession = Depends(get_async_session),
):
    if mode not in SEARCH_MODES:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "INVALID_MODE",
                "message": f"mode must be one of {SEARCH_MODES}",
                "details": {"mode": mode},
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
    results = await run_search(
        session, query=q, mode=mode, filters=filters, limit=limit, offset=offset, settings=get_settings()
    )
    return SearchResponse(items=[SearchResultOut(**vars(r)) for r in results])
