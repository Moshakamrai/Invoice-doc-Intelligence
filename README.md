# AI-Powered Document Intelligence System

Upload invoices (PDF, scanned image, or spreadsheet) and get back
grounded, structured data: every extracted field carries its page,
bounding box, and the exact source text it came from, or it's `null`.
No value is ever invented.

<!-- TODO M16: screenshots of the dashboard, inspector, cross-verify, and search pages -->
<!-- TODO M16: short walkthrough video link -->
<!-- TODO M16: headline accuracy/throughput numbers once the M15 benchmark has run -->

## Quickstart

```bash
cp .env.example .env
docker compose up --build
```

That's it. No API key required -- the default `LLM_PROVIDER=none`
means extraction runs entirely on free, local, deterministic
heuristics (label-anchored search + grounding verification), with an
optional LLM cascade stage you can turn on if you have an
OpenAI-compatible endpoint (including a local Ollama instance).

On first boot against an empty database, the backend automatically
ingests 7 named demo files (SPEC §16) through the real upload pipeline
-- a clean invoice, one with a planted math error, a noisy scanned
invoice, a 3-sheet AP ledger, a byte-different duplicate invoice, and a
truncated/password-locked PDF pair -- so there's immediately something
to look at:

- **Dashboard:** http://localhost:3000
- **API docs:** http://localhost:8000/docs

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

Full behavior spec: [`docs/SPEC.md`](docs/SPEC.md). Prompts used to
build this: [`docs/AI_ENGINEERING_LOG.md`](docs/AI_ENGINEERING_LOG.md).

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

## Known limitations

Tracked in detail in [`PROGRESS.md`](PROGRESS.md)'s "Known limitations"
section. Highlights:

- The heuristic extractor's label search only recognizes a genuinely
  multi-word label (e.g. "Balance Due") when it's explicitly checked
  for; an arbitrary never-seen two-word label split across PDF tokens
  can still be missed. Amounts/dates always fall back to `null` rather
  than a wrong guess when this happens -- see CLAUDE.md priority #2.
- CI (`.github/workflows/ci.yml`) has not yet run on real GitHub
  infrastructure; no git remote is configured for this repo yet.
- The M15 benchmark (1,000-page bundle, measured accuracy/throughput
  numbers) has not run yet -- the headline metrics placeholders above
  are intentionally empty rather than invented.
