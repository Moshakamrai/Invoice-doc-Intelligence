"""FastAPI application factory."""

import structlog
from fastapi import FastAPI
from redis.asyncio import Redis
from sqlalchemy import text

from app.api.batches import router as batches_router
from app.api.cross_verify import router as cross_verify_router
from app.api.documents import router as documents_router
from app.api.invoices import router as invoices_router
from app.api.search import router as search_router
from app.api.stats import router as stats_router
from app.api.validation import router as validation_router
from app.config import get_settings
from app.database import async_engine

logger = structlog.get_logger()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="Document Intelligence API", version="0.1.0")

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
