from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from pathlib import Path

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import BASE_DIR, settings
from app.db.base import Base
from app.models import *  # noqa: F401,F403  (register mappers)

logger = logging.getLogger(__name__)

if settings.database_url.startswith("sqlite"):
    url_path = settings.database_url.split("///", 1)[-1]
    if url_path and not url_path.startswith(":memory:"):
        Path(BASE_DIR / url_path).parent.mkdir(parents=True, exist_ok=True)

engine = create_async_engine(
    settings.database_url,
    echo=settings.db_echo,
    pool_pre_ping=True,
)
SessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

if settings.database_url.startswith("sqlite"):

    @event.listens_for(engine.sync_engine, "connect")
    def _sqlite_foreign_keys(dbapi_connection, _record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


async def init_db() -> None:
    if settings.is_postgres:
        async with engine.begin() as conn:
            try:
                await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            except Exception as exc:  # pragma: no cover - depends on deployment
                exists = (
                    await conn.execute(
                        text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
                    )
                ).scalar_one_or_none()
                if not exists:
                    raise RuntimeError(
                        "PostgreSQL requires the pgvector extension. "
                        "Use the pgvector/pgvector image or run CREATE EXTENSION vector."
                    ) from exc
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    logger.info("database ready (%s)", "postgresql" if settings.is_postgres else "sqlite")


async def get_db() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as session:
        yield session


async def dispose_db() -> None:
    await engine.dispose()
