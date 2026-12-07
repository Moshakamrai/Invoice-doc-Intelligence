"""Page-extraction pipeline integration tests (SPEC §2, §4, §12). Needs
the real compose stack (Postgres, Redis, worker-cpu actually running
process_document/extract_page_batch for real).
"""

import asyncio
import io
import uuid
from pathlib import Path

import pymupdf
import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image, ImageDraw
from PIL.PngImagePlugin import PngInfo

from app.main import app

API_KEY = "dev-local-key"
POLL_INTERVAL_S = 1
# Generous, verified against real measurements: worker-cpu's concurrency=2
# means several tests' documents queue up behind each other when the whole
# module runs back-to-back (OCR batches measured at ~25-50s per 20-page
# batch), not because any single document is slow on its own. 240s covers
# the worst observed case (a document waiting behind a full backlog before
# its own processing even starts) with headroom, while still catching a
# genuine hang.
POLL_TIMEOUT_S = 240

FIXTURES_DIR = Path(__file__).parent.parent / "fixtures"
# Pre-generated (not drawn inline): synthetic PIL text with no blur/noise
# does not survive the real preprocessing pipeline's median-blur denoise
# step the way genuinely scanned documents do (thin synthetic strokes get
# eroded; verified live -- see PROGRESS.md M4 notes). This fixture was
# built once with the same rotate+blur+noise steps eval/degrade.py uses.
SAMPLE_SCANNED_INVOICE = FIXTURES_DIR / "scanned" / "sample_invoice.png"
SAMPLE_SCANNED_INVOICE_NUMBER = "77213"


def _make_digital_pdf_bytes(page_count: int = 1, text: str = "Test invoice content") -> bytes:
    doc = pymupdf.open()
    for i in range(page_count):
        page = doc.new_page()
        # MIN_DIGITAL_CHAR_COUNT (router_ocr.py) is 40: anything shorter
        # fails the Tier 1 (digital) threshold and silently falls back to
        # Tier 2 (OCR), which is drastically slower and was the actual
        # cause of several "stuck"/slow integration test runs -- verified
        # live (see PROGRESS.md M4 notes). Pad well past that threshold.
        page.insert_text((72, 72), f"{text} page {i + 1}")
        page.insert_text((72, 100), "Invoice Number INV-1023 Supplier Acme Corp Total 482.50")
    data = doc.tobytes()
    doc.close()
    return data


def _make_scanned_invoice_png_bytes(invoice_number: str = "INV-99887") -> bytes:
    img = Image.new("RGB", (600, 300), color="white")
    draw = ImageDraw.Draw(img)
    draw.text((20, 20), "INVOICE", fill="black")
    draw.text((20, 60), f"Invoice Number: {invoice_number}", fill="black")
    draw.text((20, 100), "Total Due: 1234.56", fill="black")
    buffer = io.BytesIO()
    img.save(buffer, format="PNG")
    return buffer.getvalue()


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test", timeout=30.0) as c:
        yield c
    # ingest.py's content-hash dedup is permanent -- scan.png's byte-identical
    # content means a second real run (or an interrupted prior run leaving a
    # DUPLICATE row behind) makes every later upload of this same fixture
    # come back DUPLICATE, never a terminal status _wait_for_terminal_status
    # recognizes, so it spins for the full 240s timeout. Same fix
    # test_validation.py/test_spreadsheet_pipeline.py/test_cross_verify_api.py
    # already needed: clean up this module's own rows after every test.
    from sqlalchemy import delete

    from app.database import AsyncSessionLocal
    from app.models import Document

    async with AsyncSessionLocal() as session:
        await session.execute(delete(Document).where(Document.filename.startswith("scan-")))
        await session.commit()


async def _upload(client: AsyncClient, filename: str, content: bytes, mime: str) -> str:
    response = await client.post(
        "/api/documents/upload",
        headers={"X-API-Key": API_KEY},
        files={"files": (filename, io.BytesIO(content), mime)},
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


async def test_100_page_digital_pdf_all_pages_done(client):
    """Playbook's own M4 proof: '100-page mixed PDF all pages DONE'."""
    pdf_bytes = _make_digital_pdf_bytes(page_count=100)
    document_id = await _upload(client, "hundred_pages.pdf", pdf_bytes, "application/pdf")

    detail = await _wait_for_terminal_status(client, document_id)

    # M5 added a field-extraction stage after page extraction: this
    # fixture's minimal, label-sparse text means the heuristic extractor
    # can't confidently fill every required field, which correctly flags
    # NEEDS_REVIEW -- this test's own concern (per its docstring) is page
    # extraction, asserted below regardless of which terminal status the
    # later field-extraction stage produces.
    assert detail["status"] in ("COMPLETED", "NEEDS_REVIEW")
    assert detail["total_pages"] == 100
    assert detail["processed_pages"] == 100
    assert detail["failed_pages"] == 0

    # Spot-check a handful of individual page rows, not just the counters.
    for page_number in (1, 50, 100):
        page_response = await client.get(
            f"/api/documents/{document_id}/pages/{page_number}", headers={"X-API-Key": API_KEY}
        )
        assert page_response.status_code == 200
        page = page_response.json()
        assert page["status"] == "DONE"
        assert page["extraction_tier"] == "DIGITAL"


def _make_unique_png_variant(png_bytes: bytes) -> bytes:
    """ingest.py's content-hash dedup is permanent and keyed on raw file
    bytes, not filename -- a different filename alone doesn't avoid it.
    Embeds a random PNG tEXt metadata chunk (a standard, OCR-invisible
    field; PIL's own text-chunk support, not a hand-rolled format hack)
    so each test run uploads genuinely different bytes while the visible
    image -- and therefore the OCR result this test actually checks --
    is pixel-identical to the real fixture."""
    image = Image.open(io.BytesIO(png_bytes))
    info = PngInfo()
    info.add_text("test-run-nonce", uuid.uuid4().hex)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", pnginfo=info)
    return buffer.getvalue()


async def test_ocr_finds_invoice_number_on_scanned_image(client):
    """Playbook's own M4 proof: 'OCR finds the invoice number on a scan'."""
    png_bytes = SAMPLE_SCANNED_INVOICE.read_bytes()
    unique_png_bytes = _make_unique_png_variant(png_bytes)
    document_id = await _upload(client, f"scan-{uuid.uuid4().hex[:8]}.png", unique_png_bytes, "image/png")

    detail = await _wait_for_terminal_status(client, document_id)
    # See test_100_page_digital_pdf_all_pages_done's comment: M5's field
    # extraction stage can flag NEEDS_REVIEW on this minimal fixture.
    # This test's own concern is the OCR/page-extraction result below.
    assert detail["status"] in ("COMPLETED", "NEEDS_REVIEW")

    page_response = await client.get(
        f"/api/documents/{document_id}/pages/1", headers={"X-API-Key": API_KEY}
    )
    page = page_response.json()
    assert page["extraction_tier"] == "OCR"
    assert page["ocr_confidence"] is not None
    assert page["ocr_confidence"] > 0.8
    assert SAMPLE_SCANNED_INVOICE_NUMBER in page["raw_text"]


async def test_page_image_endpoint_serves_a_real_png(client):
    pdf_bytes = _make_digital_pdf_bytes(page_count=1)
    document_id = await _upload(client, "image_test.pdf", pdf_bytes, "application/pdf")
    await _wait_for_terminal_status(client, document_id)

    response = await client.get(
        f"/api/documents/{document_id}/pages/1/image", headers={"X-API-Key": API_KEY}
    )
    assert response.status_code == 200
    assert response.content[:8] == b"\x89PNG\r\n\x1a\n"


async def test_mixed_tier_routing_within_one_document(client):
    """SPEC §4: routing is per page, not per document."""
    digital_doc = pymupdf.open()
    digital_doc.new_page().insert_text((72, 72), "Digital page with a real text layer, plenty of chars.")
    digital_bytes = digital_doc.tobytes()
    digital_doc.close()

    scanned_png = _make_scanned_invoice_png_bytes("INV-MIXED")
    scanned_doc = pymupdf.open(stream=scanned_png, filetype="png")
    scanned_pdf_page = pymupdf.open()
    scanned_pdf_page.insert_pdf(pymupdf.open("pdf", scanned_doc.convert_to_pdf()))
    scanned_doc.close()

    combined = pymupdf.open(stream=digital_bytes, filetype="pdf")
    combined.insert_pdf(scanned_pdf_page)
    mixed_bytes = combined.tobytes()
    combined.close()
    scanned_pdf_page.close()

    document_id = await _upload(client, "mixed.pdf", mixed_bytes, "application/pdf")
    await _wait_for_terminal_status(client, document_id)

    page1 = (
        await client.get(f"/api/documents/{document_id}/pages/1", headers={"X-API-Key": API_KEY})
    ).json()
    page2 = (
        await client.get(f"/api/documents/{document_id}/pages/2", headers={"X-API-Key": API_KEY})
    ).json()
    assert page1["extraction_tier"] == "DIGITAL"
    assert page2["extraction_tier"] == "OCR"


async def test_sse_stream_is_monotonic_and_ends_with_terminal_event(client):
    pdf_bytes = _make_digital_pdf_bytes(page_count=5)
    document_id = await _upload(client, "sse_test.pdf", pdf_bytes, "application/pdf")

    terminal_statuses = {"COMPLETED", "NEEDS_REVIEW", "FAILED", "CORRUPTED", "DUPLICATE"}
    seen_processed_counts = []
    saw_terminal = False

    async with client.stream(
        "GET", f"/api/documents/{document_id}/stream", headers={"X-API-Key": API_KEY}, timeout=30.0
    ) as response:
        assert response.status_code == 200
        buffer = ""
        async for chunk in response.aiter_text():
            buffer += chunk
            # sse-starlette terminates each event with "\r\n\r\n", not "\n\n"
            # (verified live: this split silently never matched, so the test
            # was failing in ~2s with an empty buffer, not actually timing
            # out against a real hang).
            while "\r\n\r\n" in buffer:
                event, buffer = buffer.split("\r\n\r\n", 1)
                data_lines = [
                    line[len("data: ") :] for line in event.splitlines() if line.startswith("data: ")
                ]
                raw_payload = "".join(data_lines).strip()
                if not raw_payload:
                    # Heartbeat events carry an empty data field by design.
                    continue
                import json

                payload = json.loads(raw_payload)
                if "processed_pages" in payload:
                    seen_processed_counts.append(int(payload["processed_pages"]))
                if payload.get("status") in terminal_statuses:
                    saw_terminal = True
                    break
            if saw_terminal:
                break

    assert saw_terminal
    assert seen_processed_counts == sorted(seen_processed_counts)


async def test_page_upsert_is_idempotent_on_reprocess(client):
    """Re-running extraction for the same document must not create
    duplicate document_pages rows (SPEC §13)."""
    from sqlalchemy import func, select

    from app.database import AsyncSessionLocal
    from app.models import DocumentPage
    from app.workers.tasks import extract_page_batch

    pdf_bytes = _make_digital_pdf_bytes(page_count=3)
    document_id = await _upload(client, "idempotency_test.pdf", pdf_bytes, "application/pdf")
    await _wait_for_terminal_status(client, document_id)

    # Re-run the same batch directly (simulating a retried/redelivered task)
    # rather than through the broker, since this only needs to prove the
    # upsert itself is idempotent, not re-test Celery dispatch.
    extract_page_batch.apply(args=(document_id, 1, 3)).get()

    stmt = select(func.count()).select_from(DocumentPage).where(DocumentPage.document_id == document_id)
    async with AsyncSessionLocal() as session:
        total = (await session.execute(stmt)).scalar_one()
    assert total == 3
