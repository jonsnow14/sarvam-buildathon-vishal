"""Read one page image or one-page PDF to text with Document AI.

Shared by व्याख्या (vyākhyā) now and अनुवाद (anuvāda) later. The input is one
JPEG, PNG, TIFF, or one-page PDF. Multi-page files are rejected before
Document AI is called. Parse runs with sarvam-vision-v1 and JSON blocks.
Blocks are joined in reading order, and page furniture is dropped.
"""

from __future__ import annotations

import struct
import time
from io import BytesIO
from typing import Any

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from app.bookbank.errors import BookBankError
from app.bookbank.ocr import VISION_MODEL, SarvamOcr, pages_from_results
from app.telemetry import SarvamTelemetry, get_telemetry, safe_error_type

MAX_IMAGE_BYTES = 20_000_000

_TYPES = {
    "jpeg": ("page.jpg", "image/jpeg"),
    "png": ("page.png", "image/png"),
    "tiff": ("page.tiff", "image/tiff"),
    "pdf": ("page.pdf", "application/pdf"),
}


def detect_kind(data: bytes) -> str:
    """Return jpeg, png, tiff, or pdf from the file's own bytes."""
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"II*\x00") or data.startswith(b"MM\x00*"):
        return "tiff"
    if data.startswith(b"%PDF"):
        return "pdf"
    return ""


def _tiff_pages(data: bytes) -> int:
    """Count the images in a TIFF by walking its chain of directories."""
    little = data.startswith(b"II")
    order = "<" if little else ">"
    try:
        offset = struct.unpack(order + "I", data[4:8])[0]
        count = 0
        seen: set[int] = set()
        while offset and offset not in seen and count < 1000:
            seen.add(offset)
            entries = struct.unpack(order + "H", data[offset : offset + 2])[0]
            next_at = offset + 2 + entries * 12
            offset = struct.unpack(order + "I", data[next_at : next_at + 4])[0]
            count += 1
        return max(count, 1)
    except struct.error:
        raise BookBankError("invalid_image", "The TIFF image could not be read.", 400) from None


def _pdf_pages(data: bytes) -> int:
    try:
        reader = PdfReader(BytesIO(data))
        if reader.is_encrypted and reader.decrypt("") == 0:
            raise BookBankError("encrypted_pdf", "The PDF is encrypted.", 400)
        return len(reader.pages)
    except PdfReadError:
        raise BookBankError("invalid_pdf", "The PDF could not be read.", 400) from None


def check_page_file(data: bytes) -> tuple[str, str, str]:
    """Validate one page file. Return (kind, filename, content type)."""
    if not data:
        raise BookBankError("empty_upload", "The page file is empty.", 400)
    if len(data) > MAX_IMAGE_BYTES:
        raise BookBankError("file_too_large", "The page file is larger than 20 MB.", 400)
    kind = detect_kind(data)
    if not kind and len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        raise BookBankError(
            "unsupported_type",
            "Sarvam Vision does not accept WebP directly. Convert the image to PNG or JPEG, "
            "or upload it through the अनुवाद page, which converts WebP automatically.",
            400,
        )
    if not kind and len(data) >= 12 and data[4:8] == b"ftyp" and data[8:12] in (
        b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1"
    ):
        raise BookBankError(
            "unsupported_type",
            "Convert this HEIC photo to JPEG or PNG before uploading it directly. "
            "The अनुवाद page converts HEIC when your browser can open it.",
            400,
        )
    if not kind:
        raise BookBankError(
            "unsupported_type",
            "Upload one page as a JPEG, PNG, or TIFF image, or a one-page PDF.",
            400,
        )
    pages = 1
    if kind == "pdf":
        pages = _pdf_pages(data)
    elif kind == "tiff":
        pages = _tiff_pages(data)
    if pages > 1:
        raise BookBankError(
            "too_many_pages",
            f"This file has {pages} pages. Upload one page only.",
            400,
        )
    if pages == 0:
        raise BookBankError("empty_page", "The PDF has no pages.", 400)
    filename, content_type = _TYPES[kind]
    return kind, filename, content_type


class PageReader:
    """One Document AI Parse job for one page. Returns the page text."""

    def __init__(self, client: Any, telemetry: SarvamTelemetry | None = None) -> None:
        self._client = client
        self._poller = SarvamOcr(client, telemetry=telemetry)
        self._telemetry = telemetry

    def __call__(self, data: bytes, language: str = "") -> str:
        _kind, filename, content_type = check_page_file(data)
        kwargs: dict[str, Any] = {
            "file": [(filename, data, content_type)],
            "model": VISION_MODEL,
            "output_format": "json",
            "content_type": "printed",
            "auto_orient": True,
        }
        if language.strip():
            kwargs["language"] = language.strip()
        tel = get_telemetry(self._telemetry)
        t0 = time.monotonic()
        try:
            job = self._client.doc_ai.parse(**kwargs)
            self._poller._wait(job.job_id)
            results = self._client.doc_ai.get_results(job.job_id, format="json")
        except BookBankError as exc:
            elapsed_ms = (time.monotonic() - t0) * 1000.0
            if tel is not None:
                tel.record(
                    endpoint="/doc-ai/parse",
                    model=VISION_MODEL,
                    status="error",
                    http_status=exc.status_code,
                    error_type=exc.code,
                    latency_ms=elapsed_ms,
                    pages=1,
                )
            if exc.code == "ocr_timeout":
                raise BookBankError("ocr_timeout", "Document AI did not finish within 90 seconds.", 504) from exc
            raise BookBankError("ocr_failed", "Document AI could not read this page.", 502) from exc
        except Exception as exc:
            elapsed_ms = (time.monotonic() - t0) * 1000.0
            status = getattr(exc, "status_code", None)
            if tel is not None:
                tel.record(
                    endpoint="/doc-ai/parse",
                    model=VISION_MODEL,
                    status="error",
                    http_status=status,
                    error_type=safe_error_type(exc, status),
                    latency_ms=elapsed_ms,
                    pages=1,
                )
            if status == 429:
                raise BookBankError("ocr_busy", "Document AI is rate limited. Try again shortly.", 503) from exc
            raise BookBankError("ocr_failed", "Document AI could not read this page.", 502) from exc
        elapsed_ms = (time.monotonic() - t0) * 1000.0
        pages = pages_from_results(results)
        text = "\n\n".join(page.text.strip() for page in pages if page.text and page.text.strip()).strip()
        if tel is not None:
            tel.record(
                endpoint="/doc-ai/parse",
                model=VISION_MODEL,
                status="ok",
                http_status=200,
                latency_ms=elapsed_ms,
                pages=1,
                output_chars=len(text),
            )
        if not text:
            raise BookBankError("no_text", "No text was found on this page.", 422)
        return text
