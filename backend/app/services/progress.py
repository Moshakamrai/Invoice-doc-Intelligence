"""Progress publishing (SPEC §12): a Redis hash per document for cheap
polling/snapshotting, plus pub/sub so SSE subscribers get live pushes.
Page counters use HINCRBY so the hash updates are fast and atomic even
under concurrent page-batch workers; DB row counters are updated
separately, once per batch, to limit write volume.
"""

import json
from datetime import UTC, datetime

import redis as redis_sync

from app.config import get_settings

_redis_client: redis_sync.Redis | None = None


def _get_redis() -> redis_sync.Redis:
    global _redis_client
    if _redis_client is None:
        _redis_client = redis_sync.Redis.from_url(get_settings().redis_url, decode_responses=True)
    return _redis_client


def _progress_key(document_id: str) -> str:
    return f"progress:{document_id}"


def _snapshot(document_id: str) -> dict:
    data = _get_redis().hgetall(_progress_key(document_id))
    return data


def _publish(document_id: str, batch_id: str | None) -> None:
    client = _get_redis()
    snapshot = _snapshot(document_id)
    payload = json.dumps(snapshot)
    client.publish(f"progress:{document_id}", payload)
    if batch_id:
        client.publish(f"progress:batch:{batch_id}", payload)


def init_progress(document_id: str, total_pages: int, batch_id: str | None = None) -> None:
    client = _get_redis()
    key = _progress_key(document_id)
    client.hset(
        key,
        mapping={
            "document_id": document_id,
            "status": "PROCESSING",
            "stage": "PAGE_EXTRACTION",
            "processed_pages": 0,
            "total_pages": total_pages,
            "failed_pages": 0,
            "pct": 0,
            "message": "Starting page extraction",
            "updated_at": datetime.now(UTC).isoformat(),
        },
    )
    _publish(document_id, batch_id)


def increment_page(document_id: str, *, failed: bool, batch_id: str | None = None) -> None:
    client = _get_redis()
    key = _progress_key(document_id)
    client.hincrby(key, "processed_pages", 1)
    if failed:
        client.hincrby(key, "failed_pages", 1)

    processed = int(client.hget(key, "processed_pages") or 0)
    total = int(client.hget(key, "total_pages") or 1)
    # Page extraction is weighted 70% of total progress per SPEC §2.
    pct = round(min(processed / total, 1.0) * 70)
    client.hset(
        key,
        mapping={
            "document_id": document_id,
            "pct": pct,
            "message": f"Processed {processed}/{total} pages",
            "updated_at": datetime.now(UTC).isoformat(),
        },
    )
    _publish(document_id, batch_id)


def set_stage(
    document_id: str, stage: str, *, message: str | None = None, batch_id: str | None = None
) -> None:
    # Spreadsheet documents (parse_spreadsheet) never call init_progress --
    # this can be the very first hset for a given document_id, so
    # document_id must be set here too, not only in init_progress.
    client = _get_redis()
    key = _progress_key(document_id)
    mapping = {"document_id": document_id, "stage": stage, "updated_at": datetime.now(UTC).isoformat()}
    if message:
        mapping["message"] = message
    client.hset(key, mapping=mapping)
    _publish(document_id, batch_id)


def finalize(
    document_id: str, status: str, *, message: str | None = None, batch_id: str | None = None
) -> None:
    client = _get_redis()
    key = _progress_key(document_id)
    mapping = {
        "document_id": document_id,
        "status": status,
        "stage": "DONE",
        "pct": 100,
        "updated_at": datetime.now(UTC).isoformat(),
    }
    if message:
        mapping["message"] = message
    client.hset(key, mapping=mapping)
    _publish(document_id, batch_id)


def get_snapshot(document_id: str) -> dict:
    """Used by the SSE endpoint to send the current state immediately to a
    new subscriber before switching to live pub/sub events."""
    return _snapshot(document_id)
