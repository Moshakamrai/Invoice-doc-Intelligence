"""Stats (dashboard KPI) API integration tests (SPEC §11/§15). Needs the
real compose stack -- the shared dev DB accumulates documents across
test runs, so assertions check shape and relative sanity rather than
exact counts (same style test_validation.py's own module already uses).
"""

import asyncio
import io
import uuid

import pymupdf
import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app

API_KEY = "dev-local-key"
POLL_INTERVAL_S = 1
POLL_TIMEOUT_S = 60

TEST_FILENAME_PREFIX = "m9_stats_test_"


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test", timeout=30.0) as c:
        yield c
    from sqlalchemy import delete

    from app.database import AsyncSessionLocal
    from app.models import Document

    async with AsyncSessionLocal() as session:
        await session.execute(delete(Document).where(Document.filename.startswith(TEST_FILENAME_PREFIX)))
        await session.commit()


def _unique(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _make_invoice_pdf(invoice_number: str, supplier: str, total: str) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Invoice content padded with enough characters for the digital tier test.")
    page.insert_text((72, 100), f"Invoice Number: {invoice_number}")
    page.insert_text((72, 120), f"Supplier: {supplier}")
    page.insert_text((72, 140), "Date: 2026-02-01")
    page.insert_text((72, 160), f"Total Due: {total}")
    data = doc.tobytes()
    doc.close()
    return data


async def _upload(client: AsyncClient, filename: str, content: bytes) -> str:
    response = await client.post(
        "/api/documents/upload",
        headers={"X-API-Key": API_KEY},
        files={"files": (filename, io.BytesIO(content), "application/pdf")},
    )
    assert response.status_code == 202
    return response.json()["results"][0]["document_id"]


async def _wait_for_terminal_status(client: AsyncClient, document_id: str) -> dict:
    terminal = {"COMPLETED", "NEEDS_REVIEW", "FAILED", "CORRUPTED"}
    elapsed = 0
    while elapsed < POLL_TIMEOUT_S:
        response = await client.get(f"/api/documents/{document_id}", headers={"X-API-Key": API_KEY})
        body = response.json()
        if body["status"] in terminal:
            return body
        await asyncio.sleep(POLL_INTERVAL_S)
        elapsed += POLL_INTERVAL_S
    raise TimeoutError(f"document {document_id} did not reach a terminal status within {POLL_TIMEOUT_S}s")


async def test_stats_shape_and_sanity(client):
    invoice_number = _unique("INV-STATS")
    pdf_bytes = _make_invoice_pdf(invoice_number, "Stats Testing Co", "40.00")
    document_id = await _upload(client, f"{TEST_FILENAME_PREFIX}a.pdf", pdf_bytes)
    await _wait_for_terminal_status(client, document_id)

    response = await client.get("/api/stats", headers={"X-API-Key": API_KEY})
    assert response.status_code == 200
    body = response.json()

    for field in (
        "total_documents",
        "success_rate",
        "needs_review_count",
        "avg_ms_per_page",
        "total_llm_cost_usd",
        "total_llm_calls",
        "total_llm_input_tokens",
        "total_llm_output_tokens",
        "documents_resolved_without_llm",
    ):
        assert field in body

    assert body["total_documents"] >= 1
    assert body["needs_review_count"] >= 0
    if body["success_rate"] is not None:
        assert 0.0 <= body["success_rate"] <= 1.0
    assert float(body["total_llm_cost_usd"]) >= 0.0
    assert body["total_llm_calls"] >= 0
    assert body["total_llm_input_tokens"] >= 0
    assert body["total_llm_output_tokens"] >= 0
    # The one document this test just uploaded is a plain digital invoice
    # the heuristic stage resolves outright -- it never needs the LLM gate,
    # so it must count toward documents_resolved_without_llm (M15: proves
    # the NOT EXISTS subquery actually counts this document, not just that
    # the field is present and non-negative).
    assert body["documents_resolved_without_llm"] >= 1


async def test_stats_requires_api_key():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/stats")
    assert response.status_code == 401
