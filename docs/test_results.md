# Test results

Real local run on 2026-12-08 (UTC), after M14's bug fixes and demo seed
work. Not fabricated -- every number below is a literal run on this
machine against the real compose stack. CI (`.github/workflows/ci.yml`)
runs the same four checks on every push/PR, but has not yet executed on
real GitHub infrastructure (no git remote configured for this repo yet
-- see PROGRESS.md's M14 known limitations).

## Summary

| Check | Result | Time |
|---|---|---|
| `ruff check backend` | All checks passed | 0.6s |
| `ruff check eval --config backend/pyproject.toml` | All checks passed | 1.0s |
| `tsc --noEmit` (frontend) | No errors | 46.2s |
| `pytest tests/unit` (backend, no Docker needed) | 293 passed | 6.6s |
| `pytest tests -m "not live"` (backend, full suite against the running compose stack) | 358 passed, 3 deselected | 68-95s |
| `npm run build` (frontend production build) | Succeeded, 6 routes | 27.2s |

Overall backend line coverage across the full suite (`--cov=app`): **80%**
(3,766 statements, 747 missed). The 3 deselected tests are the
`@pytest.mark.live` Ollama-dependent test module, skipped by default
since this machine's CI/base dev loop has no Ollama guarantee -- run
manually with `OLLAMA_LIVE_TEST=1 LLM_PROVIDER=ollama`.

## Coverage by area (lowest first -- where gaps actually are)

| Module | Coverage | Why |
|---|---|---|
| `app/services/sse.py` | 23% | SSE streaming is exercised live by `test_pipeline.py`'s polling helpers, not asserted line-by-line |
| `app/services/progress.py` | 25% | Same -- progress pub/sub is covered end-to-end via document status polling, not unit-tested per branch |
| `app/workers/tasks.py` | 41% (full suite) | Celery task bodies are long; the integration suite exercises the real call paths (uploads, OCR, LLM gate, validation, duplicate detection) but many branch combinations (retry backoffs, rare failure paths) aren't individually hit |
| `app/services/ingest.py` | 57% | Gatekeeper's many corrupt/edge-case branches (zip bombs, password-locked variants, truncated files) are covered by the demo seed's real fixtures and `test_ingest.py`, not exhaustively |
| `app/services/router_ocr.py` | 54% | OCR tier-routing's RapidOCR/pytesseract call sites need real image fixtures; most branch logic is unit-tested, the actual OCR engine calls are integration-only |

Everything in `app/services/extraction/` (heuristic, grounding, merge,
labels, parsing) sits at 94-100% -- this is the anti-hallucination core
CLAUDE.md's priority #2 is about, and it's covered deliberately more
thoroughly than peripheral modules.

## What "passing" actually means here

- `tests/unit/`: pure functions and small classes, no DB/Redis/Celery.
  Runs in <10s, no Docker required (`make test-unit`).
- `tests/integration/`: real Postgres + Redis + the actual
  `worker-cpu`/`worker-io` Celery processes already running via
  `docker compose up` -- uploads a document through the real FastAPI
  app (in-process ASGI transport, not a second HTTP hop), dispatches
  real Celery tasks, and polls real status transitions to completion.
  This is why `make test` needs the compose stack up first; it is not
  mockable without losing the thing it's actually proving (SPEC §13's
  idempotency rules, SPEC §4's OCR fallback routing, SPEC §6.4's
  grounding verifier against real extracted text).
- 3 tests are gated behind `@pytest.mark.live` + `OLLAMA_LIVE_TEST=1`:
  they need a real Ollama instance reachable at
  `host.docker.internal:11434`, which is not guaranteed on a fresh
  clone or in CI. Excluded from both `make test` and CI by default.

## Known gaps (tracked, not hidden)

- CI has not yet run on real GitHub Actions infrastructure (no remote
  configured for this repo this session). The workflow mirrors
  `docker-compose.yml`'s own already-tested Alembic/Celery invocations,
  but the service-container networking and `apt`/`pip` install steps
  haven't been confirmed on an actual runner.
- M15's 1,000-page bundle benchmark hasn't run yet -- this doc covers
  the existing unit/integration suite only, not the eval benchmark's
  own pass/fail numbers (those land in `docs/evaluation_report.md`).
