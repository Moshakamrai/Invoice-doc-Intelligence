"""Unit tests for services/rate_limit.py's key_func and limiter
construction. The real Redis-backed throttling behavior (per-key
isolation, 429 on exceeding the limit) is exercised in the integration
suite against a live Redis -- this file only covers the pure logic.
"""

from unittest.mock import MagicMock

from app.config import Settings
from app.services.rate_limit import _redis_storage_uri, api_key_identity, build_limiter


def _settings(**overrides) -> Settings:
    return Settings(_env_file=None, **overrides)  # type: ignore[call-arg]


def _request(headers: dict, client_host: str | None = "203.0.113.5") -> MagicMock:
    request = MagicMock()
    request.headers = headers
    if client_host is None:
        request.client = None
    else:
        request.client.host = client_host
    return request


def test_api_key_identity_uses_header_when_present():
    request = _request({"x-api-key": "secret-key-1"})
    assert api_key_identity(request) == "secret-key-1"


def test_api_key_identity_falls_back_to_remote_address_when_header_missing():
    request = _request({}, client_host="198.51.100.9")
    assert api_key_identity(request) == "198.51.100.9"


def test_api_key_identity_falls_back_when_header_empty_string():
    request = _request({"x-api-key": ""}, client_host="198.51.100.9")
    assert api_key_identity(request) == "198.51.100.9"


def test_redis_storage_uri_swaps_db_index():
    assert _redis_storage_uri("redis://redis:6379/0") == "redis://redis:6379/2"


def test_redis_storage_uri_handles_no_trailing_index():
    assert _redis_storage_uri("redis://redis:6379") == "redis://redis:6379/2"


def test_redis_storage_uri_preserves_auth_credentials():
    assert _redis_storage_uri("redis://user:pass@redis:6379/0") == "redis://user:pass@redis:6379/2"


def test_build_limiter_constructs_without_error():
    settings = _settings(redis_url="redis://redis:6379/0")
    limiter = build_limiter(settings)
    assert limiter._key_func is api_key_identity
