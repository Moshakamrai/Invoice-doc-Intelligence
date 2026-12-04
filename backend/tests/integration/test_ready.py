"""`/ready` checks real DB + Redis connectivity, so it needs the compose
stack (postgres + redis) running, unlike the pure-liveness /health test."""

from httpx import ASGITransport, AsyncClient

from app.main import app


async def test_ready_reports_database_and_redis_ok():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/ready")

    body = response.json()
    assert response.status_code == 200
    assert body["checks"]["database"] is True
    assert body["checks"]["redis"] is True
    assert body["status"] == "ok"
