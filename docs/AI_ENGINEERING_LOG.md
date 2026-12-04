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
