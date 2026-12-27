"""परिस्थिति (paristhiti) HTTP routes: dictation and the situation answer.

Both routes check the access secret only when one is configured, the same
rule as the book-index routes.
"""

from __future__ import annotations

from fastapi import FastAPI, File, Form, Request, UploadFile
from pydantic import BaseModel

from app.bookbank.errors import BookBankError
from app.bookbank.routes import _require_access
from app.services.dictate import audio_content_type, check_clip
from app.services.language import clean_language
from app.services.situation import SituationFlow
from app.settings import Settings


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
        _require_access(request, settings)
        data = file.file.read()
        filename = file.filename or "clip.wav"
        check_clip(filename, data)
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

    @app.post("/api/flows/situation")
    def situation(request: Request, body: SituationRequest) -> dict:
        _require_access(request, settings)
        return flow.answer(body.text, clean_language(body.language))
