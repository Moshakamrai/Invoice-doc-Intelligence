# AI-Powered Document Intelligence System

Upload invoices (PDF, scanned image, or spreadsheet) and get back
grounded, structured data: every extracted field carries its page,
bounding box, and the exact source text it came from, or it's `null`.
No value is ever invented.

<!-- TODO: screenshots of the dashboard, inspector, cross-verify, and search pages -->
<!-- TODO: recorded walkthrough video link (unlisted YouTube / Drive) -->

## Quickstart (Docker — recommended)

```bash
cp .env.example .env
docker compose up --build
```

That's it. No API key required -- the default `LLM_PROVIDER=none`
means extraction runs entirely on free, local, deterministic
heuristics (label-anchored search + grounding verification), with an
optional LLM cascade stage (see "Enabling the LLM stage with Ollama"
below).

On first boot against an empty database, the backend automatically
ingests 7 named demo files (SPEC §16) through the real upload pipeline
-- a clean invoice, one with a planted math error, a noisy scanned
invoice, a 3-sheet AP ledger, a byte-different duplicate invoice, and a
truncated/password-locked PDF pair -- so there's immediately something
to look at:

- **Dashboard:** http://localhost:3000
- **API docs:** http://localhost:8000/docs

`docker compose up --build` starts 6 services: `postgres`, `redis`,
`backend` (FastAPI), `worker-cpu` + `worker-io` (Celery), `frontend`
(Next.js). All have healthchecks; the backend waits for Postgres/Redis
to be healthy, the frontend waits for the backend.

## Running without Docker (Python + Next.js directly)

Useful for active development/debugging; Docker is still the
recommended path for just trying the app.

**Backend** (Python 3.12, needs a local Postgres 16 with the `vector`
and `pg_trgm` extensions, and a local Redis 7):

```bash
cd backend
python -m venv .venv && source .venv/bin/activate   # or .venv\Scripts\activate on Windows
pip install -r requirements.txt
cp ../.env.example ../.env   # edit DATABASE_URL/DATABASE_URL_SYNC/REDIS_URL to point at your local services
alembic upgrade head
uvicorn app.main:app --reload --port 8000
```

In two more terminals, from `backend/` with the same venv active:

```bash
celery -A app.workers.celery_app worker -Q cpu -B --concurrency=2 --loglevel=INFO
celery -A app.workers.celery_app worker -Q io --pool=threads --concurrency=8 --loglevel=INFO
```

**Frontend** (Node 24):

```bash
cd frontend
npm install
npm run dev   # http://localhost:3000, proxies /api to BACKEND_INTERNAL_URL
```

## Enabling the LLM stage with Ollama (optional)

The system is fully functional with `LLM_PROVIDER=none`. To turn on
the second-stage LLM cascade (used only when the heuristic stage's own
confidence is below `REVIEW_CONFIDENCE_THRESHOLD`):

1. Install [Ollama](https://ollama.com) on the **host machine** (not
   inside a container) and pull an instruct model, e.g.:
   ```bash
   ollama pull qwen2.5:7b-instruct
   ```
2. In `.env`, set:
   ```bash
   LLM_PROVIDER=ollama
   LLM_BASE_URL=http://host.docker.internal:11434/v1
   LLM_MODEL=qwen2.5:7b-instruct
   ```
   `host.docker.internal` is how containers reach the host's Ollama
   server; `docker-compose.yml` already adds the `extra_hosts` entry
   this needs on both Linux and Windows/Mac.
3. Restart the backend/workers: `docker compose up -d backend worker-cpu worker-io`
   (or just the `uvicorn`/`celery` processes if running without Docker).

No API key is required for Ollama. `LLM_API_KEY`/`LLM_PRICE_INPUT_PER_M`/
`LLM_PRICE_OUTPUT_PER_M` only matter for a real paid endpoint
(OpenAI/Gemini/any OpenAI-compatible API) — Ollama's own calls always
cost $0, reported as such in the evaluation report.

## What it does

- **Ingests** PDFs, images, and spreadsheets (XLSX/XLS/CSV), including
  multi-file batches and `.zip` uploads, with gatekeeping for
  corrupted/password-locked/oversized files.
- **Extracts** invoice header fields and line items via a two-stage
  cascade: free heuristic label-anchored search first, with an
  optional LLM fallback only when the heuristic stage is genuinely
  unsure (confidence-gated, never called by default).
- **Grounds** every proposed value against the source document's own
  text before trusting it -- a value whose evidence can't be found, or
  doesn't actually match what the evidence says, is nulled rather than
  guessed.
- **Validates** extracted invoices against a fixed rule set (math
  mismatches, missing required fields, unknown currency, duplicate
  invoices) and surfaces every issue with severity and the field it's
  attached to.
- **Cross-verifies** one document against another (e.g. an invoice PDF
  against the line it should match in an AP ledger spreadsheet).
- **Searches** across all ingested documents (hybrid lexical +
  semantic).
- **Scales**: large PDFs are processed as parallel page batches with
  live SSE progress, not one page at a time.

Full behavior spec: [`docs/SPEC.md`](docs/SPEC.md). Architecture
diagram + database schema: [`docs/architecture.md`](docs/architecture.md).
AI prompts used by the running app, plus disclosure of AI-assisted
development: [`docs/AI_PROMPTS_AND_DISCLOSURE.md`](docs/AI_PROMPTS_AND_DISCLOSURE.md)
(full prompt-by-prompt build log: [`docs/AI_ENGINEERING_LOG.md`](docs/AI_ENGINEERING_LOG.md)).

## Stack

Python 3.12 / FastAPI / SQLAlchemy 2.0 / Alembic, Celery 5 + Redis 7,
PostgreSQL 16 + pgvector, PyMuPDF/pdfplumber/RapidOCR for
documents/OCR, `openai` SDK against any OpenAI-compatible endpoint
(default: none -- fully offline), fastembed for local embeddings,
Next.js (App Router) + TypeScript + Tailwind + shadcn/ui for the
frontend. Full detail in [`CLAUDE.md`](CLAUDE.md)'s stack section.

## Commands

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

Real local test results (not fabricated): [`docs/test_results.md`](docs/test_results.md).
Real measured evaluation report (field accuracy, hallucination rate,
latency, success/failure rate): [`docs/evaluation_report.md`](docs/evaluation_report.md)
(raw numbers: [`docs/eval_results.json`](docs/eval_results.json)).

## Known limitations

Tracked in detail in [`PROGRESS.md`](PROGRESS.md)'s "Known limitations"
section. Highlights:

- The heuristic extractor's label search only recognizes a genuinely
  multi-word label (e.g. "Balance Due") when it's explicitly checked
  for; an arbitrary never-seen two-word label split across PDF tokens
  can still be missed. Amounts/dates always fall back to `null` rather
  than a wrong guess when this happens -- see CLAUDE.md priority #2.
- CI (`.github/workflows/ci.yml`) is written but has not yet run on
  real GitHub Actions infrastructure.
- `docs/evaluation_report.md` was generated against the small eval
  dataset + a small bundle for fast iteration, not yet the full
  1,000-page bundle (`make bundle` with no flags) -- the report says so
  explicitly rather than presenting small-scale numbers as the final,
  full-scale measurement.
- The field-accuracy numbers in the evaluation report are honestly
  low on the held-out test-split templates -- the benchmark exists to
  measure this truthfully, not to look good; see the report's own
  failure-analysis section and `PROGRESS.md`'s decisions log for what's
  been root-caused vs. still open.
