"""backfill normalized_supplier

normalized_supplier is app-set (schema.sql's own comment: "set by app:
lowercase, no punctuation / legal suffixes"), not DB-generated like
normalized_invoice_number -- every row inserted before M8 has
supplier_name set but normalized_supplier still NULL, which would
silently break DUPLICATE_INVOICE/POSSIBLE_DUPLICATE for them. A one-time
data migration, not a lazy "normalize on first validator touch" trick,
since the lazy approach would leave already-ingested rows unmatched
until something else happens to rewrite them.

Revision ID: 0002_backfill_norm_supplier
Revises: 0001_initial
Create Date: 2026-12-07

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from app.services.extraction.labels import normalize_supplier_name

revision: str = "0002_backfill_norm_supplier"
down_revision: str | None = "0001_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    conn = op.get_bind()
    rows = conn.execute(
        sa.text(
            "SELECT id, supplier_name FROM extracted_invoices "
            "WHERE supplier_name IS NOT NULL AND normalized_supplier IS NULL"
        )
    ).fetchall()
    for row in rows:
        normalized = normalize_supplier_name(row.supplier_name)
        if normalized is not None:
            conn.execute(
                sa.text("UPDATE extracted_invoices SET normalized_supplier = :n WHERE id = :id"),
                {"n": normalized, "id": row.id},
            )


def downgrade() -> None:
    op.execute("UPDATE extracted_invoices SET normalized_supplier = NULL")
