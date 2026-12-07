"""Search API integration tests (SPEC §10/§11). Needs the real compose
stack -- uploads real documents through the pipeline (now meaningfully
including embedding generation, Decision D1) and exercises /search in
all three modes plus filters.
"""

import asyncio
import io
import uuid

import pymupdf
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.main import app

API_KEY = "dev-local-key"
POLL_INTERVAL_S = 1
POLL_TIMEOUT_S = 60

TEST_FILENAME_PREFIX = "m9_search_test_"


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


def _make_text_pdf(distinctive_text: str) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), distinctive_text)
    page.insert_text((72, 100), "Padding text so the digital tier has enough characters to extract cleanly.")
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


async def test_keyword_search_finds_distinctive_text(client):
    marker = _unique("Zephyrium")
    pdf_bytes = _make_text_pdf(f"This document mentions {marker} exactly once as a marker.")
    document_id = await _upload(client, f"{TEST_FILENAME_PREFIX}keyword.pdf", pdf_bytes)
    await _wait_for_terminal_status(client, document_id)

    response = await client.get(
        "/api/search", headers={"X-API-Key": API_KEY}, params={"q": marker, "mode": "keyword"}
    )
    assert response.status_code == 200
    items = response.json()["items"]
    assert any(item["document_id"] == document_id for item in items)
    hit = next(item for item in items if item["document_id"] == document_id)
    assert "keyword" in hit["ranks"]


async def test_indexing_populates_embedding_for_completed_document(client):
    """Proves Decision D1: embedding generation actually runs as part of
    the pipeline, not left pending in the background."""
    from app.database import AsyncSessionLocal

    marker = _unique("Quibbleflux")
    pdf_bytes = _make_text_pdf(f"This document mentions {marker} as a unique embedding marker.")
    document_id = await _upload(client, f"{TEST_FILENAME_PREFIX}embed.pdf", pdf_bytes)
    await _wait_for_terminal_status(client, document_id)

    async with AsyncSessionLocal() as session:
        result = await session.execute(
            text(
                "SELECT embedding IS NOT NULL AS has_embedding "
                "FROM document_pages WHERE document_id = :doc_id"
            ),
            {"doc_id": document_id},
        )
        rows = result.all()
    assert len(rows) >= 1
    assert all(row[0] for row in rows)


async def test_semantic_search_finds_document_by_meaning(client):
    marker = _unique("Blorptacular")
    pdf_bytes = _make_text_pdf(f"This invoice references the product code {marker} for billing purposes.")
    document_id = await _upload(client, f"{TEST_FILENAME_PREFIX}semantic.pdf", pdf_bytes)
    await _wait_for_terminal_status(client, document_id)

    response = await client.get(
        "/api/search", headers={"X-API-Key": API_KEY}, params={"q": marker, "mode": "semantic"}
    )
    assert response.status_code == 200
    items = response.json()["items"]
    assert any(item["document_id"] == document_id for item in items)
    hit = next(item for item in items if item["document_id"] == document_id)
    assert "semantic" in hit["ranks"]


async def test_hybrid_search_fuses_both_rankers(client):
    marker = _unique("Narwhalicious")
    pdf_bytes = _make_text_pdf(
        f"This text repeats the word {marker} {marker} {marker} for strong keyword weight."
    )
    document_id = await _upload(client, f"{TEST_FILENAME_PREFIX}hybrid.pdf", pdf_bytes)
    await _wait_for_terminal_status(client, document_id)

    response = await client.get(
        "/api/search", headers={"X-API-Key": API_KEY}, params={"q": marker, "mode": "hybrid"}
    )
    assert response.status_code == 200
    items = response.json()["items"]
    assert any(item["document_id"] == document_id for item in items)


async def test_search_filters_narrow_by_file_kind(client):
    marker = _unique("Tribblewump")
    pdf_bytes = _make_text_pdf(f"Filter test marker {marker} for file kind narrowing.")
    document_id = await _upload(client, f"{TEST_FILENAME_PREFIX}filter.pdf", pdf_bytes)
    await _wait_for_terminal_status(client, document_id)

    matching = await client.get(
        "/api/search",
        headers={"X-API-Key": API_KEY},
        params={"q": marker, "mode": "keyword", "file_kind": "PDF"},
    )
    assert any(item["document_id"] == document_id for item in matching.json()["items"])

    non_matching = await client.get(
        "/api/search",
        headers={"X-API-Key": API_KEY},
        params={"q": marker, "mode": "keyword", "file_kind": "XLSX"},
    )
    assert not any(item["document_id"] == document_id for item in non_matching.json()["items"])


async def test_fuzzy_ranker_only_engages_for_short_queries(client):
    long_query = " ".join(["word"] * 10)
    response = await client.get(
        "/api/search", headers={"X-API-Key": API_KEY}, params={"q": long_query, "mode": "hybrid"}
    )
    assert response.status_code == 200
    items = response.json()["items"]
    assert all("fuzzy" not in item["ranks"] for item in items)


async def test_invalid_mode_returns_422(client):
    response = await client.get(
        "/api/search", headers={"X-API-Key": API_KEY}, params={"q": "anything", "mode": "bogus"}
    )
    assert response.status_code == 422


async def test_semantic_ranker_uses_hnsw_index_when_planner_considers_it(client):
    """SPEC §10: 'Prove index use with EXPLAIN in a test or the PROGRESS
    notes.' idx_pages_embedding is confirmed wired correctly here, forcing
    the planner to consider it (enable_seqscan=off) -- at today's modest
    row counts, the planner's own default (unforced) choice is a Seq Scan,
    which is the cost-based-correct choice for a small table, not a
    misconfiguration. See PROGRESS.md's M9 owner notes for the full
    EXPLAIN output captured against the real dev DB."""
    from app.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session, session.begin():
        await session.execute(text("SET LOCAL enable_seqscan = off"))
        await session.execute(text("SET LOCAL hnsw.ef_search = 100"))
        qvec = "[" + ",".join(["0.01"] * 384) + "]"
        result = await session.execute(
            text("""
                EXPLAIN (FORMAT TEXT)
                SELECT p.id, p.embedding <=> CAST(:qvec AS vector(384)) AS dist
                FROM document_pages p
                WHERE p.embedding IS NOT NULL
                ORDER BY p.embedding <=> CAST(:qvec AS vector(384)) LIMIT 50
            """),
            {"qvec": qvec},
        )
        plan_lines = [row[0] for row in result.all()]
    plan_text = "\n".join(plan_lines)
    assert "idx_pages_embedding" in plan_text
