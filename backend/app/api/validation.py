"""Validation issue endpoints (SPEC §8/§11): list + resolve."""

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_api_key
from app.constants import ISSUE_SEVERITIES, VALIDATION_RULE_CODES
from app.database import get_async_session
from app.models import ProcessingAuditLog, ValidationIssue
from app.schemas import ResolveIssueRequest, ValidationIssueListResponse, ValidationIssueOut

router = APIRouter(prefix="/api/validation", tags=["validation"], dependencies=[Depends(require_api_key)])


def _issue_not_found(issue_id: uuid.UUID) -> HTTPException:
    return HTTPException(
        status_code=404,
        detail={
            "code": "NOT_FOUND",
            "message": "Validation issue not found",
            "details": {"issue_id": str(issue_id)},
        },
    )


@router.get("/issues", response_model=ValidationIssueListResponse)
async def list_validation_issues(
    document_id: uuid.UUID | None = None,
    invoice_id: uuid.UUID | None = None,
    severity: str | None = None,
    rule_code: str | None = None,
    is_resolved: bool | None = None,
    limit: int = 50,
    offset: int = 0,
    session: AsyncSession = Depends(get_async_session),
):
    if severity is not None and severity not in ISSUE_SEVERITIES:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "INVALID_SEVERITY",
                "message": f"severity must be one of {ISSUE_SEVERITIES}",
                "details": {"severity": severity},
            },
        )
    if rule_code is not None and rule_code not in VALIDATION_RULE_CODES:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "INVALID_RULE_CODE",
                "message": f"rule_code must be one of {VALIDATION_RULE_CODES}",
                "details": {"rule_code": rule_code},
            },
        )

    filters = []
    if document_id is not None:
        filters.append(ValidationIssue.document_id == document_id)
    if invoice_id is not None:
        filters.append(ValidationIssue.invoice_id == invoice_id)
    if severity is not None:
        filters.append(ValidationIssue.severity == severity)
    if rule_code is not None:
        filters.append(ValidationIssue.rule_code == rule_code)
    if is_resolved is not None:
        filters.append(ValidationIssue.is_resolved == is_resolved)

    count_stmt = select(func.count()).select_from(ValidationIssue).where(*filters)
    total = (await session.execute(count_stmt)).scalar_one()

    stmt = (
        select(ValidationIssue)
        .where(*filters)
        .order_by(ValidationIssue.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    items = (await session.execute(stmt)).scalars().all()

    return ValidationIssueListResponse(
        items=[ValidationIssueOut.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.patch("/issues/{issue_id}", response_model=ValidationIssueOut)
async def resolve_validation_issue(
    issue_id: uuid.UUID,
    resolution: ResolveIssueRequest,
    session: AsyncSession = Depends(get_async_session),
):
    issue = await session.get(ValidationIssue, issue_id)
    if issue is None:
        raise _issue_not_found(issue_id)

    issue.is_resolved = True
    issue.resolved_by = "API"
    issue.resolved_at = datetime.now(UTC)
    issue.resolution_note = resolution.resolution_note

    session.add(
        ProcessingAuditLog(
            document_id=issue.document_id,
            invoice_id=issue.invoice_id,
            event_type="ISSUE_RESOLVED",
            actor="API",
            notes=resolution.resolution_note,
        )
    )

    await session.commit()
    await session.refresh(issue)
    return ValidationIssueOut.model_validate(issue)
