"""Security integration tests (SPEC §14): CORS lock-down, per-key upload
rate limiting, and filename sanitization. Needs the real compose stack
(Redis for the rate limiter's storage backend).
"""

import io
import uuid
from pathlib import Path

import pytest
import redis as redis_sync
from httpx import ASGITransport, AsyncClient

from app.config import get_settings
from app.main import app

API_KEY = "dev-local-key"
TEST_FILENAME_PREFIX = "m10_security_test_"

# Same small, real-but-trivial fixture test_ingest.py's own corrupt-set
# tests use -- fast to reject (CORRUPTED/FAILED), no need to wait for a
# full pipeline run just to exercise rate limiting or filename handling.
TRIVIAL_FIXTURE_PATH = Path(__file__).parent.parent / "fixtures" / "corrupt" / "fake_image.png"


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test", timeout=30.0) as c:
        yield c
    from sqlalchemy import delete

    from app.database import AsyncSessionLocal
    from app.models import Document

    async with AsyncSessionLocal() as session:
        # .contains(), not .startswith(): the malicious-filename tests
        # deliberately put the payload (e.g. "<script>...") before
        # TEST_FILENAME_PREFIX in the raw stored filename, so startswith
        # would never match those two rows and they'd leak into every
        # later test run's /api/documents results permanently.
        await session.execute(delete(Document).where(Document.filename.contains(TEST_FILENAME_PREFIX)))
        await session.commit()


@pytest.fixture(autouse=True)
def _clear_rate_limit_storage():
    """Each test gets a clean rate-limit counter for dev-local-key -- the
    Redis storage backend otherwise persists hit counts across test runs
    within the same 1-minute window, which would make this test flaky
    depending on what ran immediately before it."""
    settings = get_settings()
    r = redis_sync.from_url(settings.redis_url.rsplit("/", 1)[0] + "/2")
    for key in r.keys("LIMITS:LIMITER/*"):
        r.delete(key)
    yield
    for key in r.keys("LIMITS:LIMITER/*"):
        r.delete(key)


def _unique(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


async def _upload_trivial_file(client: AsyncClient, filename: str, api_key: str = API_KEY):
    with open(TRIVIAL_FIXTURE_PATH, "rb") as f:
        content = f.read()
    return await client.post(
        "/api/documents/upload",
        headers={"X-API-Key": api_key},
        files={"files": (filename, io.BytesIO(content), "image/png")},
    )


# --- CORS ----------------------------------------------------------------------


async def test_cors_allows_configured_frontend_origin(client):
    settings = get_settings()
    response = await client.get(
        "/api/stats",
        headers={"X-API-Key": API_KEY, "Origin": settings.cors_allowed_origin},
    )
    assert response.status_code == 200
    assert response.headers.get("access-control-allow-origin") == settings.cors_allowed_origin


async def test_cors_does_not_echo_unconfigured_origin(client):
    response = await client.get(
        "/api/stats",
        headers={"X-API-Key": API_KEY, "Origin": "http://evil.example.com"},
    )
    assert "access-control-allow-origin" not in {k.lower() for k in response.headers}


# --- Rate limiting ---------------------------------------------------------------


async def test_upload_rate_limit_returns_429_after_exceeding_limit(client):
    settings = get_settings()
    limit_count = int(settings.upload_rate_limit.split("/")[0])

    statuses = []
    for i in range(limit_count + 2):
        response = await _upload_trivial_file(client, f"{TEST_FILENAME_PREFIX}rate_{i}.png")
        statuses.append(response.status_code)

    assert statuses[:limit_count] == [202] * limit_count
    assert all(status == 429 for status in statuses[limit_count:])


async def test_upload_rate_limit_is_keyed_by_api_key_not_global(client):
    """Proves Decision D2: the rate-limit bucket is namespaced by the
    literal X-API-Key header value, not a single global counter --
    inspected directly against the real Redis storage backend rather
    than requiring a second real configured API key (this project
    deliberately ships with exactly one key by default)."""
    settings = get_settings()
    await _upload_trivial_file(client, f"{TEST_FILENAME_PREFIX}keyed_1.png")

    r = redis_sync.from_url(settings.redis_url.rsplit("/", 1)[0] + "/2")
    keys = [k.decode() for k in r.keys("LIMITS:LIMITER/*")]
    assert any(API_KEY in key for key in keys)
    # The key namespace is parameterized by the identity returned from
    # api_key_identity() -- a request using a different API key would
    # produce a disjoint Redis key (LIMITS:LIMITER/<other-key>/...), never
    # incrementing this one.
    assert all(API_KEY in key for key in keys)


# --- Filename sanitization --------------------------------------------------------


async def test_upload_response_sanitizes_malicious_filename(client):
    malicious_name = f"<script>alert(1)</script>{TEST_FILENAME_PREFIX}xss.png"
    response = await _upload_trivial_file(client, malicious_name)
    assert response.status_code == 202
    body = response.json()
    returned_filename = body["results"][0]["filename"]
    assert "<script>" not in returned_filename
    assert "scriptalert(1)/script" in returned_filename


async def test_document_list_sanitizes_malicious_filename(client):
    malicious_name = f"<script>alert(1)</script>{TEST_FILENAME_PREFIX}list.png"
    await _upload_trivial_file(client, malicious_name)

    response = await client.get(
        "/api/documents", headers={"X-API-Key": API_KEY}, params={"limit": 50}
    )
    assert response.status_code == 200
    items = response.json()["items"]
    matching = [item for item in items if TEST_FILENAME_PREFIX in item["filename"]]
    assert matching
    assert all("<script>" not in item["filename"] for item in matching)
