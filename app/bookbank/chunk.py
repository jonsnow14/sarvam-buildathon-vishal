"""Split a page into overlapping passages.

Spans are indexes into that page's text. The stored text is the slice
text[span_start:span_end], so a later citation can be checked against it.
"""

from __future__ import annotations

from dataclasses import dataclass

CHUNK_CHARS = 1000
CHUNK_OVERLAP = 150


@dataclass(frozen=True)
class PageText:
    page: int
    text: str


@dataclass(frozen=True)
class Passage:
    page: int
    span_start: int
    span_end: int
    text: str


def chunk_pages(
    pages: list[PageText],
    size: int = CHUNK_CHARS,
    overlap: int = CHUNK_OVERLAP,
) -> list[Passage]:
    passages: list[Passage] = []
    for page in pages:
        passages.extend(_chunk_page(page.page, page.text, size, overlap))
    return passages


def _chunk_page(page: int, text: str, size: int, overlap: int) -> list[Passage]:
    if size <= 0 or overlap < 0 or overlap >= size:
        raise ValueError("Chunk size must be greater than overlap, and both must be non-negative.")
    source = text.strip()
    if not source:
        return []
    if len(source) <= size:
        return [Passage(page, 0, len(source), source)]

    passages: list[Passage] = []
    start = 0
    while start < len(source):
        end = min(len(source), start + size)
        if end < len(source):
            break_at = source.rfind(" ", start + size // 2, end)
            if break_at != -1:
                end = break_at
        window = source[start:end]
        lead = len(window) - len(window.lstrip())
        piece = window.strip()
        if piece:
            span_start = start + lead
            span_end = span_start + len(piece)
            passages.append(Passage(page, span_start, span_end, source[span_start:span_end]))
        if end >= len(source):
            break
        next_start = end - overlap
        if next_start <= start:
            next_start = end
        start = next_start
    return passages
