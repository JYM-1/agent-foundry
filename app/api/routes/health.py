from __future__ import annotations

from fastapi import APIRouter
from sqlalchemy import text

from app.api.deps import DB
from app.core.config import settings
from app.services.cache import cache
from app.services.llm.gateway import gateway

router = APIRouter(tags=["system"])


@router.get("/health")
async def health(db: DB) -> dict:
    database_ok = True
    pgvector = False
    try:
        await db.execute(text("SELECT 1"))
        if settings.is_postgres:
            version = (
                await db.execute(
                    text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
                )
            ).scalar_one_or_none()
            pgvector = version is not None
    except Exception:
        database_ok = False
    return {
        "status": "ok" if database_ok else "degraded",
        "database": {
            "ok": database_ok,
            "backend": "postgresql" if settings.is_postgres else "sqlite",
            "pgvector": pgvector,
        },
        "cache": {"backend": cache.backend, "ok": cache.backend == "redis" or settings.redis_url is None},
        "llm": gateway.describe(),
        "vector_mode": "pgvector" if pgvector else "python-cosine",
        "environment": settings.environment,
    }
