"""Invoice export (SPEC §11 `/invoices/export`, §14 CSV formula-injection
escaping). Reuses search_svc.py's SearchFilters/build_filter_sql --
export is a plain filtered list over extracted_invoices, no ranking, no
query string.
"""

import csv
import io
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.search_svc import SearchFilters, build_filter_sql

FORMULA_INJECTION_LEAD_CHARS = ("=", "+", "-", "@")

EXPORT_COLUMNS = (
    "invoice_number",
    "supplier_name",
    "customer_name",
    "invoice_date",
    "currency",
    "subtotal",
    "tax",
    "total",
    "requires_manual_review",
    "extraction_method",
    "filename",
    "file_kind",
    "status",
)


def escape_csv_formula_cell(value: str) -> str:
    """SPEC §14: 'CSV cells starting with = + - @ are escaped.' Applied to
    every string cell uniformly (Decision D6) -- a leading single quote
    neutralizes the formula without altering the visible value in any
    spreadsheet application that opens the file."""
    if value and value[0] in FORMULA_INJECTION_LEAD_CHARS:
        return "'" + value
    return value


def _serialize_cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, Decimal):
        return str(value)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


async def fetch_invoice_export_rows(session: AsyncSession, *, filters: SearchFilters) -> list[dict]:
    """Loads the flat row set shared by both the CSV and JSON export
    paths -- a plain filtered join over extracted_invoices/documents, no
    ranking, no CTEs (export has no query string, unlike search_svc's
    run_search)."""
    filter_sql, params = build_filter_sql(filters, document_alias="d", invoice_alias="i")
    sql = f"""
        SELECT
            i.invoice_number, i.supplier_name, i.customer_name, i.invoice_date,
            i.currency, i.subtotal, i.tax, i.total, i.requires_manual_review,
            i.extraction_method, d.filename, d.file_kind, d.status
        FROM extracted_invoices i
        JOIN documents d ON d.id = i.document_id
        WHERE 1=1 {filter_sql}
        ORDER BY d.created_at DESC, i.segment_index
    """
    result = await session.execute(text(sql), params)
    return [dict(row) for row in result.mappings().all()]


def rows_to_csv(rows: list[dict]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(EXPORT_COLUMNS)
    for row in rows:
        writer.writerow(
            [escape_csv_formula_cell(_serialize_cell(row[col])) for col in EXPORT_COLUMNS]
        )
    return buffer.getvalue()


def rows_to_json(rows: list[dict]) -> list[dict]:
    return [{col: _serialize_cell(row[col]) for col in EXPORT_COLUMNS} for row in rows]
