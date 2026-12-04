"""initial schema

Executes db/schema.sql verbatim so that file stays the single source of
truth for the DDL (per CLAUDE.md: "Alembic migration that runs schema.sql").
Later schema changes are new Alembic migrations with their own SQL, not
edits to this file or to schema.sql.

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-05

"""

from collections.abc import Sequence
from pathlib import Path

from alembic import op

revision: str = "0001_initial"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA_SQL_PATH = Path(__file__).resolve().parents[2] / "db" / "schema.sql"


def upgrade() -> None:
    sql = SCHEMA_SQL_PATH.read_text(encoding="utf-8")
    op.execute(sql)


def downgrade() -> None:
    op.execute(
        """
        DROP TABLE IF EXISTS processing_audit_logs CASCADE;
        DROP TABLE IF EXISTS llm_calls CASCADE;
        DROP TABLE IF EXISTS cross_verifications CASCADE;
        DROP TABLE IF EXISTS validation_issues CASCADE;
        DROP TABLE IF EXISTS invoice_line_items CASCADE;
        DROP TABLE IF EXISTS extracted_invoices CASCADE;
        DROP TABLE IF EXISTS document_pages CASCADE;
        DROP TABLE IF EXISTS documents CASCADE;
        DROP FUNCTION IF EXISTS set_updated_at CASCADE;
        """
    )
