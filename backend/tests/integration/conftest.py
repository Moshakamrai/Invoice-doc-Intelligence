"""Fixtures specific to tests/integration -- these need the real
compose stack (or CI's Postgres/Redis service containers), unlike
tests/unit which must run with zero external services.
"""

import pytest
import redis as redis_sync

from app.config import get_settings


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
