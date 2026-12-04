# PROGRESS

Claude Code updates this file at the end of every milestone. The owner reads it before each session.

## Current milestone
M2 (M1 complete)

## Milestones
- [x] M1 Skeleton: compose, config, models, Alembic 0001, health/ready, Celery queues, Next.js shell + proxy, Makefile
- [ ] M2 Eval dataset generator v1 (§17), small mode for tests
- [ ] M3 Ingestion gatekeeper + upload/list/get/delete API (§3, §11)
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

## Known limitations
- No pipeline logic yet (ingest, OCR, extraction, validation, search) — M1 is skeleton only, by design.
- Frontend is a placeholder page; real dashboard/inspector/search UI land in M11-M13.
- `make dataset` / `make bundle` / `make benchmark` are explicit "not yet implemented" placeholders (M2/M15), not silent no-ops.
- Ollama not yet installed on the host; `LLM_PROVIDER=none` is the only exercised mode so far. Will be set up at M6.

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
