"""Field extraction / segmentation integration tests (SPEC §5, §6.2, §6.4,
§6.5). Needs the real compose stack, same pattern as test_pipeline.py:
upload through the live API, poll for a terminal status, then inspect
the real extracted_invoices row through the new invoices API.
"""

import asyncio
import io

import pymupdf
import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app

API_KEY = "dev-local-key"
POLL_INTERVAL_S = 1
POLL_TIMEOUT_S = 120


def _make_invoice_pdf_bytes(
    invoice_number: str = "INV-1023",
    supplier_name: str = "Acme Corp",
    invoice_date: str = "2026-03-04",
    total: str = "482.50",
    subtotal: str = "450.00",
    tax: str = "32.50",
    customer_name: str = "Sunrise Home Care Agency",
    line_item: tuple[str, str, str, str] = ("Widget", "2", "10.00", "20.00"),
) -> bytes:
    """A single-page digital invoice with real label text, a drawn
    line-item table pdfplumber can detect, and enough total characters
    to clear router_ocr's MIN_DIGITAL_CHAR_COUNT=40 threshold."""
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), supplier_name)
    page.insert_text((72, 100), f"Invoice #: {invoice_number}")
    page.insert_text((72, 120), f"Date: {invoice_date}")
    page.insert_text((72, 140), "Bill To")
    page.insert_text((72, 158), customer_name)

    cols = [72, 220, 300, 370, 450]
    rows_y = [180, 200, 220]
    headers = ["Description", "Qty", "Unit Price", "Line Total"]
    for i, h in enumerate(headers):
        page.insert_text((cols[i] + 2, rows_y[0] + 14), h, fontsize=9)
    for i, d in enumerate(line_item):
        page.insert_text((cols[i] + 2, rows_y[1] + 14), d, fontsize=9)
    page.draw_rect(pymupdf.Rect(cols[0], rows_y[0], cols[-1], rows_y[2]))
    for y in rows_y:
        page.draw_line((cols[0], y), (cols[-1], y))
    for x in cols:
        page.draw_line((x, rows_y[0]), (x, rows_y[2]))

    page.insert_text((72, 250), f"Subtotal {subtotal}")
    page.insert_text((72, 268), f"Tax {tax}")
    page.insert_text((72, 286), f"Total Due: {total}")

    data = doc.tobytes()
    doc.close()
    return data


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test", timeout=30.0) as c:
        yield c


async def _upload(client: AsyncClient, filename: str, content: bytes, mime: str = "application/pdf") -> str:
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


async def _get_invoices(client: AsyncClient, document_id: str) -> list[dict]:
    response = await client.get(f"/api/documents/{document_id}/invoices", headers={"X-API-Key": API_KEY})
    assert response.status_code == 200
    return response.json()["items"]


async def test_synthetic_digital_invoice_extracts_header_fields_and_line_item(client):
    pdf_bytes = _make_invoice_pdf_bytes()
    document_id = await _upload(client, "synthetic_invoice.pdf", pdf_bytes)
    detail = await _wait_for_terminal_status(client, document_id)
    assert detail["status"] in ("COMPLETED", "NEEDS_REVIEW")

    invoices = await _get_invoices(client, document_id)
    assert len(invoices) == 1
    invoice = invoices[0]

    assert invoice["invoice_number"] == "INV-1023"
    assert invoice["supplier_name"] == "Acme Corp"
    assert invoice["total"] == "482.50"
    assert invoice["subtotal"] == "450.00"
    assert invoice["tax"] == "32.50"
    assert invoice["invoice_date"] == "2026-03-04"

    assert len(invoice["line_items"]) >= 1
    descriptions = [li["description"] for li in invoice["line_items"]]
    assert any("Widget" in d for d in descriptions if d)


async def test_get_single_invoice_by_id_matches_list_entry(client):
    pdf_bytes = _make_invoice_pdf_bytes(invoice_number="INV-5005")
    document_id = await _upload(client, "single_invoice.pdf", pdf_bytes)
    await _wait_for_terminal_status(client, document_id)

    invoices = await _get_invoices(client, document_id)
    invoice_id = invoices[0]["id"]

    response = await client.get(f"/api/invoices/{invoice_id}", headers={"X-API-Key": API_KEY})
    assert response.status_code == 200
    body = response.json()
    assert body["id"] == invoice_id
    assert body["invoice_number"] == "INV-5005"
    assert "field_metadata" in body
    assert "total" in body["field_metadata"]


async def test_multi_invoice_document_produces_two_segments(client):
    """Concatenating two single-invoice PDFs into one document must
    produce two separate extracted_invoices rows with correct
    source_page_start/source_page_end -- the chord-dispatch-per-segment
    wiring, not just the segmentation rule logic (already covered by
    test_segmenter.py in isolation)."""
    pdf_a = pymupdf.open(stream=_make_invoice_pdf_bytes(invoice_number="INV-7001"), filetype="pdf")
    pdf_b = pymupdf.open(stream=_make_invoice_pdf_bytes(invoice_number="INV-7002"), filetype="pdf")
    pdf_a.insert_pdf(pdf_b)
    combined_bytes = pdf_a.tobytes()
    pdf_a.close()
    pdf_b.close()

    document_id = await _upload(client, "multi_invoice.pdf", combined_bytes)
    await _wait_for_terminal_status(client, document_id)

    invoices = await _get_invoices(client, document_id)
    assert len(invoices) == 2
    numbers = {inv["invoice_number"] for inv in invoices}
    assert numbers == {"INV-7001", "INV-7002"}
    for inv in invoices:
        assert inv["source_page_start"] == inv["source_page_end"]


async def test_ungrounded_proposed_value_is_rejected_not_silently_wrong(client):
    """If the extractor's positional fallback ever proposes a value that
    doesn't actually appear verbatim in the source, grounding must null
    it rather than let a wrong value through (CLAUDE.md priority #2).
    Simulated here by placing a total label with no real value nearby,
    which the heuristic extractor correctly reports as not-found -- the
    important assertion is that a missing/ungrounded total never becomes
    a silently fabricated number."""
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Mystery Supplier With No Real Amounts Stated Anywhere")
    page.insert_text((72, 100), "Invoice #: INV-0000")
    page.insert_text((72, 120), "Total Due:")  # label present, no value follows it anywhere
    pdf_bytes = doc.tobytes()
    doc.close()

    document_id = await _upload(client, "no_total_value.pdf", pdf_bytes)
    detail = await _wait_for_terminal_status(client, document_id)
    assert detail["status"] == "NEEDS_REVIEW"

    invoices = await _get_invoices(client, document_id)
    assert len(invoices) == 1
    invoice = invoices[0]
    assert invoice["total"] is None
    assert invoice["requires_manual_review"] is True


async def test_reprocessing_a_segment_does_not_duplicate_invoice_rows(client):
    """Mirrors M4's test_page_upsert_is_idempotent_on_reprocess: re-running
    extract_invoice directly for an already-processed segment must not
    create a duplicate extracted_invoices row (SPEC §13 idempotency)."""
    from sqlalchemy import func, select

    from app.database import AsyncSessionLocal
    from app.models import ExtractedInvoice
    from app.workers.tasks import extract_invoice

    pdf_bytes = _make_invoice_pdf_bytes(invoice_number="INV-9009")
    document_id = await _upload(client, "idempotency_invoice.pdf", pdf_bytes)
    await _wait_for_terminal_status(client, document_id)

    extract_invoice.apply(args=(document_id, 1, 1)).get()

    stmt = (
        select(func.count())
        .select_from(ExtractedInvoice)
        .where(ExtractedInvoice.document_id == document_id)
    )
    async with AsyncSessionLocal() as session:
        total = (await session.execute(stmt)).scalar_one()
    assert total == 1
