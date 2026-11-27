from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, File, Form, Response, UploadFile, status

from app.api.deps import DB
from app.core.config import settings
from app.core.errors import AppError
from app.models.knowledge import Document
from app.schemas.knowledge import (
    DocumentCreate,
    DocumentOut,
    SearchRequest,
    SearchResponse,
)
from app.services.rag import service as rag

router = APIRouter(tags=["knowledge"])

_TEXT_SUFFIXES = {".txt", ".md", ".markdown", ".json", ".csv", ".log", ".yaml", ".yml"}
_BINARY_SUFFIXES = {".pdf", ".docx", ".doc", ".xlsx", ".pptx", ".zip"}


@router.post("/documents", response_model=DocumentOut)
async def create_document(payload: DocumentCreate, response: Response, db: DB) -> Document:
    document, created = await rag.ingest_document(db, payload)
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    return document


@router.post("/documents/upload", response_model=DocumentOut)
async def upload_document(
    response: Response,
    db: DB,
    file: UploadFile = File(...),
    title: str | None = Form(default=None),
    source: str = Form(default=""),
) -> Document:
    filename = file.filename or "upload.txt"
    suffix = Path(filename).suffix.lower()
    if suffix in _BINARY_SUFFIXES:
        raise AppError(
            f"{suffix} extraction is not supported yet; convert to text/markdown first",
            code="unsupported_file_type",
            status_code=415,
        )
    if suffix and suffix not in _TEXT_SUFFIXES:
        raise AppError(
            f"unsupported file type '{suffix}'", code="unsupported_file_type", status_code=415
        )
    raw = await file.read(settings.max_upload_bytes + 1)
    if len(raw) > settings.max_upload_bytes:
        raise AppError("file exceeds upload size limit", code="payload_too_large", status_code=413)
    try:
        content = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            content = raw.decode("gb18030")
        except UnicodeDecodeError as exc:
            raise AppError(
                "file must be UTF-8 or GB18030 encoded text",
                code="invalid_encoding",
                status_code=415,
            ) from exc
    payload = DocumentCreate(
        title=title or Path(filename).stem,
        content=content,
        source=source or filename,
        content_type="text/markdown" if suffix in {".md", ".markdown"} else "text/plain",
    )
    document, created = await rag.ingest_document(db, payload)
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    return document


@router.get("/documents", response_model=list[DocumentOut])
async def list_documents(db: DB) -> list[Document]:
    return await rag.list_documents(db)


@router.get("/documents/{document_id}", response_model=DocumentOut)
async def get_document(document_id: str, db: DB) -> Document:
    return await rag.get_document(db, document_id)


@router.delete("/documents/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(document_id: str, db: DB) -> Response:
    await rag.delete_document(db, document_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/rag/search", response_model=SearchResponse)
async def search(payload: SearchRequest, db: DB) -> SearchResponse:
    return await rag.search_documents(db, payload)


@router.get("/rag/stats")
async def rag_stats(db: DB) -> dict:
    counts = await rag.get_chunk_counts(db)
    return {
        **counts,
        "embedding_provider": settings.embedding_provider,
        "embedding_dim": settings.embedding_dim,
        "vector_backend": "pgvector" if settings.is_postgres else "python-cosine",
    }
