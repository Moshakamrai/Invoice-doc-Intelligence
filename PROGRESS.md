# PROGRESS

Claude Code updates this file at the end of every milestone. The owner reads it before each session.

## Current milestone
M4 (M1, M2, M3 complete)

## Milestones
- [x] M1 Skeleton: compose, config, models, Alembic 0001, health/ready, Celery queues, Next.js shell + proxy, Makefile
- [x] M2 Eval dataset generator v1 (§17), small mode for tests
- [x] M3 Ingestion gatekeeper + upload/list/get/delete API (§3, §11)
- [ ] M4 Pipeline fan-out + page extraction Tier 1/2 + SSE progress + page image endpoint (§2, §4, §12)
- [ ] M5 Segmentation + heuristic extraction + grounding + bbox + confidence (§5, §6.2, §6.4, §6.5)
- [ ] M6 LLM extractor + cascade gate + cost tracking (§6.1, §6.3)
- [ ] M7 Spreadsheet pipeline (§7)
- [ ] M8 Validation + corrections/audit + reprocess + watchdog (§8, §13)
- [ ] M9 Search + embeddings + cross-verify + export + stats (§9, §10)
- [ ] M10 Security pass (§14)
- [ ] M11 Frontend: dashboard, upload, live queue
- [ ] M12 Frontend: inspector
- [ ] M13 Frontend: cross-verify + search
- [ ] M14 Demo seed + CI + README draft (§16, §18)
- [ ] M15 Full benchmark incl. 1,000-page bundle + evaluation report (§17)
- [ ] M16 Docs, AI log, final review, fresh-clone test

## Decisions log
| Date | Decision | Why | Alternatives considered |
|---|---|---|---|
| 2026-12-05 | Alembic 0001 executes `db/schema.sql` verbatim via `op.execute(Path.read_text())` instead of hand-written `op.create_table()` calls | Keeps schema.sql as the single source of truth per CLAUDE.md; avoids two DDL definitions drifting apart | Translate schema.sql into Alembic ops (rejected: duplicate source of truth) |
| 2026-12-05 | Pinned package versions resolved by actually downloading from PyPI/npm (`pip download`, `npm view`) rather than recalled from training data | Training-data version guesses were stale/wrong twice during this build (pytest, ruff, httpx, typescript) and would have produced an unreproducible requirements.txt | Guess latest versions from memory (rejected: proven unreliable live) |
| 2026-12-05 | `node:24-slim`'s built-in `node` user (uid/gid 1000) reused in the frontend Dockerfile instead of creating a new `app` user | The base image already reserves gid 1000; creating a second group at the same gid fails the build | Pick an arbitrary unused uid/gid (works, but reusing the image's own convention is simpler and more standard) |
| 2026-12-05 | Celery task-to-queue routing moved from `@task(queue=...)` to a central `task_routes` dict in `celery_app.py` | `queue=` kwarg on `@task` is deprecated in Celery 5.7 in favor of `task_routes`; avoids a deprecation warning now that will become a hard break later | Leave `queue=` kwarg (rejected: deprecated, noisy test output) |
| 2026-12-05 | Playwright added as an `eval/requirements.txt`-only dependency (never in backend/frontend images) for HTML->PDF invoice rendering | Produces realistic, professional-looking invoices from simple HTML/CSS templates with far less code per template than direct PDF drawing (ReportLab-style coordinate placement); explicitly scoped to eval tooling so it never affects the product's dependency surface | ReportLab direct PDF drawing (rejected: much more code per layout, no browser dependency but also no real benefit here since this never ships in a container) |
| 2026-12-05 | `page_count` on generated invoice labels is read back from the actual rendered PDF (`pymupdf.open(...).page_count`) after rendering, never pre-computed from a guess | First implementation hardcoded `page_count=2` whenever `multi_page=True`, but 6 line items don't actually overflow an A4 page — the label would have silently lied about the file. Bumped to 40 line items (verified to force a real second page) and made the label always match reality | Trust the generator's guess (rejected: found to be wrong in testing) |
| 2026-12-05 | `xlwt` (not openpyxl) used to write the `.xls` corrupt/legacy-format fixture | openpyxl can only write `.xlsx`; `xlwt` is the standard pure-Python library for the legacy binary format, verified to round-trip correctly with `xlrd` | pandas `to_excel` with a different engine (same underlying limitation — still needs xlwt for .xls) |
| 2026-12-05 | `process_document` is enqueued for real on every accepted upload but only marks `PROCESSING` + logs an honest "pipeline not implemented yet" audit note; never marks `COMPLETED` | CLAUDE.md forbids hardcoded fake results in production code — a document marked done that nothing actually processed would be exactly that. Proves the accept->queue->worker path end-to-end now without lying about pipeline state | Don't enqueue anything until M4 (rejected: leaves the real reliability path unproven until M4 has to build both the pipeline and the missing enqueue call) |
| 2026-12-05 | `filetype`-based type detection reused directly for XLSX/XLS/DOCX (no manual zip-peeking needed) | Verified live that `filetype.guess()` already distinguishes XLSX vs XLS vs DOCX by their internal zip/OLE2 structure, not just "it's a zip" — simpler than the originally planned manual `xl/workbook.xml` check | Manually inspect zip contents for `xl/workbook.xml` (rejected: unnecessary, filetype already does this) |
| 2026-12-05 | `csv.Sniffer().sniff()` output is cross-checked against actual multi-line, consistent field counts before trusting a file is CSV | Found live that `csv.Sniffer` alone happily calls a single line of plain English prose "comma-delimited" (it just picks the most frequent candidate character) — this misclassified the corrupt-set's `fake_image.png` (plain text) as a valid CSV and accepted it | Trust `csv.Sniffer().sniff()` alone per the SPEC's literal wording (rejected: proven to accept clearly-wrong input) |
| 2026-12-05 | `pymupdf.open(path, filetype="pdf")` called with an explicit filetype hint rather than relying on extension inference | PyMuPDF infers type from the file extension when none is given; the gatekeeper's temp files are named `{uuid}.part`, an extension PyMuPDF doesn't recognize, so without the hint it silently mis-opened and produced a confusing "as type part" error message instead of a real PDF-corruption diagnosis | Rename temp files with a `.pdf` extension before validating (rejected: more complex, and the file's real kind isn't known for certain until after detection — passing the hint explicitly is simpler and more correct) |
| 2026-12-05 | `ruff`'s B008 rule (no function calls in default arguments) configured with `extend-immutable-calls = ["fastapi.Depends", "fastapi.Header"]` rather than disabling B008 globally | `Depends(...)` in a FastAPI route signature is the required, standard pattern, not the mutable-default-argument bug B008 exists to catch; the `extend-immutable-calls` option is ruff's own documented escape hatch for exactly this case | Add `"B008"` to the global ignore list (rejected: would also silence genuine mutable-default-argument bugs elsewhere in the codebase) |

## Known limitations
- No real pipeline logic yet (page extraction, OCR, segmentation, field extraction,
  validation, search) — `process_document` honestly marks a document `PROCESSING` and
  stops; the actual work lands in M4 onward.
- Frontend is a placeholder page; real dashboard/inspector/search UI land in M11-M13.
- M3's API covers only upload/list/get/delete (SPEC §11 subset). Stream/pages/reprocess
  endpoints need the real pipeline from M4 and aren't built yet.
- The gatekeeper's scanned-document TIFF/PNG/JPG checks are tested against M2's eval
  fixtures but not yet against truly pathological real-world scans (e.g. genuinely
  massive multi-gigapixel images) beyond the `Image.MAX_IMAGE_PIXELS` guard.
- `make bundle` / `make benchmark` are explicit "not yet implemented" placeholders (M15), not silent no-ops. `make dataset` is now implemented (M2).
- `--bundle` (1,000-page PDF + ledger with planted discrepancies) is accepted by `generate_dataset.py` but raises `NotImplementedError` pointing at M15 — deferred on purpose per the Playbook, since there's no ingestion pipeline yet to validate it against.
- Ollama not yet installed on the host; `LLM_PROVIDER=none` is the only exercised mode so far. Will be set up at M6.
- `make` is not installed on this Windows host (Git Bash has no `make` on PATH). Every Makefile target was verified by running its underlying command directly instead. Install GNU Make (e.g. via Chocolatey/Scoop) or develop inside WSL2 Ubuntu (per the Playbook's own recommendation) to use `make` directly.
- The eval dataset's scanned-document degradation (rotation/blur/noise/JPEG recompression/contrast) is deliberately mild — real scans can be considerably worse (heavier skew, lower resolution, visible compression artifacts). If OCR accuracy in M4/M5 looks too easy on this dataset, revisit `eval/degrade.py`'s parameter ranges before trusting the numbers.

## Owner notes (plain-language "how it works", one block per milestone)

### M1 — Skeleton
This milestone builds nothing business-specific yet — it's the scaffolding every later
milestone plugs into. Six Docker services boot together (`postgres`, `redis`, `backend`,
`worker-cpu`, `worker-io`, `frontend`), each with a healthcheck, so `docker compose ps`
can tell you at a glance if something is actually broken vs. still starting.

The backend is a FastAPI app with two endpoints right now: `/health` (is the process up
at all) and `/ready` (can it actually reach Postgres and Redis). The database schema
(8 tables: documents, document_pages, extracted_invoices, invoice_line_items,
validation_issues, cross_verifications, llm_calls, processing_audit_logs) lives in
`backend/db/schema.sql` and is applied by a single Alembic migration that runs that
file verbatim — so there's exactly one place that defines the DB shape, not two that
could drift apart.

Celery is wired to two separate queues, `cpu` and `io`, proven with a trivial ping task
on each (`ping_cpu` / `ping_io`) — this is the "two workers, two queues" architecture
from SPEC §1, tested end-to-end before any real pipeline work is built on top of it.

The frontend is just a Next.js shell plus one important piece of real plumbing: a
proxy route (`/api/[...path]/route.ts`) that forwards every `/api/*` call from the
browser to the backend, injecting the API key server-side so it never reaches
client-side JavaScript. It also streams responses through unbuffered, which matters
later for live progress updates (SSE) — built correctly now so it doesn't need to be
revisited.

**Bugs I found and fixed while building this (worth remembering):**
1. The Alembic migration reported success (exit code 0, "Running upgrade" logged) but
   created zero tables. Root cause: a leftover `connection.execute()` probe (checking
   DB readiness) silently opened a transaction on the same connection object that was
   then handed to Alembic and closed without an explicit commit — so the whole
   migration got rolled back on close. Fixed by giving the readiness probe its own
   short-lived connection, and using `engine.connect()` as a context manager for the
   real migration connection (context managers commit on clean exit, rollback on
   exception).
2. The Celery worker healthchecks were silently stuck in "starting" forever because
   `celery inspect ping -Q cpu` is not a valid flag — `-Q` only exists on `celery
   worker`, not `celery inspect`. Fixed to use `-d celery@$HOSTNAME` (destination
   node) instead.
3. `node:24-slim` already defines a user at uid/gid 1000 (`node`); the Dockerfile's
   attempt to `groupadd --gid 1000` a second user collided and failed the build.
   Reused the image's existing `node` user instead of creating a new one.

**Why this matters for the "it runs" priority**: none of the three bugs above would
have been visible from `docker compose ps` alone — the containers were all "healthy"
in two of three cases. The lesson applied going forward: always confirm application
*state* (query the actual tables, not just the healthcheck) before calling a milestone
done.

### M2 — Evaluation dataset generator
This milestone builds no product code at all — it's offline tooling (`eval/`) that
produces test fixtures with *known correct answers*, so every later milestone (the
real extraction pipeline) has something concrete to check itself against instead of
guessing whether a result looks right.

The core idea: `labels.json` is the ground truth, written and Pydantic-validated
*before* any file exists (SPEC's "ground truth first" principle). Every invoice gets
a data record first (`eval/invoice_data.py`: internally-consistent amounts, unless
deliberately broken), and only then does a file get rendered from that record — so a
generated PDF and its label can never disagree about what the right extraction result
should be.

Five HTML/CSS templates (`eval/templates/`) are rendered to real digital PDFs with
Playwright's headless Chromium (`eval/render_pdf.py`) — genuinely distinct visual
layouts (table vs. flex vs. monospace-receipt styles, different label wording like
"Total Due" vs. "Balance Due" vs. "Grand Total") so the heuristic extractor being
built in M5 has to handle real variety, not one fixed format. Templates A-C are the
"dev" split used while building heuristics; D-E are held out as the "test" split so
headline accuracy numbers in the eventual eval report mean something.

A sample of the digital PDFs gets degraded into "scanned" look-alikes
(`eval/degrade.py`): rasterize to an image, rotate 1-5°, blur, add noise, recompress
as low-quality JPEG, reduce contrast — then save as PDF, PNG, JPG, or multi-frame
TIFF. This is what will exercise the OCR path (Tier 2) in M4.

Spreadsheets (`eval/spreadsheets.py`) produce a 3-sheet XLSX ledger (AP Ledger /
Caregiver Timesheets / Billing Summary, matching the eventual seed-data shape), a
legacy `.xls`, and three CSV encodings (UTF-8, Latin-1, semicolon-delimited) — the
real-world messiness spreadsheet parsing has to survive.

The corrupt-file set (`eval/corrupt_set.py`) builds exactly the 8 fixtures the
gatekeeper (M3) needs to prove it rejects correctly: zero-byte file, truncated PDF,
random bytes named `.pdf`, a real password-protected PDF, a text file lying about
being a `.png`, an empty CSV, a zip with its central directory chopped off (invalid
XLSX), and a real `.docx` (correctly-formed but an unsupported type). Each one was
individually verified to actually fail the way its label claims — not just "created",
but opened the way the real gatekeeper will open it and confirmed it raises/rejects.

**Bugs found and fixed while building this:**
1. A Python string-escaping mishap left two literal `\x01` control bytes inside
   `invoice_data.py`'s EU-number-format conversion function (in place of intended
   empty-string literals), silently breaking `str.maketrans` into producing garbage
   like `.1.2.3.4.,.5.6.` instead of `1.234,56`. Caught only because the EU-format
   edge case's rendered output was manually inspected rather than assumed correct
   from the code reading "plausible." Fixed with a direct byte-level patch plus a
   whole-file scan for any other hidden control characters before moving on.
2. `Page.set_content(html, base_url=...)` doesn't exist in the installed Playwright
   version (I guessed the parameter name rather than checking) — the HTML templates'
   `@import url('base.css')` needs a real page navigation to resolve relative paths.
   Fixed by writing the rendered HTML to a temp file next to the templates and using
   `page.goto(file_uri)` instead of `set_content`.
3. `multi_page=True` initially set the label's `page_count=2` as a flat assumption,
   but the actual line-item count (6) wasn't enough to overflow a real A4 page in any
   template — the file would have been 1 page while the label claimed 2. Fixed by
   bumping to 40 line items (verified to force a real second page) and by having the
   orchestrator (`generate_dataset.py`) read the true page count back from the
   rendered PDF rather than trust any precomputed guess, for every invoice.

**Why this matters**: this dataset is the only way later milestones' accuracy numbers
mean anything. A labels.json that's wrong, or a "scanned" fixture that's actually
still perfectly OCR-able, would make the eventual evaluation report (deliverable #7)
dishonest without anyone noticing. Every generator component was visually or
programmatically checked against its own output, not just assumed correct because the
code looked right.

### M3 — Ingestion gatekeeper + upload/list/get/delete API
This is the first milestone that builds real product code (M1 was scaffolding, M2 was
offline tooling). The core idea, straight from SPEC §3: **every uploaded file gets
validated before anything downstream ever sees it**, and *every* file — even a
password-protected PDF or a zero-byte CSV — still gets a `documents` row with a clear
`error_reason`, so the dashboard can show it and offer retry instead of the upload
silently vanishing.

The gatekeeper (`backend/app/services/ingest.py`) runs one pass per file, in order:
1. Stream the upload to a temp file in 1 MB chunks, hashing with SHA-256 as it goes,
   and abort the instant the cumulative size crosses `MAX_FILE_MB` — before the client
   even finishes sending, and without ever buffering the whole file in memory.
2. Zero bytes -> `CORRUPTED` immediately.
3. Detect the real file type from magic bytes (`filetype` library) — the filename
   extension is never trusted, only compared afterward to flag `EXTENSION_MISMATCH`.
4. Check for an exact-byte duplicate (same SHA-256, and the original wasn't itself
   rejected) — a duplicate gets its own row pointing at the original via
   `duplicate_of`, reuses the original's file on disk (no second copy), and is never
   processed.
5. A type-specific "cheap open" check: PyMuPDF for PDFs (catches corruption,
   password-protection, zero pages, too many pages), Pillow for images (catches
   corrupt images, reads TIFF page count), openpyxl for XLSX (catches broken zips,
   zip-bombs), xlrd for XLS, charset-normalizer + a stricter CSV sniff check for CSV.
6. If accepted: move the temp file to its permanent, content-addressed path
   (`/data/uploads/{sha[:2]}/{sha}.ext`) and enqueue the real pipeline task.

That last step — `process_document.delay(document_id)` — is enqueued for real on
every accepted upload, proving the whole accept -> queue -> worker path works end to
end right now. But the task body only does what's honestly true at this milestone:
mark the document `PROCESSING` and write an audit log note that the real pipeline
isn't built yet. It never marks anything `COMPLETED` — CLAUDE.md explicitly forbids
hardcoded fake results in production code, and a document marked "done" that nothing
actually processed would be exactly that.

The API (`backend/app/api/documents.py`) exposes upload (multipart, many files at
once, batch-tracked), list (with status/batch/file-kind filters), get (full detail),
and delete (removes the row, and the underlying file only if no other row — i.e. no
duplicate — still points at it). Every route requires a valid `X-API-Key` header,
checked with a constant-time comparison so response timing can't leak which part of a
guessed key is right.

**Bugs found and fixed while building this:**
1. `csv.Sniffer().sniff()` alone is dangerously permissive — it happily called a
   single line of plain English prose ("This is plain text, not a PNG.")
   "comma-delimited" because it just picks whichever candidate character appears most
   often. This misclassified the corrupt-set's `fake_image.png` as a *valid, accepted*
   CSV file — exactly the kind of silent wrong-acceptance the gatekeeper exists to
   prevent. Fixed by requiring at least 2 lines that each split into the same,
   greater-than-one field count on the sniffed delimiter, which plain prose essentially
   never does by accident.
2. `pymupdf.open(path)` infers file type from the filename's extension when no
   explicit hint is given. The gatekeeper's temp files are named `{uuid}.part` — an
   extension PyMuPDF doesn't recognize — so every PDF validation was silently
   mis-opening the file and producing a confusing "Failed to open file ... as type
   part" error instead of a real diagnosis. Caught by actually reading the live curl
   response text rather than just checking the HTTP status code. Fixed by passing
   `filetype="pdf"` explicitly.
3. An async SQLAlchemy engine (`app.database.async_engine`) is a module-level
   singleton holding pooled database connections, but pytest-asyncio gives each test
   function its own event loop by default — a connection opened in one test's loop
   crashed ("attached to a different loop") when reused in the next test. Fixed with
   an autouse `conftest.py` fixture that disposes the engine's pool after every test,
   so each one starts with fresh connections on its own loop.

**Why this matters**: two of these three bugs (the CSV sniffer and the PyMuPDF
extension issue) would have silently produced *wrong but plausible-looking* results —
a corrupt file accepted as valid, or a real diagnosis replaced with a confusing one —
exactly the failure mode that's hardest to notice without actually running the code
against real adversarial input and reading the real output, not just trusting that
correct-looking code behaves correctly.
