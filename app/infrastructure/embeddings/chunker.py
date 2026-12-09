from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class TextChunk:
    chunk_index: int
    title: str
    content: str
    content_hash: str
    metadata: dict[str, Any]


def compute_content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def parse_markdown_frontmatter(raw_text: str) -> tuple[dict[str, str], str]:
    stripped = raw_text.lstrip()
    if not stripped.startswith("---"):
        return {}, raw_text
    lines = stripped.splitlines()
    meta: dict[str, str] = {}
    end_idx = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
        if ":" in lines[idx]:
            key, val = lines[idx].split(":", 1)
            meta[key.strip().lower()] = val.strip()
    if end_idx is None:
        return {}, raw_text
    body = "\n".join(lines[end_idx + 1 :]).strip()
    return meta, body


def chunk_text(
    *,
    title: str,
    text: str,
    metadata: dict[str, Any],
    max_chars: int = 850,
    overlap_chars: int = 120,
) -> list[TextChunk]:
    cleaned = re.sub(r"\r\n?", "\n", text).strip()
    if not cleaned:
        return []

    paragraphs = [p.strip() for p in re.split(r"\n{2,}", cleaned) if p.strip()]
    raw_chunks: list[str] = []
    current = ""

    for para in paragraphs:
        if len(para) > max_chars:
            if current:
                raw_chunks.append(current.strip())
                current = ""
            start = 0
            while start < len(para):
                end = min(len(para), start + max_chars)
                raw_chunks.append(para[start:end].strip())
                if end >= len(para):
                    break
                start = max(0, end - overlap_chars)
            continue

        candidate = f"{current}\n\n{para}".strip() if current else para
        if len(candidate) <= max_chars:
            current = candidate
        else:
            if current:
                raw_chunks.append(current.strip())
            tail = current[-overlap_chars:].strip() if overlap_chars and current else ""
            current = f"{tail}\n\n{para}".strip() if tail and len(tail) + len(para) + 2 <= max_chars else para

    if current:
        raw_chunks.append(current.strip())

    chunks: list[TextChunk] = []
    for idx, body in enumerate(raw_chunks):
        chunk_title = title if len(raw_chunks) == 1 else f"{title} (part {idx + 1})"
        chunks.append(
            TextChunk(
                chunk_index=idx,
                title=chunk_title,
                content=body,
                content_hash=compute_content_hash(f"{chunk_title}\n{body}"),
                metadata=dict(metadata),
            )
        )
    return chunks
