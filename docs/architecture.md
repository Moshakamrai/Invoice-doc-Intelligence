# Architecture

Full behavior spec: [`SPEC.md`](SPEC.md). This doc is the "how it's
wired together" view: service topology, pipeline flow, and the
database schema.

## Service topology

```mermaid
flowchart LR
  B[Browser] --> FE[Next.js<br/>/api proxy adds API key]
  FE --> API[FastAPI]
  API -->|stream + sha256| FS[(appdata volume /data)]
  API --> PG[(Postgres 16<br/>pgvector + pg_trgm)]
  API -->|enqueue| RQ[(Redis<br/>broker + pub/sub)]
  RQ --> WC[worker-cpu<br/>render, OCR, parse,<br/>segment, validate, embed]
  RQ --> WI[worker-io<br/>LLM extraction]
  WC --> PG
  WI --> PG
  WC --> FS
  WC -->|progress| RQ
  WI -->|progress| RQ
  RQ -->|SSE| API
  WI -.->|optional| LLM[(OpenAI-compatible LLM<br/>OpenAI / Ollama / none)]
```

| Service | Image / command | Notes |
|---|---|---|
| postgres | `pgvector/pgvector:pg16` | volume `pgdata`, healthcheck `pg_isready` |
| redis | `redis:7-alpine` | broker, result backend, pub/sub |
| backend | uvicorn | runs `alembic upgrade head` then starts; seeds demo data if empty |
| worker-cpu | `celery -Q cpu`, prefork, `-B` for beat | CPU-bound: render, OCR, parse, segment, validate, embed |
| worker-io | `celery -Q io`, threads pool, concurrency 8 | network-bound: LLM calls |
| frontend | `next start` | proxies `/api/*` (including SSE streaming), injects the API key server-side |

**Why two queues:** OCR is CPU-bound; LLM calls wait on the network.
Separate pools scale independently, so a slow LLM call never starves
OCR throughput.

**Storage on the shared `/data` volume:**
- `/data/uploads/{sha[:2]}/{sha}.{ext}` — content-addressed originals
  (the user's filename never becomes a path, avoiding traversal/
  collision issues; also gives free content-hash deduplication).
- `/data/renders/{document_id}/{page}.png` — viewer images (lazy for
  digital pages, written during OCR for scanned pages).

**LLM (optional, off by default):** `LLM_PROVIDER=none` means zero
external calls — the heuristic extractor alone resolves every field,
with grounding verification as the safety net. Setting
`LLM_PROVIDER=ollama` with a local Ollama instance (`LLM_BASE_URL=
http://host.docker.internal:11434/v1`) turns on the second-stage LLM
cascade, called only when the heuristic stage's own confidence is
below `REVIEW_CONFIDENCE_THRESHOLD`.

## Pipeline flow

```text
POST /api/documents/upload
  -> gatekeeper (in request, fast, no full parse)
  -> documents row (QUEUED or CORRUPTED/FAILED/DUPLICATE)
  -> process_document.delay(id)

process_document [cpu queue]
  PDF / IMAGE:  plan page batches of PAGE_BATCH_SIZE (20)
                chord( extract_page_batch(doc, start, end) x N ) -> after_pages
  XLSX/XLS/CSV: parse_spreadsheet -> after_fields

after_pages [cpu]:  segment_document
                    chord( extract_invoice(doc, segment) [io queue] x M ) -> after_fields
after_fields [cpu]: validate_document -> index_document (embeddings) -> finalize_document
```

- Every step sets `documents.pipeline_stage` and publishes progress
  over Redis pub/sub, relayed to the browser as SSE.
- A 1,000-page document fans out into ~50 batch tasks (chord members),
  not 1,000 — keeps Celery's chord bookkeeping bounded regardless of
  document size.
- Final status: `COMPLETED` (no open ERROR/CRITICAL validation
  issues), `NEEDS_REVIEW` (any invoice flagged for review, or any page
  failed), `FAILED` (unrecoverable, or >50% of pages failed).
  `CORRUPTED`/`DUPLICATE` only ever come from the upload-time
  gatekeeper, never from later pipeline stages.

### Field extraction cascade (the core anti-hallucination path)

```mermaid
flowchart TD
  P[Page text + layout_blocks] --> H[Heuristic extractor<br/>label-anchored + positional]
  H --> G1{Grounded?<br/>evidence found + value matches}
  G1 -->|yes, high confidence| M[Merge]
  G1 -->|no, or low confidence| L[LLM extractor<br/>only if LLM_PROVIDER != none]
  L --> G2{Grounded?}
  G2 -->|yes| M
  G2 -->|no| N[Field = null<br/>+ rejected_ungrounded]
  N --> M
  M --> V[validation_issues]
```

Every candidate value — heuristic or LLM — passes through the same
grounding check before it's trusted: its evidence string must actually
appear in the source page's text, and the proposed value must actually
follow from that evidence (not just be nearby). Anything that fails
either check is nulled, never guessed.

## Database schema (ER diagram)

Full DDL: [`backend/db/schema.sql`](../backend/db/schema.sql), applied
by Alembic migration `0001_initial`. Conventions: money is always
`NUMERIC` (never float), bboxes are normalized `[x1,y1,x2,y2]` in
`0..1`, enum-like columns are `VARCHAR` + `CHECK` (mirrored in
`app/constants.py`), and an unstated value is `NULL` — nothing is
defaulted that the source document didn't actually say.

```mermaid
erDiagram
    documents ||--o{ document_pages : "has"
    documents ||--o{ extracted_invoices : "has"
    documents ||--o{ validation_issues : "has"
    documents ||--o{ llm_calls : "has"
    documents ||--o{ processing_audit_logs : "has"
    documents ||--o{ cross_verifications : "source_document_id"
    documents ||--o{ cross_verifications : "target_document_id"
    extracted_invoices ||--o{ invoice_line_items : "has"
    extracted_invoices ||--o{ validation_issues : "has"
    extracted_invoices ||--o{ llm_calls : "has"
    invoice_line_items ||--o{ validation_issues : "has"

    documents {
        uuid id PK
        uuid batch_id
        varchar filename
        varchar file_kind "PDF, IMAGE, XLSX, XLS, CSV, UNKNOWN"
        char64 file_hash_sha256 "content-addressed, dedup key"
        uuid duplicate_of FK
        varchar status "QUEUED..COMPLETED..FAILED..."
        varchar pipeline_stage
        varchar extraction_tier "DIGITAL, OCR, MIXED, SPREADSHEET"
        int total_pages
        int processed_pages
        numeric estimated_cost_usd
        int processing_time_ms
    }
    document_pages {
        uuid id PK
        uuid document_id FK
        int page_number
        varchar extraction_tier "DIGITAL, OCR, SPREADSHEET"
        text raw_text
        jsonb layout_blocks "[{text,bbox,conf}]"
        numeric ocr_confidence
        vector embedding "384-dim, bge-small-en-v1.5"
        tsvector search_tsv "generated, English stemming"
    }
    extracted_invoices {
        uuid id PK
        uuid document_id FK
        int segment_index
        int source_page_start
        int source_page_end
        varchar invoice_number
        varchar normalized_invoice_number "generated, dedup key"
        date invoice_date
        varchar supplier_name
        varchar normalized_supplier "app-computed, dedup key"
        varchar customer_name
        char3 currency "ISO 4217 or NULL"
        numeric subtotal
        numeric tax
        numeric total
        varchar extraction_method "HEURISTIC, LLM, HYBRID, SPREADSHEET, MANUAL"
        numeric overall_confidence
        jsonb field_metadata "per field: confidence, method, page, bbox, evidence"
        boolean requires_manual_review
        boolean is_manually_verified
    }
    invoice_line_items {
        uuid id PK
        uuid invoice_id FK
        int line_order
        text description
        numeric quantity
        numeric unit_price
        numeric line_total
        jsonb bbox
    }
    validation_issues {
        uuid id PK
        uuid document_id FK
        uuid invoice_id FK
        uuid line_item_id FK
        varchar rule_code
        varchar severity "INFO, WARNING, ERROR, CRITICAL"
        varchar field_name
        text message
        boolean is_resolved
    }
    cross_verifications {
        uuid id PK
        uuid source_document_id FK
        uuid target_document_id FK
        varchar match_status "MATCHED, PARTIAL, MISMATCH, NO_MATCH"
        int matched_count
        int discrepancy_count
        jsonb discrepancy_summary
    }
    llm_calls {
        uuid id PK
        uuid document_id FK
        uuid invoice_id FK
        varchar purpose "INVOICE_EXTRACTION, HEADER_MAPPING, EMBEDDING"
        varchar provider
        varchar model
        varchar prompt_version
        int input_tokens
        int output_tokens
        numeric cost_usd
        varchar status "OK, ERROR, INVALID_OUTPUT"
    }
    processing_audit_logs {
        uuid id PK
        uuid document_id FK
        uuid invoice_id FK
        varchar event_type
        varchar actor
        jsonb old_values
        jsonb new_values
    }
```

### Why these tables look the way they do

- **`extracted_invoices.field_metadata`** is where grounding lives on
  disk: per field, `{confidence, method, page, bbox, evidence, status}`
  — the inspector UI reads this directly to render the confidence
  badge, the evidence tooltip, and the clickable bounding box. A field
  the system couldn't ground has `status: "rejected_ungrounded"` and a
  `null` value, with the originally-proposed (untrusted) value kept
  under `proposed` for transparency — never silently dropped, never
  silently trusted.
- **`normalized_invoice_number`/`normalized_supplier`** are generated/
  computed specifically so `DUPLICATE_INVOICE` detection can index-scan
  an equality match instead of fuzzy-comparing every pair of invoices.
- **`document_pages.search_tsv`/`embedding`** back the hybrid search:
  Postgres full-text (`tsvector`, GIN index) for keyword/BM25-style
  ranking, pgvector HNSW for semantic similarity, combined via
  reciprocal rank fusion (RRF) in `services/search_svc.py`.
- **`llm_calls`** is an append-only audit log, not just a cache — every
  real model call (including the versioned prompt it used) is kept
  permanently for cost reporting and reproducibility, independent of
  whether the resulting field was ultimately grounded/trusted.
