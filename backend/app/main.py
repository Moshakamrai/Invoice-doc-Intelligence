"""FastAPI application factory."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from redis.asyncio import Redis
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
from sqlalchemy import text

from app.api.batches import router as batches_router
from app.api.cross_verify import router as cross_verify_router
from app.api.documents import router as documents_router
from app.api.invoices import router as invoices_router
from app.api.search import router as search_router
from app.api.stats import router as stats_router
from app.api.validation import router as validation_router
from app.config import get_settings
from app.database import AsyncSessionLocal, async_engine
from app.services.rate_limit import get_limiter
from app.services.seed import seed_demo_data

logger = structlog.get_logger()


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    async with AsyncSessionLocal() as session:
        await seed_demo_data(session, settings)
    yield


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="Document Intelligence API", version="0.1.0", lifespan=_lifespan)

    # SPEC §14: CORS locked to the frontend origin, and a per-API-key
    # upload rate limit (slowapi). Defense-in-depth here, not the primary
    # boundary -- the Next.js frontend's own server-side proxy is the only
    # thing that ever calls this backend from a browser context, so a real
    # cross-origin attack via the shipped frontend isn't actually
    # reachable today. See PROGRESS.md's M10 decisions log.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[settings.cors_allowed_origin],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.state.limiter = get_limiter(settings)
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
    app.add_middleware(SlowAPIMiddleware)

    @app.get("/health", tags=["system"])
    async def health() -> dict:
        """Liveness: the process is up. No dependency checks."""
        return {"status": "ok"}

    @app.get("/ready", tags=["system"])
    async def ready() -> dict:
        """Readiness: can we actually reach Postgres and Redis."""
        checks = {"database": False, "redis": False}

        try:
            async with async_engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            checks["database"] = True
        except Exception:
            logger.warning("readiness_check_failed", dependency="database")

        try:
            redis_client = Redis.from_url(settings.redis_url)
            await redis_client.ping()
            await redis_client.aclose()
            checks["redis"] = True
        except Exception:
            logger.warning("readiness_check_failed", dependency="redis")

        all_ready = all(checks.values())
        return {"status": "ok" if all_ready else "not_ready", "checks": checks}

    app.include_router(documents_router)
    app.include_router(batches_router)
    app.include_router(invoices_router)
    app.include_router(validation_router)
    app.include_router(search_router)
    app.include_router(cross_verify_router)
    app.include_router(stats_router)

    return app


app = create_app()
