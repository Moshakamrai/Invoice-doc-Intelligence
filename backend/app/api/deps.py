"""Shared FastAPI dependencies for the /api routes."""

import hmac

from fastapi import Header, HTTPException

from app.config import get_settings


def _matches_any(candidate: str, valid_keys: set[str]) -> bool:
    # Constant-time compare per key (SPEC §14) so response timing can't be
    # used to learn which prefix of a guessed key is correct.
    return any(hmac.compare_digest(candidate, key) for key in valid_keys)


async def require_api_key(x_api_key: str | None = Header(default=None)) -> None:
    settings = get_settings()
    if x_api_key is None or not _matches_any(x_api_key, settings.api_key_set):
        raise HTTPException(
            status_code=401,
            detail={"code": "UNAUTHORIZED", "message": "Missing or invalid X-API-Key header", "details": {}},
        )
