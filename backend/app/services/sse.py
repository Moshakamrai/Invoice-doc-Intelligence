"""Shared SSE event-generator helpers for the progress-streaming endpoints
(SPEC §12): snapshot-first for late subscribers, then live pub/sub events,
periodic heartbeat, closes on a terminal status.
"""

import json

from redis.asyncio import Redis

SSE_HEARTBEAT_SECONDS = 15
TERMINAL_STATUSES = {"COMPLETED", "NEEDS_REVIEW", "FAILED", "CORRUPTED", "DUPLICATE"}


async def document_progress_events(document_id: str, redis_client: Redis, initial_snapshot: dict):
    if initial_snapshot:
        yield {"event": "progress", "data": json.dumps(initial_snapshot)}
        if initial_snapshot.get("status") in TERMINAL_STATUSES:
            return

    async for event in _subscribe_and_yield(redis_client, f"progress:{document_id}"):
        yield event


async def batch_progress_events(batch_id: str, redis_client: Redis):
    """No single-row snapshot exists for a batch (only per-document
    progress hashes do) -- a late subscriber just starts receiving events
    from whichever documents in the batch are still updating."""
    async for event in _subscribe_and_yield(redis_client, f"progress:batch:{batch_id}"):
        yield event


async def _subscribe_and_yield(redis_client: Redis, channel: str):
    pubsub = redis_client.pubsub()
    await pubsub.subscribe(channel)
    try:
        while True:
            message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=SSE_HEARTBEAT_SECONDS)
            if message is None:
                yield {"event": "heartbeat", "data": ""}
                continue
            payload = message["data"]
            yield {"event": "progress", "data": payload}
            data = json.loads(payload)
            if data.get("status") in TERMINAL_STATUSES:
                return
    finally:
        await pubsub.unsubscribe(channel)
        await pubsub.aclose()
