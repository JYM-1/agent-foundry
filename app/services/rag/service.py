from __future__ import annotations

import hashlib
import logging
import time
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.constants import DocumentStatus
from app.core.errors import AppError, NotFoundError
from app.models.knowledge import Chunk, Document
from app.schemas.knowledge import DocumentCreate, SearchRequest, SearchResponse
from app.services.cache import cache
from app.services.embeddings import embedder, estimate_tokens
from app.services.rag.chunking import chunk_text
from app.services.rag.store import search_chunks

logger = logging.getLogger(__name__)


def checksum_of(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


async def ingest_document(
    db: AsyncSession, payload: DocumentCreate, *, replace_existing: bool = False
) -> tuple[Document, bool]:
    content = payload.content
    if len(content.encode("utf-8")) > settings.max_upload_bytes:
        raise AppError("document exceeds upload size limit", code="payload_too_large", status_code=413)
    digest = checksum_of(content)
    existing = (
        await db.execute(select(Document).where(Document.checksum == digest))
    ).scalar_one_or_none()
    if existing:
        if not replace_existing:
            return existing, False
        await db.delete(existing)
        await db.flush()

    drafts = chunk_text(content)
    if not drafts:
        raise AppError("document has no indexable text", code="empty_document", status_code=422)

    document = Document(
        title=payload.title,
        source=payload.source,
        content_type=payload.content_type,
        checksum=digest,
        status=DocumentStatus.PENDING.value,
        meta=payload.meta,
        char_count=len(content),
    )
    db.add(document)
    await db.flush()

    try:
        vectors = await embedder.embed([draft.content for draft in drafts])
    except Exception as exc:
        document.status = DocumentStatus.FAILED.value
        document.meta = {**payload.meta, "error": str(exc)[:500]}
        await db.commit()
        raise

    for draft, vector in zip(drafts, vectors):
        db.add(
            Chunk(
                document_id=document.id,
                position=draft.position,
                content=draft.content,
                tokens=draft.tokens,
                embedding=vector,
                meta=draft.meta,
            )
        )
    document.status = DocumentStatus.READY.value
    document.chunk_count = len(drafts)
    await db.commit()
    await db.refresh(document)
    await cache.delete_prefix("rag:search:")
    logger.info("ingested document %s (%d chunks)", document.id, len(drafts))
    return document, True


async def get_document(db: AsyncSession, document_id: str) -> Document:
    document = await db.get(Document, document_id)
    if document is None:
        raise NotFoundError("document", document_id)
    return document


async def delete_document(db: AsyncSession, document_id: str) -> None:
    document = await get_document(db, document_id)
    await db.delete(document)
    await db.commit()
    await cache.delete_prefix("rag:search:")


async def list_documents(db: AsyncSession) -> list[Document]:
    result = await db.execute(select(Document).order_by(Document.created_at.desc()))
    return list(result.scalars().all())


async def search_documents(db: AsyncSession, payload: SearchRequest) -> SearchResponse:
    started = time.perf_counter()
    cache_key = "rag:search:" + hashlib.sha256(
        (
            payload.query
            + "|"
            + str(payload.top_k)
            + "|"
            + ",".join(sorted(payload.document_ids))
            + "|"
            + payload.strategy
            + "|"
            + str(payload.min_score)
            + "|"
            + settings.embedding_provider
            + "|"
            + settings.embedding_model
            + "|"
            + str(settings.embedding_dim)
        ).encode("utf-8")
    ).hexdigest()
    cached = await cache.get_json(cache_key)
    if cached is not None:
        return SearchResponse(
            query=payload.query,
            hits=cached,
            took_ms=int((time.perf_counter() - started) * 1000),
        )

    vectors = await embedder.embed([payload.query])
    hits = await search_chunks(
        db,
        query=payload.query,
        query_vector=vectors[0],
        top_k=payload.top_k,
        document_ids=payload.document_ids,
        strategy=payload.strategy,
        min_score=payload.min_score,
    )
    simplified = [
        {
            "id": hit["id"],
            "document_id": hit["document_id"],
            "title": hit["title"],
            "position": hit["position"],
            "content": hit["content"],
            "score": round(hit["score"], 4),
            "vector_score": round(hit["vector_score"], 4),
            "lexical_score": round(hit["lexical_score"], 4),
        }
        for hit in hits
    ]
    await cache.set_json(cache_key, simplified, settings.rag_cache_ttl_s)
    return SearchResponse(
        query=payload.query,
        hits=simplified,
        took_ms=int((time.perf_counter() - started) * 1000),
    )


async def get_chunk_counts(db: AsyncSession) -> dict[str, int]:
    from sqlalchemy import func

    result = await db.execute(select(func.count()).select_from(Chunk))
    chunk_count = int(result.scalar_one() or 0)
    result = await db.execute(select(func.count()).select_from(Document))
    return {"documents": int(result.scalar_one() or 0), "chunks": chunk_count}


async def preview_text_for_embedding(text: str) -> list[float]:
    return (await embedder.embed([text]))[0]


async def delete_all_documents(db: AsyncSession) -> None:
    await db.execute(delete(Chunk))
    await db.execute(delete(Document))
    await db.commit()
    await cache.delete_prefix("rag:search:")


def estimate_chunk_count(content: str) -> int:
    return max(1, estimate_tokens(content) // 300)
