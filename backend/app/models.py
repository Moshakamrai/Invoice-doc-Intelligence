"""SQLAlchemy 2.0 ORM models matching backend/db/schema.sql exactly.

schema.sql (applied via Alembic migration 0001_initial) is the source of
truth for the actual DDL — these classes exist so the API and Celery tasks
can read/write rows with type-safe Python objects. If the two drift, fix
schema.sql first and mirror the change here in the same commit.
"""

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    CHAR,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())


def _created_at() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


def _updated_at() -> Mapped[datetime]:
    """documents and extracted_invoices both have a BEFORE UPDATE trigger
    (schema.sql's trg_documents_updated / trg_invoices_updated) that sets
    this to NOW() at the DB level on every UPDATE, regardless of what the
    ORM declares -- onupdate=func.now() here is belt-and-suspenders so the
    ORM layer honestly documents what the DB already does, not the
    mechanism the watchdog actually depends on."""
    return mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class Document(Base):
    __tablename__ = "documents"

    id: Mapped[uuid.UUID] = _uuid_pk()
    batch_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    filename: Mapped[str] = mapped_column(String(512), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(128), nullable=False)
    file_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    file_hash_sha256: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    storage_path: Mapped[str] = mapped_column(Text, nullable=False)
    duplicate_of: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("documents.id", ondelete="SET NULL")
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, server_default="QUEUED")
    pipeline_stage: Mapped[str | None] = mapped_column(String(32))
    extraction_tier: Mapped[str | None] = mapped_column(String(16))
    total_pages: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    processed_pages: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    failed_pages: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    llm_input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    llm_output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    estimated_cost_usd: Mapped[Decimal] = mapped_column(Numeric(10, 6), nullable=False, server_default="0")
    processing_time_ms: Mapped[int | None] = mapped_column(Integer)
    error_reason: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()

    pages: Mapped[list["DocumentPage"]] = relationship(
        back_populates="document", cascade="all, delete-orphan"
    )
    invoices: Mapped[list["ExtractedInvoice"]] = relationship(
        back_populates="document", cascade="all, delete-orphan"
    )

    __table_args__ = (
        CheckConstraint("file_size_bytes >= 0", name="documents_file_size_bytes_check"),
        CheckConstraint(
            "file_kind IN ('PDF','IMAGE','XLSX','XLS','CSV','UNKNOWN')", name="documents_file_kind_check"
        ),
        CheckConstraint(
            "status IN ('QUEUED','PROCESSING','COMPLETED','NEEDS_REVIEW','FAILED','CORRUPTED','DUPLICATE')",
            name="documents_status_check",
        ),
        CheckConstraint(
            "pipeline_stage IN ('INGEST','PAGE_EXTRACTION','SEGMENTATION','FIELD_EXTRACTION',"
            "'VALIDATION','INDEXING','DONE')",
            name="documents_pipeline_stage_check",
        ),
        CheckConstraint(
            "extraction_tier IN ('DIGITAL','OCR','MIXED','SPREADSHEET')",
            name="documents_extraction_tier_check",
        ),
    )


class DocumentPage(Base):
    __tablename__ = "document_pages"

    id: Mapped[uuid.UUID] = _uuid_pk()
    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("documents.id", ondelete="CASCADE"), nullable=False
    )
    page_number: Mapped[int] = mapped_column(Integer, nullable=False)
    sheet_name: Mapped[str | None] = mapped_column(String(255))
    row_start: Mapped[int | None] = mapped_column(Integer)
    row_end: Mapped[int | None] = mapped_column(Integer)
    extraction_tier: Mapped[str | None] = mapped_column(String(16))
    raw_text: Mapped[str | None] = mapped_column(Text)
    layout_blocks: Mapped[list] = mapped_column(JSONB, nullable=False, server_default="[]")
    ocr_confidence: Mapped[Decimal | None] = mapped_column(Numeric(5, 4))
    deskew_angle: Mapped[Decimal | None] = mapped_column(Numeric(6, 2))
    display_image_path: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="PENDING")
    error_reason: Mapped[str | None] = mapped_column(Text)
    processing_ms: Mapped[int | None] = mapped_column(Integer)
    # search_tsv and embedding are DB-managed (generated column / set by the indexing step);
    # intentionally not mapped here to avoid the ORM trying to write search_tsv.

    document: Mapped["Document"] = relationship(back_populates="pages")

    __table_args__ = (
        UniqueConstraint(
            "document_id", "page_number", name="document_pages_document_id_page_number_key"
        ),
        CheckConstraint(
            "extraction_tier IN ('DIGITAL','OCR','SPREADSHEET')", name="document_pages_tier_check"
        ),
        CheckConstraint("status IN ('PENDING','DONE','FAILED')", name="document_pages_status_check"),
    )


class ExtractedInvoice(Base):
    __tablename__ = "extracted_invoices"

    id: Mapped[uuid.UUID] = _uuid_pk()
    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("documents.id", ondelete="CASCADE"), nullable=False
    )
    segment_index: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    source_page_start: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    source_page_end: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    source_sheet: Mapped[str | None] = mapped_column(String(255))
    invoice_number: Mapped[str | None] = mapped_column(String(128))
    # DB-generated (GENERATED ALWAYS AS ... STORED in schema.sql) -- mapped
    # read-only so the ORM can read it back (validator.py's duplicate-check
    # needs it) without ever including it in an INSERT/UPDATE itself. Every
    # real write path uses a raw pg_insert(...).values(...) Core statement
    # that simply never mentions this column, so there is no risk of the
    # ORM trying to write a value Postgres computes itself.
    normalized_invoice_number: Mapped[str | None] = mapped_column(String(128), insert_default=None)
    invoice_date: Mapped[object | None] = mapped_column(Date)
    supplier_name: Mapped[str | None] = mapped_column(String(255))
    normalized_supplier: Mapped[str | None] = mapped_column(String(255))
    customer_name: Mapped[str | None] = mapped_column(String(255))
    currency: Mapped[str | None] = mapped_column(CHAR(3))
    subtotal: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    tax: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    total: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    extraction_method: Mapped[str | None] = mapped_column(String(16))
    overall_confidence: Mapped[Decimal | None] = mapped_column(Numeric(5, 4))
    field_metadata: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")
    requires_manual_review: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    is_manually_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    verified_by: Mapped[str | None] = mapped_column(String(128))
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()

    document: Mapped["Document"] = relationship(back_populates="invoices")
    line_items: Mapped[list["InvoiceLineItem"]] = relationship(
        back_populates="invoice", cascade="all, delete-orphan"
    )

    __table_args__ = (
        UniqueConstraint(
            "document_id", "segment_index", name="extracted_invoices_document_id_segment_index_key"
        ),
        CheckConstraint(
            "extraction_method IN ('HEURISTIC','LLM','HYBRID','SPREADSHEET','MANUAL')",
            name="extracted_invoices_method_check",
        ),
    )


class InvoiceLineItem(Base):
    __tablename__ = "invoice_line_items"

    id: Mapped[uuid.UUID] = _uuid_pk()
    invoice_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("extracted_invoices.id", ondelete="CASCADE"), nullable=False
    )
    line_order: Mapped[int] = mapped_column(Integer, nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    quantity: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    unit_price: Mapped[Decimal | None] = mapped_column(Numeric(14, 4))
    line_total: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    source_page: Mapped[int | None] = mapped_column(Integer)
    confidence: Mapped[Decimal | None] = mapped_column(Numeric(5, 4))
    bbox: Mapped[dict | None] = mapped_column(JSONB)

    invoice: Mapped["ExtractedInvoice"] = relationship(back_populates="line_items")

    __table_args__ = (
        UniqueConstraint("invoice_id", "line_order", name="invoice_line_items_invoice_id_line_order_key"),
    )


class ValidationIssue(Base):
    __tablename__ = "validation_issues"

    id: Mapped[uuid.UUID] = _uuid_pk()
    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("documents.id", ondelete="CASCADE"), nullable=False
    )
    invoice_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("extracted_invoices.id", ondelete="CASCADE")
    )
    line_item_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("invoice_line_items.id", ondelete="CASCADE")
    )
    rule_code: Mapped[str] = mapped_column(String(64), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False, server_default="ERROR")
    field_name: Mapped[str | None] = mapped_column(String(64))
    expected_value: Mapped[str | None] = mapped_column(Text)
    actual_value: Mapped[str | None] = mapped_column(Text)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    is_resolved: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    resolved_by: Mapped[str | None] = mapped_column(String(128))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolution_note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()

    __table_args__ = (
        CheckConstraint(
            "severity IN ('INFO','WARNING','ERROR','CRITICAL')", name="validation_issues_severity_check"
        ),
    )


class CrossVerification(Base):
    __tablename__ = "cross_verifications"

    id: Mapped[uuid.UUID] = _uuid_pk()
    source_document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("documents.id", ondelete="CASCADE"), nullable=False
    )
    target_document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("documents.id", ondelete="CASCADE"), nullable=False
    )
    match_status: Mapped[str] = mapped_column(String(32), nullable=False)
    matched_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    discrepancy_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    parameters: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")
    discrepancy_summary: Mapped[list] = mapped_column(JSONB, nullable=False, server_default="[]")
    created_at: Mapped[datetime] = _created_at()

    __table_args__ = (
        CheckConstraint(
            "match_status IN ('MATCHED','PARTIAL','MISMATCH','NO_MATCH')",
            name="cross_verifications_status_check",
        ),
        CheckConstraint(
            "source_document_id <> target_document_id", name="cross_verifications_distinct_check"
        ),
    )


class LlmCall(Base):
    __tablename__ = "llm_calls"

    id: Mapped[uuid.UUID] = _uuid_pk()
    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("documents.id", ondelete="CASCADE"), nullable=False
    )
    invoice_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("extracted_invoices.id", ondelete="SET NULL")
    )
    purpose: Mapped[str] = mapped_column(String(32), nullable=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    model: Mapped[str] = mapped_column(String(128), nullable=False)
    prompt_version: Mapped[str | None] = mapped_column(String(32))
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(10, 6), nullable=False, server_default="0")
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()

    __table_args__ = (
        CheckConstraint(
            "purpose IN ('INVOICE_EXTRACTION','HEADER_MAPPING','EMBEDDING')", name="llm_calls_purpose_check"
        ),
        CheckConstraint("status IN ('OK','ERROR','INVALID_OUTPUT')", name="llm_calls_status_check"),
    )


class ProcessingAuditLog(Base):
    __tablename__ = "processing_audit_logs"

    id: Mapped[uuid.UUID] = _uuid_pk()
    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("documents.id", ondelete="CASCADE"), nullable=False
    )
    invoice_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("extracted_invoices.id", ondelete="SET NULL")
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    actor: Mapped[str] = mapped_column(String(128), nullable=False, server_default="SYSTEM")
    old_values: Mapped[dict | None] = mapped_column(JSONB)
    new_values: Mapped[dict | None] = mapped_column(JSONB)
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()
