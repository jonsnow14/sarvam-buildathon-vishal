"""Book-index HTTP routes for विद्यामित्र (vidyāmitra).

Health stays open. These routes check the access secret only when one is
configured. Phase 2 leaves it empty on loopback so the page can upload
without embedding the secret in the HTML. Phase 5 sets the secret on the host.
"""

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.bookbank.errors import BookBankError
from app.bookbank.index import BookIndex
from app.settings import Settings


class RetrieveRequest(BaseModel):
    query: str


class LinkRequest(BaseModel):
    url: str
    title: str = ""
    language: str = ""


def register_bookbank(app: FastAPI, index: BookIndex, settings: Settings) -> None:
    @app.get("/api/bookbank/books")
    def list_books(request: Request) -> dict:
        _require_access(request, settings)
        return {"books": index.list_books()}

    @app.post("/api/bookbank/books")
    def upload_book(
        request: Request,
        file: UploadFile = File(...),
        title: str = Form(""),
        language: str = Form(""),
    ) -> dict:
        _require_access(request, settings)
        filename = file.filename or "book"
        data = file.file.read()
        return index.ingest(filename, data, title=title, language=language)

    @app.post("/api/bookbank/links")
    def index_link(request: Request, body: LinkRequest) -> dict:
        _require_access(request, settings)
        return index.ingest_link(body.url, title=body.title, language=body.language)

    @app.delete("/api/bookbank/books/{book_id}")
    def delete_book(book_id: str, request: Request) -> dict:
        _require_access(request, settings)
        index.delete(book_id)
        return {"deleted": book_id}

    @app.post("/api/bookbank/retrieve")
    def retrieve(request: Request, body: RetrieveRequest) -> dict:
        _require_access(request, settings)
        return {"spans": index.retrieve(body.query)}


def register_errors(app: FastAPI) -> None:
    @app.exception_handler(BookBankError)
    def handle_bookbank_error(_request: Request, exc: BookBankError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status,
            content={"error": {"code": exc.code, "message": exc.message}},
        )

    @app.exception_handler(RequestValidationError)
    def handle_validation(_request: Request, _exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={"error": {"code": "invalid_request", "message": "The request body is not valid."}},
        )


def _require_access(request: Request, settings: Settings) -> None:
    secret = settings.access_secret
    if not secret:
        return
    if request.headers.get("x-access-secret", "") != secret:
        raise BookBankError("unauthorized", "Access secret is required.", 401)
