"""Pydantic request/response models for the REST API (SPEC §11)."""

import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict


class DocumentUploadResult(BaseModel):
    """One element of POST /documents/upload's response array."""

    model_config = ConfigDict(from_attributes=True)

    document_id: uuid.UUID
    filename: str
    status: str
    duplicate_of: uuid.UUID | None = None
    error_reason: str | None = None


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


class ApiError(BaseModel):
    """Error envelope shape per CLAUDE.md conventions."""

    code: str
    message: str
    details: dict = {}


class DocumentPageDetail(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    page_number: int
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
