"""Shared pytest fixtures.

`asyncio_default_fixture_loop_scope = "function"` (pyproject.toml) gives
each async test its own event loop, but `app.database.async_engine`'s
connection pool is a module-level singleton — a pooled connection opened
in one test's loop is invalid in the next test's loop. Dispose the pool
after every test so each one starts with fresh connections on its own
loop instead of reusing (and crashing on) a stale one.
"""

import pytest
import redis as redis_sync

from app.config import get_settings
from app.database import async_engine


@pytest.fixture(autouse=True)
async def _dispose_engine_pool_after_test():
    yield
    await async_engine.dispose()


@pytest.fixture(autouse=True)
def _clear_upload_rate_limit_before_each_test():
    """M10's per-key upload rate limit (SPEC §14) is real, Redis-backed
    state shared across the whole test process -- every integration test
    in this suite uses the same dev-local-key, so without this, whichever
    test happens to run late in a session inherits hit counts from every
    upload any earlier, unrelated test made and fails with a spurious 429.
    Clearing the counter before each test keeps the rate limit itself
    fully real and exercised (test_security.py proves the 429 behavior
    directly) without letting it leak across unrelated tests."""
    settings = get_settings()
    redis_url = settings.redis_url.rsplit("/", 1)[0] + "/2"
    r = redis_sync.from_url(redis_url)
    for key in r.keys("LIMITS:LIMITER/*"):
        r.delete(key)
    yield
