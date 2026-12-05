"""Shared pytest fixtures.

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
