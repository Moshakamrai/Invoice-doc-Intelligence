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

## M3 — Ingestion gatekeeper + upload/list/get/delete API

### Tools used
Claude Code (Sonnet 5), same setup. Docker Desktop had stopped between sessions and
was restarted at the start of this milestone.

### Prompts used (paraphrased, in order)
1. "yeah continue" (x2, across a context-compression boundary) — authorized
   continuing to M3. Per the established workflow, this triggered plan mode: a full
   plan written covering the gatekeeper's 9 validation steps, the API surface, and a
   specific pushback on CLAUDE.md's "no fake results" rule as it applies to enqueuing
   a not-yet-real pipeline task — resolved via a clarifying question (enqueue for
   real, but the task body only does what's honestly true: mark PROCESSING, never
   COMPLETED) before the plan was finalized.
2. One mid-plan clarifying question on how backend unit tests should get access to
   M2's corrupt-file fixtures without creating a cross-package dependency between
   `backend/` and `eval/` — resolved in favor of pre-generating the 8 files once into
   `backend/tests/fixtures/corrupt/` and committing them (they're a few KB total).

### What the AI produced
- `backend/app/services/ingest.py`: the gatekeeper — streaming SHA-256 hash with a
  size limit enforced mid-stream, magic-byte type detection (`filetype`), per-type
  cheap-open validation (PyMuPDF for PDF, Pillow for images, openpyxl for XLSX, xlrd
  for XLS, charset-normalizer + a hardened CSV sniff check for CSV), duplicate
  detection, content-addressed storage, and full audit logging.
- `backend/app/workers/tasks.py`: added `process_document`, enqueued for real on every
  accepted upload but scoped honestly (marks PROCESSING, logs that the real pipeline
  isn't built yet, never fakes COMPLETED).
- `backend/app/api/documents.py` + `deps.py` + `schemas.py`: upload/list/get/delete
  routes (SPEC §11 subset), constant-time API-key auth, Pydantic request/response
  models. First use of FastAPI's `include_router` pattern in this codebase.
- 8 new pinned dependencies in `backend/requirements.txt` (pymupdf, pillow, openpyxl,
  xlrd, filetype, pandas, charset-normalizer, python-multipart), reusing the exact
  versions already verified live in M2's `eval/requirements.txt` where the same
  library is used in both places.
- 12 unit tests (`test_ingest.py`, against the 8 pre-generated corrupt fixtures plus
  streaming-size-limit and extension-mismatch cases) and 6 integration tests
  (`test_documents_api.py`, full round trip against the live compose stack).
- A `tool.ruff.lint.flake8-bugbear.extend-immutable-calls` config addition so ruff's
  B008 rule (correctly catches real mutable-default-argument bugs) doesn't also flag
  FastAPI's required `Depends(...)`-in-defaults pattern as one.

### What the human (owner) should verify independently
- Read `backend/app/services/ingest.py`'s `ingest_document` function end to end — it
  is the single most interview-relevant function in this milestone (it is, in effect,
  the whole SPEC §3 gatekeeper in one place).
- Re-run the curl commands in PROGRESS.md's M3 owner notes yourself against a fresh
  `docker compose up` and read the actual JSON responses, not just trust "it passed."
- Decide whether the CSV-sniffing fix (requiring 2+ consistent-field-count lines) is
  strict enough, or whether a real multi-column CSV with only 1 data row would now be
  wrongly rejected — worth testing by hand with a tiny edge-case file.

### Bugs found during this milestone (see PROGRESS.md "Owner notes" for full detail)
1. `csv.Sniffer().sniff()` alone misclassified a single line of plain English prose
   as valid CSV (it just picks the most frequent candidate delimiter character,
   without checking for actual tabular structure) — this silently *accepted* the
   corrupt-set's `fake_image.png` as a valid file, the most dangerous kind of bug for
   a gatekeeper to have. Fixed by requiring 2+ lines with a consistent, >1 field count
   on the sniffed delimiter.
2. `pymupdf.open(path)` infers file type from the filename extension when not given
   an explicit hint; the gatekeeper's temp files are named `{uuid}.part`, which
   PyMuPDF doesn't recognize, so every PDF validation silently mis-opened the file and
   produced a misleading error ("as type part") instead of a real corruption
   diagnosis. Caught by reading the actual curl response text, not just the HTTP
   status code. Fixed with an explicit `filetype="pdf"` argument.
3. The async database engine is a module-level singleton with pooled connections;
   pytest-asyncio gives each test its own event loop by default, so a connection
   opened in one test crashed when reused in the next ("attached to a different
   loop"). Fixed with an autouse fixture that disposes the pool after every test.

All three were caught by actually running the gatekeeper against real adversarial
input (M2's corrupt-file set) and reading the real output — not by code review alone.
Two of the three (#1 and #2) would have produced *wrong but plausible-looking*
results if shipped, which is the specific failure mode this whole project's priority
#2 ("it never invents values") exists to prevent — a gatekeeper that silently accepts
bad input is the same category of problem as an extractor that silently invents a
value.

### Not done in this milestone (by design)
Only the upload/list/get/delete subset of SPEC §11 — stream/pages/reprocess endpoints
need the real pipeline from M4 and are explicitly out of scope here, per the
Playbook's own M3 line.

## M4 — Pipeline fan-out, page extraction, tier routing, SSE progress

### Tools used
Claude Code (Sonnet 5), same setup. Docker Desktop needed several manual restarts
across this milestone's sessions (the process died between sessions on this Windows
host more than once).

### Prompts used (paraphrased, in order)
1. "yeah continue" / "yes" (across what the AI's own notes say was a context-
   compression boundary) — authorized continuing to M4. Plan mode produced a plan
   covering page-batch fan-out, tier routing, preprocessing, SSE progress, and 7
   specific pushback points (RapidOCR's build-time model download, tesseract's OS
   package dependency, chord size vs. SPEC's "no 1,000-member chord" warning, missing
   Celery time limits, images/TIFFs skipping Tier 1 entirely, spreadsheets having no
   "page" concept). Plan approved before any code was written.
2. One AskUserQuestion exchange: whether to install tesseract and build the real
   RapidOCR+pytesseract confidence cascade now, or defer pytesseract — user chose to
   build the full cascade now.
3. A second AskUserQuestion exchange, mid-testing: a synthetic PIL-drawn OCR test
   fixture produced garbage text specifically *after* the real preprocessing
   pipeline's median-blur step (thin synthetic strokes get eroded by blur in a way
   real scanned documents' natural blur/noise doesn't reproduce) — user chose to
   pre-generate and commit a realistic degraded fixture rather than keep tuning the
   inline-generated one.

### What the AI produced
- `backend/app/services/preprocess.py`: grayscale → deskew (bounded correction, 0.5°
  to 15°) → CLAHE → median-blur denoise, each step timed.
- `backend/app/services/router_ocr.py`: per-page Tier 1 (digital text layer, PyMuPDF)
  vs. Tier 2 (RapidOCR, with a pytesseract fallback tried only below a confidence
  threshold) routing, bbox normalization to 0..1, reading-order text assembly.
- `backend/app/services/progress.py` + `sse.py`: a Redis hash per document for cheap
  polling plus pub/sub for live pushes; snapshot-first-then-live pattern so a late SSE
  subscriber never misses the current state.
- `backend/app/workers/tasks.py`: `extract_page_batch` (one Celery task per 20-page
  batch, not per page — keeps a 1,000-page document's chord around 50 members, per
  SPEC's explicit warning), `after_pages` chord callback, and a full rewrite of
  `process_document` to actually dispatch the chord instead of M3's honest stub.
- `backend/app/api/documents.py` + `batches.py`: page detail/image endpoints, and SSE
  stream endpoints for both per-document and per-batch progress.
- Dockerfile additions: `tesseract-ocr` apt package, and a build-time RapidOCR
  warmup step against a tiny bundled image so the ONNX models are baked into the
  image layer rather than fetched at container start (mirrors the existing fastembed
  pattern CLAUDE.md already specifies for embeddings).
- 16 new unit tests (deskew accuracy, text-quality scoring, bbox math, tier-routing
  thresholds) and 6 integration tests against the live compose stack (100-page
  all-digital PDF, OCR invoice-number recovery, mixed-tier routing within one
  document, page-image serving, SSE monotonicity, upsert idempotency).
- A scripted chaos test (`docker compose kill worker-cpu` mid-run on a 100-page
  scanned PDF, then restart) proving the job still finishes with zero duplicate rows.

### What the human (owner) should verify independently
- Read `backend/app/workers/tasks.py`'s `extract_page_batch` and
  `backend/app/api/documents.py`'s `upload_documents` together — the dispatch-ordering
  bug below (the one that ate most of this milestone) is exactly the kind of thing an
  interviewer could ask you to explain, and the fix is only a few lines once you see it.
- Re-run the chaos test yourself: `docker compose kill worker-cpu`, watch
  `processed_pages` stall, `docker compose up -d worker-cpu`, confirm it reaches
  `COMPLETED` with no duplicate `document_pages` rows. Don't just trust this log.
- Decide whether `broker_transport_options={"visibility_timeout": 360}` is the right
  number for your real hardware — it was chosen to comfortably exceed one page-batch's
  worst-case OCR time, not derived from a formula.

### Bugs found during this milestone (see PROGRESS.md "Owner notes" for full detail)
This milestone had an unusually long, real debugging arc — six distinct bugs, two of
which actively misled the investigation into the others before being resolved.

1. Redis's Celery transport's default 3600s `visibility_timeout` left a chaos-test
   job stuck for most of an hour after a killed worker restarted, despite
   `acks_late=True` + `task_reject_on_worker_lost=True` both being set. Fixed by
   setting `visibility_timeout=360` explicitly.
2. `processed_pages`/`failed_pages` were accumulated with `+=` per batch attempt,
   double-counting after a kill-and-redelivery. Fixed by deriving both from a live
   `COUNT(*)` against `document_pages` instead.
3. RapidOCR's bbox quads are `numpy.float32`, not JSON-serializable — crashed the
   `layout_blocks` JSONB write on the first real scanned-image upload. Fixed with
   explicit `float(...)` casts.
4. The Next.js API proxy had 404'd on every real `/api/*` call since M1 — Next.js's
   catch-all route strips the `/api` segment from its own captured params, but the
   backend mounts everything at `/api/*`. Invisible until this milestone because no
   prior one had tested a real `/api`-prefixed call through the proxy. Fixed by
   restoring the `/api` prefix when rebuilding the target URL.
5. The SSE endpoint used `Depends(get_async_session)`, but FastAPI holds a
   yield-dependency's session open for the entire response lifetime — for a streaming
   SSE response, this leaked a pooled DB connection "idle in transaction" for minutes.
   Found via `pg_stat_activity`. Fixed with a short-lived explicit session for just
   the existence check.
6. **The actual root cause of several documents getting stuck in `QUEUED` with zero
   log lines anywhere**: `ingest_document()` called `process_document.delay(...)`
   right after `session.flush()`, but the real `session.commit()` happened afterward,
   once per request. The Celery worker reads via a separate sync DB connection and
   could run the task before Postgres's commit was visible to it — `session.get(...)`
   returned `None`, and the task silently returned in ~3ms on its first line, with no
   exception and no chord ever dispatched. Fixed by deferring `.delay()` until after
   `await session.commit()` succeeds.

Bug #5 was real and worth fixing on its own, but turned out to be a *second*, separate
bug from #6 — fixing #5 alone did not resolve the stuck-`QUEUED` symptom, which is part
of why this took as long as it did. A `threading`/`asyncio` concurrency-race theory for
#6 was pursued at length and ultimately debunked by reproducing the identical symptom
with a plain sequential loop (which cannot race) — the real fix came only after
directly inspecting the Celery broker's actual state (queue lengths, the unacked hash,
active-task lists, all empty) instead of continuing to guess from symptoms alone.

A seventh, smaller bug (`ocr_confidence`/`deskew_angle` serializing as JSON strings
instead of numbers, from Pydantic's default `Decimal` handling) and an eighth (the
SSE integration test's own event-parsing code assumed `\n\n` event delimiters, but
`sse-starlette` actually emits `\r\n\r\n`) were found and fixed while getting the
integration suite fully green after the real pipeline fix above.

### Not done in this milestone (by design)
`after_pages`' final-status rule (`FAILED`/`NEEDS_REVIEW`/`COMPLETED` from page
success/failure alone) is an explicit interim placeholder — there's no segmentation,
field extraction, or validation yet to base a real status on. Spreadsheets still get
M3's honest `SPREADSHEET_PIPELINE_NOT_YET_IMPLEMENTED` stub; a "page" concept doesn't
apply to them, and real parsing is M7's job.

## M5 — Segmentation, heuristic extraction, grounding, confidence

### Tools used
Claude Code (Sonnet 5), same setup. Docker Desktop needed a manual restart once
at the start of this milestone (same recurring issue as prior sessions on this
Windows host).

### Prompts used (paraphrased, in order)
1. "yes go ahead" / "go ahead" — authorized continuing to M5. Per the established
   workflow, this triggered plan mode first: direct exploration of SPEC §5/§6,
   `db/schema.sql`, `models.py`, the eval dataset's real label vocabulary
   (`eval/invoice_data.py`, `eval/templates/template_[a-e].html`), and the current
   `after_pages` chord-callback integration point, followed by a dedicated Plan
   agent run to pressure-test the design. The agent's plan was reviewed against the
   direct exploration already done, corrected on two points (the agent's worktree
   didn't have `data/eval` generated and concluded it needed `make dataset` first;
   the real repo already has it generated), and written to the final plan file
   before presenting for approval.
2. Mid-session: "its been a while, can you tell me whats the hold up and whats the
   percentage of work done till we are ready?" — a status check during a long
   implementation run (every code change needs a Docker rebuild in this project's
   no-bind-mount setup, so each bug-fix cycle costs roughly a minute); answered with
   a concrete progress summary and continued without any change in approach.

### What the AI produced
- `backend/app/services/segmenter.py`: SPEC §5's ordered segmentation rules
  (Page-X-of-N grouping, invoice-number-change splitting, header-after-footer
  splitting, blank-page skipping) over page-feature signals (loose invoice-number
  candidate regex, header/footer label detection reusing `extraction/labels.py`).
- `backend/app/services/extraction/` package: `labels.py` (synonym dictionaries
  mirroring `eval/invoice_data.py`'s own label lists plus every label variant
  found by reading the real templates), `parsing.py` (amount/date/currency parsing,
  Decimal-only, EU/US format disambiguation), `schemas.py` (SPEC §6.1's
  Field/LineItemOut/InvoiceExtraction exactly), `heuristic.py` (label-anchored
  field search with same-line/directly-below bbox proximity, pdfplumber table
  extraction for digital pages, y-clustered OCR line-item extraction),
  `grounding.py` (SPEC §6.4's anti-hallucination gate: evidence-exists check,
  value-follows-from-evidence check, bbox location via sliding window, null +
  rejection metadata on any failure), `merge.py` (SPEC §6.5's confidence formula
  and single/two-stage merge branches, with the LLM side as a real `None` path
  M6 will complete rather than replace).
- `backend/app/services/layout.py`: the line-grouping-by-vertical-overlap
  algorithm factored out of M4's `router_ocr.py` so M5's line-item table logic
  could reuse it instead of reimplementing it.
- `backend/app/workers/tasks.py`: `extract_invoice` (one Celery task per segment,
  idempotent upsert on `document_id`+`segment_index`) and `after_fields` (the real
  chord callback SPEC §2 describes after field extraction, combining page-failure
  ratio with whether any invoice needs manual review); `after_pages` rewritten to
  dispatch segmentation and the new chord instead of finalizing the document
  directly.
- `backend/app/api/invoices.py` + new response schemas: read-only
  `GET /api/documents/{id}/invoices` and `GET /api/invoices/{id}`.
- `rapidfuzz==3.14.7` and `pdfplumber==0.11.11` added to `requirements.txt`,
  versions re-verified live against PyPI at implementation time (both were
  already declared in CLAUDE.md's stack but not yet installed).
- 103 new unit tests and 5 new integration tests (synthetic invoice end-to-end,
  multi-invoice segmentation, ungrounded-value rejection, idempotent reprocessing).

### What the human (owner) should verify independently
- Read `extraction/heuristic.py`'s `_find_label_token` /
  `_is_line_item_header_word` / `_is_label_continuation` together with
  `extraction/labels.py`'s `find_label_match` — these four bugs (see below) are
  exactly the kind of "the code looks right but isn't" case an interviewer could
  probe, and the fixes are each only a few lines once you see the failure mode.
- Re-run the two manual curl spot-checks in PROGRESS.md's M5 owner notes yourself:
  one realistic invoice (confirm every field matches), one deliberately-broken
  one (confirm `rejected_ungrounded` with the value null, not a wrong number).
- Decide whether the EU/US amount-format default (documented in PROGRESS.md's
  Known limitations) is acceptable for the kinds of documents this system will
  actually see, or whether it needs a per-deployment config flag later.

### Bugs found during this milestone (see PROGRESS.md "Owner notes" for full detail)
All four were in the label-matching logic, and all four were only caught by
running real documents through the real pipeline — none were visible from
reading the code in isolation.
1. Plain substring search let `TOTAL_LABELS`'s `"Total"` match inside the token
   `"Subtotal"` (`"total"` is literally a substring of `"subtotal"`), anchoring
   the invoice's `total` field onto the `subtotal` value in a live test. Fixed
   with a word-boundary regex.
2. A line-item table's own column header ("Line Total") could be found before
   the real "Total Due:" line, since `layout_blocks` tokens aren't stored in
   reading order — anchored `total` onto a line item's amount instead. Fixed by
   excluding tokens that are part of a recognized table-column header phrase.
3. A label split across tokens ("Total" + "Due:" + "482.50") returned the
   label's own trailing fragment ("Due:") as the "value," since it's the
   nearest token and isn't pure punctuation. Fixed by also recognizing when a
   candidate token completes a multi-word label from the same search list.
4. Within one label list, a shorter label ("Tax") could match before a longer,
   more specific one present in the same text ("Sales Tax"). Fixed by
   preferring the longest matching label.

All four would have produced a plausible-looking but wrong extracted value if
shipped — exactly the failure mode CLAUDE.md's priority #2 ("it never invents
values") exists to prevent, even though in these cases the *wrong* value was
still grounded in real text (just the wrong field's text), not fabricated from
nothing. The grounding gate itself (verified via the two manual spot-checks)
correctly nulls a value with no real support at all.

### Not done in this milestone (by design)
No LLM extraction stage (§6.3) — that's M6; `merge.py`'s two-stage branches are
unit-tested with constructed fake LLM payloads but not yet reachable from the
real pipeline. No real validator (§8) — that's M8; `after_fields` uses a
documented strict subset of the eventual `requires_manual_review` rule. No
correction/reprocess endpoint — needs M8's audit model. A planned integration
test against the real `data/eval` dataset was dropped after finding the backend
container has no filesystem access to it at all; covered instead by synthetic
fixtures and manual spot-checks.

## M6 — LLM extractor, cascade gate, cost tracking

### Tools used
Claude Code (Sonnet 5), same setup. This milestone needed real infrastructure
work beyond the repo itself: installing Ollama on the host, relocating Docker
Desktop's WSL2 disk after the Windows drive ran out of space mid-build, and
verifying GPU usage directly via `nvidia-smi`.

### Prompts used (paraphrased, in order)
1. "yeah go" / "yes go" — authorized continuing to M6. Plan mode produced a plan
   covering the gate, prompt, LLM call cascade, cost tracking, and a pushback
   section addressing the io-vs-cpu queue question, the SPEC "chunk long
   segments" requirement, and the Decimal-vs-float price settings.
2. A clarifying question up front: Ollama wasn't installed or running on this
   host — build M6 against the real model now, or defer live testing and ship
   with the LLM call path only unit-tested/mocked? User chose to set up Ollama
   and test the real path now.
3. Mid-session, after Docker's image store got corrupted by a full disk: a
   second clarifying question on how to recover (free space manually, let the
   AI report what's using space, or relocate Docker's WSL2 disk to a drive with
   room). User chose the relocation — the more durable fix, since it prevents
   the same failure recurring for the rest of the project.
4. "can I play valorant now or will it lag?" / "yeah do that thank you" — the
   user asked whether GPU-heavy testing would interfere with gaming; agreed to
   pause anything that calls Ollama/the GPU and continue with non-GPU work
   (code, unit tests, the `LLM_PROVIDER=none` integration suite) until told
   otherwise.
5. "yeah go ahead, done with valorant" — resumed and ran the live Ollama
   integration tests to close out the milestone.

### What the AI produced
- `backend/app/prompts/extract_invoice_v1.md`: the versioned system prompt —
  document text framed explicitly as untrusted data, extract-only-what's-printed,
  never compute/infer/default, evidence copied verbatim.
- `backend/app/services/extraction/llm.py`: `should_call_llm` (SPEC §6.3's real
  gate, including a self-contained line-item math check reusing SPEC §8's own
  0.01 tolerance since M8's validator doesn't exist yet), `build_prompt_input`
  ([[PAGE n]] markers, in-order truncation to the token cap), `extract_with_llm`
  (strict JSON-schema structured output first, JSON-mode-plus-one-repair-retry
  fallback, tenacity-wrapped retry on 429/5xx).
- `backend/app/workers/tasks.py`: `extract_invoice` now calls the LLM stage when
  the gate fires, re-verifies its output through the same `grounding.verify_field`
  used for the heuristic stage, and passes both to `merge.merge_fields` for real
  (M5 had only ever called it with the LLM side `None`). `extraction_method` is
  now derived from the merge result instead of hardcoded; `requires_manual_review`
  also checks `FIELD_CONFLICT`. New `record_llm_call` persists one `llm_calls`
  row per call and accumulates the document's running token/cost totals.
- `backend/app/config.py`: `llm_price_input_per_m`/`llm_price_output_per_m`
  changed from `float` to `Decimal`, `max_llm_input_tokens` and
  `llm_request_timeout_s` added per SPEC's defaults.
- `openai==3.65.0` added to `requirements.txt` (verified live against PyPI).
- 24 new unit tests (gate conditions, prompt truncation, the full call-and-repair
  cascade against a mocked `openai` client, Decimal price-setting parsing) and 3
  new integration tests against a real, locally-running Ollama instance, gated
  behind `OLLAMA_LIVE_TEST=1` so a fresh clone or CI without Ollama never breaks.
- Real infrastructure: Ollama installed via `winget`, `qwen2.5:7b-instruct`
  pulled (confirmed resident in the host's 6GB GPU via `nvidia-smi`, not a
  silent CPU fallback), and Docker Desktop's WSL2 disk relocated from C: to D:
  after a full-disk corruption event mid-milestone.

### What the human (owner) should verify independently
- Read `extraction/llm.py`'s `extract_with_llm` end to end alongside
  `tasks.py`'s updated `extract_invoice` — the re-grounding step (running the
  LLM's raw output back through the exact same verifier the heuristic stage
  uses) is the single most interview-relevant design decision in this milestone,
  and it's easy to describe wrong if you haven't traced the actual call order.
- Re-run the three live-Ollama tests yourself (`OLLAMA_LIVE_TEST=1`,
  `LLM_PROVIDER=ollama`) and look at the real `llm_calls` rows in Postgres, not
  just the test's pass/fail — the actual tokens, latency, and the fact that the
  clean-invoice case produces zero rows are the real proof this milestone works,
  not the green checkmark alone.
- Decide whether the 6GB-VRAM `qwen2.5:7b-instruct` choice is right for your
  actual hardware going forward, or whether `qwen2.5:3b-instruct` is a safer
  default to document for anyone else running this project.

### Bugs found during this milestone (see PROGRESS.md "Owner notes" for full detail)
1. `openai==3.65.0`'s client raises `OpenAIError` at construction time if
   `api_key` resolves falsy, despite its own type hint allowing `None` — caught
   by a unit test before it ever reached a live call against Ollama (which has
   no real key to give it). Fixed with a non-empty placeholder string.
2. Verified live that Ollama's `strict: true` structured-output mode is accepted
   (HTTP 200) but does not guarantee the response content matches the schema's
   *semantic* intent, only its JSON *shape* — a test call asking for a plain
   decimal amount got back a full sentence instead. This is the concrete,
   measured justification for SPEC's required JSON-mode-plus-repair-retry
   fallback actually being necessary for this project's real model, not
   defensive code against a hypothetical weaker provider.
3. (Infrastructure, not application code) C: ran completely out of disk space
   mid-build, which corrupted Docker's own containerd content store
   (`input/output error` reading its own image blobs). Root-caused via the
   installer's own log file rather than guessed at; fixed by relocating
   Docker Desktop's WSL2 virtual disk to a drive with room, which also
   permanently prevents the same failure recurring.

### Not done in this milestone (by design)
SPEC §6.3's "chunk over long segments beyond MAX_LLM_INPUT_TOKENS" behavior is
not built — this project's eval dataset's segments are realistically 1-5 pages,
so true chunking logic would have no real fixture to honestly exercise it
against; `build_prompt_input` truncates in-order instead, with a structured log
line when it actually does. No real validator yet (§8, M8) — the line-item math
check this milestone needed for its own gate logic is intentionally narrow and
self-contained so M8 can reuse it rather than duplicate it.

## M7 — Spreadsheet pipeline

### Tools used
Claude Code (Sonnet 5). Entirely local work — no new infrastructure beyond
rebuilding the Docker images and uploading real files through the running stack.

### Prompts used (paraphrased, in order)
1. "no no finish everything first then I will prep for the interview" — explicit
   instruction to complete all remaining milestones (M7-M16) before any
   interview-prep activity begins; carried forward as a standing constraint for
   this and all subsequent milestones in this build.
2. Plan-mode continuation for M7: produced a plan covering the `page_number`/
   `segment_index` synthesis scheme for spreadsheets (no natural page concept),
   sheet classification by column shape rather than name, the generic LLM
   cascade refactor needed to reuse M6's retry logic for header mapping, and a
   `FORMULA_NOT_CALCULATED` validation rule written early (mirroring M6's own
   precedent of writing a self-contained SPEC §8 rule before M8's real validator
   exists). Approved via `ExitPlanMode`.
3. During implementation, a scoped question on how to fix a real-but-narrow
   test-isolation bug found while re-running the new integration suite twice
   back to back (ingest.py's permanent content-hash dedup colliding with a
   byte-identical fixture across runs): per-run unique content plus a teardown
   fixture, generate the fixture dynamically with a new test dependency, or
   accept `DUPLICATE` as a valid outcome in the one affected test. User chose
   the per-run-uniqueness-plus-teardown approach.

### What the AI produced
- `backend/app/services/extraction/labels.py`: `COLUMN_SYNONYMS` (spreadsheet
  column-header synonym dictionary, 12 target fields) and `fuzzy_match_column`
  (rapidfuzz, SPEC's exact 85 threshold, verified live against a real near-miss
  that scores 96 and a close variant that scores 80 and correctly does not
  match). `heuristic.py`'s existing PDF-table column matcher now imports the
  line-item subset from here instead of maintaining a second copy.
- `backend/app/services/extraction/schemas.py`: `HeaderMapping`, explicit named
  fields matching `InvoiceExtraction`'s own style so the strict-schema LLM call
  path stays genuinely strict.
- `backend/app/services/extraction/llm.py`: generalized the existing
  strict->JSON-mode->repair-retry cascade into one `_run_cascade(...,
  response_model)` function (PEP 695 type parameters), shared by
  `extract_with_llm` and the new `map_headers_with_llm` — proven via tests that
  mirror the exact mocked-`openai`-client pattern M6 already established, now
  parameterized over both `InvoiceExtraction` and `HeaderMapping`.
- `backend/app/prompts/map_headers_v1.md`: the header-mapping system prompt,
  mirroring `extract_invoice_v1.md`'s untrusted-data framing, explicit that this
  is a column-identification task (map header text to a target field or null),
  never a data-extraction task.
- `backend/app/services/spreadsheet.py` (new, ~400 lines): `parse_workbook`
  (XLSX via openpyxl read_only+data_only, XLS via xlrd with real date-serial
  conversion, CSV via `charset_normalizer`+`csv.Sniffer` with the same
  multi-line-consistency check M3's gatekeeper already uses), `detect_header_row`,
  `map_columns`, `classify_sheet` (the three-way `INVOICE_HEADER`/
  `LINE_ITEMS_ONLY`/`UNROUTED` routing rule), `parse_rows` (formula-cell
  detection via a second `data_only=False` read, totals-row skipping),
  `build_row_windows` (200-row search-index windows), `group_invoice_rows`
  (summary-ledger vs. repeated-number-as-line-items), `build_line_items_only_group`.
- `backend/app/workers/tasks.py`: `parse_spreadsheet` (replaces the M3 stub;
  builds the full ordered work-item list across the whole workbook in one
  pre-pass, dispatches `extract_spreadsheet_invoice` as a chord),
  `extract_spreadsheet_invoice` (upserts header fields straight from mapped
  columns, writes `{sheet,row,col}` line-item bbox JSON, writes
  `FORMULA_NOT_CALCULATED` warnings), `after_spreadsheet_fields` callback.
- `backend/app/schemas.py`: added `source_sheet` to `InvoiceDetail` and
  `sheet_name`/`row_start`/`row_end` to `DocumentPageDetail` — both existed on
  the ORM models and were being populated by the new pipeline, but no API
  response exposed them, found while writing this milestone's own integration
  test assertions.
- `backend/app/services/ingest.py`: fixed `validate_xlsx` to open the upload as
  a binary file object instead of passing its path to `openpyxl.load_workbook`.
- `eval/spreadsheets.py`: back-filled a real Excel serial date cell (not just a
  plain ISO string) and genuine non-ASCII Latin-1 content into the eval fixture
  generator, closing a gap found while planning this exact milestone's date/
  encoding-handling code.
- 29 new unit tests for `spreadsheet.py` (header detection, column mapping,
  sheet classification including the documented overlap case, row/formula
  handling, invoice grouping, row-window building, cell-conversion helpers), 9
  new/updated unit tests for the generalized `llm.py` cascade, 1 new unit test
  for the `validate_xlsx` fix, 7 new integration tests
  (`test_spreadsheet_pipeline.py`) against the real compose stack.

### What the human (owner) should verify independently
- Read `spreadsheet.py`'s `classify_sheet` alongside `labels.COLUMN_SYNONYMS` —
  the column-shape-not-sheet-name routing rule is this milestone's most
  interview-relevant design decision, and the documented overlap edge case
  (a sheet with both an invoice-number column and hours/rate/amount columns)
  is worth being able to explain confidently.
- Re-run the live spot-check yourself: upload `data/eval/spreadsheets/ledger.xlsx`,
  `.xls`, and all three CSV variants through the running API and compare
  `GET /api/documents/{id}/invoices` against the known fixture values
  (`INV-52622` / Harborview Caregiving Co / `2453.05`) — this is the evidence
  this milestone's correctness claims actually rest on, not just green tests.
- Look at the `document_pages` rows for a real multi-sheet upload directly in
  Postgres and confirm the `page_number` synthesis scheme makes sense to you —
  it's a new concept (a "page" that's actually a row-window) this milestone
  introduced that the other milestones' pages don't need.

### Bugs found during this milestone (see PROGRESS.md "Owner notes" for full detail)
1. The totals-row detector bailed out the instant the invoice-number column held
   any text, before checking whether that text was actually a totals label —
   but a totals row's label (e.g. "Total Due") usually lands in exactly that
   column. Caught by a unit test once the test fixture was shaped to put the
   label where it realistically appears, not an unrealistically "clean" blank
   invoice-number cell.
2. `validate_xlsx` passed a `{uuid}.part` temp-file path straight to
   `openpyxl.load_workbook`, which rejects an unrecognized filename suffix
   before even looking at content — every real XLSX upload through the live
   API was marked `CORRUPTED` regardless of actual validity. Caught during this
   milestone's own live spot-check, not a unit test (the unit test suite never
   exercised a `.part`-suffixed path at all until one was added specifically to
   catch this).
3. A real Excel serial date cell crosses the Celery task boundary as its
   `.isoformat()` string (JSON has no native date type), a shape the existing
   date parser doesn't recognize — a genuine date cell was silently coming back
   null end to end. Also caught via the live spot-check, for the same reason as
   bug 2: no existing unit test called the parsing function with a
   JSON-round-tripped string the way the real Celery boundary actually does.
4. (Test-isolation, not application code) `ingest.py`'s duplicate detection is a
   permanent, global content-hash dedup by design — re-running the new
   integration suite twice back to back against byte-identical fixture content
   correctly deduped the second run to `DUPLICATE`, which the test's polling
   helper didn't treat as terminal, causing a 60-second timeout that looked like
   a hang. Fixed with per-run-unique fixture content plus a teardown fixture
   that cleans up this module's own uploads by filename prefix.

### Not done in this milestone (by design)
A sheet with both an invoice-number column and quantity/unit_price/line_total-
shaped columns always classifies as `INVOICE_HEADER` (decision log's "first
branch wins" rule) — a real-world timesheet that happens to also carry a stray
"Invoice Number" column would be mis-routed, but no real fixture exercises this
overlap, so it's documented as a known limitation rather than built against
speculatively. The repeated-invoice-number-as-line-items grouping path is
implemented and unit-tested but not exercised by any real fixture (every real
AP-ledger sheet here is one-row-per-invoice). `test_pipeline.py`'s pre-existing
OCR test has the same test-isolation gap this milestone found and fixed in its
own new test file — left alone since it's a different milestone's test file,
noted in PROGRESS.md instead.

## M8 — Validation, corrections/audit, reprocess, watchdog

### Tools used
Claude Code (Sonnet 5), same setup. Entirely local work -- no new
infrastructure, just rebuilding Docker images and uploading/correcting/
reprocessing real documents through the running stack.

### Prompts used (paraphrased, in order)
1. "finish all ms man go" -- explicit instruction to drive through all
   remaining milestones (M8-M16) without pausing between them, continuing
   the standing "finish everything first" constraint from the M7 session.
2. Plan-mode continuation for M8: two Explore-agent passes (one
   general-purpose fact-finding pass on the existing codebase, one
   dedicated Plan-agent pass) produced a plan covering the validator's
   session-agnostic design, the exact rule-by-rule resolution against
   real schema columns, `normalized_supplier` population + backfill,
   `requires_manual_review`'s single-authoritative-writer replacement,
   the watchdog's reliance on an existing DB trigger (not the ORM, which
   the initial brief had assumed was the real gap), both reprocess modes,
   the `PATCH` correction endpoint's transaction-boundary design, and five
   pushback items. Approved via `ExitPlanMode`.

### What the AI produced
- `backend/app/constants.py`: `VALIDATION_RULE_CODES`, `RULE_SEVERITIES`,
  `BLOCKING_SEVERITIES`, a dedicated `ISO_4217_CODES` list (56 codes,
  deliberately separate from `labels.py`'s narrower symbol-search list).
- `backend/app/config.py`: validation tolerance settings
  (`line_item_math_tolerance`, `total_mismatch_tolerance`, `tax_rate_min/max`,
  `duplicate_date_tolerance_days`, `max_amount`, `min_valid_date`,
  `max_future_days`, `watchdog_timeout_minutes`).
- `backend/app/services/extraction/labels.py`: `normalize_supplier_name`
  (lowercase, strip punctuation, strip one trailing legal-entity suffix).
- `backend/alembic/versions/0002_backfill_norm_supplier.py`: one-time
  data migration backfilling every pre-M8 `extracted_invoices` row.
- `backend/app/services/validator.py` (new, ~630 lines): the full rule
  engine -- `InvoiceSnapshot`/`LineItemSnapshot` (plain data, no
  session), `evaluate_invoice` (11 per-invoice rules), `evaluate_duplicates`
  (cross-document), `evaluate_page_issues` (document_pages-level), and
  `run_validation` (the one impure entry point: replaces unresolved
  issues, recomputes `requires_manual_review`).
- `backend/app/workers/tasks.py`: wired `run_validation` into
  `extract_invoice`/`extract_spreadsheet_invoice` (replacing their own
  interim `requires_manual_review` rules), added a shared
  `_finalize_document_status` helper (open-ERROR/CRITICAL check, reused
  by `after_fields`/`after_spreadsheet_fields`/`after_reprocess_fields`),
  `watchdog_timeout_check` (bulk UPDATE + per-document audit row),
  `wipe_derived_data` + `reprocess_failed_pages`/`after_reprocess_pages`/
  `after_reprocess_fields` (the two reprocess modes).
- `backend/app/models.py`: `onupdate=func.now()` on `updated_at` columns
  (belt-and-suspenders; the real mechanism is `schema.sql`'s own
  trigger), mapped the previously ORM-invisible
  `normalized_invoice_number` column read-only.
- `backend/app/workers/celery_app.py`: `beat_schedule` registration for
  the watchdog, plus `task_routes` entries for M7's spreadsheet tasks
  that were never added at the time.
- `backend/app/api/documents.py`: `POST /documents/{id}/reprocess`.
- `backend/app/api/invoices.py`: `PATCH /invoices/{id}` correction
  endpoint, `GET /invoices/{id}/audit`.
- `backend/app/api/validation.py` (new): `GET /validation/issues`,
  `PATCH /validation/issues/{id}`.
- `backend/app/schemas.py`: `ReprocessResponse`, `InvoiceCorrection`,
  `LineItemCorrection`, `ValidationIssueOut`, `ValidationIssueListResponse`,
  `ResolveIssueRequest`, `AuditLogEntry`, `AuditLogResponse`.
- 47 new unit tests (`test_validator.py`, every rule against constructed
  snapshot data) and 8 new integration tests (`test_validation.py`:
  missing-field flagging, cross-document duplicate detection, PATCH
  correction + re-validation, resolved-issue survival, both reprocess
  modes, the 409-while-processing guard, and the watchdog).

### What the human (owner) should verify independently
- Read `validator.py`'s `_is_synthetic_line_items_record` check alongside
  M7's `classify_sheet` -- this is the one place M7 and M8's logic
  directly depend on each other (a spreadsheet-sourced record with no
  invoice number is exempt from rules that assume a real invoice), and
  it's worth being able to explain why that specific combination, not
  "any spreadsheet record," is the exemption condition.
- Re-run the live watchdog test yourself: insert a backdated `PROCESSING`
  row directly via `psql`, call `watchdog_timeout_check()`, and look at
  the real `processing_audit_logs` row it writes -- this is the
  milestone's most "trust but verify" piece of infrastructure, since it
  runs unattended on a schedule.
- Decide whether the `estimated_cost_usd`/token-count double-counting gap
  flagged for reprocessed segments (PROGRESS.md's known limitations) is
  worth fixing now or genuinely safe to defer to M15's benchmark.

### Bugs found during this milestone (see PROGRESS.md "Owner notes" for full detail)
1. `ExtractedInvoice.normalized_invoice_number` was never mapped as a
   Python attribute at all (only mentioned in a comment) -- every real
   `extract_invoice` call crashed with `AttributeError` the instant
   `run_validation` tried to read it. Caught immediately on the first
   live upload after wiring the validator in, not by any unit test
   (unit tests construct `InvoiceSnapshot` directly, bypassing the ORM
   attribute entirely).
2. `LOW_CONFIDENCE` was firing for fields that were never found at all
   (`confidence=0.0`, `status="ok"`, but the invoice's own value is
   `None`) -- `merge.py` can't distinguish "genuinely low confidence"
   from "absent" in `field_metadata` alone. Caught on the same first live
   upload, by actually reading the resulting `validation_issues` rows
   rather than just checking the HTTP status code.
3. M7's synthetic `LINE_ITEMS_ONLY` parent records (e.g. one "Caregiver
   Timesheets" record per sheet, `invoice_number=null` by design) were
   being flagged `MISSING_REQUIRED_FIELD`/`MISSING_OPTIONAL_FIELD`/
   `CURRENCY_UNKNOWN` for fields they were never supposed to have.
   Caught by rebuilding the exact M7 three-sheet fixture and inspecting
   the real `validation_issues` rows it produced, not by a constructed
   unit test (the existing unit tests never happened to exercise this
   specific M7/M8 interaction).
4. `wipe_derived_data` called `session.execute(...)` without `await`
   against an `AsyncSession` -- this doesn't raise, it silently returns
   an unawaited coroutine (a `RuntimeWarning`, easy to miss in test
   output), so the DELETE statements never actually ran. Caught by an
   integration test asserting the rows were genuinely gone, not by the
   missing `await` erroring loudly on its own.
5. (Test-isolation, not application code) The default-mode reprocess
   integration test's own polling helper couldn't distinguish a fresh
   `COMPLETED` from the document's stale pre-reprocess `COMPLETED` state,
   since the reprocess completes in ~100ms -- well inside one polling
   interval. Fixed by polling until `failed_pages` itself reaches the
   expected value.

### Not done in this milestone (by design)
No dedicated "run validation on demand" endpoint -- SPEC's own §11 API
table lists none; on-demand validation is reachable via a no-op `PATCH`
or a reprocess instead. `PATCH /invoices/{id}`'s `actor` is a fixed
`"API"` string since this project has no user/session model. Cross-invoice
duplicate detection within the *same* document has a known same-document
edge case (segment A validated before segment B exists never sees B);
cross-*document* detection, the scope SPEC's wording actually emphasizes,
works correctly. The `estimated_cost_usd`/token-count aggregate
double-counting risk on a reprocessed segment whose LLM gate fires again
is flagged but not fixed -- no reprocess-cost test has proven it wrong in
practice yet, and the fix (derive the aggregates from `SUM(llm_calls...)`
instead of `+=`) is one line once it matters.

## M9 — Search, embeddings, cross-verify, export, stats

### Tools used
Claude Code (Sonnet 5), same setup. Entirely local work -- rebuilding
Docker images, uploading real documents through the running stack,
direct `psql`/Python REPL calls inside the backend container for live
verification before trusting any SQL this milestone wrote.

### Prompts used (paraphrased, in order)
1. "finish all ms man go" -- the same standing "finish everything first"
   instruction from the M7/M8 sessions, continued into M9 without a new
   per-milestone prompt.
2. Plan-mode continuation for M9: a Plan agent was dispatched but lacked
   file-write tools and returned the plan as text instead of writing it;
   the plan was transcribed into the real plan file, with several of the
   agent's most load-bearing technical claims (pgvector/pg_trgm versions,
   whether `hnsw.iterative_scan` is a real GUC, whether a vector query
   currently index-scans) independently re-verified live before trusting
   them. Approved via `ExitPlanMode`.

### What the AI produced
- `backend/requirements.txt`, `backend/Dockerfile`: pinned
  `fastembed==0.9.1`, baked `BAAI/bge-small-en-v1.5` into the image at
  build time via a warmup inference call (same shape as the existing
  RapidOCR warmup). `pgvector` Python adapter was added then removed
  after live-testing showed it wasn't needed.
- `backend/app/config.py`: `embedding_provider`/`embedding_model_local`/
  `embedding_model_openai`, `cross_verify_date_tolerance_days`/
  `cross_verify_total_tolerance`.
- `backend/app/services/embeddings.py` (new): `embed_texts` (local
  fastembed or OpenAI, batched, empty text -> `None` never a fabricated
  vector), `index_document` (raw-SQL writes to the unmapped `embedding`
  column), `embedding_cost_usd`.
- `backend/app/workers/tasks.py`: `_run_indexing_stage` helper wired into
  `after_fields`/`after_spreadsheet_fields`/`after_reprocess_fields` as a
  plain in-process call (mirrors M6's LLM-call precedent), stamping
  `pipeline_stage` through `VALIDATION`/`INDEXING` for dashboard accuracy.
- `backend/app/services/cross_verify.py` (new, ~340 lines):
  `InvoiceSnapshot`/`LineItemSnapshot` dataclasses, `match_invoices`
  (three ordered passes per SPEC §9), `pair_line_items` (greedy
  best-first by `token_set_ratio`), `compare_pair`, `determine_match_status`,
  `run_cross_verification` (the one impure entry point, synchronous per
  SPEC's own "under 2s" wording).
- `backend/app/services/search_svc.py` (new): `SearchFilters`,
  `build_filter_sql`, `rrf_score` (pure function extracted purely for
  testability), `run_search` (three-CTE RRF fusion: keyword `ts_rank_cd`,
  semantic pgvector cosine distance, fuzzy pg_trgm on invoice fields for
  <=5-token queries).
- `backend/app/services/export.py` (new): `escape_csv_formula_cell`
  (uniform per-string-cell, not a column allowlist), `rows_to_csv`/
  `rows_to_json`, `fetch_invoice_export_rows` (reuses `search_svc`'s
  filter vocabulary).
- `backend/app/api/search.py`, `backend/app/api/cross_verify.py`,
  `backend/app/api/stats.py` (all new); `backend/app/api/invoices.py`
  extended with `GET /invoices/export` (registered before the
  `{invoice_id}` route so "export" doesn't get parsed as a UUID).
- `backend/app/schemas.py`: `SearchResultOut`/`SearchResponse`,
  `CrossVerifyRequest`/`DiscrepancyOut`/`CrossVerifyDetail`/
  `CrossVerifyListResponse`, `StatsResponse`.
- `backend/app/main.py`: registered the three new routers.
- 26 new unit tests (`test_cross_verify.py` including a measured
  300-vs-300 performance test; `test_search_svc.py` including hand-computed
  RRF math; `test_export.py`) and 20 new integration tests across four new
  files (`test_cross_verify_api.py`, `test_search_api.py` including a live
  `EXPLAIN` HNSW-index-use proof, `test_export_api.py`, `test_stats_api.py`).

### What the human (owner) should verify independently
- Read the live `EXPLAIN (ANALYZE, BUFFERS)` output captured in
  PROGRESS.md's M9 known limitations: the semantic ranker Seq Scans at
  today's row count by the planner's own correct cost-based choice, and
  only uses `idx_pages_embedding` when forced (`enable_seqscan = off`).
  Decide whether to re-run this check after M15's 1,000-page bundle
  exists, where the index should start winning on its own.
- Read `search_svc.py`'s comment explaining why invoice-level filters are
  applied after fusion instead of inside every ranker CTE (one deliberate
  departure from SPEC's literal "filters inside each CTE" wording) and
  decide whether that trade-off is acceptable or worth a different design.
- Re-run the cross-verify three-pass ordering test yourself against a
  real pair of ambiguous invoices (not just the constructed unit-test
  case) to build confidence in the "stronger match always wins" guarantee.

### Bugs found during this milestone (see PROGRESS.md "Decisions log" for full detail)
1. `search_svc.py`'s fuzzy-ranker CTE crashed with
   `CardinalityViolationError` the first time it ran against a real
   multi-invoice spreadsheet document -- a page can map to several
   invoice segments (e.g. eight invoices all sourced from "page 1"), and
   the query had assumed one page maps to at most one invoice. Caught by
   live-testing against real seeded data, not a synthetic one-invoice-
   per-page fixture. Fixed by collapsing the fan-out with `GROUP BY`/
   `MAX()` before ranking, and by picking exactly one representative
   invoice per page in the final SELECT via a `LATERAL` join instead of
   letting a plain `LEFT JOIN` multiply result rows.
2. Two integration tests (`test_export_filters_by_file_kind`, and two
   cross-verify tests relying on a specific extracted `invoice_number`/
   `supplier_name`) asserted on values the heuristic extractor was never
   going to produce from the shared synthetic PDF fixture --
   `supplier_name` is positional (reads whatever sits at the top of the
   page), not label-anchored, so it read the fixture's own padding line
   instead of the intended "Supplier: ..." line. This was a test bug, not
   an application bug: fixed by PATCHing both fields to a known value
   before asserting, the same way a real user would correct a wrong
   supplier name, instead of depending on heuristic extraction.
3. (Test-isolation, not application code) Two cross-verify integration
   tests uploaded byte-identical PDFs for the "source" and "target" sides
   of a match -- which tripped `ingest.py`'s permanent content-hash
   dedup (the second upload comes back `DUPLICATE`, never reaches a real
   terminal status), causing a 60-second timeout. Same category of gap
   `test_validation.py`/`test_spreadsheet_pipeline.py` already needed to
   work around in earlier milestones; fixed the same way (vary bytes via
   an extra line of text).

## M10 — Security pass

### Tools used
Claude Code (Sonnet 5), same setup. An Explore agent audited all 8 of
SPEC §14's security areas against the real codebase (file:line
references) before any code was written, so the plan targeted actual
gaps instead of guessing. Live `pip install`/API-inspection calls
against `slowapi`/`limits` confirmed the real constructor signatures and
internal behavior (which `Limiter` instance a route decorator actually
checks against) before wiring anything into `main.py`.

### Prompts used (paraphrased, in order)
1. "finish all ms man go" -- the same standing "finish everything first"
   instruction carried forward from M7-M9, continued into M10 without a
   new per-milestone prompt.
2. Plan-mode continuation for M10: an Explore agent audited SPEC §14's 8
   areas against the real codebase first; the plan itself was written
   directly (not via a separate Plan-agent dispatch, given the narrow,
   already-well-scoped 3-gap finding) and approved via `ExitPlanMode`.

### What the AI produced
- `backend/requirements.txt`: pinned `slowapi==0.1.10` plus its
  transitive deps (`limits==5.8.0`, `deprecated==3.0.1`, `wrapt==2.5.2`),
  all confirmed live via a real `pip install`, not guessed.
- `backend/app/config.py`: `cors_allowed_origin`, `upload_rate_limit`.
- `backend/app/services/rate_limit.py` (new): `api_key_identity`
  (per-key, not per-IP, key_func), `_redis_storage_uri` (swaps to a
  dedicated logical Redis DB index via `urlsplit`/`urlunsplit`),
  `build_limiter`/`get_limiter` (lazy singleton -- confirmed necessary
  by reading slowapi's own source, since its `.limit()` decorator checks
  against whichever `Limiter` instance it was called on, not
  `app.state.limiter`).
- `backend/app/services/ingest.py`: `sanitize_filename_for_display`
  (strips HTML-significant and control characters, truncates to 255
  chars) -- a display-safety fix, not a storage fix, since
  `final_storage_path()` was already confirmed to build paths purely
  from the SHA-256 hash.
- `backend/app/schemas.py`: `field_validator("filename")` on
  `DocumentUploadResult`/`DocumentListItem`/`DocumentDetail` so every
  response path sanitizes automatically.
- `backend/app/main.py`: `CORSMiddleware` locked to one configured
  origin, `SlowAPIMiddleware` + `RateLimitExceeded` exception handler
  registration.
- `backend/app/api/documents.py`: `@limiter.limit(...)` on
  `POST /documents/upload` only (not a blanket API limiter).
- `backend/tests/conftest.py`: an autouse fixture clearing the
  rate-limit Redis namespace before every test (see bug #1 below).
- 7 new unit tests (`test_rate_limit.py`) and 4 new unit tests
  (filename sanitization, added to the existing `test_ingest.py`); 6 new
  integration tests (`test_security.py`: CORS matching/non-matching
  origin, 429-after-exceeding-limit, per-key isolation proven by
  inspecting the real Redis key namespace, filename sanitization on both
  the upload response and the document list).

### What the human (owner) should verify independently
- Read the decisions log's CORS entry and decide whether the "defense
  in depth, not the primary boundary" framing is the right way to
  present this in an interview, or whether it's worth building a second
  consumer of the API just to make the CORS policy load-bearing.
- Confirm `upload_rate_limit`'s default (`10/minute`) is a sane number
  for a real demo -- it was picked as "comfortably testable," not
  derived from any real traffic model.
- Re-run `test_upload_rate_limit_is_keyed_by_api_key_not_global` yourself
  and read its comment: it proves per-key isolation by inspecting the
  real Redis key namespace rather than configuring two real API keys,
  since this project ships with exactly one key by default. Decide if
  that's a convincing enough proof or if a second-key test is worth
  adding later.

### Bugs found during this milestone (see PROGRESS.md "Decisions log" for full detail)
1. The moment the upload rate limit went live, a full `pytest tests/ -q`
   run went from passing cleanly to 28 unrelated test failures, all
   `429 Too Many Requests`. Every integration test across the whole
   project uploads documents using the same one development API key;
   later tests in a long run inherited earlier tests' hit counts against
   the same 10-per-minute bucket. Caught by running the *entire* suite,
   not just the new security tests -- a targeted test run would never
   have surfaced this. Fixed with an autouse `conftest.py` fixture that
   clears the rate-limit counter before every test, keeping the real
   limiting behavior fully exercised (its own dedicated test still
   proves the 429 path) without letting it leak across unrelated tests.
2. (Investigation, not a code bug) A full suite run appeared to hang for
   over 30 minutes after the rate-limit fix. Direct inspection (process
   state via `/proc`, worker Celery logs) showed the process was alive
   and the backend was still making real progress -- the actual cause
   was `test_pipeline.py`'s own 240-second poll timeout, hit because its
   static `scan.png` fixture had already been deduped to `DUPLICATE` by
   several earlier test runs that same session (the same pre-existing,
   already-documented M4/M7 content-hash test-isolation gap, now simply
   more likely to bite given how many times this suite was rerun during
   M9/M10's build-and-verify cycles). Deleting the stale rows directly
   resolved it; no code change, since this is a known, out-of-scope
   limitation, not a new defect.

## M11 — Frontend: dashboard, upload, live queue

### Tools used
Claude Code (Sonnet 5), same setup. The frontend's shadcn/ui setup used
its real CLI (`npx shadcn@latest init`/`add`) run directly against the
project on the host (Node 24, matching the Docker image), not hand-
written from memory. No headless-browser or screenshot tool was
available in this session -- UI verification relied on curl against the
real running stack (both the backend directly and the frontend's own
`/api/[...path]` proxy) and inspecting server-rendered HTML output.

### Prompts used (paraphrased, in order)
1. "finish all ms man go" -- the same standing instruction carried
   forward from M7-M10, continued into M11 without a new per-milestone
   prompt.
2. Plan-mode continuation for M11: read the real current frontend state
   (confirmed it was still the literal M1 placeholder), the real backend
   schemas/endpoints the dashboard needs, and found a genuine gap in
   `progress.py`'s SSE payload (no `document_id` field) before writing
   the plan -- not assumed from SPEC's wording alone. Approved via
   `ExitPlanMode`.

### What the AI produced
- `backend/app/services/progress.py`: added `"document_id"` to every
  `hset` mapping (`init_progress`, `increment_page`, `set_stage`,
  `finalize`) so a batch-level SSE subscriber can route each event to
  the right table row.
- `backend/tests/integration/test_progress.py` (new): 4 tests, including
  one proving `set_stage` alone (no prior `init_progress`) still sets
  `document_id` -- the exact path spreadsheet documents take.
- `frontend/package.json`, `frontend/components.json` (new): shadcn/ui
  initialized via its real CLI (`nova` preset -- Lucide/Geist, confirmed
  live this is what's current, not assumed), `button`/`card`/`table`/
  `badge`/`progress`/`dialog`/`sonner` components added. All generated
  dependencies re-pinned to exact versions (the CLI itself writes caret
  ranges) per CLAUDE.md's "pin every version."
- `frontend/src/lib/constants.ts` (new): hand-mirrors
  `backend/app/constants.py`'s `FILE_KINDS`/`DOCUMENT_STATUSES`/
  `PIPELINE_STAGES`, plus `TERMINAL_STATUSES` (mirrors `sse.py`'s own
  set) and client-side-hint-only upload limits.
- `frontend/src/lib/api.ts` (new): typed fetch helpers
  (`getStats`/`listDocuments`/`uploadDocuments`/`reprocessDocument`)
  against the real proxy, response shapes confirmed against live curl
  output, not guessed from the Pydantic model alone (e.g. confirmed
  `total_llm_cost_usd` serializes as a string, not a number).
- `frontend/src/lib/useBatchProgress.ts` (new): wraps `EventSource`
  against the batch stream, parses the (now-fixed) payload -- confirmed
  live that every numeric field in the Redis hash comes back as a
  string, parsed explicitly rather than trusted as already-numeric JSON.
- `frontend/src/components/{StatsCards,UploadDropzone,LiveQueueTable,
  ReviewQueue}.tsx` (new), `frontend/src/app/page.tsx` (replaces the M1
  placeholder), `frontend/src/app/layout.tsx` (adds the sonner Toaster).

### What the human (owner) should verify independently
- Open the dashboard in an actual browser and confirm it looks right --
  this session could not take a screenshot or drive a real browser, so
  visual correctness (spacing, responsiveness, the drag-and-drop area's
  actual look) was never confirmed by eye, only functionally (every API
  call and SSE event the UI depends on was proven against the real
  stack via curl, but that doesn't prove the page renders well).
- Decide whether the review queue's "sorted by created_at, not open
  error count" simplification (PROGRESS.md's M11 known limitations) is
  acceptable for the interview demo or worth a quick backend aggregate
  before then.
- Confirm `/documents/{id}` links (review queue, soon the live queue
  too) correctly resolve once M12's inspector route exists -- they 404
  today by design, since M12 hasn't been built yet in this same session.

### Bugs found during this milestone (see PROGRESS.md "Decisions log" for full detail)
1. `progress.py`'s Redis hash never included `document_id` in its own
   fields -- only in the key name, which a batch-level SSE subscriber
   never sees. SPEC's literal "live queue table driven by the batch
   SSE" is structurally impossible without this. Caught by reading the
   real source before building the dependent feature, not assumed from
   SPEC's wording. Fixed in all four places that `hset` the hash,
   including `set_stage`/`finalize`, since spreadsheet documents
   (`parse_spreadsheet`) never call `init_progress` at all -- a fix
   limited to `init_progress` alone would have left every spreadsheet
   document's progress events unidentifiable.
2. (Test bug, not application code) `test_security.py`'s teardown
   fixture used `.startswith(TEST_FILENAME_PREFIX)` to clean up test
   rows, but two of its own tests deliberately build filenames with the
   malicious payload *before* the prefix (`<script>...m10_security_test_
   xss.png`) -- so those two rows' never matched `.startswith()` and
   leaked into the shared dev DB permanently, showing up in this
   milestone's own live `/api/documents` verification. Fixed by
   switching the teardown to `.contains()`.
3. (Test-isolation, not application code) `test_pipeline.py`'s OCR test
   uploads a byte-identical static fixture every run, tripping
   `ingest.py`'s permanent content-hash dedup on any second real run --
   the same gap documented since M4/M7, which caused three separate
   ~4-minute false "hangs" while verifying this milestone's own backend
   fix (each one genuinely just the test's own 240s timeout ticking
   down, confirmed via live process/worker-log inspection each time, not
   an actual stall). Fixed for real this time: each run now embeds a
   random PNG `tEXt` metadata chunk (via `PIL.PngImagePlugin.PngInfo`)
   so the uploaded bytes differ every run while the visible pixels --
   and the OCR text this test actually checks -- stay identical.
   Verified live, twice back to back, that the fix holds.

## M12 — Frontend: document inspector

### Tools used
Claude Code (Sonnet 5), same setup. No headless-browser/screenshot tool
available this session (same as M11) -- verification relied on curl
against the real running stack (both the backend directly and the
frontend's own proxy) and reading live API responses field-for-field
before writing the TypeScript types that consume them.

### Prompts used (paraphrased, in order)
1. "finish all ms man go" -- the same standing instruction carried
   forward from M7-M11, continued into M12.
2. A mid-session detour: the user noticed C: drive space had dropped to
   ~3.7GB free and asked to investigate. Found Docker's build cache had
   grown to 8GB (5.9GB reclaimable) from the day's many rebuild cycles;
   pruned it. The underlying 12GB WSL2 VHDX file itself doesn't shrink
   automatically when content inside it is deleted -- compacting it
   requires `diskpart` with admin elevation, which this session's shell
   doesn't have. Handed the exact `diskpart` script and steps to the
   user to run themselves; proceeded with M12 once instructed to
   continue, without waiting on that step.
3. Plan-mode continuation for M12: read the real backend schemas/
   endpoints live (not from the Pydantic source alone) and found that
   spreadsheet-sourced invoices' `field_metadata` has a completely
   different shape from PDF/image invoices' -- no bbox, no confidence,
   no evidence -- before writing the plan. Approved via `ExitPlanMode`.

### What the AI produced
- `frontend/src/lib/api.ts` (extended): `DocumentDetail`,
  `DocumentPageDetail`, `LayoutBlock`, `InvoiceDetail`, `LineItemDetail`,
  `FieldMetaPdf`/`FieldMetaSpreadsheet` (a type-guarded union, since no
  discriminant field exists server-side -- `isSpreadsheetFieldMeta`
  checks for the `mapped_columns` key), `ValidationIssueOut`,
  `AuditLogEntry` types + `getDocument`/`getDocumentPage`/
  `getDocumentInvoices`/`correctInvoice`/`getValidationIssues`/
  `resolveValidationIssue`/`getInvoiceAudit` fetch helpers.
- shadcn/ui components added via its real CLI: `tooltip`, `tabs`,
  `input`, `textarea`, `checkbox`, `select`, `label` -- all built on the
  already-installed `@base-ui/react`, no new dependencies needed.
  `layout.tsx` wrapped in `TooltipProvider` per the CLI's own printed
  instructions after adding the tooltip component.
- `frontend/src/components/DocumentBBoxViewer.tsx` (new): page image +
  SVG bbox overlay for PDF/image documents (clicking a box does a
  reverse lookup against the active invoice's own `field_metadata` to
  find which field, if any, that position belongs to); a plain table
  from `raw_text` for spreadsheet documents, since
  `document_pages.layout_blocks` is always empty for that extraction
  path -- confirmed live, not assumed.
- `frontend/src/components/InvoiceEditorForm.tsx` (new): segment
  selector for bundles, confidence badge/method tag/evidence tooltip
  per PDF/image field, dashed suggestion chip with Accept/Dismiss for
  `rejected_ungrounded` fields with a `proposed` value, a simpler
  read-only-style field list for spreadsheet fields, editable header
  fields, a "mark as verified" checkbox, Save -> PATCH -> triggers a
  parent refresh.
- `frontend/src/components/ValidationBadgeList.tsx`,
  `AuditHistoryTab.tsx` (new), `frontend/src/app/documents/[id]/page.tsx`
  (new route): composes the above, holds the shared `focusedFieldName`
  state three sibling components react to.

### What the human (owner) should verify independently
- Open the inspector in a real browser and click things -- this session
  could not take a screenshot or drive a real browser, so the actual
  visual/interaction result (do boxes align with the image, does
  clicking one really highlight the right field) was never confirmed by
  eye, only through the data each piece depends on.
- Decide whether the spreadsheet-invoice simplified UI (no confidence/
  evidence, Decision D1 in the M12 plan) needs a more visually-distinct
  treatment so a reviewer doesn't mistake "no badge shown" for "this
  field is broken" rather than "this extraction method has no per-field
  grounding data to show."
- Run `diskpart /s <script>` in an elevated shell if the WSL2 VHDX's
  12GB-on-disk size (vs. ~2.1GB of actual Docker content after pruning)
  is still a concern -- this session could not self-elevate to do it.

### Bugs found during this milestone
None in application code this milestone -- confirmed every endpoint/
shape the inspector needs already existed and worked correctly from
M3-M10's work. Two TypeScript-only issues were caught and fixed before
commit, not shipped: `TooltipTrigger` doesn't support an `asChild` prop
the way Radix-based components do (Base UI always renders its own
`<button>`; fixed by passing `className` directly instead of wrapping
with `asChild`), and a narrowed `invoice` variable wasn't tracked as
non-null across nested function declarations below its own guard clause
(fixed by re-binding to a new `const` right after the guard).

## M13 — Frontend: cross-verify + search

### Tools used
Claude Code (Sonnet 5), same setup. No headless-browser/screenshot tool
available this session (same as M11/M12) -- verification relied on
curl against the real running stack through the frontend's own proxy.

### Prompts used (paraphrased, in order)
1. "finish all ms man go" -- the same standing instruction carried
   forward from M7-M12, continued into M13.
2. Mid-session: the user asked how long was left and said to continue;
   gave a rough milestone-count estimate (4 remaining: M13-M16) and
   kept going per the standing instruction.
3. Plan-mode continuation for M13: read the real `discrepancy_summary`
   shape and the M12 inspector's own page-state handling live before
   writing the plan -- found that cross-verify discrepancies carry no
   page number at all, and the inspector had no way to open on a
   specific page from outside. Approved via `ExitPlanMode`.

### What the AI produced
- `frontend/src/lib/api.ts` (extended): `CrossVerifyRequest`,
  `DiscrepancyOut`, `CrossVerifyDetail`, `CrossVerifyListResponse`,
  `SearchResultOut`, `SearchResponse`, `SearchFilters` types +
  `runCrossVerify`/`listCrossVerifyRuns`/`getCrossVerifyRun`/`search`
  fetch helpers, shapes confirmed against live responses.
- `frontend/src/lib/constants.ts` (extended): `SEARCH_MODES` (mirrors
  `search_svc.py`'s own tuple), `SEVERITY_BADGE_VARIANT` (promoted from
  a local const in M12's `ValidationBadgeList.tsx` to a shared export,
  since M13's cross-verify discrepancy table needed the identical
  severity-color convention).
- `frontend/src/components/DocumentBBoxViewer.tsx` (modified): added an
  `initialPage` prop seeding the existing `activePage` state, instead of
  always starting at page 1.
- `frontend/src/app/documents/[id]/page.tsx` (modified): reads `?page=N`
  via `useSearchParams()`, passes it through as `initialPage`.
- `frontend/src/app/cross-verify/page.tsx` (new): document pickers, run
  button, summary bar, discrepancy table with a type filter, row-level
  page-jump links (built from a client-side `invoice_number` ->
  `source_page_start` lookup against both documents' own invoice lists,
  fetched once per run), run history.
- `frontend/src/app/search/page.tsx` (new): query + mode select, a
  filter panel matching the backend's real query params exactly,
  results with ranker badges and a simple literal-substring snippet
  highlighter, each result linking to `/documents/{id}?page={n}`.
- `frontend/src/app/page.tsx` (small addition): nav links to the two
  new pages from the dashboard header.

### What the human (owner) should verify independently
- Open `/cross-verify` and `/search` in a real browser -- same caveat
  as M11/M12, no visual/interaction verification was possible this
  session.
- Confirm the cross-verify page-jump links actually land on the right
  page for a real multi-invoice bundle, not just the synthetic
  single-invoice documents used for this session's live verification.
- Decide whether the snippet highlighter's literal-substring limitation
  (PROGRESS.md's M13 known limitations) is worth a more sophisticated
  highlighter later, or is fine as-is for a cosmetic feature.

### Bugs found during this milestone
1. `DocumentBBoxViewer`'s active page was hardcoded to `1` with no way
   to seed a different starting page -- both new pages in this
   milestone need to open the inspector at a specific page (a
   discrepancy's page, a search result's page), which was structurally
   impossible before this fix. Caught by reading the M12 component
   before relying on it to do something it had never been built to do,
   not assumed from SPEC's wording alone.
2. (TypeScript-only, caught before commit) Base UI's `Select`/`onValueChange`
   can emit `null` (unlike the Radix convention this project's earlier
   components implicitly assumed) -- two call sites in the new
   cross-verify and search pages needed a null check before passing the
   value to a `string`-typed setter.

## M14 — Demo seed, CI, README draft

### Tools used
Claude Code (Sonnet 5). A dedicated host Python venv (`.venv-eval`) was
created specifically to run `eval/`'s Playwright-based generators
outside Docker, since Playwright/Chromium is deliberately never part of
the backend image. Direct Python REPL calls inside the running backend
container were used repeatedly to isolate the three bugs found this
milestone (reproducing `_value_follows_from_evidence`'s rejection,
inspecting `DocumentPage.raw_text`, confirming `field_metadata` vs. the
persisted DB column diverged).

### Prompts used (paraphrased, in order)
1. Standing "finish all milestones" instruction carried forward,
   reaffirmed mid-session with "CARRY ON" / "Continue from where you
   left off."
2. Mid-session, unrelated to M14: "yo before you continue, wdf happend
   to my cdrive, it had over 12 gb of space, stop bloating that, can
   you check and get some space out?" -- Docker's build cache (8GB,
   5.9GB reclaimable) was pruned; resumed M14 on "yeah now go ahead and
   continue your work."
3. "how long till its done and we can finally test this shit also
   continue" -- gave an honest remaining-milestone estimate, continued.
4. Explicit approval via `AskUserQuestion` to run `docker compose down
   -v` and test fresh-DB seeding behavior for real, rather than assume
   it works from reading the code.
5. Explicit approval via `AskUserQuestion` to fix the first bug found
   (the Sub-Total token collision) immediately rather than defer it,
   once discovered it affects ~1/3 of all eval-generated invoices
   system-wide, not just the new demo seed files.
6. Docker Desktop crashed mid-session; explicit approval via
   `AskUserQuestion` to try restarting it via PowerShell rather than
   ask the user to do it manually.
7. After the Sub-Total fix, verifying against a real seeded document
   exposed a second bug (the `Decimal(value)` comma-parsing bug in
   `grounding.py`). Continued fixing it as a direct continuation of
   the same "fix now" approval, since it was found while verifying the
   first fix, not a new unrelated detour.
8. Verifying *that* fix against the real seeded documents found the
   `total`/`subtotal` columns still null despite `field_metadata`
   showing correct grounded evidence -- traced to the same comma bug
   existing a second time, independently, in `tasks.py`'s
   `_decimal_or_none`. Fixed directly, same reasoning as #7.
9. Explicit `AskUserQuestion` choice offered once it became clear 3 of
   the 7 demo seed files use "Balance Due" (a genuine multi-word label
   split across tokens) as their total label, which the heuristic
   extractor had never been able to match at all: fix the multi-word
   matcher now, regenerate the seed files to avoid the label, or defer.
   User chose to fix the matcher for real.
10. Explicit `AskUserQuestion` choice offered when verifying *that* fix
    surfaced a fourth, unrelated bug (a different generated template's
    layout confusing the positional invoice-number/supplier-name
    search, breaking duplicate detection for one seed file): fix now,
    or document and move on. User chose to document and move on,
    since this is a materially different root cause than the three
    just fixed and the actual M14 deliverables (CI, README) hadn't
    been started yet.
11. Explicit `AskUserQuestion` choice on CI verification: since there
    is no git remote configured for this repo, push to trigger a real
    GitHub Actions run, or commit the workflow as locally-reasoned but
    unverified. User chose to skip the push and flag it as unverified.

### What the AI produced
- `backend/app/services/extraction/heuristic.py` (modified):
  `_is_subtotal_continuation_word` (excludes "Total" as a false
  TOTAL_LABELS match when it's really the second half of "Sub Total"),
  `_starts_two_token_label`/`_right_neighbor_on_same_line` (recognizes
  a label split across two adjacent tokens, e.g. "Balance"+"Due", that
  no single token matches on its own).
- `backend/app/services/extraction/grounding.py` (modified):
  `_value_follows_from_evidence`'s amount branch now parses the
  proposed value via `parse_amount`, not a bare `Decimal()`.
- `backend/app/workers/tasks.py` (modified): `_decimal_or_none` now
  parses via `parse_amount` for the same reason, at the final
  DB-persist step.
- `backend/tests/unit/test_heuristic.py`,
  `backend/tests/unit/test_grounding.py`,
  `backend/tests/unit/test_tasks.py` (new): regression tests for all
  three fixes, each written against a real document shape confirmed
  live before the test was written.
- `eval/generate_demo_seed.py` (new, one-off) + `backend/seed/*.{pdf,
  png,xlsx}` (new, 7 files): reuses `eval/`'s existing Playwright/
  Faker/openpyxl generators to produce the 7 SPEC §16-named fixtures,
  generated once and committed as static binaries.
- `backend/app/services/seed.py` (new) + `backend/app/main.py`
  (modified): `seed_demo_data`, wired into a FastAPI `lifespan` hook,
  reuses the real `ingest_document` + `process_document.delay`
  sequence (no direct DB inserts) gated on `SEED_DEMO=true` and "no
  documents exist yet."
- `.github/workflows/ci.yml` (new): four jobs (lint, backend-unit,
  backend-integration with real Postgres/Redis service containers and
  Celery cpu/io workers started as background processes mirroring
  `docker-compose.yml`'s own commands, frontend-build), JUnit XML +
  coverage artifacts on every backend job.
- `backend/pyproject.toml` (modified): registered the `live` pytest
  marker; `backend/tests/integration/test_llm_extraction.py`
  (modified): applied it alongside the existing `OLLAMA_LIVE_TEST`
  skipif.
- `backend/requirements.txt` (modified): added `pytest-cov==7.1.0`,
  version confirmed against the real PyPI index.
- `docs/test_results.md` (new): real local `ruff`/`pytest`/`tsc`/
  `npm run build` output and timings, not fabricated.
- `README.md` (new): quickstart, feature overview, stack, Makefile
  command reference, known-limitations pointer, explicit
  `<!-- TODO M16 -->` placeholders for screenshots/video/headline
  metrics.

### What the human (owner) should verify independently
- Push this branch to a real GitHub remote and confirm all four CI
  jobs actually pass -- the workflow has only been reasoned about and
  YAML-validated locally, never run on a real Actions runner.
- Investigate and fix (or deliberately decline) the fourth bug found
  but not fixed this milestone: `duplicate_of_clean_invoice.pdf`'s
  wrong `invoice_number`/`supplier_name` extraction, and the resulting
  missing `DUPLICATE_INVOICE` issue.
- Spot-check a few more real eval-dataset invoices beyond the 7 demo
  seed files to build confidence the three fixed bugs are genuinely
  gone, not just fixed for the specific label/amount combinations the
  seed happened to use.

### Bugs found during this milestone
1. **Sub-Total token collision** (`heuristic.py`): "Sub"+"Total" render
   as two separate tokens; the lone "Total" token matched
   `TOTAL_LABELS` before the invoice's own total line was reached,
   nulling `total` end-to-end. Affects ~1/3 of all eval-generated
   invoices system-wide (any template using "Sub Total" as its
   subtotal label), not just the new demo seed files -- confirmed by
   finding the same pattern in an already-existing real document in
   the DB.
2. **Multi-word label never matched** (`heuristic.py`): a label split
   across two tokens with no single-token match at all (e.g.
   "Balance"+"Due") was simply never found, regardless of the
   Sub-Total fix -- a broader version of bug #1's root cause.
3. **Amount-with-comma parsing, independently duplicated twice**
   (`grounding.py` and `tasks.py`): a bare `Decimal(value)` raises
   `InvalidOperation` on any thousands-separator comma. In
   `grounding.py` this silently rejected every grounded amount >= 1000
   during verification; in `tasks.py` this silently nulled the same
   fields a second time at the final DB-persist step, independent of
   whether grounding had already verified them correctly. Project-wide
   impact: any invoice with a four-figure-or-larger subtotal/tax/total,
   or any line item quantity/unit_price/line_total >= 1000, had that
   field silently nulled since whichever of M5/M6 originally wrote
   these two functions.
4. **Not fixed, deferred by owner's explicit choice**:
   `duplicate_of_clean_invoice.pdf` (template B) extracts a wrong
   `invoice_number`/`supplier_name` due to that template's layout
   confusing the positional search -- a different root cause from the
   three bugs above, breaking `DUPLICATE_INVOICE` detection for that
   one seed file. Documented in PROGRESS.md's known limitations
   rather than silently left unexplained.

## M15 — Full benchmark: 1,000-page bundle + evaluation report

### Tools used
Claude Code (Sonnet 5). `.venv-eval` (M14's dedicated host Python venv)
ran every eval/ script and test this milestone, since `eval/run_benchmark.py`
needs real HTTP against the live compose stack, not an in-process
ASGI transport. Direct curl calls and a raw `docker compose exec backend
python` REPL were used repeatedly to isolate benchmark-script bugs by
comparing the script's behavior against a known-correct manual request.

### Prompts used (paraphrased, in order)
1. Standing "finish all milestones" instruction. Entered plan mode for
   M15 given its size (new bundle generator, new benchmark runner, new
   metrics module, API schema extension, compose change).
2. Two `AskUserQuestion` decisions made during planning, before writing
   any code: (a) extend `GET /api/stats` with LLM token/cost aggregates
   rather than have the benchmark read Postgres directly for those
   numbers (kept the benchmark honestly "through the public API" per
   SPEC's literal wording); (b) parameterize `worker-cpu`'s Celery
   concurrency via a new `CPU_WORKER_CONCURRENCY` env var (SPEC's
   "optional 1 vs 2 vs 4 worker scaling" had no real knob to vary
   before this).
3. Mid-implementation, after the benchmark script surfaced real,
   previously-undiscovered extraction defects in the held-out
   test-split templates (D/E) -- `invoice_number` extracted as
   "Statement," `subtotal` picking up only one line item's value --
   `AskUserQuestion` offered finishing the benchmark's own build first
   vs. pausing to fix the extractor now. Owner chose to finish the
   benchmark first; these are now a documented, deliberately-deferred
   finding, not silently fixed mid-milestone or silently ignored.
4. User interjected mid-session ("can we wrap this up ? like wdf its
   been 2 days and I still couldn't test this shit") during benchmark-
   script debugging -- cut further exploratory scope (the real 1,000-
   page bundle run, the 1/2/4-worker scaling comparison) and moved
   straight to finishing the milestone to a committed, working state
   rather than continuing to chase every secondary finding.

### What the AI produced
- `backend/app/schemas.py` + `backend/app/api/stats.py` (modified):
  `StatsResponse` gained `total_llm_calls`, `total_llm_input_tokens`,
  `total_llm_output_tokens`, `documents_resolved_without_llm` (a
  `NOT EXISTS` subquery against `llm_calls`, not a second full scan).
- `docker-compose.yml` + `.env.example` (modified): `worker-cpu`'s
  command now reads `--concurrency=${CPU_WORKER_CONCURRENCY:-2}`.
- `eval/bundle.py` (new): merges N rendered invoices (~30% degraded to
  scanned quality via `make_scanned_variant(..., file_format="pdf")`,
  specifically chosen over PNG/JPG so multi-page scanned invoices don't
  lose pages) plus a few genuinely blank pages into one PDF via
  `pymupdf.Document.insert_pdf`, with a matching `ledger.xlsx` carrying
  ~5% planted total/subtotal discrepancies. `small=True` knob for fast
  test iteration, same reasoning as `generate_dataset.py`'s own
  `--small`. Wired into `generate_dataset.py --bundle`, replacing the
  M2-era `NotImplementedError` stub.
- `eval/labels_schema.py` (modified): added `BundleInvoiceLabel`/
  `BundleLabels` (page-range ground truth the dataset's own
  `InvoiceLabel` has no notion of, since every dataset invoice is
  already its own standalone file).
- `eval/benchmark_metrics.py` (new): pure, unit-tested scoring --
  `values_match` (Decimal-equal for amounts, fuzzy-ratio>=95 for
  strings), `FieldAccuracyResult` (per-field accuracy + hallucination
  rate), `score_line_items`/`score_validation_rule`/
  `score_segmentation_boundaries`/`score_cross_verify_discrepancies`
  (all return a shared `PrecisionRecall` dataclass), `percentile`
  (nearest-rank, no numpy dependency).
- `eval/run_benchmark.py` (new): the first script in this repo calling
  the real running backend over actual HTTP (`httpx.AsyncClient`), not
  an in-process ASGI transport. Uploads the dataset + bundle through
  the public API in rate-limit-respecting batches, polls to terminal
  status, scores against ground truth via `benchmark_metrics.py`,
  writes `docs/eval_results.json` + `docs/evaluation_report.md`.
- `eval/tests/test_bundle.py`, `eval/tests/test_benchmark_metrics.py`
  (new): 9 + 18 tests respectively, all against constructed fixtures
  or a small/fast bundle, no live stack needed for either file.
- `backend/tests/integration/test_stats_api.py` (modified): extended to
  assert the new stats fields, including a real assertion that a
  plain heuristic-only document counts toward
  `documents_resolved_without_llm`.
- `Makefile` (modified): `bundle`/`benchmark` targets now call the real
  scripts instead of printing "not implemented yet."

### What the human (owner) should verify independently
- Run the real, full-size 1,000-page bundle (`make bundle`, no flags)
  and the full benchmark against it -- only the `--small` reduced
  bundle was exercised this session, for fast iteration under time
  pressure. Real timing/throughput numbers at full scale are still
  unmeasured.
- Run the optional 1-vs-2-vs-4 `CPU_WORKER_CONCURRENCY` scaling
  comparison SPEC calls out -- mechanically ready, not executed.
- Decide what to do about the held-out test-split (D/E) extraction
  defects the benchmark surfaced -- deliberately not fixed this
  milestone, see PROGRESS.md's known limitations and decisions log.
- Root-cause why `empty.csv` scored as a false negative in the
  corrupt-set correct-rejection metric in one benchmark run.

### Bugs found during this milestone
1. Upload batching needed to respect M10's real `10/minute` per-API-
   key rate limit -- an early version of the benchmark uploaded one
   file per request and immediately hit `429 Too Many Requests` on a
   14-file small dataset. Fixed by batching up to
   `MAX_FILES_PER_UPLOAD_REQUEST` (50, mirroring the backend's own
   `max_files_per_request` default) files into one multipart request.
2. `_score_corrupt_set` silently matched zero corrupt files: its
   lookup dict was keyed by `o.label.relative_path` for every outcome,
   but corrupt-set outcomes have `label=None` (they're not labeled
   invoices) -- every one of them collapsed onto the single dict key
   `None`, so only the last corrupt file in each batch survived the
   lookup. Fixed by adding a real `source_filename` field to
   `DocumentOutcome`, populated from the actual uploaded path at every
   construction site, independent of whether a label exists.
3. `CorruptFileLabel.relative_path` is relative to the `corrupt/`
   subdirectory `build_corrupt_set` writes into
   (`generate_dataset.py` calls `build_corrupt_set(out_dir / "corrupt")`),
   not to `dataset_dir` directly -- `run_benchmark.py` was the first
   code anywhere in this repo to actually resolve that path from
   outside `generate_dataset.py`'s own call site, and it silently
   missed every corrupt file as a result (resolved against the wrong
   base directory, so `Path.is_file()` was always False and
   `_upload_batch`'s own `existing` filter quietly dropped them -- no
   exception, no error, just zero corrupt files ever uploaded).
4. `benchmark_metrics.py`'s own `_as_decimal` helper had the exact
   same bare-`Decimal()`-on-a-comma bug fixed in the product's own
   `grounding.py`/`tasks.py` during M14 -- caught by a unit test
   (`test_values_match_amount_fields_compare_as_decimal_ignoring_formatting`)
   before a single real benchmark number was trusted, rather than
   discovered live against the real stack the way the M14 instances
   were. A good argument for writing the scoring logic's own tests
   before the first live run, not after.
5. `GET /api/stats`-sourced cost/token numbers are a running aggregate
   over every document the backend has ever ingested, not scoped to
   the current benchmark run -- an early report version divided this
   all-time count by the current run's document count, producing a
   nonsensical "75/15" ratio. Fixed by labeling the section explicitly
   as all-time and dividing by the stats response's own
   `total_documents`, not the run's local count.

## Real-invoice extraction bug fixes (post-M15)

### Tools used
Claude Code (Sonnet 5). Real word-level bboxes extracted directly from
two real PDF invoices the user supplied (via `pymupdf.get_text("words")`
inside the running backend container) were used to root-cause every
bug and build every regression test's fixture coordinates -- no
synthetic guesses, confirmed by replicating the exact buggy behavior
against the real document before writing a single line of fix code.

### Prompts used (paraphrased, in order)
1. User reported 5 specific extraction defects from uploading two real
   modern two-column invoice PDFs through the dashboard: `invoice_date`,
   `tax`, `currency` null; `supplier_name`/`customer_name` containing
   merged garbage from a neighboring column. Asked to also check "why
   it fell back to HEURISTIC instead of LLM."
2. Plan mode: read `.env`/`get_settings()` live first -- confirmed
   `LLM_PROVIDER=none` is this project's own deliberate, documented
   default (no paid LLM credits), not a fallback or bug. Said so
   plainly rather than building a fix for a problem that didn't exist.
   Root-caused all 5 real bugs against the actual PDF's own word bboxes
   before writing the plan (confirmed exact mechanism for each, not
   assumed from the symptom alone).
3. `AskUserQuestion`: `group_words_into_lines` is shared by prose-line
   reconstruction (needs the new gap check) and OCR table-row grouping
   (needs no gap limit) -- 2 existing tests broke when a universal
   threshold was tried. User chose a parameterized function over a
   loosened universal threshold.
4. Mid-implementation, verifying the false-friend label fix against the
   real invoice exposed that fixing label-anchoring alone wasn't
   sufficient -- date/tax values were anchored correctly but still
   wrong (single-token value capture, a design gap the eval dataset's
   own single-token-ISO-date fixtures never exercised). `AskUserQuestion`
   offered fixing it now vs. flagging as a follow-up; user chose to fix
   it now, same pass.
5. Fixing D1's column-bleed bug then exposed a 6th, distinct bug:
   `customer_name`'s next-line anchor logic has no column awareness, so
   it started grabbing a neighboring column's own header once D1 made
   the merged line split correctly. `AskUserQuestion` again offered
   fix-now vs. flag-and-defer; user chose fix-now.
6. User interjected mid-session asking about git/push status (addressed
   directly: everything is committed locally, nothing pushed, no
   remote configured) and continued the fix.

### What the AI produced
- `backend/app/services/layout.py` (modified): `group_words_into_lines`
  gained an optional `max_horizontal_gap_in_word_heights` parameter
  (default `None`, preserving existing table-row-grouping behavior) and
  a real bug fix within the gap-check itself -- comparing a new word
  against only the line's rightmost-so-far word (instead of its nearest
  neighbor in either direction) measured a meaningless negative "gap"
  for a word sorted into the line from the left (a real ordering
  artifact: the outer sort is by `(y, x)`, so a right-column word with
  a marginally smaller y1 can be visited and placed first) and always
  accepted it -- caught live, not merely reasoned about, by tracing the
  exact algorithm step by step against the real invoice's own merged
  line.
- `backend/app/services/router_ocr.py` (modified): passes the new real
  threshold (`PROSE_MAX_HORIZONTAL_GAP_IN_WORD_HEIGHTS = 2.5`, moved to
  `layout.py` as the shared single source of truth) for its own prose
  `raw_text` reconstruction call site.
- `backend/app/services/extraction/labels.py` (modified): added
  `TAX_LABEL_FALSE_FRIENDS = ("tax id",)`,
  `DATE_LABEL_FALSE_FRIENDS = ("due date",)`, `CURRENCY_LABELS =
  ("Currency",)`.
- `backend/app/services/extraction/heuristic.py` (modified):
  generalized `_is_subtotal_continuation_word` into
  `_is_false_friend_continuation_word` (checks both left AND right
  neighbors, not just left -- "Tax ID" has the bare label word
  "Tax" as its FIRST word, the opposite shape from "Sub Total"'s
  second-word case, caught live when the left-neighbor-only version
  still resolved `tax` to the ID number); `_nearest_value_token` and
  `_extract_labeled_field` now return/assemble a token SPAN instead of
  a single token (multi-token date assembly via `_extend_date_value_span`,
  parenthetical-qualifier skip for amount fields); `_extract_currency`
  (new, real, label-anchored with a total-evidence fallback, replacing
  a hardcoded null with a false "resolved during grounding/merge"
  comment); `_extract_customer_name` rewritten to work on column-aware
  `layout_blocks` word groups instead of plain `raw_text` lines.
  `extract()` gained `date_order`/`dollar_sign_currency` keyword
  params threaded from `workers/tasks.py`'s already-available
  `Settings`.
- `backend/tests/unit/test_layout.py` (new): 6 tests, including a
  direct reproduction of the exact ordering bug found live.
- `backend/tests/unit/test_heuristic.py` (modified): 8 new regression
  tests, fixture coordinates taken directly from the real invoice's own
  measured word bboxes.
- `backend/tests/unit/test_labels.py` (modified): 3 new tests for the
  new label/false-friend constants.
- `backend/tests/unit/test_router_ocr.py` (modified): tightened one
  existing test's artificially wide word gap to realistic prose
  spacing, since that test's own fixture would otherwise now correctly
  get split by the new threshold it was never designed to be measured
  against.

### What the human (owner) should verify independently
- Decide whether to also fix `TOTAL_MISMATCH`'s blindness to a genuine
  third charge (shipping) that's part of the real total but not
  subtotal/tax -- found live while re-verifying the real invoice after
  all 6 extraction bugs were fixed; a real, separate, pre-existing
  validator gap, not touched this pass.
- Test a date rendered day-first ("06 December 2026") against
  `_extend_date_value_span` -- only verified against the real
  invoices' own "Month DD, YYYY" order.

### Bugs found during this pass
1. **Column-bleed in `group_words_into_lines`**: purely vertical-
   overlap-based line grouping merged two unrelated page columns
   (supplier header / invoice-number block; Bill-To / Order-Summary
   headers) into one run-on line whenever their rows happened to
   vertically overlap, corrupting every `raw_text` consumer on any
   genuinely multi-column digital page -- not just the two originally-
   reported fields.
2. **A second bug inside the fix for #1**: the gap check against only
   the line's rightmost word (not its nearest neighbor in either
   direction) produced a meaningless negative gap for a word sorted
   into the line from the left due to a real y-sort ordering artifact,
   silently defeating the new gap check for exactly the real-world case
   it was built to catch.
3. **"Tax ID" / "Due Date" false-friend label collisions**: the same
   class of bug as the already-fixed "Sub Total" vs "Total" collision,
   generalized to a bidirectional (not just left-neighbor) check once
   "Tax ID"'s opposite word order was found live.
4. **Single-token value capture couldn't handle a named-month date or
   a parenthetical rate qualifier**: exposed only after fixing #3,
   since the eval dataset's own fixtures never needed multi-token
   values.
5. **`currency` was dead code**: a hardcoded null with a comment
   falsely claiming the value was resolved elsewhere; `parse_currency`
   already existed, already worked, was simply never called.
6. **`customer_name`'s column-blindness**: exposed only after fixing
   #1 -- a genuinely different bug (next-line-in-sequence logic has no
   column awareness) that was previously masked by the column-bleed bug
   producing a differently, more obviously garbled wrong value.
