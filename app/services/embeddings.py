from __future__ import annotations

import hashlib
import math
import re
from abc import ABC, abstractmethod

import httpx

from app.core.config import settings
from app.core.errors import AppError, ValidationError

_WORD_RE = re.compile(r"[a-zA-Z0-9_]+")
_CJK_RE = re.compile(r"[一-鿿]")


def estimate_tokens(text: str) -> int:
    cjk = len(_CJK_RE.findall(text))
    words = len(_WORD_RE.findall(text))
    other = max(0, len(text) - cjk - sum(len(w) for w in _WORD_RE.findall(text)))
    return max(1, cjk + words + other // 4)


def tokenize_for_matching(text: str) -> list[str]:
    lowered = text.lower()
    tokens = _WORD_RE.findall(lowered)
    cjk_chars = _CJK_RE.findall(lowered)
    tokens.extend(cjk_chars)
    tokens.extend("".join(pair) for pair in zip(cjk_chars, cjk_chars[1:]))
    return tokens


class EmbeddingProvider(ABC):
    name: str

    @abstractmethod
    async def embed(self, texts: list[str]) -> list[list[float]]: ...


class HashEmbeddingProvider(EmbeddingProvider):
    """Deterministic feature hashing; for offline development and tests only."""

    name = "hash"

    def __init__(self, dim: int) -> None:
        self.dim = dim

    def _embed_one(self, text: str) -> list[float]:
        vector = [0.0] * self.dim
        tokens = tokenize_for_matching(text)
        if not tokens:
            return vector
        for token in tokens:
            digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
            index = int.from_bytes(digest[:4], "little") % self.dim
            sign = 1.0 if digest[4] % 2 == 0 else -1.0
            weight = 1.0 + math.log1p(len(token))
            vector[index] += sign * weight
        norm = math.sqrt(sum(v * v for v in vector))
        if norm:
            vector = [v / norm for v in vector]
        return vector

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._embed_one(text) for text in texts]


class OpenAIEmbeddingProvider(EmbeddingProvider):
    name = "openai"

    def __init__(self) -> None:
        self.base_url = settings.embedding_base_url.rstrip("/")
        self.api_key = settings.embedding_api_key or settings.openai_api_key
        self.model = settings.embedding_model

    async def embed(self, texts: list[str]) -> list[list[float]]:
        if not self.api_key:
            raise AppError(
                "embedding API key is not configured",
                code="embedding_not_configured",
                status_code=503,
            )
        vectors: list[list[float]] = []
        async with httpx.AsyncClient(timeout=60) as client:
            for start in range(0, len(texts), settings.embedding_batch_size):
                batch = texts[start : start + settings.embedding_batch_size]
                response = await client.post(
                    f"{self.base_url}/embeddings",
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    json={"model": self.model, "input": batch},
                )
                if response.status_code >= 400:
                    raise AppError(
                        f"embedding request failed ({response.status_code}): {response.text[:300]}",
                        code="embedding_error",
                        status_code=502,
                    )
                payload = response.json()
                for item in sorted(payload["data"], key=lambda d: d["index"]):
                    vectors.append([float(x) for x in item["embedding"]])
        if vectors and len(vectors[0]) != settings.embedding_dim:
            raise ValidationError(
                f"embedding dimension mismatch: model returned {len(vectors[0])}, "
                f"FOUNDRY_EMBEDDING_DIM is {settings.embedding_dim}"
            )
        return vectors


def get_embedder() -> EmbeddingProvider:
    if settings.embedding_provider == "openai":
        return OpenAIEmbeddingProvider()
    return HashEmbeddingProvider(settings.embedding_dim)


embedder = get_embedder()
