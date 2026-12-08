"""Shared pytest fixtures -- applies to tests/unit AND tests/integration.
Only fixtures with no external dependency (DB/Redis) belong here; a
Redis- or DB-touching autouse fixture at this level runs before every
unit test too, which has no service containers to reach in CI's
backend-unit job (confirmed live: every tests/unit test errored with
`redis.exceptions.ConnectionError` once backend-unit ran on real GitHub
Actions infrastructure for the first time, since that job deliberately
has no Redis service container -- unit tests are supposed to need
none). See tests/integration/conftest.py for the Redis-dependent
rate-limit-clearing fixture, scoped to only where it's actually needed.

`asyncio_default_fixture_loop_scope = "function"` (pyproject.toml) gives
each async test its own event loop, but `app.database.async_engine`'s
connection pool is a module-level singleton — a pooled connection opened
in one test's loop is invalid in the next test's loop. Dispose the pool
after every test so each one starts with fresh connections on its own
loop instead of reusing (and crashing on) a stale one.
"""

import pytest

from app.database import async_engine


@pytest.fixture(autouse=True)
async def _dispose_engine_pool_after_test():
    yield
    await async_engine.dispose()
