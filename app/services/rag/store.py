from __future__ import annotations

import logging
import math
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.knowledge import Chunk, Document
from app.services.embeddings import tokenize_for_matching

logger = logging.getLogger(__name__)

_pgvector_ok: bool | None = None


def _normalize(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vector))
    return [v / norm for v in vector] if norm else vector


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b:
        return 0.0
    return sum(x * y for x, y in zip(a, b))


def _lexical_score(query: str, content: str) -> float:
    query_tokens = set(tokenize_for_matching(query))
    if not query_tokens:
        return 0.0
    content_tokens = set(tokenize_for_matching(content))
    return len(query_tokens & content_tokens) / len(query_tokens)


async def _postgres_candidates(
    db: AsyncSession,
    query_vector: list[float],
    document_ids: list[str],
    limit: int,
) -> list[dict[str, Any]] | None:
    global _pgvector_ok
    if not settings.is_postgres or _pgvector_ok is False:
        return None
    try:
        distance = Chunk.embedding.cosine_distance(query_vector).label("distance")
        stmt = (
            select(Chunk, Document.title, Document.source, distance)
            .join(Document, Document.id == Chunk.document_id)
            .where(Chunk.embedding.is_not(None), Document.status == "ready")
            .order_by(distance)
            .limit(limit)
        )
        if document_ids:
            stmt = stmt.where(Chunk.document_id.in_(document_ids))
        rows = (await db.execute(stmt)).all()
        _pgvector_ok = True
        return [
            {
                "id": chunk.id,
                "document_id": chunk.document_id,
                "title": title,
                "source": source,
                "position": chunk.position,
                "content": chunk.content,
                "vector_score": max(0.0, 1.0 - float(distance_value)),
                "meta": chunk.meta or {},
            }
            for chunk, title, source, distance_value in rows
        ]
    except Exception as exc:
        logger.warning("pgvector query failed (%s); falling back to python cosine", exc)
        await db.rollback()
        _pgvector_ok = False
        return None


async def _python_candidates(
    db: AsyncSession,
    query_vector: list[float],
    document_ids: list[str],
    limit: int,
) -> list[dict[str, Any]]:
    stmt = (
        select(Chunk, Document.title, Document.source)
        .join(Document, Document.id == Chunk.document_id)
        .where(Chunk.embedding.is_not(None), Document.status == "ready")
        .limit(50_000)
    )
    if document_ids:
        stmt = stmt.where(Chunk.document_id.in_(document_ids))
    rows = (await db.execute(stmt)).all()
    query_vec = _normalize(query_vector)
    scored: list[dict[str, Any]] = []
    for chunk, title, source in rows:
        vector = chunk.embedding or []
        scored.append(
            {
                "id": chunk.id,
                "document_id": chunk.document_id,
                "title": title,
                "source": source,
                "position": chunk.position,
                "content": chunk.content,
                "vector_score": max(0.0, _cosine(query_vec, _normalize(vector))),
                "meta": chunk.meta or {},
            }
        )
    scored.sort(key=lambda item: item["vector_score"], reverse=True)
    return scored[:limit]


async def search_chunks(
    db: AsyncSession,
    *,
    query: str,
    query_vector: list[float],
    top_k: int,
    document_ids: list[str],
    strategy: str,
    min_score: float,
) -> list[dict[str, Any]]:
    candidate_limit = max(top_k * 6, 20)
    candidates = await _postgres_candidates(db, query_vector, document_ids, candidate_limit)
    if candidates is None:
        candidates = await _python_candidates(db, query_vector, document_ids, candidate_limit)

    for item in candidates:
        lexical = _lexical_score(query, item["content"])
        item["lexical_score"] = lexical
        if strategy == "hybrid":
            item["score"] = 0.75 * item["vector_score"] + 0.25 * lexical
        else:
            item["score"] = item["vector_score"]

    candidates = [c for c in candidates if c["score"] >= min_score]
    candidates.sort(key=lambda item: item["score"], reverse=True)
    return candidates[:top_k]
