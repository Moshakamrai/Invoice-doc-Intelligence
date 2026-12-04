# AI Engineering Log

Append one section per milestone: what was asked, what the AI produced, what the human
verified. Honesty here matters more than polish — this is the primary artifact for
deliverable #9 (AI prompts and disclosure).

## M1 — Skeleton

### Tools used
Claude Code (Sonnet 5), inside the VS Code extension, on Windows with Git Bash as the
execution shell and Docker Desktop for containers.

### Prompts used (paraphrased, in order)
1. "go through everything in this folder, I was given an assessment this is what I
   generated from gemini and claude and go through it and understand and explain to
   me what's going on and what to do, think I am a complete noob" — resulted in a
   full read of the brief PDF, CLAUDE.md, SPEC.md, PLAYBOOK.md, and schema.sql, and a
   plain-language explanation of the architecture, pipeline, anti-hallucination
   design, and database schema.
2. "we need to do with complete free solutions btw. are we yes or no?" — confirmed
   every component (LLM via Ollama/`none`, embeddings via fastembed, OCR via
   RapidOCR/pytesseract, DB/queue self-hosted) has a zero-cost path with no API key.
3. "yeah go ahead with everything, make sure its clean and most efficient always" —
   authorized starting M1. Per CLAUDE.md's working rule, this was done in plan mode
   first (plan written, pushback on spec risks called out, approved before any code
   was written), then implemented.

### What the AI produced
- All of M1 per the approved plan: `docker-compose.yml`, `.env.example`, `Makefile`,
  backend skeleton (`config.py`, `constants.py`, `database.py`, `models.py`, Alembic
  migration `0001_initial`, FastAPI app with `/health` + `/ready`, Celery app with
  `cpu`/`io` queues and ping tasks, Dockerfiles), frontend skeleton (Next.js App
  Router shell, streaming `/api` proxy route, Dockerfile), and backend unit +
  integration tests.
- Package versions were not recalled from training data — each one was resolved by
  actually running `pip download <pkg>` / `npm view <pkg> version` against the live
  registries and reading the result, specifically because an initial guess at
  `pytest==8.4.1` / `ruff==0.9.4` / `httpx==0.28.1` / `typescript==5.9.3` turned out
  stale on the first check (true latest: 9.2.0 / 0.17.6 / 0.29.0 / 5.9.3-confirmed
  after a wrong detour through 7.0.2). This is recorded because it is a concrete,
  checkable example of the "verify, don't guess" principle from CLAUDE.md
  ("If unsure about a library API, inspect the installed version").

### What the human (owner) should verify independently
- Read `docker-compose.yml`, `backend/app/models.py`, and `backend/alembic/env.py`
  end to end — the env.py bug (see below) is exactly the kind of subtle issue an
  interviewer could ask about.
- Run `docker compose down -v && docker compose up --build -d` from a clean clone and
  confirm independently that `\dt` inside postgres shows all 9 tables (8 app tables +
  `alembic_version`).
- Re-run `pytest /app/tests -q` inside the backend container and read the test files
  to understand what each one actually proves (not just that it's green).

### Bugs found during this milestone (see PROGRESS.md "Owner notes" for full detail)
1. Alembic migration silently rolled back (exit 0, zero tables created) due to a
   leftover readiness-probe connection sharing a transaction with the migration
   connection. Fixed by isolating the probe to its own connection and using
   `engine.connect()` as a context manager.
2. `worker-cpu` / `worker-io` healthchecks hung in "starting" forever because
   `celery inspect ping -Q cpu` used an invalid flag (`-Q` doesn't exist on
   `inspect`, only on `worker`). Fixed to target by destination node name instead.
3. Frontend Docker build failed creating a redundant uid/gid 1000 user that
   `node:24-slim` already defines. Fixed to reuse the image's built-in `node` user.

All three were caught by actually executing and inspecting state (querying the
database, reading container logs, re-running the build) rather than trusting a
"healthy" status or a zero exit code at face value — the governing principle for
this whole project (CLAUDE.md: "Never claim done without evidence").

### Not done in this milestone (by design)
No pipeline, extraction, validation, or real UI — M1 is scaffolding only, per the
approved plan and PROGRESS.md "Known limitations".

## M2 — Evaluation dataset generator

### Tools used
Claude Code (Sonnet 5), same setup as M1.

### Prompts used (paraphrased, in order)
1. "go ahead" — authorized continuing to M2 after the M1 summary. Per the working
   workflow, this triggered plan mode again: full plan written (directory layout,
   library choices, pushback on spec risks), with two clarifying questions asked and
   answered before the plan was finalized (HTML+Playwright vs. direct PDF drawing for
   templates; whether Playwright as a new, non-stack-pinned dependency was acceptable
   as an eval-only dev dependency — both resolved in favor of Playwright, eval-only,
   never in product Docker images).

### What the AI produced
- `eval/labels_schema.py`: Pydantic v2 ground-truth models (`InvoiceLabel`,
  `LineItemLabel`, `SpreadsheetInvoiceLabel`, `CorruptFileLabel`, `DatasetLabels`).
- `eval/invoice_data.py`: deterministic invoice data generator — normal invoices,
  7 labeled edge cases (missing tax/customer/invoice number, multi-page line items,
  credit note, EU number format, prompt injection), 3 planted validation errors
  (line-item math, subtotal, total mismatch), duplicate-invoice generation.
- 5 genuinely distinct HTML/CSS invoice templates (`eval/templates/`) and
  `eval/render_pdf.py` (Jinja2 + Playwright headless Chromium -> real digital PDFs).
- `eval/degrade.py`: scanned-document simulation (rasterize, rotate, blur, noise,
  JPEG recompress, reduce contrast) outputting PDF/PNG/JPG/multi-frame TIFF.
- `eval/spreadsheets.py`: 3-sheet XLSX ledger, legacy `.xls`, 3 CSV encodings.
- `eval/corrupt_set.py`: the 8 corrupt/edge files SPEC §17 lists, each verified to
  actually trigger its claimed failure mode (not just "created").
- `eval/generate_dataset.py`: CLI orchestrator (`--seed`, `--small`, `--out`;
  `--bundle` explicitly raises `NotImplementedError` pointing at M15).
- 19 tests across `eval/tests/`: schema validation (valid round-trip, rejects bad
  data), determinism (same seed -> byte-identical labels.json), every generated file
  format actually opens and matches its label, every corrupt file actually fails the
  way the real gatekeeper will encounter it.
- Package versions for 5 new libraries (playwright, jinja2, faker, xlwt, pikepdf
  considered-then-rejected, filetype, pymupdf) resolved by `pip download` against the
  live PyPI index, not recalled — PyMuPDF in particular recently reset its versioning
  from the 1.2x.x series to 2.x (`pymupdf==2.2` is genuinely latest, not a typo), which
  training-data recall would almost certainly have gotten wrong.

### What the human (owner) should verify independently
- Open 3-5 generated invoice PDFs yourself (`data/eval/invoices/digital/*.pdf`) and a
  few scanned variants (`data/eval/invoices/scanned/*`) — confirm they look like
  real invoices and real (if mild) scans, not just that the code runs.
- Read `eval/invoice_data.py`'s edge-case and planted-error branches end to end —
  you'll want to explain in an interview exactly how a "duplicate invoice" or a
  "subtotal mismatch" fixture is constructed and why the expected rule code follows.
- Decide, once M4/M5's OCR is built, whether `eval/degrade.py`'s degradation
  parameters are harsh enough — flagged in PROGRESS.md as deliberately mild for now.

### Bugs found during this milestone (see PROGRESS.md "Owner notes" for full detail)
1. A string-escaping mishap left two literal `\x01` bytes inside
   `invoice_data.py`'s EU-number-format function in place of intended empty-string
   literals, silently corrupting the output (`str.maketrans` logic was also wrong on
   its own merits — fixed to a clean two-character swap). Caught by actually printing
   and reading the rendered value, not by assuming the code was correct as written.
2. `Page.set_content(html, base_url=...)` was called with a parameter that doesn't
   exist on the installed Playwright version — guessed rather than checked. Fixed by
   writing rendered HTML to a temp file and using `page.goto(file://...)` so the
   template's relative `@import url('base.css')` resolves correctly.
3. `multi_page=True` set a label's `page_count=2` as a flat assumption while the
   actual content (6 line items) didn't overflow a real page — the file and its own
   label would have disagreed. Fixed by generating enough line items to force a real
   second page (verified: 40 items -> genuinely 2 PDF pages) and by having the CLI
   orchestrator always read the true page count back from the rendered file rather
   than trust any precomputed number, for every invoice.

All three were caught by actually running the code and inspecting its real output
(rendered PDFs opened and read, generated images viewed, page counts checked against
files on disk) rather than trusting that code which reads correctly must behave
correctly — consistent with the M1 lesson and CLAUDE.md's "never claim done without
evidence."

### Not done in this milestone (by design)
`--bundle` (1,000-page PDF + ledger.xlsx with planted discrepancies) is accepted as a
CLI flag but intentionally not implemented — it raises `NotImplementedError` with a
message pointing at M15, per the Playbook's own sequencing ("`--bundle` can land in
M15"). There is no ingestion pipeline yet to meaningfully validate a 1,000-page bundle
against, so building it now would be unverifiable, premature work.
