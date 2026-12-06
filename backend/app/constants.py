"""Single source of truth for enum-like string values used across the app.

Mirrors the CHECK constraints in db/schema.sql. The frontend copy lives at
frontend/src/lib/constants.ts and must be kept in sync by hand (no shared
build step between the two languages).
"""

# documents.file_kind
FILE_KINDS = ("PDF", "IMAGE", "XLSX", "XLS", "CSV", "UNKNOWN")

# documents.status
DOCUMENT_STATUSES = (
    "QUEUED",
    "PROCESSING",
    "COMPLETED",
    "NEEDS_REVIEW",
    "FAILED",
    "CORRUPTED",
    "DUPLICATE",
)

# documents.pipeline_stage
PIPELINE_STAGES = (
    "INGEST",
    "PAGE_EXTRACTION",
    "SEGMENTATION",
    "FIELD_EXTRACTION",
    "VALIDATION",
    "INDEXING",
    "DONE",
)

# documents.extraction_tier
EXTRACTION_TIERS = ("DIGITAL", "OCR", "MIXED", "SPREADSHEET")

# document_pages.extraction_tier
PAGE_EXTRACTION_TIERS = ("DIGITAL", "OCR", "SPREADSHEET")

# document_pages.status
PAGE_STATUSES = ("PENDING", "DONE", "FAILED")

# extracted_invoices.extraction_method
EXTRACTION_METHODS = ("HEURISTIC", "LLM", "HYBRID", "SPREADSHEET", "MANUAL")

# validation_issues.severity
ISSUE_SEVERITIES = ("INFO", "WARNING", "ERROR", "CRITICAL")

# cross_verifications.match_status
MATCH_STATUSES = ("MATCHED", "PARTIAL", "MISMATCH", "NO_MATCH")

# llm_calls.purpose
LLM_CALL_PURPOSES = ("INVOICE_EXTRACTION", "HEADER_MAPPING", "EMBEDDING")

# llm_calls.status
LLM_CALL_STATUSES = ("OK", "ERROR", "INVALID_OUTPUT")

# Celery queue names (SPEC §1: cpu = render/OCR/parse/segment/validate/embed, io = LLM calls)
QUEUE_CPU = "cpu"
QUEUE_IO = "io"

# The four fields SPEC §8's MISSING_REQUIRED_FIELD rule treats as required.
# Single source of truth for merge.py's overall_confidence (= min over
# exactly these) and the eventual M8 validator, so the same list is never
# hand-typed in two places where it could silently drift.
REQUIRED_INVOICE_FIELDS = ("invoice_number", "invoice_date", "supplier_name", "total")

# SPEC §6.5: field_confidence = method_prior * match_score * source_quality.
# "llm" is unused until M6 -- a constant definition, not executable stub
# logic, so it doesn't trip CLAUDE.md's no-stubs rule.
METHOD_PRIORS = {
    "label_anchored": 0.95,
    "positional": 0.80,
    "llm": 0.90,
}
