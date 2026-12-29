"""Read an अनुवाद translation aloud with Sarvam's beta Bulbul v4 Pro model.

The installed sarvamai 0.1.52 does not list bulbul:v4-pro, so this service
calls the documented REST endpoint directly and keeps existing dependencies.
"""

from __future__ import annotations

import base64
import binascii
import io
import logging
import math
import struct
import time
import wave

import httpx

from app.bookbank.errors import BookBankError
from app.services.language import TRANSLATE_LANGUAGES, translation_language
from app.services.translate import split_passage
from app.services.dictate import wav_duration_seconds
from app.settings import TTS_MODEL
from app.telemetry import SarvamTelemetry, get_telemetry, safe_error_type

logger = logging.getLogger(__name__)

TTS_URL = "https://api.sarvam.ai/text-to-speech"
TTS_CHUNK_CHARS = 500
# A translation can be longer than the 8,000-character source passage.
MAX_SPEECH_CHARS = 32000
SAMPLE_RATE = 22050

# The first voice is the default. Every request names a speaker explicitly:
# Pro otherwise uses an English voice whatever the language.
VOICES: dict[str, list[tuple[str, str]]] = {
    "en-IN": [
        ("payal_en_edtech", "Payal — teaching"),
        ("shabana_en_edtech", "Shabana — teaching"),
        ("kalpit_en_edtech", "Kalpit — teaching"),
        ("aparna_en_companion", "Aparna — friendly"),
    ],
    "hi-IN": [
        ("shruti_hi_edtech", "Shruti — teaching"),
        ("ishita_hi_edtech", "Ishita — teaching"),
        ("ritu_hi_edtech", "Ritu — teaching"),
        ("roopa_hi_narration", "Roopa — narration"),
        ("anand_hi_documentary", "Anand — documentary"),
    ],
    "bn-IN": [
        ("roopa_bn_conversational", "Roopa — conversational"),
        ("arnab_bn_conversation", "Arnab — conversational"),
    ],
    "gu-IN": [
        ("pooja_gu_conversational", "Pooja — conversational"),
        ("bhavik_gu_conversation", "Bhavik — conversational"),
    ],
    "kn-IN": [
        ("suchitra_kn_narration", "Suchitra — narration"),
        ("payal_en_edtech", "Payal — alternative"),
    ],
    "ml-IN": [
        ("payal_en_edtech", "Payal — teaching"),
        ("kalpit_en_edtech", "Kalpit — teaching"),
    ],
    "mr-IN": [
        ("mrunal_mr_narration", "Mrunal — narration"),
        ("mukul_mr_stories", "Mukul — stories"),
    ],
    "od-IN": [
        ("payal_en_edtech", "Payal — teaching"),
        ("kalpit_en_edtech", "Kalpit — teaching"),
    ],
    "pa-IN": [
        ("harpreet_pa_narration", "Harpreet — narration"),
        ("payal_en_edtech", "Payal — alternative"),
    ],
    "ta-IN": [
        ("gokul_ta_narration", "Gokul — narration"),
        ("payal_en_edtech", "Payal — alternative"),
    ],
    "te-IN": [
        ("kavitha_te_narration", "Kavitha — narration"),
        ("tarun_te_narration", "Tarun — narration"),
    ],
}


def _speakable(text: str) -> bool:
    return any(char.isalnum() for char in text)


def _invalid_audio() -> BookBankError:
    return BookBankError("speech_failed", "The audio service returned invalid audio. Try again.", 502)


def join_wav(clips: list[bytes]) -> tuple[bytes, float]:
    """Join PCM WAV clips in order into one playable WAV file."""
    if not clips:
        raise _invalid_audio()
    output = io.BytesIO()
    params = None
    total_frames = 0
    try:
        with wave.open(output, "wb") as joined:
            for clip in clips:
                with wave.open(io.BytesIO(clip), "rb") as part:
                    current = (part.getnchannels(), part.getsampwidth(), part.getframerate())
                    frames = part.getnframes()
                    data = part.readframes(frames)
                    if not data or len(data) != frames * current[0] * current[1]:
                        raise _invalid_audio()
                    if params is None:
                        params = current
                        joined.setnchannels(current[0])
                        joined.setsampwidth(current[1])
                        joined.setframerate(current[2])
                    elif current != params:
                        raise _invalid_audio()
                    joined.writeframes(data)
                    total_frames += frames
    except (wave.Error, EOFError, RuntimeError, struct.error) as exc:
        raise _invalid_audio() from exc
    assert params is not None
    return output.getvalue(), total_frames / params[2]


def _retry_delay(response: httpx.Response) -> float | None:
    value = response.headers.get("retry-after")
    if value is None:
        return 1.0
    try:
        delay = float(value)
    except ValueError:
        return None
    if not math.isfinite(delay) or delay > 5:
        return None
    return max(0.0, delay)


def _upstream_error(status: int) -> BookBankError:
    if status == 429 or status == 503:
        return BookBankError("speech_busy", "The audio service is busy. Try again shortly.", 503)
    if status == 504:
        return BookBankError("speech_timeout", "The audio service took too long. Try again.", 504)
    if status == 422:
        return BookBankError(
            "speech_not_enabled",
            "Sarvam Bulbul v4 Pro audio is not enabled for this Sarvam account.",
            503,
        )
    if status in (401, 403):
        return BookBankError(
            "speech_access_denied",
            "The audio service did not accept the server's Sarvam credentials.",
            502,
        )
    return BookBankError("speech_failed", "The audio service could not read this translation. Try again.", 502)


class SarvamSpeech:
    def __init__(
        self,
        api_key: str,
        transport: httpx.BaseTransport | None = None,
        telemetry: SarvamTelemetry | None = None,
    ) -> None:
        self._api_key = api_key
        self._transport = transport
        self._telemetry = telemetry

    def _request(self, client: httpx.Client, text: str, language: str, speaker: str) -> list[bytes]:
        body = {
            "text": text,
            "language_code": language,
            "model": TTS_MODEL,
            "speaker": speaker,
            "output_audio_codec": "wav",
            "speech_sample_rate": SAMPLE_RATE,
        }
        tel = get_telemetry(self._telemetry)
        elapsed_ms = 0.0
        for attempt in range(2):
            t0 = time.monotonic()
            try:
                response = client.post(
                    TTS_URL,
                    headers={"api-subscription-key": self._api_key},
                    json=body,
                )
            except httpx.TimeoutException as exc:
                elapsed_ms = (time.monotonic() - t0) * 1000.0
                if tel is not None:
                    tel.record(
                        endpoint="/text-to-speech",
                        model=TTS_MODEL,
                        status="error",
                        error_type=safe_error_type(exc),
                        latency_ms=elapsed_ms,
                        input_chars=len(text),
                    )
                raise BookBankError("speech_timeout", "The audio service took too long. Try again.", 504) from exc
            except httpx.HTTPError as exc:
                elapsed_ms = (time.monotonic() - t0) * 1000.0
                if tel is not None:
                    tel.record(
                        endpoint="/text-to-speech",
                        model=TTS_MODEL,
                        status="error",
                        error_type=safe_error_type(exc),
                        latency_ms=elapsed_ms,
                        input_chars=len(text),
                    )
                raise BookBankError(
                    "speech_failed", "The audio service could not read this translation. Try again.", 502
                ) from exc
            elapsed_ms = (time.monotonic() - t0) * 1000.0
            if response.status_code in (429, 503) and attempt == 0:
                if tel is not None:
                    tel.record(
                        endpoint="/text-to-speech",
                        model=TTS_MODEL,
                        status="error",
                        http_status=response.status_code,
                        error_type=f"http_{response.status_code}",
                        latency_ms=elapsed_ms,
                        input_chars=len(text),
                    )
                delay = _retry_delay(response)
                if delay is not None:
                    time.sleep(delay)
                    continue
            if response.status_code != 200:
                if tel is not None:
                    tel.record(
                        endpoint="/text-to-speech",
                        model=TTS_MODEL,
                        status="error",
                        http_status=response.status_code,
                        error_type=f"http_{response.status_code}",
                        latency_ms=elapsed_ms,
                        input_chars=len(text),
                    )
                logger.warning("Sarvam TTS returned HTTP %s", response.status_code)
                raise _upstream_error(response.status_code)
            break
        try:
            payload = response.json()
            audios = payload["audios"]
            if not isinstance(audios, list) or not audios:
                raise _invalid_audio()
            clips = []
            for audio in audios:
                if not isinstance(audio, str) or not audio:
                    raise _invalid_audio()
                clips.append(base64.b64decode(audio, validate=True))
        except (ValueError, KeyError, TypeError, binascii.Error) as exc:
            if tel is not None:
                tel.record(
                    endpoint="/text-to-speech",
                    model=TTS_MODEL,
                    status="error",
                    http_status=200,
                    error_type="invalid_audio",
                    latency_ms=elapsed_ms,
                    input_chars=len(text),
                )
            raise _invalid_audio() from exc
        if tel is not None:
            durations = [d for d in (wav_duration_seconds(clip) for clip in clips) if d is not None]
            audio_sec = round(sum(durations), 3) if durations else None
            tel.record(
                endpoint="/text-to-speech",
                model=TTS_MODEL,
                status="ok",
                http_status=200,
                latency_ms=elapsed_ms,
                input_chars=len(text),
                audio_seconds=audio_sec,
            )
        warnings = payload.get("warnings")
        if warnings:
            logger.warning(
                "Sarvam TTS returned %s warning(s), request_id=%s",
                len(warnings) if isinstance(warnings, list) else 1,
                payload.get("request_id"),
            )
        return clips

    def synthesize(self, text: str, language_code: str, speaker: str = "") -> dict:
        text = text.strip()
        if not text:
            raise BookBankError("empty_passage", "There is no translated text to read aloud.", 400)
        if len(text) > MAX_SPEECH_CHARS:
            raise BookBankError(
                "passage_too_long",
                f"The translation is too long for audio. Keep it to {MAX_SPEECH_CHARS} characters or fewer.",
                400,
            )
        language = translation_language(language_code)
        if not language_code.strip():
            raise BookBankError("target_language_required", "Choose the language for the audio.", 400)
        if not language:
            raise BookBankError("unsupported_language", "The target language is not supported.", 400)
        if language not in VOICES:
            return {
                "available": False,
                "language_code": language,
                "model": TTS_MODEL,
                "message": (
                    f"Audio is not available for {TRANSLATE_LANGUAGES[language]} yet. "
                    "You can still read and copy the translation."
                ),
            }
        voices = [voice for voice, _ in VOICES[language]]
        selected = speaker.strip() or voices[0]
        if selected not in voices:
            raise BookBankError(
                "unsupported_speaker",
                f"Choose one of the available voices for {TRANSLATE_LANGUAGES[language]}.",
                400,
            )
        chunks = [chunk for chunk, _ in split_passage(text, TTS_CHUNK_CHARS) if _speakable(chunk)]
        if not chunks:
            raise BookBankError("empty_passage", "There are no words or numbers to read aloud.", 400)

        clips: list[bytes] = []
        with httpx.Client(timeout=90, transport=self._transport) as client:
            for chunk in chunks:
                clips.extend(self._request(client, chunk, language, selected))
        audio, duration = join_wav(clips)
        return {
            "available": True,
            "audio": base64.b64encode(audio).decode("ascii"),
            "mime_type": "audio/wav",
            "language_code": language,
            "model": TTS_MODEL,
            "speaker": selected,
            "chunks": len(chunks),
            "duration_seconds": round(duration, 3),
        }
