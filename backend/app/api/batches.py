"""SSE progress for a whole upload batch (SPEC §11)."""

import uuid

from fastapi import APIRouter, Depends
from redis.asyncio import Redis
from sse_starlette.sse import EventSourceResponse

from app.api.deps import require_api_key
from app.config import get_settings
from app.services.sse import batch_progress_events

router = APIRouter(prefix="/api/batches", tags=["batches"], dependencies=[Depends(require_api_key)])


@router.get("/{batch_id}/stream")
async def stream_batch_progress(batch_id: uuid.UUID):
    settings = get_settings()
    redis_client = Redis.from_url(settings.redis_url, decode_responses=True)
    return EventSourceResponse(batch_progress_events(str(batch_id), redis_client))
