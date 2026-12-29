"""व्याख्या (vyākhyā) HTTP routes: the explanation and the example action.

POST /api/flows/explain takes JSON {"text": ..., "language": ...} for a pasted
passage, or multipart form data with one page file (and an optional language).
It has no example field. POST /api/flows/explain/{id}/example is the separate
action that creates a real-life example for a stored explanation.

In trial mode, visitors get 1 explanation (text <= 1,500 chars or upload <= 2 MB)
and each real-life example (/example) counts as one व्याख्या query.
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
from app.services.example import ExampleFlow
from app.services.explain import ExplainFlow
from app.services.image_text import MAX_IMAGE_BYTES
from app.services.language import clean_language
from app.settings import Settings
from app.trial import resolve_access, run_with_trial_reservation

_MAX_JSON_BYTES = 200_000
_MAX_MULTIPART_BYTES = MAX_IMAGE_BYTES + 100_000


def _text_field(value) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise BookBankError("invalid_request", "The request body is not valid.", 422)
    return value


async def _read_explain_input(
    request: Request,
    *,
    max_upload_bytes: int = MAX_IMAGE_BYTES,
    is_trial: bool = False,
) -> tuple[str, bytes | None, str]:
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
            text = _text_field(form.get("text"))
            language = _text_field(form.get("language"))
            upload = form.get("file")
            data = None
            if upload is not None and hasattr(upload, "read"):
                data = await upload.read(max_upload_bytes + 1)
                if not data and not (getattr(upload, "filename", "") or ""):
                    data = None  # an empty file field means no file was chosen
            elif upload is not None and str(upload).strip():
                raise BookBankError("invalid_request", "Send the page as a file.", 422)
            return text, data, language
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
        except ValueError as exc:
            raise BookBankError("invalid_request", "The request body is not valid.", 422) from exc
        if not isinstance(body, dict):
            raise BookBankError("invalid_request", "The request body is not valid.", 422)
        return _text_field(body.get("text")), None, _text_field(body.get("language"))
    raise BookBankError(
        "unsupported_media_type",
        "Send JSON with a pasted passage, or multipart form data with one page file.",
        415,
    )


def register_explain(app: FastAPI, settings: Settings, explain_flow: ExplainFlow, example_flow: ExampleFlow) -> None:
    @app.post("/api/flows/explain")
    async def explain(request: Request) -> dict:
        role = resolve_access(request, settings, allow_trial=True, allow_judge=True)
        is_trial = role == "trial"
        max_upload = (
            settings.trial_max_upload_bytes
            if is_trial
            else (settings.judge_max_upload_bytes if role == "judge" else MAX_IMAGE_BYTES)
        )
        text, data, language = await _read_explain_input(
            request,
            max_upload_bytes=max_upload,
            is_trial=is_trial,
        )
        if is_trial:
            check_trial_upload_size(data, settings, kind="file")
            if text.strip():
                enforce_trial_text_guardrails(text, settings, label="passage")
            return await run_in_threadpool(
                run_with_trial_reservation,
                request,
                "explain",
                lambda: explain_flow.explain(
                    text,
                    data,
                    clean_language(language),
                    max_tokens=settings.trial_max_output_tokens,
                    trial_settings=settings,
                ),
            )
        if role == "judge":
            check_judge_upload_size(data, settings, kind="file")
            if text.strip():
                enforce_judge_text_guardrails(text, settings, label="passage")
            return await run_in_threadpool(
                run_with_judge_reservation,
                request,
                lambda: explain_flow.explain(text, data, clean_language(language)),
            )
        return await run_in_threadpool(explain_flow.explain, text, data, clean_language(language))

    @app.post("/api/flows/explain/{explanation_id}/example")
    def example(explanation_id: str, request: Request) -> dict:
        role = resolve_access(request, settings, allow_trial=True, allow_judge=True)
        if role == "trial":
            # A real-life example is one counted व्याख्या query.
            return run_with_trial_reservation(request, "explain", lambda: example_flow.example(explanation_id))
        if role == "judge":
            return run_with_judge_reservation(request, lambda: example_flow.example(explanation_id), kind="query")
        return example_flow.example(explanation_id)
