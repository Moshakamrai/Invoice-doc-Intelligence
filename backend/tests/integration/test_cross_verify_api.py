"""Cross-verify API integration tests (SPEC §9/§11). Needs the real
compose stack -- uploads two real PDFs through the actual pipeline and
reconciles them via the live endpoints.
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

TEST_FILENAME_PREFIX = "m9_cross_verify_test_"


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


def _make_invoice_pdf(
    invoice_number: str, supplier: str, total: str, extra_lines: list[str] | None = None
) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Invoice content padded with enough characters for the digital tier test.")
    page.insert_text((72, 100), f"Invoice Number: {invoice_number}")
    page.insert_text((72, 120), f"Supplier: {supplier}")
    page.insert_text((72, 140), "Date: 2026-02-01")
    y = 160
    for line in extra_lines or []:
        page.insert_text((72, y), line)
        y += 20
    page.insert_text((72, y), f"Total Due: {total}")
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


async def _get_invoice(client: AsyncClient, document_id: str) -> dict:
    response = await client.get(f"/api/documents/{document_id}/invoices", headers={"X-API-Key": API_KEY})
    items = response.json()["items"]
    assert len(items) == 1
    return items[0]


async def _patch_invoice(client: AsyncClient, invoice_id: str, **fields) -> dict:
    response = await client.patch(
        f"/api/invoices/{invoice_id}", headers={"X-API-Key": API_KEY}, json=fields
    )
    assert response.status_code == 200
    return response.json()


async def test_cross_verify_exact_match_zero_discrepancies(client):
    # Byte-identical PDFs would trip ingest.py's permanent content-hash
    # dedup (the second upload comes back DUPLICATE, not a real terminal
    # status) -- vary bytes via extra_lines, same fix test_validation.py's
    # own duplicate-detection test already needed. supplier_name/
    # invoice_number are then PATCHed to a known-identical value on both
    # sides so the match is a genuine exact match, not an accidental one
    # that depends on this fixture's heuristic extraction (which, as
    # labels.py documents, reads supplier_name positionally from whatever
    # text sits at the top of the page -- not reliably the literal string
    # passed into this fixture).
    invoice_number = _unique("INV-XV-EXACT")
    source_bytes = _make_invoice_pdf(invoice_number, "CrossVerify Testing Co", "100.00")
    target_bytes = _make_invoice_pdf(
        invoice_number, "CrossVerify Testing Co", "100.00", extra_lines=["Copy: target side"]
    )
    source_id = await _upload(client, f"{TEST_FILENAME_PREFIX}exact_a.pdf", source_bytes)
    target_id = await _upload(client, f"{TEST_FILENAME_PREFIX}exact_b.pdf", target_bytes)
    await _wait_for_terminal_status(client, source_id)
    await _wait_for_terminal_status(client, target_id)

    source_invoice = await _get_invoice(client, source_id)
    target_invoice = await _get_invoice(client, target_id)
    await _patch_invoice(
        client, source_invoice["id"], invoice_number=invoice_number, supplier_name="CrossVerify Testing Co"
    )
    await _patch_invoice(
        client, target_invoice["id"], invoice_number=invoice_number, supplier_name="CrossVerify Testing Co"
    )

    response = await client.post(
        "/api/cross-verify",
        headers={"X-API-Key": API_KEY},
        json={"source_document_id": source_id, "target_document_id": target_id},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["match_status"] == "MATCHED"
    assert body["matched_count"] == 1
    assert body["discrepancy_count"] == 0


async def test_cross_verify_total_mismatch_detected(client):
    invoice_number = _unique("INV-XV-MISMATCH")
    source_bytes = _make_invoice_pdf(invoice_number, "CrossVerify Mismatch Co", "100.00")
    target_bytes = _make_invoice_pdf(invoice_number, "CrossVerify Mismatch Co", "150.00")
    source_id = await _upload(client, f"{TEST_FILENAME_PREFIX}mismatch_a.pdf", source_bytes)
    target_id = await _upload(client, f"{TEST_FILENAME_PREFIX}mismatch_b.pdf", target_bytes)
    await _wait_for_terminal_status(client, source_id)
    await _wait_for_terminal_status(client, target_id)

    response = await client.post(
        "/api/cross-verify",
        headers={"X-API-Key": API_KEY},
        json={"source_document_id": source_id, "target_document_id": target_id},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["match_status"] == "MISMATCH"
    assert body["discrepancy_count"] >= 1
    total_discs = [d for d in body["discrepancy_summary"] if d["field"] == "total"]
    assert len(total_discs) == 1
    assert total_discs[0]["type"] == "VALUE_MISMATCH"


async def test_cross_verify_missing_in_target_when_invoice_only_in_source(client):
    # supplier_name is positional (labels.py), not label-anchored, so both
    # sides of this fixture can extract similar supplier text from the
    # shared padding line regardless of the distinct strings passed in --
    # confirmed live. PATCH both to genuinely unrelated, deliberately
    # non-matchable values (different number, different supplier, totals
    # far outside tolerance) so this test's NO_MATCH outcome is
    # deterministic, not dependent on what the heuristic happened to find.
    invoice_number = _unique("INV-XV-ONLYSOURCE")
    other_number = _unique("INV-XV-UNRELATED")
    source_bytes = _make_invoice_pdf(invoice_number, "CrossVerify OnlySource Co", "75.00")
    target_bytes = _make_invoice_pdf(
        other_number, "Completely Different Supplier", "999.00", extra_lines=["Unrelated copy"]
    )
    source_id = await _upload(client, f"{TEST_FILENAME_PREFIX}onlysource_a.pdf", source_bytes)
    target_id = await _upload(client, f"{TEST_FILENAME_PREFIX}onlysource_b.pdf", target_bytes)
    await _wait_for_terminal_status(client, source_id)
    await _wait_for_terminal_status(client, target_id)

    source_invoice = await _get_invoice(client, source_id)
    target_invoice = await _get_invoice(client, target_id)
    await _patch_invoice(
        client,
        source_invoice["id"],
        invoice_number=invoice_number,
        supplier_name="CrossVerify OnlySource Co",
        total="75.00",
    )
    await _patch_invoice(
        client,
        target_invoice["id"],
        invoice_number=other_number,
        supplier_name="Completely Different Supplier",
        total="999.00",
    )

    response = await client.post(
        "/api/cross-verify",
        headers={"X-API-Key": API_KEY},
        json={"source_document_id": source_id, "target_document_id": target_id},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["match_status"] == "NO_MATCH"
    missing_types = {d["type"] for d in body["discrepancy_summary"]}
    assert "MISSING_IN_TARGET" in missing_types
    assert "MISSING_IN_SOURCE" in missing_types


async def test_cross_verify_rejects_same_document(client):
    invoice_number = _unique("INV-XV-SAME")
    pdf_bytes = _make_invoice_pdf(invoice_number, "CrossVerify Same Co", "50.00")
    document_id = await _upload(client, f"{TEST_FILENAME_PREFIX}same.pdf", pdf_bytes)
    await _wait_for_terminal_status(client, document_id)

    response = await client.post(
        "/api/cross-verify",
        headers={"X-API-Key": API_KEY},
        json={"source_document_id": document_id, "target_document_id": document_id},
    )
    assert response.status_code == 422


async def test_cross_verify_404_on_missing_document(client):
    invoice_number = _unique("INV-XV-404")
    pdf_bytes = _make_invoice_pdf(invoice_number, "CrossVerify 404 Co", "50.00")
    document_id = await _upload(client, f"{TEST_FILENAME_PREFIX}404.pdf", pdf_bytes)
    await _wait_for_terminal_status(client, document_id)

    response = await client.post(
        "/api/cross-verify",
        headers={"X-API-Key": API_KEY},
        json={
            "source_document_id": document_id,
            "target_document_id": "00000000-0000-0000-0000-000000000000",
        },
    )
    assert response.status_code == 404


async def test_cross_verify_list_and_detail_round_trip(client):
    # Byte-identical PDFs would trip ingest.py's permanent content-hash
    # dedup -- vary bytes via extra_lines (same fix the exact-match test
    # above needed).
    invoice_number = _unique("INV-XV-HISTORY")
    source_bytes = _make_invoice_pdf(invoice_number, "CrossVerify History Co", "60.00")
    target_bytes = _make_invoice_pdf(
        invoice_number, "CrossVerify History Co", "60.00", extra_lines=["Copy: target side"]
    )
    source_id = await _upload(client, f"{TEST_FILENAME_PREFIX}history_a.pdf", source_bytes)
    target_id = await _upload(client, f"{TEST_FILENAME_PREFIX}history_b.pdf", target_bytes)
    await _wait_for_terminal_status(client, source_id)
    await _wait_for_terminal_status(client, target_id)

    create_resp = await client.post(
        "/api/cross-verify",
        headers={"X-API-Key": API_KEY},
        json={"source_document_id": source_id, "target_document_id": target_id},
    )
    run_id = create_resp.json()["id"]

    list_resp = await client.get(
        "/api/cross-verify", headers={"X-API-Key": API_KEY}, params={"document_id": source_id}
    )
    assert list_resp.status_code == 200
    assert any(item["id"] == run_id for item in list_resp.json()["items"])

    detail_resp = await client.get(f"/api/cross-verify/{run_id}", headers={"X-API-Key": API_KEY})
    assert detail_resp.status_code == 200
    assert detail_resp.json()["id"] == run_id
