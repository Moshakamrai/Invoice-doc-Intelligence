"""Invoice export API integration tests (SPEC §11/§14). Needs the real
compose stack -- uploads a document, corrects its supplier name to a
formula-injection probe string, then exports via the real endpoint.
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

TEST_FILENAME_PREFIX = "m9_export_test_"
MALICIOUS_SUPPLIER = "=cmd|' /c calc'!A0"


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


async def _get_invoice(client: AsyncClient, document_id: str) -> dict:
    response = await client.get(f"/api/documents/{document_id}/invoices", headers={"X-API-Key": API_KEY})
    items = response.json()["items"]
    assert len(items) == 1
    return items[0]


async def test_csv_export_escapes_formula_injection_supplier(client):
    invoice_number = _unique("INV-EXPORT-CSV")
    pdf_bytes = _make_invoice_pdf(invoice_number, "Export Testing Co", "80.00")
    document_id = await _upload(client, f"{TEST_FILENAME_PREFIX}csv.pdf", pdf_bytes)
    await _wait_for_terminal_status(client, document_id)

    invoice = await _get_invoice(client, document_id)
    patch_resp = await client.patch(
        f"/api/invoices/{invoice['id']}",
        headers={"X-API-Key": API_KEY},
        json={"supplier_name": MALICIOUS_SUPPLIER},
    )
    assert patch_resp.status_code == 200

    export_resp = await client.get(
        "/api/invoices/export",
        headers={"X-API-Key": API_KEY},
        params={"format": "csv", "supplier": "cmd"},
    )
    assert export_resp.status_code == 200
    assert export_resp.headers["content-type"].startswith("text/csv")
    body = export_resp.text
    assert f"'{MALICIOUS_SUPPLIER}" in body
    assert f",{MALICIOUS_SUPPLIER}," not in body  # never appears unescaped


async def test_json_export_leaves_value_unescaped(client):
    invoice_number = _unique("INV-EXPORT-JSON")
    pdf_bytes = _make_invoice_pdf(invoice_number, "Export JSON Testing Co", "90.00")
    document_id = await _upload(client, f"{TEST_FILENAME_PREFIX}json.pdf", pdf_bytes)
    await _wait_for_terminal_status(client, document_id)

    invoice = await _get_invoice(client, document_id)
    await client.patch(
        f"/api/invoices/{invoice['id']}",
        headers={"X-API-Key": API_KEY},
        json={"supplier_name": MALICIOUS_SUPPLIER},
    )

    export_resp = await client.get(
        "/api/invoices/export",
        headers={"X-API-Key": API_KEY},
        params={"format": "json", "supplier": "cmd"},
    )
    assert export_resp.status_code == 200
    rows = export_resp.json()
    assert any(row["supplier_name"] == MALICIOUS_SUPPLIER for row in rows)


async def test_export_invalid_format_422(client):
    response = await client.get(
        "/api/invoices/export", headers={"X-API-Key": API_KEY}, params={"format": "xml"}
    )
    assert response.status_code == 422


async def test_export_filters_by_file_kind(client):
    # This fixture's padding line ("Invoice content padded...") sits above
    # the real "Invoice Number:"/"Supplier:" lines, and the heuristic's
    # invoice-number label match + supplier's positional (top-of-page, see
    # labels.py's own comment) extraction both latch onto that padding text
    # instead -- confirmed live, not a guess. PATCH both fields to known
    # values first (same as the other export tests already do with
    # MALICIOUS_SUPPLIER) instead of depending on heuristic extraction
    # picking a specific string out of this synthetic fixture.
    invoice_number = _unique("INV-EXPORT-FILTER")
    pdf_bytes = _make_invoice_pdf(invoice_number, "Export Filter Testing Co", "70.00")
    document_id = await _upload(client, f"{TEST_FILENAME_PREFIX}filter.pdf", pdf_bytes)
    await _wait_for_terminal_status(client, document_id)

    invoice = await _get_invoice(client, document_id)
    patch_resp = await client.patch(
        f"/api/invoices/{invoice['id']}",
        headers={"X-API-Key": API_KEY},
        json={"invoice_number": invoice_number, "supplier_name": "Export Filter Testing Co"},
    )
    assert patch_resp.status_code == 200

    response = await client.get(
        "/api/invoices/export",
        headers={"X-API-Key": API_KEY},
        params={"format": "json", "file_kind": "PDF", "supplier": "Export Filter Testing"},
    )
    assert response.status_code == 200
    rows = response.json()
    assert any(row["invoice_number"] == invoice_number for row in rows)
    assert all(row["file_kind"] == "PDF" for row in rows)
