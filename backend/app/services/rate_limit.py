"""Rate limiting (SPEC §14: "upload rate limit per key, via slowapi").

slowapi evaluates key_func before FastAPI's own Depends chain runs, so
a request with a missing/invalid X-API-Key still needs a key_func that
doesn't crash -- require_api_key (app/api/deps.py) is what actually
rejects that request with a 401; this module only decides what bucket
to count a request's rate limit against.
"""

from urllib.parse import urlsplit, urlunsplit

from fastapi import Request
from slowapi import Limiter
from slowapi.util import get_remote_address

from app.config import Settings


def api_key_identity(request: Request) -> str:
    """Rate-limit bucket key: the caller's X-API-Key (SPEC says "per key",
    not per IP -- multiple legitimate callers can share one IP behind a
    NAT/corporate proxy, and a leaked key is the actual thing worth
    throttling). Falls back to the remote address only when the header is
    missing, so slowapi's own pre-Depends evaluation never raises on a
    request that require_api_key will reject with a clean 401 anyway."""
    api_key = request.headers.get("x-api-key")
    if api_key:
        return api_key
    return get_remote_address(request)


def _redis_storage_uri(redis_url: str) -> str:
    """Swaps the logical Redis DB index to one Celery doesn't use, so rate
    limit counters never share keyspace with the broker/result backend
    (both on index 0 per config.py's default) -- same physical Redis
    instance, a different logical database. Uses urlsplit/urlunsplit
    (not string slicing) so it's correct whether or not redis_url already
    has a path component, and preserves any auth credentials in the URL."""
    parts = urlsplit(redis_url)
    return urlunsplit(parts._replace(path="/2"))


def build_limiter(settings: Settings) -> Limiter:
    return Limiter(
        key_func=api_key_identity,
        storage_uri=_redis_storage_uri(settings.redis_url),
    )


# slowapi's @limiter.limit(...) decorator checks limits against whichever
# Limiter instance it was called on (confirmed by reading extension.py's
# _check_request_limit, which uses `self`, not app.state.limiter) --
# main.py's middleware/exception-handler registration and documents.py's
# route decorator must share this exact object, not two separately
# constructed Limiter()s, even though both would point at the same Redis
# storage. One lazy singleton, same shape as embeddings.py's
# _get_local_model, avoids that fragility outright.
_limiter: Limiter | None = None


def get_limiter(settings: Settings) -> Limiter:
    global _limiter
    if _limiter is None:
        _limiter = build_limiter(settings)
    return _limiter
