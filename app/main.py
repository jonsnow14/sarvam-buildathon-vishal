"""HTTP shell.

Phase 1 serves health and the page. Phase 2 adds the book-index routes.
Phase 3 adds dictation and the परिस्थिति answer. Phase 4 adds व्याख्या:
an explanation of a supplied passage or page, and a separate example action.
अनुवाद stays disabled on the page.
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
from app.services.situation import SarvamGenerator, SituationFlow
from app.settings import Settings, get_settings

STATIC_PAGE = Path(__file__).resolve().parent / "static" / "index.html"


def create_app(
    settings: Settings | None = None,
    embedder=None,
    ocr=None,
    fetcher=None,
    dictator=None,
    generator=None,
    page_reader=None,
) -> FastAPI:
    resolved = settings if settings is not None else get_settings()
    app = FastAPI(title="विद्यामित्र (vidyāmitra)")
    app.state.settings = resolved
    app.state.sarvam = build_client(resolved)
    app.state.bookbank = BookIndex(
        resolved,
        embedder if embedder is not None else SarvamEmbedder(resolved),
        ocr if ocr is not None else SarvamOcr(app.state.sarvam),
        fetcher,
    )
    chat = generator if generator is not None else SarvamGenerator(app.state.sarvam, resolved.chat_model)
    app.state.explanations = ExplanationStore()
    app.state.explain = ExplainFlow(
        chat,
        app.state.explanations,
        page_reader if page_reader is not None else PageReader(app.state.sarvam),
        resolved.chat_model,
    )
    app.state.example = ExampleFlow(chat, app.state.explanations, resolved.chat_model)
    app.state.situation = SituationFlow(
        app.state.bookbank,
        chat,
    )
    register_errors(app)
    register_bookbank(app, app.state.bookbank, resolved)
    register_situation(
        app,
        resolved,
        dictator if dictator is not None else SarvamDictator(app.state.sarvam),
        app.state.situation,
    )
    register_explain(app, resolved, app.state.explain, app.state.example)

    @app.get("/access-config")
    def access_config() -> dict[str, bool]:
        return {"required": bool(resolved.access_secret)}

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC_PAGE)

    return app
