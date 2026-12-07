"""Validation + corrections/audit + reprocess + watchdog integration
tests (SPEC §8, §11, §13). Needs the real compose stack (Postgres, Redis,
worker-cpu actually running extract_invoice/run_validation for real).
"""

import asyncio
import io
import uuid
from datetime import UTC, datetime, timedelta

import pymupdf
import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app

API_KEY = "dev-local-key"
POLL_INTERVAL_S = 1
POLL_TIMEOUT_S = 60

# Every upload in this module uses this filename prefix so the teardown
# fixture can clean up exactly this module's rows -- same fix M7's
# test_spreadsheet_pipeline.py needed for the identical reason: ingest.py's
# duplicate detection is a permanent, global content-hash dedup, so a
# byte-identical fixture across repeated test runs would otherwise short-
# circuit to DUPLICATE and never reach a real terminal status.
TEST_FILENAME_PREFIX = "m8_validation_test_"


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


def _unique(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _make_invoice_pdf(
    invoice_number: str,
    supplier: str,
    total: str,
    extra_lines: list[str] | None = None,
    include_date: bool = True,
) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Invoice content padded with enough characters for the digital tier test.")
    page.insert_text((72, 100), f"Invoice Number: {invoice_number}")
    page.insert_text((72, 120), f"Supplier: {supplier}")
    y = 140
    if include_date:
        page.insert_text((72, y), "Date: 2026-02-01")
        y += 20
    for line in extra_lines or []:
        page.insert_text((72, y), line)
        y += 20
    page.insert_text((72, y), f"Total Due: {total}")
    data = doc.tobytes()
    doc.close()
    return data


async def _get_invoice(client: AsyncClient, document_id: str) -> dict:
    response = await client.get(
        f"/api/documents/{document_id}/invoices", headers={"X-API-Key": API_KEY}
    )
    items = response.json()["items"]
    assert len(items) == 1
    return items[0]


async def test_missing_required_field_flags_requires_manual_review(client):
    invoice_number = _unique("INV")
    pdf_bytes = _make_invoice_pdf(invoice_number, "Acme Validation Testing Co", "100.00", include_date=False)
    document_id = await _upload(
        client, f"{TEST_FILENAME_PREFIX}missing_field.pdf", pdf_bytes, "application/pdf"
    )
    detail = await _wait_for_terminal_status(client, document_id)
    assert detail["status"] == "NEEDS_REVIEW"

    invoice = await _get_invoice(client, document_id)
    assert invoice["requires_manual_review"] is True

    issues_resp = await client.get(
        "/api/validation/issues",
        headers={"X-API-Key": API_KEY},
        params={"invoice_id": invoice["id"], "rule_code": "MISSING_REQUIRED_FIELD"},
    )
    issues = issues_resp.json()["items"]
    assert any(i["field_name"] == "invoice_date" for i in issues)


async def test_duplicate_invoice_detected_across_documents(client):
    invoice_number = _unique("INV-DUP")
    supplier = "Acme Duplicate Testing Corp"
    pdf_bytes = _make_invoice_pdf(invoice_number, supplier, "250.00")

    first_id = await _upload(client, f"{TEST_FILENAME_PREFIX}dup_a.pdf", pdf_bytes, "application/pdf")
    await _wait_for_terminal_status(client, first_id)

    # A second, byte-different PDF (different filename text) carrying the
    # exact same invoice_number + supplier -- a real duplicate, not a
    # dedup-by-content-hash false positive.
    second_bytes = _make_invoice_pdf(
        invoice_number, supplier, "250.00", extra_lines=["Note: resubmitted copy"]
    )
    second_id = await _upload(client, f"{TEST_FILENAME_PREFIX}dup_b.pdf", second_bytes, "application/pdf")
    await _wait_for_terminal_status(client, second_id)

    second_invoice = await _get_invoice(client, second_id)
    issues_resp = await client.get(
        "/api/validation/issues",
        headers={"X-API-Key": API_KEY},
        params={"invoice_id": second_invoice["id"], "rule_code": "DUPLICATE_INVOICE"},
    )
    assert len(issues_resp.json()["items"]) >= 1


async def test_patch_invoice_correction_sets_manual_method_and_revalidates(client):
    invoice_number = _unique("INV-PATCH")
    pdf_bytes = _make_invoice_pdf(invoice_number, "Correction Testing Co", "100.00")
    document_id = await _upload(client, f"{TEST_FILENAME_PREFIX}correction.pdf", pdf_bytes, "application/pdf")
    await _wait_for_terminal_status(client, document_id)

    invoice = await _get_invoice(client, document_id)
    invoice_id = invoice["id"]

    patch_resp = await client.patch(
        f"/api/invoices/{invoice_id}",
        headers={"X-API-Key": API_KEY},
        json={"invoice_date": "2026-02-01", "verify": True},
    )
    assert patch_resp.status_code == 200
    corrected = patch_resp.json()
    assert corrected["invoice_date"] == "2026-02-01"
    assert corrected["field_metadata"]["invoice_date"]["method"] == "MANUAL"
    assert corrected["field_metadata"]["invoice_date"]["confidence"] == 1.0
    assert corrected["is_manually_verified"] is True
    # The previously-open MISSING_REQUIRED_FIELD for invoice_date is gone
    # now that re-validation ran and the field is present.
    assert corrected["requires_manual_review"] is False

    audit_resp = await client.get(
        f"/api/invoices/{invoice_id}/audit", headers={"X-API-Key": API_KEY}
    )
    audit_entries = audit_resp.json()["items"]
    assert any(
        entry["event_type"] == "FIELD_CORRECTED" and entry["new_values"]["invoice_date"] == "2026-02-01"
        for entry in audit_entries
    )


async def test_resolve_issue_survives_revalidation(client):
    invoice_number = _unique("INV-RESOLVE")
    pdf_bytes = _make_invoice_pdf(invoice_number, "Resolve Testing Co", "100.00", include_date=False)
    document_id = await _upload(client, f"{TEST_FILENAME_PREFIX}resolve.pdf", pdf_bytes, "application/pdf")
    await _wait_for_terminal_status(client, document_id)

    invoice = await _get_invoice(client, document_id)
    issues_resp = await client.get(
        "/api/validation/issues",
        headers={"X-API-Key": API_KEY},
        params={"invoice_id": invoice["id"], "rule_code": "MISSING_REQUIRED_FIELD"},
    )
    issues = [i for i in issues_resp.json()["items"] if i["field_name"] == "invoice_date"]
    assert len(issues) == 1
    issue_id = issues[0]["id"]

    resolve_resp = await client.patch(
        f"/api/validation/issues/{issue_id}",
        headers={"X-API-Key": API_KEY},
        json={"resolution_note": "Reviewed manually, acceptable as-is."},
    )
    assert resolve_resp.status_code == 200
    assert resolve_resp.json()["is_resolved"] is True

    # Re-validate via a no-op PATCH (empty correction, still re-validates).
    await client.patch(
        f"/api/invoices/{invoice['id']}", headers={"X-API-Key": API_KEY}, json={}
    )

    issues_resp_after = await client.get(
        "/api/validation/issues",
        headers={"X-API-Key": API_KEY},
        params={"invoice_id": invoice["id"], "rule_code": "MISSING_REQUIRED_FIELD", "is_resolved": True},
    )
    resolved_after = [i for i in issues_resp_after.json()["items"] if i["field_name"] == "invoice_date"]
    assert len(resolved_after) == 1
    assert resolved_after[0]["id"] == issue_id  # same row, not replaced


async def test_reprocess_default_mode_reruns_only_failed_page(client):
    from sqlalchemy import select, update

    from app.database import AsyncSessionLocal
    from app.models import Document, DocumentPage

    invoice_number = _unique("INV-REPROCESS")
    pdf_bytes = _make_invoice_pdf(invoice_number, "Reprocess Testing Co", "300.00")
    document_id = await _upload(
        client, f"{TEST_FILENAME_PREFIX}reprocess_default.pdf", pdf_bytes, "application/pdf"
    )
    await _wait_for_terminal_status(client, document_id)

    async with AsyncSessionLocal() as session:
        await session.execute(
            update(DocumentPage)
            .where(DocumentPage.document_id == document_id, DocumentPage.page_number == 1)
            .values(status="FAILED")
        )
        await session.execute(
            update(Document).where(Document.id == document_id).values(failed_pages=1)
        )
        await session.commit()

    response = await client.post(
        f"/api/documents/{document_id}/reprocess", headers={"X-API-Key": API_KEY}
    )
    assert response.status_code == 202
    body = response.json()
    assert body["mode"] == "default"
    assert body["attempt_count"] == 1

    # A plain "poll until terminal" helper can't tell this reprocess run's
    # eventual COMPLETED apart from the stale COMPLETED already sitting on
    # the row from before reprocess_failed_pages.delay() even started --
    # verified live this reprocess finishes in ~100ms, well inside one
    # polling interval, so the very first poll can catch the document
    # still showing its *pre*-reprocess COMPLETED/failed_pages=1 state.
    # Poll until failed_pages actually drops to 0 instead.
    detail = None
    elapsed = 0
    while elapsed < POLL_TIMEOUT_S:
        response = await client.get(f"/api/documents/{document_id}", headers={"X-API-Key": API_KEY})
        detail = response.json()
        if detail["status"] == "COMPLETED" and detail["failed_pages"] == 0:
            break
        await asyncio.sleep(POLL_INTERVAL_S)
        elapsed += POLL_INTERVAL_S
    assert detail["status"] == "COMPLETED"
    assert detail["failed_pages"] == 0

    async with AsyncSessionLocal() as session:
        page = (
            await session.execute(
                select(DocumentPage).where(
                    DocumentPage.document_id == document_id, DocumentPage.page_number == 1
                )
            )
        ).scalar_one()
        assert page.status == "DONE"


async def test_reprocess_full_mode_wipes_and_rebuilds(client):
    from sqlalchemy import func, select

    from app.database import AsyncSessionLocal
    from app.models import DocumentPage, ExtractedInvoice

    invoice_number = _unique("INV-FULL")
    pdf_bytes = _make_invoice_pdf(invoice_number, "Full Reprocess Testing Co", "400.00")
    document_id = await _upload(
        client, f"{TEST_FILENAME_PREFIX}reprocess_full.pdf", pdf_bytes, "application/pdf"
    )
    await _wait_for_terminal_status(client, document_id)

    response = await client.post(
        f"/api/documents/{document_id}/reprocess?full=true", headers={"X-API-Key": API_KEY}
    )
    assert response.status_code == 202
    assert response.json()["mode"] == "full"
    assert response.json()["attempt_count"] == 1

    detail = await _wait_for_terminal_status(client, document_id)
    assert detail["status"] in ("COMPLETED", "NEEDS_REVIEW")
    assert detail["attempt_count"] == 1  # preserved, not reset by the wipe

    async with AsyncSessionLocal() as session:
        page_count = (
            await session.execute(
                select(func.count()).select_from(DocumentPage).where(DocumentPage.document_id == document_id)
            )
        ).scalar_one()
        invoice_count = (
            await session.execute(
                select(func.count())
                .select_from(ExtractedInvoice)
                .where(ExtractedInvoice.document_id == document_id)
            )
        ).scalar_one()
    assert page_count == 1
    assert invoice_count == 1


async def test_reprocess_rejects_while_already_processing(client):
    from sqlalchemy import update

    from app.database import AsyncSessionLocal
    from app.models import Document

    invoice_number = _unique("INV-BUSY")
    pdf_bytes = _make_invoice_pdf(invoice_number, "Busy Testing Co", "50.00")
    document_id = await _upload(client, f"{TEST_FILENAME_PREFIX}busy.pdf", pdf_bytes, "application/pdf")
    await _wait_for_terminal_status(client, document_id)

    async with AsyncSessionLocal() as session:
        await session.execute(
            update(Document).where(Document.id == document_id).values(status="PROCESSING")
        )
        await session.commit()

    response = await client.post(
        f"/api/documents/{document_id}/reprocess", headers={"X-API-Key": API_KEY}
    )
    assert response.status_code == 409


async def test_watchdog_marks_stale_processing_document_failed(client):
    """Direct task invocation, not a real 30-minute wait -- mirrors
    test_pipeline.py's existing pattern of calling a Celery task function
    synchronously in-process. The stale row must be inserted with a
    backdated created_at/updated_at (schema.sql's trg_documents_updated
    trigger only fires on UPDATE, not INSERT, so this is the only way to
    construct a genuinely-stale row for the test)."""
    from app.database import AsyncSessionLocal
    from app.models import Document, ProcessingAuditLog
    from app.workers.tasks import watchdog_timeout_check

    stale_time = datetime.now(UTC) - timedelta(minutes=45)
    async with AsyncSessionLocal() as session:
        doc = Document(
            filename=f"{TEST_FILENAME_PREFIX}watchdog_stale.pdf",
            mime_type="application/pdf",
            file_kind="PDF",
            file_size_bytes=100,
            file_hash_sha256=uuid.uuid4().hex + uuid.uuid4().hex[:32],
            storage_path="/tmp/does-not-exist.pdf",
            status="PROCESSING",
            created_at=stale_time,
            updated_at=stale_time,
        )
        session.add(doc)
        await session.commit()
        document_id = doc.id

    watchdog_timeout_check()

    async with AsyncSessionLocal() as session:
        refreshed = await session.get(Document, document_id)
        assert refreshed.status == "FAILED"
        assert refreshed.error_reason == "Processing timed out"

        from sqlalchemy import select

        audit = (
            await session.execute(
                select(ProcessingAuditLog).where(
                    ProcessingAuditLog.document_id == document_id,
                    ProcessingAuditLog.event_type == "WATCHDOG_TIMEOUT",
                )
            )
        ).scalar_one_or_none()
        assert audit is not None
