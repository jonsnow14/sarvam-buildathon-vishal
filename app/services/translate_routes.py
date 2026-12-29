"""अनुवाद (anuvāda) HTTP route.

POST /api/flows/translate takes JSON with a pasted passage in "text", or
multipart form data with one page in "file". Both send "target_language_code"
and an optional "source_language_code" (blank or "auto" detects it).
In trial mode, visitors get 1 translation (and 1 default-voice audio for that
exact translation).
"""

from __future__ import annotations

import json

from fastapi import FastAPI, Request
from starlette.concurrency import run_in_threadpool

from app.bookbank.errors import BookBankError
from app.guardrails import (
    check_judge_upload_size,
    check_trial_upload_size,
    enforce_judge_text_guardrails,
    enforce_trial_text_guardrails,
)
from app.judge import run_with_judge_reservation
from app.services.image_text import MAX_IMAGE_BYTES
from app.services.translate import TranslateFlow
from app.settings import Settings
from app.trial import (
    get_trial_store,
    resolve_access,
    run_with_trial_reservation,
)

_MAX_JSON_BYTES = 200_000
_MAX_MULTIPART_BYTES = MAX_IMAGE_BYTES + 100_000


def _text_field(value) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise BookBankError("invalid_request", "The request body is not valid.", 422)
    return value


async def _read_translate_input(
    request: Request,
    *,
    max_upload_bytes: int = MAX_IMAGE_BYTES,
    is_trial: bool = False,
) -> tuple[str, bytes | None, str, str]:
    content_type = request.headers.get("content-type", "").lower()
    if content_type.startswith("multipart/form-data"):
        max_multi = max_upload_bytes + 100_000
        length = request.headers.get("content-length", "")
        if length.isdigit() and int(length) > max_multi:
            if is_trial:
                raise BookBankError(
                    "trial_file_too_large",
                    "Trial mode limits uploads to 2 MB. Use a smaller file or enter the access secret.",
                    413,
                )
            raise BookBankError("file_too_large", "The page file is larger than 20 MB.", 400)
        try:
            form = await request.form()
        except Exception as exc:
            raise BookBankError("invalid_request", "The request body is not valid.", 422) from exc
        try:
            for name in ("text", "file", "target_language_code", "source_language_code"):
                if len(form.getlist(name)) > 1:
                    raise BookBankError("invalid_request", "Send one page and one value for each field.", 422)
            for name, value in form.multi_items():
                if name != "file" and hasattr(value, "read"):
                    raise BookBankError("invalid_request", "Send one page in the file field.", 422)
            text = _text_field(form.get("text"))
            target = _text_field(form.get("target_language_code"))
            source = _text_field(form.get("source_language_code"))
            upload = form.get("file")
            data = None
            if upload is not None and hasattr(upload, "read"):
                data = await upload.read(max_upload_bytes + 1)
                if not data and not (getattr(upload, "filename", "") or ""):
                    data = None
            elif upload is not None and str(upload).strip():
                raise BookBankError("invalid_request", "Send the page as a file.", 422)
            return text, data, target, source
        finally:
            await form.close()
    if content_type.startswith("application/json") or not content_type:
        max_json = 32_000 if is_trial else _MAX_JSON_BYTES
        raw = await request.body()
        if len(raw) > max_json:
            if is_trial:
                raise BookBankError(
                    "trial_input_too_long",
                    "Trial mode limits request size. Shorten your passage or enter the access secret.",
                    413,
                )
            raise BookBankError("passage_too_long", "The passage is too long.", 400)
        try:
            body = json.loads(raw or b"{}")
        except (ValueError, UnicodeDecodeError) as exc:
            raise BookBankError("invalid_request", "The request body is not valid.", 422) from exc
        if not isinstance(body, dict):
            raise BookBankError("invalid_request", "The request body is not valid.", 422)
        if body.get("file") is not None:
            raise BookBankError("invalid_request", "Send the page as multipart form data.", 422)
        return (
            _text_field(body.get("text")),
            None,
            _text_field(body.get("target_language_code")),
            _text_field(body.get("source_language_code")),
        )
    raise BookBankError(
        "unsupported_media_type",
        "Send JSON with a pasted passage, or multipart form data with one page file.",
        415,
    )


def register_translate(app: FastAPI, settings: Settings, flow: TranslateFlow) -> None:
    @app.post("/api/flows/translate")
    async def translate(request: Request) -> dict:
        role = resolve_access(request, settings, allow_trial=True, allow_judge=True)
        is_trial = role == "trial"
        max_upload = (
            settings.trial_max_upload_bytes
            if is_trial
            else (settings.judge_max_upload_bytes if role == "judge" else MAX_IMAGE_BYTES)
        )
        text, data, target, source = await _read_translate_input(
            request,
            max_upload_bytes=max_upload,
            is_trial=is_trial,
        )
        if is_trial:
            check_trial_upload_size(data, settings, kind="file")
            if text.strip():
                enforce_trial_text_guardrails(text, settings, label="passage")

            def _do_translate() -> dict:
                result = flow.translate(text, data, target, source)
                store = get_trial_store(request)
                identities = store.identities_for(request)
                if result.get("translation") and result.get("target_language_code"):
                    store.grant_translation_speech(
                        identities,
                        result["translation"],
                        result["target_language_code"],
                    )
                return result

            return await run_in_threadpool(
                run_with_trial_reservation,
                request,
                "translate",
                _do_translate,
            )
        if role == "judge":
            check_judge_upload_size(data, settings, kind="file")
            if text.strip():
                enforce_judge_text_guardrails(text, settings, label="passage")
            return await run_in_threadpool(
                run_with_judge_reservation,
                request,
                lambda: flow.translate(text, data, target, source),
            )
        return await run_in_threadpool(flow.translate, text, data, target, source)
