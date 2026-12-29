"""अनुवाद (anuvāda): translate a passage the user supplied.

The passage is pasted text or the text Document AI read from one page.
This flow does not search the book index and does not call sarvam-105b.
Long passages are split at paragraph or sentence boundaries into pieces
under the 2,000-character limit of sarvam-translate:v1.
"""

from __future__ import annotations

import re
import time
import unicodedata

import httpx

from app.bookbank.errors import BookBankError
from app.bookbank.ocr import VISION_MODEL
from app.services.image_text import check_page_file
from app.services.language import TRANSLATE_LANGUAGES, translation_language
from app.settings import TRANSLATE_MODEL
from app.telemetry import SarvamTelemetry, extract_token_usage, get_telemetry, safe_error_type

MAX_PASSAGE_CHARS = 8000
CHUNK_CHARS = 1800
IDENTIFY_CHARS = 1000

_SENTENCE_END = re.compile('[.!?।॥۔؟…]["\'”’»)\\]]*$')
_PARAGRAPH = re.compile(r"\n\s*\n")


def _boundary(word: str, separator: str) -> int:
    """3 for a paragraph, 2 for a line, 1 for a sentence, 0 inside a sentence."""
    if _PARAGRAPH.search(separator.replace("\r\n", "\n")):
        return 3
    if "\n" in separator or "\r" in separator:
        return 2
    if _SENTENCE_END.search(word):
        return 1
    return 0


def _split_long(sentence: str, limit: int) -> list[tuple[str, str, int]]:
    """Split one oversized sentence at words, or inside a single oversized word."""
    pieces: list[tuple[str, str, int]] = []
    current = ""
    pending = ""
    for match in re.finditer(r"(\S+)(\s*)", sentence):
        word, space = match.groups()
        if len(word) > limit:
            if current:
                pieces.append((current, pending, 0))
                current, pending = "", ""
            while len(word) > limit:
                cut = limit
                while cut > 1 and (
                    unicodedata.category(word[cut]).startswith("M")
                    or word[cut] in "\u200c\u200d"
                    or word[cut - 1] in "\u200c\u200d"
                ):
                    cut -= 1
                pieces.append((word[:cut], "", 0))
                word = word[cut:]
            current, pending = word, space
            continue
        if current and len(current) + len(pending) + len(word) > limit:
            pieces.append((current, pending, 0))
            current = word
        else:
            current = current + pending + word if current else word
        pending = space
    if current:
        pieces.append((current, pending, 0))
    return pieces


def split_passage(text: str, limit: int = CHUNK_CHARS) -> list[tuple[str, str]]:
    """Return (piece, separator after it). Joining every part restores the text."""
    text = text.strip()
    units: list[tuple[str, str, int]] = []
    sentence = ""
    for match in re.finditer(r"(\S+)(\s*)", text):
        word, space = match.groups()
        sentence += word
        priority = _boundary(word, space)
        if priority or not space:
            if len(sentence) <= limit:
                units.append((sentence, space, priority))
            else:
                pieces = _split_long(sentence, limit)
                pieces[-1] = (pieces[-1][0], space, priority)
                units.extend(pieces)
            sentence = ""
        else:
            sentence += space

    chunks: list[tuple[str, str]] = []
    start = 0
    while start < len(units):
        end = start + 1
        length = len(units[start][0])
        while end < len(units):
            added = len(units[end - 1][1]) + len(units[end][0])
            if length + added > limit:
                break
            length += added
            end += 1
        if end < len(units):
            # Prefer a paragraph break when it still fills at least half a piece.
            length = 0
            best = end
            for index in range(start, end):
                if index > start:
                    length += len(units[index - 1][1])
                length += len(units[index][0])
                if units[index][2] == 3 and length >= limit // 2:
                    best = index + 1
            end = best
        content = units[start][0]
        for index in range(start + 1, end):
            content += units[index - 1][1] + units[index][0]
        chunks.append((content, units[end - 1][1]))
        start = end
    return chunks


def _service_error(exc: Exception, detection: bool = False) -> BookBankError:
    status = getattr(exc, "status_code", None)
    if status == 429:
        return BookBankError("translation_busy", "The translation service is rate limited. Try again shortly.", 503)
    if isinstance(exc, (httpx.TimeoutException, TimeoutError)) or status == 504:
        return BookBankError("translation_timeout", "The translation service took too long. Try again.", 504)
    if detection:
        return BookBankError(
            "language_detection_failed",
            "The source language could not be detected. Choose the source language and try again.",
            502,
        )
    return BookBankError("translation_failed", "The translation service could not translate this passage. Try again.", 502)


class SarvamTranslator:
    def __init__(self, client, model: str = TRANSLATE_MODEL, telemetry: SarvamTelemetry | None = None) -> None:
        self._client = client
        self._model = model
        self._telemetry = telemetry

    def identify(self, text: str) -> str:
        sample = text[:IDENTIFY_CHARS]
        tel = get_telemetry(self._telemetry)
        t0 = time.monotonic()
        try:
            response = self._client.text.identify_language(
                input=sample,
                request_options={"max_retries": 0},
            )
        except Exception as exc:
            elapsed_ms = (time.monotonic() - t0) * 1000.0
            status = getattr(exc, "status_code", None)
            if tel is not None:
                tel.record(
                    endpoint="/text-lid",
                    model="text-lid",
                    status="error",
                    http_status=status,
                    error_type=safe_error_type(exc, status),
                    latency_ms=elapsed_ms,
                    input_chars=len(sample),
                )
            raise _service_error(exc, detection=True) from exc
        elapsed_ms = (time.monotonic() - t0) * 1000.0
        if tel is not None:
            tel.record(
                endpoint="/text-lid",
                model="text-lid",
                status="ok",
                http_status=200,
                latency_ms=elapsed_ms,
                input_chars=len(sample),
            )
        code = getattr(response, "language_code", None)
        return code if isinstance(code, str) else ""

    def __call__(self, text: str, source: str, target: str) -> str:
        tel = get_telemetry(self._telemetry)
        t0 = time.monotonic()
        try:
            response = self._client.text.translate(
                input=text,
                source_language_code=source,
                target_language_code=target,
                mode="formal",
                model=self._model,
                request_options={"max_retries": 0},
            )
        except Exception as exc:
            elapsed_ms = (time.monotonic() - t0) * 1000.0
            status = getattr(exc, "status_code", None)
            if tel is not None:
                tel.record(
                    endpoint="/translate",
                    model=self._model,
                    status="error",
                    http_status=status,
                    error_type=safe_error_type(exc, status),
                    latency_ms=elapsed_ms,
                    input_chars=len(text),
                )
            raise _service_error(exc) from exc
        elapsed_ms = (time.monotonic() - t0) * 1000.0
        translated = getattr(response, "translated_text", None)
        out_chars = len(translated.strip()) if isinstance(translated, str) else 0
        prompt_toks, cached_toks, completion_toks, total_toks = extract_token_usage(response)
        if tel is not None:
            tel.record(
                endpoint="/translate",
                model=self._model,
                status="ok",
                http_status=200,
                latency_ms=elapsed_ms,
                prompt_tokens=prompt_toks,
                cached_prompt_tokens=cached_toks,
                completion_tokens=completion_toks,
                total_tokens=total_toks,
                input_chars=len(text),
                output_chars=out_chars,
            )
        if not isinstance(translated, str) or not translated.strip():
            raise BookBankError("translation_failed", "The translation came back empty. Try again.", 502)
        return translated.strip()


class TranslateFlow:
    def __init__(self, translator, page_reader=None, model: str = TRANSLATE_MODEL) -> None:
        self._translator = translator
        self._page_reader = page_reader
        self._model = model

    def translate(
        self,
        text: str = "",
        file_data: bytes | None = None,
        target_language: str = "",
        source_language: str = "",
    ) -> dict:
        passage = (text or "").strip()
        has_file = file_data is not None
        if passage and has_file:
            raise BookBankError("one_input", "Paste a passage or upload one page, not both.", 400)
        if not passage and not has_file:
            raise BookBankError("empty_passage", "Paste a passage or upload a photo of one page.", 400)

        target = translation_language(target_language)
        if not target_language.strip():
            raise BookBankError("target_language_required", "Choose the language to translate into.", 400)
        if not target:
            raise BookBankError("unsupported_language", "The target language is not supported.", 400)
        requested_source = source_language.strip()
        detected = not requested_source or requested_source.lower() == "auto"
        source = "" if detected else translation_language(requested_source)
        if not detected and not source:
            raise BookBankError("unsupported_language", "The source language is not supported.", 400)

        kind = "pasted"
        if has_file:
            check_page_file(file_data)
            if self._page_reader is None:
                raise BookBankError("ocr_failed", "Document AI is not available.", 502)
            passage = self._page_reader(file_data, source).strip()
            kind = "image"
            if not passage:
                raise BookBankError("no_text", "No text was found on this page.", 422)
        if len(passage) > MAX_PASSAGE_CHARS:
            raise BookBankError(
                "passage_too_long",
                f"The passage is too long. Keep it to {MAX_PASSAGE_CHARS} characters or fewer.",
                400,
            )

        if detected:
            source = translation_language(self._translator.identify(passage))
            if not source:
                raise BookBankError(
                    "source_language_required",
                    "The source language could not be detected. Choose the source language and try again.",
                    422,
                )

        chunks = split_passage(passage)
        translated: list[str] = []
        for index, (chunk, separator) in enumerate(chunks):
            translated.append(self._translator(chunk, source, target))
            if index < len(chunks) - 1:
                translated.append(separator or " ")
        return {
            "passage": passage,
            "translation": "".join(translated),
            "source": kind,
            "source_language_code": source,
            "target_language_code": target,
            "source_language": TRANSLATE_LANGUAGES[source],
            "target_language": TRANSLATE_LANGUAGES[target],
            "source_detected": detected,
            "chunks": len(chunks),
            "model": self._model,
            "ocr_model": VISION_MODEL if kind == "image" else None,
        }
