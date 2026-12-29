"""परिस्थिति (paristhiti) HTTP routes: dictation and the situation answer.

Both routes check the access secret only when one is configured, the same
rule as the book-index routes. In trial mode, visitors get 1 situation answer
(and at most 1 dictation while their situation try is still unused).
"""

from __future__ import annotations

from fastapi import FastAPI, File, Form, Request, UploadFile
from pydantic import BaseModel

from app.bookbank.errors import BookBankError
from app.bookbank.trial_scope import current_scope
from app.bookbank.routes import trial_scope_for
from app.guardrails import (
    check_judge_upload_size,
    check_trial_upload_size,
    enforce_judge_text_guardrails,
    enforce_trial_text_guardrails,
)
from app.judge import judge_scope_for, run_with_judge_reservation
from app.services.dictate import audio_content_type, check_clip
from app.services.language import clean_language
from app.services.situation import SituationFlow
from app.settings import Settings
from app.trial import (
    get_trial_store,
    resolve_access,
    run_with_trial_reservation,
)


class SituationRequest(BaseModel):
    text: str
    language: str = ""


def register_situation(app: FastAPI, settings: Settings, dictator, flow: SituationFlow) -> None:
    @app.post("/api/dictate")
    def dictate(
        request: Request,
        file: UploadFile = File(...),
        language: str = Form(""),
    ) -> dict:
        role = resolve_access(request, settings, allow_trial=True, allow_judge=True)
        if role == "trial":
            data = file.file.read(settings.trial_max_audio_bytes + 1)
            check_trial_upload_size(data, settings, kind="audio")
        elif role == "judge":
            data = file.file.read(settings.judge_max_audio_bytes + 1)
            check_judge_upload_size(data, settings, kind="audio")
        else:
            data = file.file.read()
        filename = file.filename or "clip.wav"
        check_clip(filename, data)

        def _do_dictate() -> dict:
            result = dictator(filename, data, audio_content_type(filename, file.content_type), language)
            if not result.text and not result.transcript:
                raise BookBankError("no_speech", "No speech was heard in the recording.", 422)
            return {
                "text": result.text or result.transcript,
                "transcript": result.transcript,
                "language_code": result.language_code,
                "degraded": result.degraded,
                "model": result.model,
            }

        if role == "trial":
            return run_with_trial_reservation(request, "dictate", _do_dictate)
        if role == "judge":
            return run_with_judge_reservation(request, _do_dictate, kind="query")
        return _do_dictate()

    @app.post("/api/flows/situation")
    def situation(request: Request, body: SituationRequest) -> dict:
        role = resolve_access(request, settings, allow_trial=True, allow_judge=True)
        if role == "trial":
            enforce_trial_text_guardrails(body.text, settings, label="situation")
            token = current_scope.set(trial_scope_for(request))
            try:
                return run_with_trial_reservation(
                    request,
                    "situation",
                    lambda: flow.answer(
                        body.text,
                        clean_language(body.language),
                        max_tokens=settings.trial_max_output_tokens,
                    ),
                )
            finally:
                current_scope.reset(token)
        if role == "judge":
            enforce_judge_text_guardrails(body.text, settings, label="situation")
            token = current_scope.set(judge_scope_for(request))
            try:
                return run_with_judge_reservation(
                    request,
                    lambda: flow.answer(body.text, clean_language(body.language)),
                    kind="query",
                )
            finally:
                current_scope.reset(token)
        return flow.answer(body.text, clean_language(body.language))
