"""Pydantic request/response models for the REST API (SPEC §11)."""

import uuid
from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, field_validator

from app.services.ingest import sanitize_filename_for_display


class DocumentUploadResult(BaseModel):
    """One element of POST /documents/upload's response array."""

    model_config = ConfigDict(from_attributes=True)

    document_id: uuid.UUID
    filename: str
    status: str
    duplicate_of: uuid.UUID | None = None
    error_reason: str | None = None

    @field_validator("filename")
    @classmethod
    def _sanitize_filename(cls, value: str) -> str:
        return sanitize_filename_for_display(value)


class UploadBatchResponse(BaseModel):
    batch_id: uuid.UUID
    results: list[DocumentUploadResult]


class DocumentListItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    batch_id: uuid.UUID | None
    filename: str
    file_kind: str
    status: str
    total_pages: int
    created_at: datetime

    @field_validator("filename")
    @classmethod
    def _sanitize_filename(cls, value: str) -> str:
        return sanitize_filename_for_display(value)


class DocumentListResponse(BaseModel):
    items: list[DocumentListItem]
    total: int
    limit: int
    offset: int


class DocumentDetail(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    batch_id: uuid.UUID | None
    filename: str
    mime_type: str
    file_kind: str
    file_size_bytes: int
    file_hash_sha256: str
    duplicate_of: uuid.UUID | None
    status: str
    pipeline_stage: str | None
    extraction_tier: str | None
    total_pages: int
    processed_pages: int
    failed_pages: int
    attempt_count: int
    estimated_cost_usd: Decimal
    processing_time_ms: int | None
    error_reason: str | None
    started_at: datetime | None
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime

    @field_validator("filename")
    @classmethod
    def _sanitize_filename(cls, value: str) -> str:
        return sanitize_filename_for_display(value)


class ReprocessResponse(BaseModel):
    document_id: uuid.UUID
    mode: str  # "default" or "full"
    attempt_count: int
    message: str | None = None


class ApiError(BaseModel):
    """Error envelope shape per CLAUDE.md conventions."""

    code: str
    message: str
    details: dict = {}


class DocumentPageDetail(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    page_number: int
    sheet_name: str | None
    row_start: int | None
    row_end: int | None
    extraction_tier: str | None
    raw_text: str | None
    layout_blocks: list[dict]
    # Confidence score and rotation angle, not currency -- expose as float so
    # API clients get a JSON number, not Pydantic's default string-safe
    # Decimal serialization (verified live: broke a `> 0.8` comparison in a
    # test). The DB column stays NUMERIC/Decimal; this is an API-boundary cast.
    ocr_confidence: float | None
    deskew_angle: float | None
    status: str
    error_reason: str | None


class LineItemDetail(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    line_order: int
    description: str | None
    quantity: Decimal | None
    unit_price: Decimal | None
    line_total: Decimal | None
    source_page: int | None
    confidence: float | None
    bbox: dict | None


class InvoiceDetail(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    document_id: uuid.UUID
    segment_index: int
    source_page_start: int
    source_page_end: int
    source_sheet: str | None
    invoice_number: str | None
    invoice_date: date | None
    supplier_name: str | None
    customer_name: str | None
    currency: str | None
    subtotal: Decimal | None
    tax: Decimal | None
    total: Decimal | None
    extraction_method: str | None
    overall_confidence: float | None
    field_metadata: dict
    requires_manual_review: bool
    is_manually_verified: bool
    line_items: list[LineItemDetail]


class InvoiceListResponse(BaseModel):
    items: list[InvoiceDetail]


class LineItemCorrection(BaseModel):
    """Identifies an existing line item by its line_order; only fields
    actually present in the request body are applied (exclude_unset)."""

    line_order: int
    description: str | None = None
    quantity: Decimal | None = None
    unit_price: Decimal | None = None
    line_total: Decimal | None = None


class InvoiceCorrection(BaseModel):
    """PATCH /invoices/{id} (SPEC §8/§11): partial correction. Only
    fields actually present in the request body are applied -- this is
    not InvoiceDetail's full shape, deliberately narrower (no id/
    document_id/segment_index/field_metadata, which are not user-editable)."""

    invoice_number: str | None = None
    invoice_date: date | None = None
    supplier_name: str | None = None
    customer_name: str | None = None
    currency: str | None = None
    subtotal: Decimal | None = None
    tax: Decimal | None = None
    total: Decimal | None = None
    line_items: list[LineItemCorrection] | None = None
    verify: bool = False


class ValidationIssueOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    document_id: uuid.UUID
    invoice_id: uuid.UUID | None
    line_item_id: uuid.UUID | None
    rule_code: str
    severity: str
    field_name: str | None
    expected_value: str | None
    actual_value: str | None
    message: str
    is_resolved: bool
    resolved_by: str | None
    resolved_at: datetime | None
    resolution_note: str | None
    created_at: datetime


class ValidationIssueListResponse(BaseModel):
    items: list[ValidationIssueOut]
    total: int
    limit: int
    offset: int


class ResolveIssueRequest(BaseModel):
    resolution_note: str


class AuditLogEntry(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    document_id: uuid.UUID
    invoice_id: uuid.UUID | None
    event_type: str
    actor: str
    old_values: dict | None
    new_values: dict | None
    notes: str | None
    created_at: datetime


class AuditLogResponse(BaseModel):
    items: list[AuditLogEntry]


class SearchResultOut(BaseModel):
    document_id: uuid.UUID
    filename: str
    file_kind: str
    page_number: int
    invoice_id: uuid.UUID | None
    invoice_number: str | None
    supplier_name: str | None
    total: Decimal | None
    score: float
    ranks: dict[str, int]
    snippet: str | None


class SearchResponse(BaseModel):
    items: list[SearchResultOut]
    # SPEC's RRF fusion runs each ranker CTE with its own inner LIMIT
    # (needed for the HNSW index) -- there's no cheap, natural "total
    # matches" number without an expensive full scan that would defeat
    # the entire point of that inner LIMIT. See PROGRESS.md's M9 known
    # limitations.


class CrossVerifyRequest(BaseModel):
    source_document_id: uuid.UUID
    target_document_id: uuid.UUID
    date_tolerance_days: int | None = None
    total_tolerance: Decimal | None = None


class DiscrepancyOut(BaseModel):
    invoice_number: str | None
    type: str
    field: str | None
    line_order: int | None
    source_value: str | None
    target_value: str | None
    diff: str | None
    severity: str


class CrossVerifyDetail(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    source_document_id: uuid.UUID
    target_document_id: uuid.UUID
    match_status: str
    matched_count: int
    discrepancy_count: int
    parameters: dict
    discrepancy_summary: list[dict]
    created_at: datetime


class CrossVerifyListResponse(BaseModel):
    items: list[CrossVerifyDetail]
    total: int
    limit: int
    offset: int


class StatsResponse(BaseModel):
    total_documents: int
    success_rate: float | None
    needs_review_count: int
    avg_ms_per_page: float | None
    total_llm_cost_usd: Decimal
    total_llm_calls: int
    total_llm_input_tokens: int
    total_llm_output_tokens: int
    documents_resolved_without_llm: int
