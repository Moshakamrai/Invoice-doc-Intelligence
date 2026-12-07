"""Spreadsheet pipeline integration tests (SPEC §7). Needs the real
compose stack (Postgres, Redis, worker-cpu actually running
parse_spreadsheet/extract_spreadsheet_invoice for real).

Synthetic, in-test-built fixtures mirror the real eval dataset's shape
(data/eval/spreadsheets/) rather than reading those files directly: the
backend container has no filesystem access to data/eval (same gap M5
already documented). The real eval fixtures were spot-checked manually
by uploading them through the live API from the host -- see PROGRESS.md's
M7 owner notes for the actual returned values.
"""

import asyncio
import csv
import io
import uuid
from decimal import Decimal
from pathlib import Path

import openpyxl
import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app

API_KEY = "dev-local-key"
POLL_INTERVAL_S = 1
POLL_TIMEOUT_S = 60

AP_LEDGER_HEADER = ["Invoice Number", "Invoice Date", "Supplier", "Customer", "Subtotal", "Tax", "Total"]
TIMESHEET_HEADER = ["Caregiver", "Date", "Hours", "Rate", "Amount"]
BILLING_SUMMARY_HEADER = ["Supplier", "Invoice Count", "Total Billed"]

# Pre-generated via xlwt (not available in the backend's own dependency set
# -- xlwt is only ever needed to *write* the legacy XLS format, which this
# project never does in production code, only in eval/ fixture generation
# and this one test). Committed once rather than adding xlwt as a backend
# requirement just to generate a file inline at test time.
FIXTURES_DIR = Path(__file__).parent.parent / "fixtures" / "spreadsheets"
SINGLE_SHEET_XLS = FIXTURES_DIR / "single_sheet_ledger.xls"

# Every upload in this module uses this filename prefix so the cleanup
# fixture below can delete exactly this module's rows, regardless of
# which other tests ran before/after.
TEST_FILENAME_PREFIX = "m7_spreadsheet_pipeline_test_"


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test", timeout=30.0) as c:
        yield c
    # Teardown: the single static XLS fixture (SINGLE_SHEET_XLS) is
    # byte-identical across every test run, so without this cleanup a
    # second run's upload of it would be deduped to DUPLICATE and never
    # reach COMPLETED -- verified live this reproduced consistently
    # across two consecutive full-suite runs. Deleting by this module's
    # filename prefix (not a blanket wipe) keeps this scoped to tests
    # that actually ran here.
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


async def _get_invoices(client: AsyncClient, document_id: str) -> list[dict]:
    response = await client.get(f"/api/documents/{document_id}/invoices", headers={"X-API-Key": API_KEY})
    assert response.status_code == 200
    return response.json()["items"]


def _unique_invoice_number(prefix: str) -> str:
    """ingest.py's duplicate detection is by content hash, scoped globally
    and forever (not reset between test runs, matching make test's design
    against the persistent compose postgres) -- a fixture with the exact
    same bytes as a prior run's upload short-circuits to DUPLICATE and
    never reaches COMPLETED. Verified live: re-running this suite twice
    back-to-back reproduced this exact failure on every byte-identical
    fixture. Each invoice number is salted with a fresh uuid so every test
    run's content is genuinely new."""
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _build_three_sheet_xlsx() -> bytes:
    """AP-Ledger-shaped + Timesheet-shaped + Billing-Summary-shaped
    sheets, mirroring the real ledger.xlsx's structure."""
    inv1, inv2 = _unique_invoice_number("INV-1001"), _unique_invoice_number("INV-1002")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "AP Ledger"
    ws.append(AP_LEDGER_HEADER)
    ws.append([inv1, "2026-10-19", "Acme Co", "Beta Inc", 90.00, 10.00, 100.00])
    ws.append([inv2, "2026-10-20", "Acme Co", "Gamma LLC", 190.00, 19.00, 209.00])

    ws2 = wb.create_sheet("Caregiver Timesheets")
    ws2.append(TIMESHEET_HEADER)
    ws2.append(["Jane Doe", "2026-10-01", 4, 25.0, 100.0])
    ws2.append(["John Roe", "2026-10-02", 6, 22.5, 135.0])

    ws3 = wb.create_sheet("Billing Summary")
    ws3.append(BILLING_SUMMARY_HEADER)
    ws3.append(["Acme Co", 2, 309.00])

    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue(), inv1, inv2


def _build_csv(delimiter: str, supplier_name: str = "Acme Co") -> tuple[bytes, str]:
    invoice_number = _unique_invoice_number("INV-3001")
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=delimiter)
    writer.writerow(AP_LEDGER_HEADER)
    writer.writerow([invoice_number, "2026-11-02", supplier_name, "Beta Inc", "90.00", "10.00", "100.00"])
    return buffer.getvalue().encode("utf-8"), invoice_number


def _build_formula_cell_xlsx() -> tuple[bytes, str]:
    invoice_number = _unique_invoice_number("INV-4001")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "AP Ledger"
    ws.append(AP_LEDGER_HEADER)
    # Subtotal is a formula openpyxl never calculates -- data_only=True
    # reads it back as None, the FORMULA_NOT_CALCULATED case.
    ws.append([invoice_number, "2026-11-03", "Acme Co", "Beta Inc", "=50+40", 10.00, 100.00])
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue(), invoice_number


async def test_three_sheet_xlsx_routes_each_sheet_correctly(client):
    xlsx_bytes, inv1, inv2 = _build_three_sheet_xlsx()
    document_id = await _upload(
        client,
        f"{TEST_FILENAME_PREFIX}three_sheet.xlsx",
        xlsx_bytes,
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    detail = await _wait_for_terminal_status(client, document_id)
    assert detail["status"] == "COMPLETED"
    assert detail["total_pages"] == 3
    assert detail["extraction_tier"] == "SPREADSHEET"

    invoices = await _get_invoices(client, document_id)
    assert len(invoices) == 3

    ap_ledger_invoices = [inv for inv in invoices if inv["invoice_number"] is not None]
    assert {inv["invoice_number"] for inv in ap_ledger_invoices} == {inv1, inv2}
    for inv in ap_ledger_invoices:
        assert inv["extraction_method"] == "SPREADSHEET"
        assert inv["source_sheet"] == "AP Ledger"

    timesheet_invoice = next(inv for inv in invoices if inv["invoice_number"] is None)
    assert timesheet_invoice["source_sheet"] == "Caregiver Timesheets"
    assert len(timesheet_invoice["line_items"]) == 2
    descriptions = {item["description"] for item in timesheet_invoice["line_items"]}
    assert descriptions == {"Jane Doe", "John Roe"}
    jane = next(item for item in timesheet_invoice["line_items"] if item["description"] == "Jane Doe")
    assert Decimal(jane["quantity"]) == Decimal("4.0000")
    assert Decimal(jane["unit_price"]) == Decimal("25.0000")
    assert Decimal(jane["line_total"]) == Decimal("100.00")

    # Billing Summary produced zero extracted_invoices rows (decision #5)
    # but all three sheets are present in document_pages for search.
    assert not any(inv.get("source_sheet") == "Billing Summary" for inv in invoices)

    page_response = await client.get(
        f"/api/documents/{document_id}/pages/3", headers={"X-API-Key": API_KEY}
    )
    assert page_response.status_code == 200
    page = page_response.json()
    assert page["sheet_name"] == "Billing Summary"
    assert "Total Billed" in page["raw_text"]


async def test_xls_single_sheet_ledger_extracts_correctly(client):
    xls_bytes = SINGLE_SHEET_XLS.read_bytes()
    document_id = await _upload(
        client, f"{TEST_FILENAME_PREFIX}single_sheet.xls", xls_bytes, "application/vnd.ms-excel"
    )
    detail = await _wait_for_terminal_status(client, document_id)
    assert detail["status"] == "COMPLETED"

    invoices = await _get_invoices(client, document_id)
    assert len(invoices) == 1
    assert invoices[0]["invoice_number"] == "INV-2001"
    assert invoices[0]["total"] == "55.00"
    assert invoices[0]["invoice_date"] == "2026-11-01"


@pytest.mark.parametrize("delimiter", [",", ";"])
async def test_csv_delimiter_variants_parse_correctly(client, delimiter):
    csv_bytes, invoice_number = _build_csv(delimiter)
    document_id = await _upload(
        client, f"{TEST_FILENAME_PREFIX}ledger_{delimiter}.csv", csv_bytes, "text/csv"
    )
    detail = await _wait_for_terminal_status(client, document_id)
    assert detail["status"] == "COMPLETED"

    invoices = await _get_invoices(client, document_id)
    assert len(invoices) == 1
    assert invoices[0]["invoice_number"] == invoice_number
    assert invoices[0]["total"] == "100.00"
    assert invoices[0]["supplier_name"] == "Acme Co"


async def test_latin1_csv_with_real_non_ascii_content_decodes_correctly(client):
    supplier = "Riverside Médical Distributors"
    invoice_number = _unique_invoice_number("INV-5001")
    csv_text = (
        ",".join(AP_LEDGER_HEADER)
        + "\n"
        + f"{invoice_number},2026-11-04,{supplier},Beta Inc,90.00,10.00,100.00\n"
    )
    csv_bytes = csv_text.encode("latin-1")
    document_id = await _upload(client, f"{TEST_FILENAME_PREFIX}ledger_latin1.csv", csv_bytes, "text/csv")
    detail = await _wait_for_terminal_status(client, document_id)
    assert detail["status"] == "COMPLETED"

    invoices = await _get_invoices(client, document_id)
    assert len(invoices) == 1
    assert invoices[0]["supplier_name"] == supplier


async def test_formula_cell_without_cache_produces_null_field_and_warning(client):
    """No validation_issues API exists yet (M8) -- queried directly via
    the ORM, matching how test_pipeline.py's idempotency test reaches
    past the API layer when the API doesn't expose what's being
    checked."""
    from sqlalchemy import select

    from app.database import AsyncSessionLocal
    from app.models import ValidationIssue

    xlsx_bytes, invoice_number = _build_formula_cell_xlsx()
    document_id = await _upload(
        client,
        f"{TEST_FILENAME_PREFIX}formula_cell.xlsx",
        xlsx_bytes,
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    detail = await _wait_for_terminal_status(client, document_id)
    assert detail["status"] == "COMPLETED"

    invoices = await _get_invoices(client, document_id)
    assert len(invoices) == 1
    invoice = invoices[0]
    assert invoice["invoice_number"] == invoice_number
    assert invoice["subtotal"] is None  # formula cell, never calculated by openpyxl
    # FORMULA_NOT_CALCULATED is a WARNING per SPEC §8's table, not an
    # ERROR/CRITICAL -- on its own it does not set requires_manual_review
    # (that flag now comes from the real validator, M8, not the old
    # inline "any formula warning" heuristic this test originally
    # asserted against).
    assert invoice["requires_manual_review"] is False

    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(ValidationIssue).where(ValidationIssue.document_id == document_id)
        )
        issues = result.scalars().all()
    assert any(
        issue.rule_code == "FORMULA_NOT_CALCULATED" and issue.field_name == "subtotal" for issue in issues
    )


async def test_parse_spreadsheet_rerun_is_idempotent(client):
    """Re-running parse_spreadsheet for an already-processed document must
    not create duplicate document_pages/extracted_invoices rows (SPEC
    §13), mirroring test_pipeline.py's page-upsert idempotency check."""
    from sqlalchemy import func, select

    from app.database import AsyncSessionLocal
    from app.models import DocumentPage, ExtractedInvoice
    from app.workers.tasks import parse_spreadsheet

    xlsx_bytes, _inv1, _inv2 = _build_three_sheet_xlsx()
    document_id = await _upload(
        client,
        f"{TEST_FILENAME_PREFIX}idempotency_test.xlsx",
        xlsx_bytes,
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    await _wait_for_terminal_status(client, document_id)

    invoices_before = await _get_invoices(client, document_id)
    invoice_ids_before = {inv["id"] for inv in invoices_before}

    parse_spreadsheet.apply(args=(document_id,)).get()
    await asyncio.sleep(2)  # the chord's fan-out tasks run async even via .apply()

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

    assert page_count == 3
    assert invoice_count == 3

    invoices_after = await _get_invoices(client, document_id)
    invoice_ids_after = {inv["id"] for inv in invoices_after}
    assert invoice_ids_after == invoice_ids_before
