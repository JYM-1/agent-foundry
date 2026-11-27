from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.services.embeddings import estimate_tokens

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+)$", re.MULTILINE)
_SENTENCE_RE = re.compile(r"(?<=[。！？!?；;])\s*|(?<=[.])\s+")


@dataclass(slots=True)
class ChunkDraft:
    content: str
    position: int
    tokens: int
    meta: dict[str, Any] = field(default_factory=dict)


def _normalize(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _heading_before(text: str, offset: int) -> str | None:
    heading = None
    for match in _HEADING_RE.finditer(text, 0, offset):
        heading = match.group(2).strip()
    return heading


def _split_long(block: str, max_chars: int) -> list[str]:
    sentences = [s.strip() for s in _SENTENCE_RE.split(block) if s.strip()]
    if not sentences:
        return [block[i : i + max_chars] for i in range(0, len(block), max_chars)]
    pieces: list[str] = []
    current = ""
    for sentence in sentences:
        if len(sentence) > max_chars:
            if current:
                pieces.append(current)
                current = ""
            pieces.extend(sentence[i : i + max_chars] for i in range(0, len(sentence), max_chars))
            continue
        if len(current) + len(sentence) + 1 > max_chars:
            pieces.append(current)
            current = sentence
        else:
            current = f"{current} {sentence}".strip()
    if current:
        pieces.append(current)
    return pieces


def chunk_text(
    text: str,
    *,
    target_chars: int = 900,
    overlap_chars: int = 120,
    max_chars: int = 1400,
) -> list[ChunkDraft]:
    normalized = _normalize(text)
    if not normalized:
        return []

    blocks: list[tuple[str, str | None]] = []
    cursor = 0
    for raw in re.split(r"\n\s*\n", normalized):
        block = raw.strip()
        if not block:
            cursor += len(raw) + 2
            continue
        heading = _heading_before(normalized, normalized.find(block, cursor))
        cursor = normalized.find(block, cursor) + len(block)
        if heading and block.startswith("#"):
            heading = None
        for piece in _split_long(block, max_chars):
            blocks.append((piece, heading))

    drafts: list[ChunkDraft] = []
    current: list[str] = []
    current_len = 0
    heading: str | None = None
    position = 0

    def flush() -> None:
        nonlocal current, current_len, position
        content = "\n\n".join(current).strip()
        if not content:
            return
        drafts.append(
            ChunkDraft(
                content=content,
                position=position,
                tokens=estimate_tokens(content),
                meta={"heading": heading} if heading else {},
            )
        )
        position += 1
        current = []
        current_len = 0

    for block, block_heading in blocks:
        addition = len(block) + (2 if current else 0)
        if current and current_len + addition > target_chars:
            tail = current[-1][-overlap_chars:] if overlap_chars else ""
            flush()
            if tail:
                current = [tail]
                current_len = len(tail)
        if block_heading:
            heading = block_heading
        current.append(block)
        current_len += addition
    flush()
    return drafts
