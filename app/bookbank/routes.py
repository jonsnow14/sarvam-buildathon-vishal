"""Book-index HTTP routes for विद्यामित्र (vidyāmitra).

Health stays open. These routes check the access secret only when one is
configured. Phase 2 leaves it empty on loopback so the page can upload
without embedding the secret in the HTML. Phase 5 sets the secret on the host.
In trial mode, visitors can list and search the shared books plus their own
trial books (5 searches), add 1 PDF (max 1,500 chunks, 20 MB) and 1 public
link, and delete only their own trial books.
"""

import logging
from pathlib import Path

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.bookbank.errors import BookBankError
from app.bookbank.index import BookIndex
from app.bookbank.trial_scope import OWNER_SCOPE, BookScope, current_scope
from app.guardrails import enforce_judge_text_guardrails, enforce_trial_text_guardrails
from app.judge import judge_scope_for, run_with_judge_reservation
from app.settings import Settings
from app.trial import (
    get_trial_store,
    require_access_or_trial,
    resolve_access,
    run_with_trial_reservation,
)
from pydantic import BaseModel

logger = logging.getLogger(__name__)


class RetrieveRequest(BaseModel):
    query: str


class LinkRequest(BaseModel):
    url: str
    title: str = ""
    language: str = ""


def trial_scope_for(request: Request) -> BookScope:
    ids = get_trial_store(request).identities_for(request)
    return BookScope(is_trial=True, cookie_hash=ids.cookie_hash, fp_hash=ids.fp_hash, ip_hash=ids.ip_hash)


def register_bookbank(app: FastAPI, index: BookIndex, settings: Settings) -> None:
    def purge() -> None:
        index.purge_expired_trial_books(settings.trial_book_ttl_hours)

    @app.get("/api/bookbank/books")
    def list_books(request: Request) -> dict:
        role = resolve_access(request, settings, allow_trial=True, allow_judge=True)
        purge()
        if role == "trial":
            store = get_trial_store(request)
            store.check_ip_burst(store.identities_for(request).ip_hash)
            return {"books": index.list_books(trial_scope_for(request))}
        if role == "judge":
            index.purge_expired_trial_books(settings.judge_book_ttl_hours)
            return {"books": index.list_books(judge_scope_for(request))}
        return {"books": index.list_books(OWNER_SCOPE)}

    @app.post("/api/bookbank/books")
    def upload_book(
        request: Request,
        file: UploadFile = File(...),
        title: str = Form(""),
        language: str = Form(""),
    ) -> dict:
        role = resolve_access(request, settings, allow_trial=True, allow_judge=True)
        filename = file.filename or "book"
        if role == "owner":
            data = file.file.read()
            return index.ingest(filename, data, title=title, language=language)
        if role == "judge":
            limit = settings.judge_book_max_bytes
            data = file.file.read(limit + 1)
            if len(data) > limit:
                raise BookBankError(
                    "judge_file_too_large",
                    f"Judge mode limits a book upload to {limit // (1024 * 1024)} MB. Use a smaller file.",
                    413,
                )
            if Path(filename).suffix.lower() == ".pdf" and not data.startswith(b"%PDF"):
                raise BookBankError("invalid_pdf", "The file is not a PDF.", 400)
            index.purge_expired_trial_books(settings.judge_book_ttl_hours)
            scope = judge_scope_for(request)
            return run_with_judge_reservation(
                request,
                lambda: index.ingest(
                    filename,
                    data,
                    title=title,
                    language=language,
                    trial_owner=scope,
                    max_chunks=settings.judge_book_max_chunks,
                ),
                kind="ingest",
            )
        store = get_trial_store(request)
        identities = store.identities_for(request)
        store.check_ip_burst(identities.ip_hash)
        if Path(filename).suffix.lower() != ".pdf":
            raise BookBankError(
                "trial_pdf_only",
                "Trial mode accepts one PDF book. Text files and other formats need the access secret.",
                400,
            )
        limit = settings.trial_book_max_bytes
        data = file.file.read(limit + 1)
        if len(data) > limit:
            raise BookBankError(
                "trial_file_too_large",
                f"Trial mode limits a PDF book to {limit // (1024 * 1024)} MB. Use a smaller PDF.",
                413,
            )
        if not data.startswith(b"%PDF"):
            raise BookBankError("invalid_pdf", "The file is not a PDF.", 400)
        purge()
        scope = trial_scope_for(request)
        return run_with_trial_reservation(
            request,
            "book_pdf",
            lambda: index.ingest(
                filename,
                data,
                title=title,
                language=language,
                trial_owner=scope,
                max_chunks=settings.trial_book_max_chunks,
            ),
            check_burst=False,
        )

    @app.post("/api/bookbank/links")
    def index_link(request: Request, body: LinkRequest) -> dict:
        role = resolve_access(request, settings, allow_trial=True, allow_judge=True)
        if role == "owner":
            return index.ingest_link(body.url, title=body.title, language=body.language)
        if role == "judge":
            index.purge_expired_trial_books(settings.judge_book_ttl_hours)
            scope = judge_scope_for(request)
            return run_with_judge_reservation(
                request,
                lambda: index.ingest_link(
                    body.url,
                    title=body.title,
                    language=body.language,
                    trial_owner=scope,
                    max_chunks=settings.judge_book_max_chunks,
                    max_bytes=settings.judge_book_max_bytes,
                ),
                kind="ingest",
            )
        store = get_trial_store(request)
        identities = store.identities_for(request)
        store.check_ip_burst(identities.ip_hash)
        purge()
        scope = trial_scope_for(request)
        return run_with_trial_reservation(
            request,
            "book_link",
            lambda: index.ingest_link(
                body.url,
                title=body.title,
                language=body.language,
                trial_owner=scope,
                max_chunks=settings.trial_book_max_chunks,
                max_bytes=settings.trial_book_max_bytes,
            ),
            check_burst=False,
        )

    @app.delete("/api/bookbank/books/{book_id}")
    def delete_book(book_id: str, request: Request) -> dict:
        role = resolve_access(request, settings, allow_trial=True, allow_judge=True)
        if role == "trial":
            store = get_trial_store(request)
            store.check_ip_burst(store.identities_for(request).ip_hash)
            index.delete(book_id, trial_scope_for(request))
        elif role == "judge":
            index.delete(book_id, judge_scope_for(request))
        else:
            index.delete(book_id, OWNER_SCOPE)
        return {"deleted": book_id}

    @app.post("/api/bookbank/retrieve")
    def retrieve(request: Request, body: RetrieveRequest) -> dict:
        role = resolve_access(request, settings, allow_trial=True, allow_judge=True)
        purge()
        if role == "trial":
            enforce_trial_text_guardrails(body.query, settings, label="search query")
            scope = trial_scope_for(request)
            return run_with_trial_reservation(
                request,
                "bookbank",
                lambda: {"spans": index.retrieve(body.query, scope)},
            )
        if role == "judge":
            enforce_judge_text_guardrails(body.query, settings, label="search query")
            index.purge_expired_trial_books(settings.judge_book_ttl_hours)
            scope = judge_scope_for(request)
            return run_with_judge_reservation(
                request,
                lambda: {"spans": index.retrieve(body.query, scope)},
                kind="query",
            )
        return {"spans": index.retrieve(body.query, OWNER_SCOPE)}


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

    @app.exception_handler(Exception)
    def handle_unexpected(_request: Request, _exc: Exception) -> JSONResponse:
        logger.exception("Unhandled server error")
        return JSONResponse(
            status_code=500,
            content={"error": {"code": "internal_error", "message": "An internal error occurred. Please try again."}},
        )


def _require_access(request: Request, settings: Settings) -> None:
    require_access_or_trial(request, settings, allow_trial=False)
