import time

from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError

from alembic import context
from app import models  # noqa: F401  (imported for side effect: registers models on Base.metadata)
from app.config import get_settings
from app.database import Base

config = context.config
settings = get_settings()
target_metadata = Base.metadata

CONNECT_RETRIES = 10
CONNECT_RETRY_DELAY_S = 2


def _wait_until_ready(engine) -> None:
    """Postgres' healthcheck can report ready a moment before it accepts DDL
    on a cold volume. Retry briefly instead of assuming instant readiness.
    Uses its own short-lived connection so it never shares a transaction
    with the migration connection Alembic goes on to commit."""
    last_error: OperationalError | None = None
    for _attempt in range(1, CONNECT_RETRIES + 1):
        try:
            with engine.connect() as probe:
                probe.execute(text("SELECT 1"))
            return
        except OperationalError as exc:
            last_error = exc
            time.sleep(CONNECT_RETRY_DELAY_S)
    raise RuntimeError(f"Could not connect to database after {CONNECT_RETRIES} attempts") from last_error


def run_migrations_offline() -> None:
    context.configure(
        url=settings.database_url_sync,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(settings.database_url_sync, pool_pre_ping=True)
    _wait_until_ready(engine)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
