-- Document Intelligence System schema v1
-- Applied by Alembic migration 0001_initial, which executes this file.
-- Conventions:
--   money      = NUMERIC (Decimal in Python, never float)
--   bboxes     = normalized [x1, y1, x2, y2] in 0..1, relative to the page image the viewer shows
--   enums      = VARCHAR + CHECK, mirrored in app/constants.py
--   unknown    = NULL. Nothing is defaulted that the document did not state (e.g. currency).

CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

CREATE OR REPLACE FUNCTION set_updated_at() RETURNS trigger AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- ---------------------------------------------------------------------------
-- 1. documents: one row per uploaded file (including rejected ones)
-- ---------------------------------------------------------------------------
CREATE TABLE documents (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    batch_id            UUID,
    filename            VARCHAR(512) NOT NULL,
    mime_type           VARCHAR(128) NOT NULL,
    file_kind           VARCHAR(16)  NOT NULL
                        CHECK (file_kind IN ('PDF','IMAGE','XLSX','XLS','CSV','UNKNOWN')),
    file_size_bytes     BIGINT NOT NULL CHECK (file_size_bytes >= 0),
    file_hash_sha256    CHAR(64) NOT NULL,
    storage_path        TEXT NOT NULL,
    duplicate_of        UUID REFERENCES documents(id) ON DELETE SET NULL,
    status              VARCHAR(32) NOT NULL DEFAULT 'QUEUED'
                        CHECK (status IN ('QUEUED','PROCESSING','COMPLETED','NEEDS_REVIEW',
                                          'FAILED','CORRUPTED','DUPLICATE')),
    pipeline_stage      VARCHAR(32)
                        CHECK (pipeline_stage IN ('INGEST','PAGE_EXTRACTION','SEGMENTATION',
                                                  'FIELD_EXTRACTION','VALIDATION','INDEXING','DONE')),
    extraction_tier     VARCHAR(16)
                        CHECK (extraction_tier IN ('DIGITAL','OCR','MIXED','SPREADSHEET')),
    total_pages         INT NOT NULL DEFAULT 0,
    processed_pages     INT NOT NULL DEFAULT 0,
    failed_pages        INT NOT NULL DEFAULT 0,
    attempt_count       INT NOT NULL DEFAULT 0,
    llm_input_tokens    INT NOT NULL DEFAULT 0,
    llm_output_tokens   INT NOT NULL DEFAULT 0,
    estimated_cost_usd  NUMERIC(10,6) NOT NULL DEFAULT 0,
    processing_time_ms  INT,
    error_reason        TEXT,
    started_at          TIMESTAMPTZ,
    completed_at        TIMESTAMPTZ,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_documents_hash    ON documents(file_hash_sha256);
CREATE INDEX idx_documents_status  ON documents(status);
CREATE INDEX idx_documents_batch   ON documents(batch_id);
CREATE INDEX idx_documents_created ON documents(created_at DESC);
CREATE TRIGGER trg_documents_updated BEFORE UPDATE ON documents
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- ---------------------------------------------------------------------------
-- 2. document_pages: one row per PDF page / image frame / spreadsheet row window
-- ---------------------------------------------------------------------------
CREATE TABLE document_pages (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id         UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    page_number         INT NOT NULL,                 -- 1-based
    sheet_name          VARCHAR(255),                 -- spreadsheets only
    row_start           INT,                          -- spreadsheets: row window (keeps tsvector < 1 MB)
    row_end             INT,
    extraction_tier     VARCHAR(16) CHECK (extraction_tier IN ('DIGITAL','OCR','SPREADSHEET')),
    raw_text            TEXT,
    layout_blocks       JSONB NOT NULL DEFAULT '[]'::jsonb,  -- [{"text","bbox":[x1,y1,x2,y2],"conf"}]
    ocr_confidence      NUMERIC(5,4),
    deskew_angle        NUMERIC(6,2),
    display_image_path  TEXT,                         -- OCR pages: the preprocessed image (bboxes match it)
    status              VARCHAR(16) NOT NULL DEFAULT 'PENDING'
                        CHECK (status IN ('PENDING','DONE','FAILED')),
    error_reason        TEXT,
    processing_ms       INT,
    search_tsv          TSVECTOR GENERATED ALWAYS AS
                        (to_tsvector('english', COALESCE(raw_text, ''))) STORED,
    embedding           VECTOR(384),                  -- bge-small-en-v1.5, or OpenAI with dimensions=384
    UNIQUE (document_id, page_number)
);
CREATE INDEX idx_pages_tsv       ON document_pages USING GIN (search_tsv);
CREATE INDEX idx_pages_embedding ON document_pages USING hnsw (embedding vector_cosine_ops);
CREATE INDEX idx_pages_failed    ON document_pages(document_id) WHERE status = 'FAILED';

-- ---------------------------------------------------------------------------
-- 3. extracted_invoices: one row per invoice segment (a 1,000-page bundle -> many rows)
-- ---------------------------------------------------------------------------
CREATE TABLE extracted_invoices (
    id                        UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id               UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    segment_index             INT NOT NULL DEFAULT 0,
    source_page_start         INT NOT NULL DEFAULT 1,
    source_page_end           INT NOT NULL DEFAULT 1,
    source_sheet              VARCHAR(255),
    invoice_number            VARCHAR(128),
    normalized_invoice_number VARCHAR(128) GENERATED ALWAYS AS
        (NULLIF(UPPER(REGEXP_REPLACE(COALESCE(invoice_number, ''), '[^A-Za-z0-9]', '', 'g')), '')) STORED,
    invoice_date              DATE,
    supplier_name             VARCHAR(255),
    normalized_supplier       VARCHAR(255),           -- set by app: lowercase, no punctuation / legal suffixes
    customer_name             VARCHAR(255),
    currency                  CHAR(3),                -- ISO 4217. NULL when not stated. Never defaulted.
    subtotal                  NUMERIC(14,2),
    tax                       NUMERIC(14,2),
    total                     NUMERIC(14,2),
    extraction_method         VARCHAR(16)
                              CHECK (extraction_method IN ('HEURISTIC','LLM','HYBRID','SPREADSHEET','MANUAL')),
    overall_confidence        NUMERIC(5,4),
    field_metadata            JSONB NOT NULL DEFAULT '{}'::jsonb,  -- per field: confidence, method, page, bbox, evidence
    requires_manual_review    BOOLEAN NOT NULL DEFAULT FALSE,
    is_manually_verified      BOOLEAN NOT NULL DEFAULT FALSE,
    verified_by               VARCHAR(128),
    verified_at               TIMESTAMPTZ,
    created_at                TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at                TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (document_id, segment_index)
);
CREATE INDEX idx_invoices_dup_key       ON extracted_invoices(normalized_invoice_number, normalized_supplier);
CREATE INDEX idx_invoices_number_trgm   ON extracted_invoices USING GIN (invoice_number gin_trgm_ops);
CREATE INDEX idx_invoices_supplier_trgm ON extracted_invoices USING GIN (supplier_name gin_trgm_ops);
CREATE INDEX idx_invoices_date          ON extracted_invoices(invoice_date);
CREATE INDEX idx_invoices_total         ON extracted_invoices(total);
CREATE INDEX idx_invoices_review        ON extracted_invoices(document_id) WHERE requires_manual_review;
CREATE TRIGGER trg_invoices_updated BEFORE UPDATE ON extracted_invoices
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

-- ---------------------------------------------------------------------------
-- 4. invoice_line_items
-- ---------------------------------------------------------------------------
CREATE TABLE invoice_line_items (
    id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    invoice_id   UUID NOT NULL REFERENCES extracted_invoices(id) ON DELETE CASCADE,
    line_order   INT NOT NULL,
    description  TEXT,
    quantity     NUMERIC(12,4),
    unit_price   NUMERIC(14,4),
    line_total   NUMERIC(14,2),
    source_page  INT,
    confidence   NUMERIC(5,4),
    bbox         JSONB,          -- {"page": n, "bbox": [...]} or {"sheet": "...", "row": r}
    UNIQUE (invoice_id, line_order)
);

-- ---------------------------------------------------------------------------
-- 5. validation_issues
-- ---------------------------------------------------------------------------
CREATE TABLE validation_issues (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id     UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    invoice_id      UUID REFERENCES extracted_invoices(id) ON DELETE CASCADE,
    line_item_id    UUID REFERENCES invoice_line_items(id) ON DELETE CASCADE,
    rule_code       VARCHAR(64) NOT NULL,
    severity        VARCHAR(16) NOT NULL DEFAULT 'ERROR'
                    CHECK (severity IN ('INFO','WARNING','ERROR','CRITICAL')),
    field_name      VARCHAR(64),
    expected_value  TEXT,
    actual_value    TEXT,
    message         TEXT NOT NULL,
    is_resolved     BOOLEAN NOT NULL DEFAULT FALSE,
    resolved_by     VARCHAR(128),
    resolved_at     TIMESTAMPTZ,
    resolution_note TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_issues_document ON validation_issues(document_id);
CREATE INDEX idx_issues_invoice  ON validation_issues(invoice_id);
CREATE INDEX idx_issues_open     ON validation_issues(severity) WHERE NOT is_resolved;

-- ---------------------------------------------------------------------------
-- 6. cross_verifications: PDF<->PDF and PDF<->spreadsheet reconciliation runs
-- ---------------------------------------------------------------------------
CREATE TABLE cross_verifications (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    source_document_id  UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    target_document_id  UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    match_status        VARCHAR(32) NOT NULL
                        CHECK (match_status IN ('MATCHED','PARTIAL','MISMATCH','NO_MATCH')),
    matched_count       INT NOT NULL DEFAULT 0,
    discrepancy_count   INT NOT NULL DEFAULT 0,
    parameters          JSONB NOT NULL DEFAULT '{}'::jsonb,   -- tolerances used
    discrepancy_summary JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CHECK (source_document_id <> target_document_id)
);
CREATE INDEX idx_xv_source ON cross_verifications(source_document_id);
CREATE INDEX idx_xv_target ON cross_verifications(target_document_id);

-- ---------------------------------------------------------------------------
-- 7. llm_calls: every model call, for cost reporting and prompt versioning
-- ---------------------------------------------------------------------------
CREATE TABLE llm_calls (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id     UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    invoice_id      UUID REFERENCES extracted_invoices(id) ON DELETE SET NULL,
    purpose         VARCHAR(32) NOT NULL
                    CHECK (purpose IN ('INVOICE_EXTRACTION','HEADER_MAPPING','EMBEDDING')),
    provider        VARCHAR(32) NOT NULL,
    model           VARCHAR(128) NOT NULL,
    prompt_version  VARCHAR(32),
    input_tokens    INT NOT NULL DEFAULT 0,
    output_tokens   INT NOT NULL DEFAULT 0,
    latency_ms      INT,
    cost_usd        NUMERIC(10,6) NOT NULL DEFAULT 0,
    status          VARCHAR(16) NOT NULL CHECK (status IN ('OK','ERROR','INVALID_OUTPUT')),
    error           TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_llm_calls_document ON llm_calls(document_id);

-- ---------------------------------------------------------------------------
-- 8. processing_audit_logs: pipeline history + every human correction
-- ---------------------------------------------------------------------------
CREATE TABLE processing_audit_logs (
    id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id  UUID NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    invoice_id   UUID REFERENCES extracted_invoices(id) ON DELETE SET NULL,
    event_type   VARCHAR(64) NOT NULL,   -- INGESTED, INGEST_REJECTED, STAGE_STARTED, STAGE_COMPLETED,
                                         -- PAGE_FAILED, FIELD_CORRECTED, ISSUE_RESOLVED, REPROCESS_REQUESTED, ...
    actor        VARCHAR(128) NOT NULL DEFAULT 'SYSTEM',
    old_values   JSONB,
    new_values   JSONB,
    notes        TEXT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_audit_document ON processing_audit_logs(document_id, created_at);
CREATE INDEX idx_audit_invoice  ON processing_audit_logs(invoice_id);
