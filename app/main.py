"""HTTP shell.

Phase 1 serves health and the page. Phase 2 adds the book-index routes.
Phase 3 adds dictation and the परिस्थिति answer. Phase 4 adds व्याख्या:
an explanation of a supplied passage or page, and a separate example action.
Phase 5 adds अनुवाद: a translation of a supplied passage or page.
"""

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse

from app.bookbank.embed import SarvamEmbedder
from app.bookbank.index import BookIndex
from app.bookbank.ocr import SarvamOcr
from app.bookbank.routes import register_bookbank, register_errors
from app.sarvam_client import build_client
from app.services.dictate import SarvamDictator
from app.services.example import ExampleFlow
from app.services.explain import ExplainFlow, ExplanationStore
from app.services.explain_routes import register_explain
from app.services.image_text import PageReader
from app.services.routes import register_situation
from app.services.speech import SarvamSpeech
from app.services.speech_routes import register_speech
from app.services.situation import SarvamGenerator, SituationFlow
from app.services.translate import SarvamTranslator, TranslateFlow
from app.services.translate_routes import register_translate
from app.settings import Settings, get_settings
from app.judge import JudgeStore, register_judge_routes
from app.telemetry import SarvamTelemetry, register_telemetry
from app.trial import TrialStore, register_trial_routes

STATIC_PAGE = Path(__file__).resolve().parent / "static" / "index.html"
BOOK_BACKGROUND = STATIC_PAGE.parent / "book-bg.webp"


def create_app(
    settings: Settings | None = None,
    embedder=None,
    ocr=None,
    fetcher=None,
    dictator=None,
    generator=None,
    page_reader=None,
    translator=None,
    speech=None,
) -> FastAPI:
    resolved = settings if settings is not None else get_settings()
    app = FastAPI(title="विद्यामित्र (vidyāmitra)")
    app.state.settings = resolved
    app.state.telemetry = SarvamTelemetry.from_settings(resolved)
    app.state.trial = TrialStore(resolved)
    app.state.judge = JudgeStore(resolved)
    app.state.sarvam = build_client(resolved)
    app.state.bookbank = BookIndex(
        resolved,
        embedder if embedder is not None else SarvamEmbedder(resolved, telemetry=app.state.telemetry),
        ocr if ocr is not None else SarvamOcr(app.state.sarvam, telemetry=app.state.telemetry),
        fetcher,
    )
    chat = (
        generator
        if generator is not None
        else SarvamGenerator(app.state.sarvam, resolved.chat_model, telemetry=app.state.telemetry)
    )
    app.state.explanations = ExplanationStore()
    reader = (
        page_reader
        if page_reader is not None
        else PageReader(app.state.sarvam, telemetry=app.state.telemetry)
    )
    app.state.explain = ExplainFlow(
        chat,
        app.state.explanations,
        reader,
        resolved.chat_model,
    )
    app.state.example = ExampleFlow(chat, app.state.explanations, resolved.chat_model)
    app.state.translate = TranslateFlow(
        translator
        if translator is not None
        else SarvamTranslator(app.state.sarvam, telemetry=app.state.telemetry),
        reader,
    )
    app.state.situation = SituationFlow(
        app.state.bookbank,
        chat,
    )
    register_errors(app)
    register_telemetry(app, resolved, app.state.telemetry)
    register_trial_routes(app, resolved, app.state.trial)
    register_judge_routes(app, resolved, app.state.judge)
    register_bookbank(app, app.state.bookbank, resolved)
    register_situation(
        app,
        resolved,
        dictator
        if dictator is not None
        else SarvamDictator(app.state.sarvam, telemetry=app.state.telemetry),
        app.state.situation,
    )
    register_explain(app, resolved, app.state.explain, app.state.example)
    register_translate(app, resolved, app.state.translate)
    app.state.speech = (
        speech
        if speech is not None
        else SarvamSpeech(resolved.api_subscription_key, telemetry=app.state.telemetry)
    )
    register_speech(app, resolved, app.state.speech)

    @app.get("/access-config")
    def access_config() -> dict[str, bool]:
        return {
            "required": bool(resolved.access_secret),
            "judge_enabled": app.state.judge.is_enabled(),
        }

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/ready")
    def ready() -> dict[str, bool]:
        return {"ready": True}

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC_PAGE)

    @app.get("/static/book-bg.webp")
    def book_background() -> FileResponse:
        # Public page asset: outside /api/*, so no access secret is needed
        # (public, trial, and judge visitors all load it).
        return FileResponse(
            BOOK_BACKGROUND,
            media_type="image/webp",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    return app
