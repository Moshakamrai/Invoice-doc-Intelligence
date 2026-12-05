"""Full upload -> list -> get -> delete round trip against the real app
and a real Postgres/Redis (needs the compose stack: `docker compose up`).
"""

import io

import pymupdf
import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app

API_KEY = "dev-local-key"  # matches .env.example's default


def _make_pdf_bytes(text: str = "Test invoice") -> bytes:
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), text)
    data = doc.tobytes()
    doc.close()
    return data


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def test_missing_api_key_is_rejected(client):
    response = await client.get("/api/documents")
    assert response.status_code == 401


async def test_wrong_api_key_is_rejected(client):
    response = await client.get("/api/documents", headers={"X-API-Key": "wrong-key"})
    assert response.status_code == 401


async def test_upload_list_get_delete_round_trip(client):
    pdf_bytes = _make_pdf_bytes("Round trip test invoice")
    headers = {"X-API-Key": API_KEY}

    upload_response = await client.post(
        "/api/documents/upload",
        headers=headers,
        files={"files": ("test_invoice.pdf", io.BytesIO(pdf_bytes), "application/pdf")},
    )
    assert upload_response.status_code == 202
    body = upload_response.json()
    assert len(body["results"]) == 1
    result = body["results"][0]
    assert result["status"] == "QUEUED"
    assert result["error_reason"] is None
    document_id = result["document_id"]

    list_response = await client.get("/api/documents", headers=headers)
    assert list_response.status_code == 200
    ids_in_list = [item["id"] for item in list_response.json()["items"]]
    assert document_id in ids_in_list

    get_response = await client.get(f"/api/documents/{document_id}", headers=headers)
    assert get_response.status_code == 200
    detail = get_response.json()
    assert detail["file_kind"] == "PDF"
    assert detail["total_pages"] == 1

    delete_response = await client.delete(f"/api/documents/{document_id}", headers=headers)
    assert delete_response.status_code == 204

    get_after_delete = await client.get(f"/api/documents/{document_id}", headers=headers)
    assert get_after_delete.status_code == 404


async def test_duplicate_upload_returns_duplicate_status(client):
    pdf_bytes = _make_pdf_bytes("Duplicate detection test invoice")
    headers = {"X-API-Key": API_KEY}

    first = await client.post(
        "/api/documents/upload",
        headers=headers,
        files={"files": ("original.pdf", io.BytesIO(pdf_bytes), "application/pdf")},
    )
    first_id = first.json()["results"][0]["document_id"]

    second = await client.post(
        "/api/documents/upload",
        headers=headers,
        files={"files": ("copy.pdf", io.BytesIO(pdf_bytes), "application/pdf")},
    )
    second_result = second.json()["results"][0]
    assert second_result["status"] == "DUPLICATE"
    assert second_result["duplicate_of"] == first_id


async def test_corrupted_upload_still_gets_a_row_with_reason(client):
    headers = {"X-API-Key": API_KEY}
    response = await client.post(
        "/api/documents/upload",
        headers=headers,
        files={"files": ("empty.pdf", io.BytesIO(b""), "application/pdf")},
    )
    result = response.json()["results"][0]
    assert result["status"] == "CORRUPTED"
    assert result["error_reason"] == "File is empty (0 bytes)"


async def test_list_filters_by_status(client):
    headers = {"X-API-Key": API_KEY}
    await client.post(
        "/api/documents/upload",
        headers=headers,
        files={"files": ("filter_test_empty.pdf", io.BytesIO(b""), "application/pdf")},
    )
    response = await client.get("/api/documents", headers=headers, params={"status": "CORRUPTED"})
    assert response.status_code == 200
    assert all(item["status"] == "CORRUPTED" for item in response.json()["items"])
