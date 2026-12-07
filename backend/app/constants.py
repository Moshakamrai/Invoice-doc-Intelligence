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

# validation_issues.rule_code (SPEC §8's full table). FORMULA_NOT_CALCULATED
# is SPEC §7's own row-handling warning (written by services/spreadsheet.py
# at parse time, before this table existed as a real enum) -- included here
# now that there's a real rule-code registry, not a one-off local constant.
VALIDATION_RULE_CODES = (
    "MISSING_REQUIRED_FIELD",
    "MISSING_OPTIONAL_FIELD",
    "INVALID_NUMERIC",
    "INVALID_DATE",
    "LINE_ITEM_MATH_MISMATCH",
    "SUBTOTAL_MISMATCH",
    "TOTAL_MISMATCH",
    "TAX_RATE_ANOMALY",
    "DUPLICATE_INVOICE",
    "POSSIBLE_DUPLICATE",
    "CURRENCY_UNKNOWN",
    "UNGROUNDED_VALUE",
    "LOW_CONFIDENCE",
    "FIELD_CONFLICT",
    "PAGE_EXTRACTION_FAILED",
    "LOW_OCR_QUALITY",
    "FORMULA_NOT_CALCULATED",
)

FORMULA_NOT_CALCULATED = "FORMULA_NOT_CALCULATED"

# Fixed severity per rule code, per SPEC §8's table exactly (TOTAL_MISMATCH's
# tax-may-be-missing downgrade to WARNING is a validator-time exception
# handled in code, not representable as a single fixed severity here).
RULE_SEVERITIES = {
    "MISSING_REQUIRED_FIELD": "ERROR",
    "MISSING_OPTIONAL_FIELD": "INFO",
    "INVALID_NUMERIC": "ERROR",
    "INVALID_DATE": "WARNING",
    "LINE_ITEM_MATH_MISMATCH": "ERROR",
    "SUBTOTAL_MISMATCH": "ERROR",
    "TOTAL_MISMATCH": "ERROR",
    "TAX_RATE_ANOMALY": "WARNING",
    "DUPLICATE_INVOICE": "ERROR",
    "POSSIBLE_DUPLICATE": "WARNING",
    "CURRENCY_UNKNOWN": "WARNING",
    "UNGROUNDED_VALUE": "WARNING",
    "LOW_CONFIDENCE": "WARNING",
    "FIELD_CONFLICT": "WARNING",
    "PAGE_EXTRACTION_FAILED": "ERROR",
    "LOW_OCR_QUALITY": "WARNING",
    "FORMULA_NOT_CALCULATED": "WARNING",
}

# Severities that set extracted_invoices.requires_manual_review / flip a
# document's final status away from COMPLETED when any issue is open.
# CRITICAL never appears as a fixed severity above (no rule in the table
# uses it) -- kept here anyway since the DB CHECK constraint and SPEC's own
# "any open ERROR/CRITICAL" wording both allow a future manually-escalated
# issue to use it. See PROGRESS.md's M8 decisions log.
BLOCKING_SEVERITIES = ("ERROR", "CRITICAL")

# ISO 4217 currency codes recognized by the validator's CURRENCY_UNKNOWN rule.
# Deliberately separate from extraction/labels.py's ISO_CURRENCY_CODES, which
# is a small, narrow list of codes the heuristic extractor's free-text search
# looks for directly in document text -- a different scope (what the
# extractor searches for vs. what the validator considers a legitimate code)
# that would be misleading to conflate under one name.
ISO_4217_CODES = (
    "USD", "EUR", "GBP", "JPY", "CHF", "CAD", "AUD", "NZD", "CNY", "HKD",
    "SGD", "SEK", "NOK", "DKK", "PLN", "CZK", "HUF", "RON", "BGN", "ISK",
    "TRY", "RUB", "INR", "IDR", "KRW", "MYR", "PHP", "THB", "VND", "ZAR",
    "MXN", "BRL", "ARS", "CLP", "COP", "PEN", "ILS", "AED", "SAR", "QAR",
    "KWD", "BHD", "OMR", "JOD", "EGP", "NGN", "KES", "GHS", "PKR", "BDT",
    "LKR", "TWD", "UAH", "KZT", "XAF", "XOF",
)
