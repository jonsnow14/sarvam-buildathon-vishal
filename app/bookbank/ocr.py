"""OCR a scanned PDF with Document AI Parse.

The call uses sarvam-vision-v1 and JSON blocks. Page furniture is dropped.
The job is polled until it finishes or 90 seconds pass.
"""

from __future__ import annotations

import time
from typing import Any

from app.bookbank.chunk import PageText
from app.bookbank.errors import BookBankError

VISION_MODEL = "sarvam-vision-v1"
_FURNITURE = {"header", "footer", "page number", "page-number", "page_number", "folio"}
_TERMINAL_OK = {"completed", "partially_completed"}
_TERMINAL_BAD = {"failed", "rejected"}
_TIMEOUT_S = 90


class SarvamOcr:
    def __init__(self, client: Any) -> None:
        self._client = client

    def __call__(self, data: bytes, filename: str, language: str) -> list[PageText]:
        name = filename or "book.pdf"
        kwargs: dict[str, Any] = {
            "file": [(name, data, "application/pdf")],
            "model": VISION_MODEL,
            "output_format": "json",
            "content_type": "printed",
        }
        if language.strip():
            kwargs["language"] = language.strip()
        job = self._client.doc_ai.parse(**kwargs)
        self._wait(job.job_id)
        results = self._client.doc_ai.get_results(job.job_id, format="json")
        return pages_from_results(results)

    def _wait(self, job_id: str) -> None:
        deadline = time.monotonic() + _TIMEOUT_S
        while True:
            status = self._client.doc_ai.get_status(job_id)
            state = status.status
            if state in _TERMINAL_OK:
                return
            if state in _TERMINAL_BAD:
                message = "Document AI rejected the scan."
                error = getattr(status, "error", None)
                detail = getattr(error, "message", None) if error else None
                if detail:
                    message = f"Document AI rejected the scan: {detail}"
                raise BookBankError("ocr_failed", message, 502)
            if time.monotonic() >= deadline:
                raise BookBankError(
                    "ocr_timeout",
                    "Document AI did not finish within 90 seconds.",
                    504,
                )
            time.sleep(1)


def pages_from_results(results: Any) -> list[PageText]:
    kind = getattr(results, "type", None)
    if kind != "digitise":
        raise BookBankError(
            "ocr_failed",
            "Document AI returned a result this indexer cannot read.",
            502,
        )
    pages: list[PageText] = []
    for document in results.documents or []:
        for page in document.pages or []:
            text = _page_text(page)
            if text:
                pages.append(PageText(page=int(page.page_num or 1), text=text))
    return pages


def _page_text(page: Any) -> str:
    blocks = list(page.blocks or [])
    blocks.sort(key=lambda block: block.reading_order or 0)
    parts: list[str] = []
    for block in blocks:
        tag = (block.layout_tag or "").strip().lower()
        if tag in _FURNITURE:
            continue
        text = (block.text or "").strip()
        if text:
            parts.append(text)
    return "\n".join(parts).strip()
