"""Sarvam Dictate clip transcription for परिस्थिति (paristhiti).

`POST /v2/dictate` through `client.dictate.transcribe`, pinned to
`dictate-v1-2026-11-05`. The clip is at most 30 seconds and 10,000,000 bytes.
The finished `text` is what the page puts in the editable transcript.
`degraded` stays on the response so the page can say when the finishing
step did not run.
"""

from __future__ import annotations

import io
import struct
import time
from dataclasses import dataclass

from app.bookbank.errors import BookBankError
from app.services.language import clean_language
from app.telemetry import SarvamTelemetry, extract_dictate_seconds, get_telemetry, safe_error_type

DICTATE_MODEL = "dictate-v1-2026-11-05"
MAX_CLIP_SECONDS = 30.0
MAX_CLIP_BYTES = 10_000_000

_AUDIO_TYPES = {
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".mp4": "audio/mp4",
    ".ogg": "audio/ogg",
    ".opus": "audio/ogg",
    ".webm": "audio/webm",
    ".flac": "audio/flac",
    ".aac": "audio/aac",
}


@dataclass(frozen=True)
class Dictation:
    text: str
    transcript: str
    language_code: str
    degraded: str | None
    model: str


def wav_duration_seconds(data: bytes) -> float | None:
    """Duration of a PCM or extensible WAV file, or None when it is not WAV."""
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        return None
    offset = 12
    byte_rate = None
    data_size = None
    while offset + 8 <= len(data):
        chunk_id = data[offset : offset + 4]
        (size,) = struct.unpack_from("<I", data, offset + 4)
        body = offset + 8
        if chunk_id == b"fmt " and size >= 16 and body + 16 <= len(data):
            (byte_rate,) = struct.unpack_from("<I", data, body + 8)
        elif chunk_id == b"data":
            data_size = min(size, len(data) - body)
            break
        offset = body + size + (size & 1)
    if not byte_rate or data_size is None:
        return None
    return data_size / byte_rate


def check_clip(filename: str, data: bytes) -> None:
    if not data:
        raise BookBankError("empty_audio", "The recording is empty.", 400)
    if len(data) > MAX_CLIP_BYTES:
        raise BookBankError("audio_too_large", "The recording is larger than 10 MB.", 400)
    seconds = wav_duration_seconds(data)
    if seconds is not None and seconds > MAX_CLIP_SECONDS + 0.05:
        raise BookBankError(
            "audio_too_long",
            f"The recording is {seconds:.1f} seconds. Dictate accepts at most 30 seconds.",
            400,
        )


def audio_content_type(filename: str, content_type: str | None) -> str:
    if content_type and content_type.startswith("audio/"):
        return content_type
    suffix = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    return _AUDIO_TYPES.get(suffix, "application/octet-stream")


class SarvamDictator:
    def __init__(self, client, telemetry: SarvamTelemetry | None = None) -> None:
        self._client = client
        self._telemetry = telemetry

    def __call__(self, filename: str, data: bytes, content_type: str, language: str = "") -> Dictation:
        kwargs = {
            "file": (filename or "clip.wav", io.BytesIO(data), content_type),
            "model": DICTATE_MODEL,
            "language_code": clean_language(language) or "auto",
        }
        tel = get_telemetry(self._telemetry)
        wav_sec = wav_duration_seconds(data)
        t0 = time.monotonic()
        try:
            response = self._client.dictate.with_raw_response.transcribe(
                **kwargs,
                request_options={"max_retries": 0},
            ).data
        except Exception as exc:  # SDK status errors and transport errors
            elapsed_ms = (time.monotonic() - t0) * 1000.0
            status = getattr(exc, "status_code", None)
            if tel is not None:
                tel.record(
                    endpoint="/v2/dictate",
                    model=DICTATE_MODEL,
                    status="error",
                    http_status=status,
                    error_type=safe_error_type(exc, status),
                    latency_ms=elapsed_ms,
                    audio_seconds=wav_sec,
                    not_billed=True,
                )
            raise _dictate_error(exc) from exc
        elapsed_ms = (time.monotonic() - t0) * 1000.0
        degraded = getattr(response, "degraded", None)
        text_out = (getattr(response, "text", "") or "").strip()
        if tel is not None:
            billed_sec = extract_dictate_seconds(response, fallback_seconds=wav_sec)
            tel.record(
                endpoint="/v2/dictate",
                model=DICTATE_MODEL,
                status="ok",
                http_status=200,
                latency_ms=elapsed_ms,
                audio_seconds=billed_sec,
                output_chars=len(text_out),
                not_billed=bool(degraded),
            )
        return Dictation(
            text=text_out,
            transcript=(getattr(response, "transcript", "") or "").strip(),
            language_code=clean_language(getattr(response, "language_code", None)),
            degraded=str(degraded) if degraded else None,
            model=str(getattr(response, "model", "") or DICTATE_MODEL),
        )


def _dictate_error(exc: Exception) -> BookBankError:
    status = getattr(exc, "status_code", None)
    if status == 400:
        return BookBankError(
            "dictate_rejected",
            "Dictate could not read this recording. Record again, up to 30 seconds.",
            400,
        )
    if status == 429:
        return BookBankError("dictate_busy", "Dictate is rate limited. Try again shortly.", 503)
    return BookBankError("dictate_failed", "Dictate could not transcribe the recording.", 502)
