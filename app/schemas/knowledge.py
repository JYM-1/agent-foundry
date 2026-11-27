from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.schemas.common import ORMModel


class DocumentCreate(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    content: str = Field(min_length=1)
    source: str = ""
    content_type: str = "text/markdown"
    meta: dict[str, Any] = Field(default_factory=dict)


class DocumentOut(ORMModel):
    id: str
    title: str
    source: str
    content_type: str
    checksum: str
    status: str
    chunk_count: int
    char_count: int
    meta: dict[str, Any]
    created_at: datetime


class ChunkPreview(BaseModel):
    id: str
    document_id: str
    title: str
    position: int
    content: str
    score: float
    vector_score: float
    lexical_score: float


class SearchRequest(BaseModel):
    query: str = Field(min_length=1)
    top_k: int = Field(default=5, ge=1, le=30)
    document_ids: list[str] = Field(default_factory=list)
    strategy: Literal["vector", "hybrid"] = "hybrid"
    min_score: float = Field(default=0.0, ge=0.0, le=1.0)


class SearchResponse(BaseModel):
    query: str
    hits: list[ChunkPreview]
    took_ms: int
