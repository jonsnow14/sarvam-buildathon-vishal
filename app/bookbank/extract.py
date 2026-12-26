"""Turn an upload into page text.

A text file is one page. A PDF with a text layer is read locally, including
books longer than the page cap. A PDF whose text layer is empty, or only a
few characters, is a scan and is sent to the OCR callable. The page cap
applies only to that OCR path. An encrypted PDF is opened when the user
password is empty.
"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from app.bookbank.chunk import PageText
from app.bookbank.errors import BookBankError

MAX_UPLOAD_BYTES = 25_000_000
_MIN_TEXT_CHARS = 20


def extract_upload(
    filename: str,
    data: bytes,
    *,
    page_cap: int,
    ocr,
    language: str = "",
) -> tuple[str, list[PageText]]:
    if not data:
        raise BookBankError("empty_upload", "The upload is empty.", 400)
    if len(data) > MAX_UPLOAD_BYTES:
        raise BookBankError(
            "file_too_large",
            "The upload is larger than 25 MB.",
            400,
        )
    suffix = Path(filename or "").suffix.lower()
    if suffix == ".txt":
        return "text", [_text_page(data)]
    if suffix == ".pdf":
        return _extract_pdf(data, page_cap=page_cap, ocr=ocr, language=language, filename=filename)
    raise BookBankError(
        "unsupported_type",
        "Upload a UTF-8 .txt file or a .pdf file.",
        400,
    )


def _text_page(data: bytes) -> PageText:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise BookBankError(
            "not_utf8",
            "The text file is not valid UTF-8.",
            400,
        ) from exc
    if not text.strip():
        raise BookBankError("empty_book", "The book has no text to index.", 400)
    return PageText(page=1, text=text.strip())


def _extract_pdf(data: bytes, *, page_cap: int, ocr, language: str, filename: str) -> tuple[str, list[PageText]]:
    if not data.startswith(b"%PDF"):
        raise BookBankError("invalid_pdf", "The file is not a PDF.", 400)
    try:
        reader = PdfReader(BytesIO(data))
    except PdfReadError as exc:
        raise BookBankError("invalid_pdf", "The PDF could not be read.", 400) from exc
    if reader.is_encrypted:
        # An empty user password is how many "secured" text PDFs still open.
        opened = reader.decrypt("")
        if opened == 0:
            raise BookBankError("encrypted_pdf", "The PDF is encrypted.", 400)
    page_count = len(reader.pages)
    if page_count == 0:
        raise BookBankError("empty_book", "The book has no text to index.", 400)
    pages: list[PageText] = []
    for number, page in enumerate(reader.pages, start=1):
        extracted = page.extract_text() or ""
        pages.append(PageText(page=number, text=extracted.strip()))
    joined = "".join(page.text for page in pages)
    if len("".join(joined.split())) >= _MIN_TEXT_CHARS:
        usable = [page for page in pages if page.text]
        if not usable:
            raise BookBankError("empty_book", "The book has no text to index.", 400)
        return "pdf", usable
    if page_count > page_cap:
        raise BookBankError(
            "too_many_pages",
            f"This book has {page_count} pages. The cap is {page_cap}.",
            400,
        )
    ocr_pages = ocr(data, filename, language)
    usable = [page for page in ocr_pages if page.text and page.text.strip()]
    if not usable:
        raise BookBankError("empty_book", "The book has no text to index.", 400)
    _reject_ocr_over_cap(usable, page_cap)
    return "ocr", [PageText(page=page.page, text=page.text.strip()) for page in usable]


def _reject_ocr_over_cap(pages: list[PageText], page_cap: int) -> None:
    numbers = {page.page for page in pages}
    if len(numbers) > page_cap or any(page.page > page_cap for page in pages):
        raise BookBankError(
            "too_many_pages",
            f"This book has more than {page_cap} pages. The cap is {page_cap}.",
            400,
        )
