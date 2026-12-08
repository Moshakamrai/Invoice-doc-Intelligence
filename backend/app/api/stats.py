"""Dashboard KPI endpoint (SPEC §11/§15)."""

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_api_key
from app.database import get_async_session
from app.schemas import StatsResponse

router = APIRouter(prefix="/api", tags=["stats"], dependencies=[Depends(require_api_key)])


@router.get("/stats", response_model=StatsResponse)
async def get_stats(session: AsyncSession = Depends(get_async_session)):
    result = await session.execute(
        text("""
            SELECT
                COUNT(*) AS total_documents,
                COUNT(*) FILTER (WHERE status NOT IN ('QUEUED', 'PROCESSING')) AS decided_documents,
                COUNT(*) FILTER (WHERE status = 'COMPLETED') AS completed_documents,
                COUNT(*) FILTER (WHERE status = 'NEEDS_REVIEW') AS needs_review_count,
                AVG(processing_time_ms::float / total_pages)
                    FILTER (WHERE processing_time_ms IS NOT NULL AND total_pages > 0) AS avg_ms_per_page,
                COALESCE(SUM(estimated_cost_usd), 0) AS total_llm_cost_usd,
                COUNT(*) FILTER (
                    WHERE NOT EXISTS (
                        SELECT 1 FROM llm_calls WHERE llm_calls.document_id = documents.id
                    )
                ) AS documents_resolved_without_llm
            FROM documents
        """)
    )
    row = result.mappings().one()

    llm_totals = (
        await session.execute(
            text("""
                SELECT
                    COUNT(*) AS total_llm_calls,
                    COALESCE(SUM(input_tokens), 0) AS total_llm_input_tokens,
                    COALESCE(SUM(output_tokens), 0) AS total_llm_output_tokens
                FROM llm_calls
            """)
        )
    ).mappings().one()

    success_rate = None
    if row["decided_documents"] > 0:
        success_rate = row["completed_documents"] / row["decided_documents"]

    return StatsResponse(
        total_documents=row["total_documents"],
        success_rate=success_rate,
        needs_review_count=row["needs_review_count"],
        avg_ms_per_page=row["avg_ms_per_page"],
        total_llm_cost_usd=row["total_llm_cost_usd"],
        total_llm_calls=llm_totals["total_llm_calls"],
        total_llm_input_tokens=llm_totals["total_llm_input_tokens"],
        total_llm_output_tokens=llm_totals["total_llm_output_tokens"],
        documents_resolved_without_llm=row["documents_resolved_without_llm"],
    )
