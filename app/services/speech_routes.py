"""Audio route for a completed अनुवाद translation."""

from __future__ import annotations

import json

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from app.bookbank.errors import BookBankError
from app.services.speech import VOICES, SarvamSpeech
from app.settings import Settings, TTS_MODEL
from app.judge import run_with_judge_reservation
from app.trial import get_trial_store, resolve_access

_MAX_JSON_BYTES = 400_000


def register_speech(app: FastAPI, settings: Settings, speech: SarvamSpeech) -> None:
    @app.get("/api/flows/translate/speech/voices")
    def voices(request: Request) -> dict:
        resolve_access(request, settings, allow_trial=False, allow_judge=True)
        return {
            "model": TTS_MODEL,
            "languages": {
                language: [{"id": voice, "name": name} for voice, name in choices]
                for language, choices in VOICES.items()
            },
        }

    @app.post("/api/flows/translate/speech")
    async def synthesize(request: Request) -> JSONResponse:
        role = resolve_access(request, settings, allow_trial=True, allow_judge=True)
        is_trial = role == "trial"
        content_type = request.headers.get("content-type", "").lower()
        if content_type and not content_type.startswith("application/json"):
            raise BookBankError("unsupported_media_type", "Send the translated text as JSON.", 415)
        max_bytes = 32_000 if is_trial else _MAX_JSON_BYTES
        raw = bytearray()
        async for part in request.stream():
            raw.extend(part)
            if len(raw) > max_bytes:
                raise BookBankError("passage_too_long", "The translation is too long for audio.", 400)
        try:
            body = json.loads(raw or b"{}")
        except (ValueError, UnicodeDecodeError) as exc:
            raise BookBankError("invalid_request", "The request body is not valid.", 422) from exc
        if not isinstance(body, dict):
            raise BookBankError("invalid_request", "The request body is not valid.", 422)
        fields = {}
        for name in ("text", "language_code", "speaker"):
            value = body.get(name)
            if value is None:
                value = ""
            if not isinstance(value, str):
                raise BookBankError("invalid_request", "The request body is not valid.", 422)
            try:
                value.encode("utf-8")
            except UnicodeEncodeError as exc:
                raise BookBankError("invalid_request", "The request body is not valid.", 422) from exc
            fields[name] = value

        if is_trial:
            store = get_trial_store(request)
            identities = store.identities_for(request)
            text_hash, lang = store.reserve_translation_speech(
                identities, fields["text"], fields["language_code"], fields["speaker"]
            )
            try:
                result = await run_in_threadpool(
                    speech.synthesize, fields["text"], fields["language_code"], ""
                )
            except Exception:
                store.refund_translation_speech(identities, text_hash, lang)
                raise
            return JSONResponse(result, headers={"Cache-Control": "no-store"})

        if role == "judge":
            result = await run_in_threadpool(
                run_with_judge_reservation,
                request,
                lambda: speech.synthesize(fields["text"], fields["language_code"], fields["speaker"]),
            )
            return JSONResponse(result, headers={"Cache-Control": "no-store"})

        result = await run_in_threadpool(
            speech.synthesize, fields["text"], fields["language_code"], fields["speaker"]
        )
        return JSONResponse(result, headers={"Cache-Control": "no-store"})
