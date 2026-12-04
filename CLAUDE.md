# CLAUDE.md

AI-Powered Document Intelligence System. 5-day take-home assessment for an AI Engineer role.

- Full behavior spec: `docs/SPEC.md` (source of truth; section numbers referenced as §n)
- Progress tracker and milestone list: `PROGRESS.md`
- Original brief: `brief/` (gitignored, read-only)

Read CLAUDE.md, PROGRESS.md and the relevant SPEC sections at the start of every session.

## What matters most (priority order)

1. **It runs.** `cp .env.example .env && docker compose up --build` on a clean machine gives a working app with demo data and **no API key required**.
2. **It never invents values.** Every extracted field is grounded in the source text (page + bbox + evidence) or it is `null`. See §6.4.
3. **It scales honestly.** 1,000-page PDFs are processed as parallel page batches with live progress. Every number in the eval report is measured, never estimated.
4. **It is explainable.** The human owner must defend every decision in a technical interview. Prefer simple, standard, well-known solutions over clever ones.

## Working rules

- One milestone at a time (PROGRESS.md). Start every milestone in plan mode and wait for approval before writing code.
- In the plan, call out anything in the spec you think is wrong, risky, or overbuilt. Push back; do not silently comply.
- Never claim done without evidence: test output, `docker compose ps` healthy, curl output, or screenshots.
- Tests ship in the same change as the code. Bug fix = failing test first.
- No stubs, TODOs, `pass` bodies, or hardcoded fake results in production code. Out-of-scope items go to PROGRESS.md "Known limitations".
- Do not add dependencies outside the stack below without asking. Pin every version (requirements.txt, package.json).
- If unsure about a library API, inspect the installed version (source, `help()`, docs) instead of guessing.
- Money is `Decimal` in Python and `NUMERIC` in Postgres. Never float.
- Small commits after each green step, conventional messages (`feat:`, `fix:`, `test:`, `docs:`, `chore:`).
- After each milestone: update PROGRESS.md (done, decisions, limitations, owner notes), append the prompts used to `docs/AI_ENGINEERING_LOG.md`, commit.
- Keep modules focused and under ~400 lines. Clear names over comments; comment the *why*.

## Stack (do not swap without asking)

- **Backend:** Python 3.12, FastAPI, Pydantic v2 + pydantic-settings, SQLAlchemy 2.0 (async engine for API, sync engine for Celery, shared ORM models), Alembic, sse-starlette, tenacity, structlog.
- **Queue:** Celery 5 + Redis 7 (broker, result backend, pub/sub). Queues: `cpu` (render, OCR, parsing, segmentation, validation, embeddings) and `io` (LLM calls).
- **Documents/vision:** PyMuPDF, pdfplumber, openpyxl, xlrd (XLS), pandas, opencv-python-headless, Pillow, rapidocr with onnxruntime (verify current package name), pytesseract fallback, rapidfuzz, charset-normalizer, filetype.
- **AI:** `openai` SDK against any OpenAI-compatible endpoint (`LLM_PROVIDER`, `LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY`). `LLM_PROVIDER=none` = heuristic-only, zero external calls (the default). The owner has **no paid LLM credits**: develop and benchmark against Ollama on the host GPU (`http://host.docker.internal:11434/v1`). Local 7-8B models are slower and weaker than cloud models, so keep prompts short, send only the segment text, and always validate output with Pydantic plus the grounding verifier. Embeddings: fastembed `BAAI/bge-small-en-v1.5` (384-dim, local, baked into the image at build time) by default; OpenAI `text-embedding-3-small` with `dimensions=384` optional.
- **DB:** PostgreSQL 16 + pgvector + pg_trgm (`pgvector/pgvector:pg16`). Schema in `backend/db/schema.sql`, applied by Alembic migration `0001_initial`. Later changes = new Alembic migrations.
- **Frontend:** Next.js (App Router, current stable), TypeScript strict, Tailwind, shadcn/ui, lucide-react. Viewer = server-rendered page PNGs + SVG bbox overlay (no react-pdf). Next.js route handlers proxy `/api/*` to the backend and inject the API key server-side.
- **Infra:** docker compose services `postgres`, `redis`, `backend`, `worker-cpu`, `worker-io`, `frontend`. Healthchecks on all; `depends_on: condition: service_healthy`. Shared volume `appdata` at `/data`.

## Commands (keep this section accurate as the Makefile evolves)

```bash
make up            # docker compose up --build -d
make down          # stop
make reset         # down -v, wipe data, up again (fresh seed)
make logs          # follow backend + workers
make test          # backend unit + integration tests (needs compose postgres/redis)
make test-unit     # fast unit tests, no docker
make test-eval     # eval dataset generator tests (~15s, Playwright)
make lint          # ruff (backend + eval) + tsc --noEmit
make dataset       # generate eval dataset (data/eval)
make bundle        # generate the 1,000-page bundle + ledger
make benchmark     # run eval against the running stack -> docs/evaluation_report.md
```

## Repo layout

```text
backend/app/{main.py, config.py, constants.py, database.py, models.py, schemas.py}
backend/app/api/          documents, invoices, validation, cross_verify, search, stats
backend/app/services/     ingest, router_ocr, preprocess, segmenter, spreadsheet, validator,
                          cross_verify, search_svc, embeddings, progress, export
backend/app/services/extraction/  heuristic, llm, grounding, merge, labels, parsing
backend/app/prompts/      extract_invoice_v1.md, map_headers_v1.md
backend/app/workers/      celery_app.py, tasks.py
backend/alembic/          migrations (0001 executes db/schema.sql)
backend/seed/             demo files + seeder
backend/tests/{unit,integration,fixtures}/
eval/                     generate_dataset.py, run_benchmark.py, templates/
frontend/src/app/         page.tsx, documents/[id], cross-verify, search, api/[...path] (proxy)
frontend/src/components/  UploadDropzone, LiveProgressDrawer, DocumentBBoxViewer,
                          InvoiceEditorForm, ValidationBadgeList, ...
docs/                     SPEC.md, architecture.md, evaluation_report.md, test_results.md,
                          AI_ENGINEERING_LOG.md
```

## Conventions

- Bboxes: normalized `[x1, y1, x2, y2]` in 0..1, relative to the image the viewer displays. OCR pages display their preprocessed (deskewed) image so boxes line up.
- Status values, stages, rule codes, severities: defined once in `app/constants.py`, mirrored in `frontend/src/lib/constants.ts`.
- Every pipeline step is idempotent (upsert on natural keys). Retries never duplicate rows.
- Structured JSON logs with `document_id`. Never log raw document text or extracted values.
- Prompts are versioned files in `app/prompts/`; the version is saved on every `llm_calls` row.
- API errors: `{ "code": "...", "message": "...", "details": {...} }` with correct HTTP status.
- Line endings LF everywhere (`.gitattributes`). Shell scripts in containers break with CRLF.

## Definition of done (every milestone)

- [ ] `make test` green; new tests cover the happy path and at least one failure path
- [ ] `docker compose up --build` healthy
- [ ] `make lint` clean
- [ ] PROGRESS.md and docs/AI_ENGINEERING_LOG.md updated
- [ ] Committed
