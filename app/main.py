"""HTTP shell.

Phase 1 serves health and the page. Phase 2 adds the Book Bank index routes.
Situation, Explain, and Translate stay disabled on the page.
"""

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse

from app.bookbank.embed import SarvamEmbedder
from app.bookbank.index import BookIndex
from app.bookbank.ocr import SarvamOcr
from app.bookbank.routes import register_bookbank, register_errors
from app.sarvam_client import build_client
from app.settings import Settings, get_settings

STATIC_PAGE = Path(__file__).resolve().parent / "static" / "index.html"


def create_app(settings: Settings | None = None, embedder=None, ocr=None, fetcher=None) -> FastAPI:
    resolved = settings if settings is not None else get_settings()
    app = FastAPI(title="Book Bank")
    app.state.settings = resolved
    app.state.sarvam = build_client(resolved)
    app.state.bookbank = BookIndex(
        resolved,
        embedder if embedder is not None else SarvamEmbedder(resolved),
        ocr if ocr is not None else SarvamOcr(app.state.sarvam),
        fetcher,
    )
    register_errors(app)
    register_bookbank(app, app.state.bookbank, resolved)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC_PAGE)

    return app
