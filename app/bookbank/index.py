"""SQLite index, vector file, and in-memory matrix.

The database is the source of truth. vectors.npy is rewritten after every
change so the file beside the database matches the chunks. Search uses the
in-memory matrix, rebuilt under one lock after each write and at startup.
"""

from __future__ import annotations

import sqlite3
import time
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from app.bookbank.chunk import PageText, Passage, chunk_pages
from app.bookbank.errors import BookBankError
from app.bookbank.extract import extract_upload
from app.bookbank.fetch import fetch_url, html_to_text, looks_like_pdf
from app.bookbank.trial_scope import OWNER_SCOPE, BookScope, current_scope
from app.settings import Settings

TOP_K = 5


class BookIndex:
    def __init__(self, settings: Settings, embedder, ocr, fetcher=None) -> None:
        self._settings = settings
        self._embedder = embedder
        self._ocr = ocr
        self._fetcher = fetcher if fetcher is not None else fetch_url
        self._lock = threading.Lock()
        self._dir = settings.data_dir
        self._dir.mkdir(parents=True, exist_ok=True)
        self._db_path = self._dir / "bookbank.sqlite"
        self._vector_path = self._dir / "vectors.npy"
        self._matrix = np.zeros((0, 0), dtype=np.float32)
        self._ids: list[int] = []
        self._dim: int | None = None
        self._init_db()
        self._reload()

    def ingest(
        self,
        filename: str,
        data: bytes,
        title: str = "",
        language: str = "",
        *,
        trial_owner: BookScope | None = None,
        max_chunks: int | None = None,
    ) -> dict:
        resolved_title = title.strip() or Path(filename or "book").stem or "book"
        source_kind, pages = extract_upload(
            filename,
            data,
            page_cap=self._settings.page_cap,
            ocr=self._ocr,
            language=language,
        )
        passages = chunk_pages(pages)
        if not passages:
            raise BookBankError("empty_book", "The book has no text to index.", 400)
        _check_chunk_cap(passages, max_chunks)
        vectors = self._embedder.embed_documents(resolved_title, [passage.text for passage in passages])
        if len(vectors) != len(passages):
            raise BookBankError("embed_failed", "The embedding service returned an unexpected body.", 502)
        return self._store(
            resolved_title,
            source_kind,
            Path(filename or "book").name,
            passages,
            vectors,
            source_url="",
            trial_owner=trial_owner,
            trial_kind="pdf" if trial_owner is not None else "",
        )

    def ingest_link(
        self,
        url: str,
        title: str = "",
        language: str = "",
        *,
        trial_owner: BookScope | None = None,
        max_chunks: int | None = None,
        max_bytes: int | None = None,
    ) -> dict:
        if max_bytes is not None and self._fetcher is fetch_url:
            fetched = fetch_url(url, max_bytes=max_bytes)
        else:
            fetched = self._fetcher(url)
        if max_bytes is not None and len(fetched.body) > max_bytes:
            raise BookBankError(
                "trial_file_too_large",
                f"Trial mode limits a linked file to {max_bytes // (1024 * 1024)} MB.",
                413,
            )
        if looks_like_pdf(fetched.url, fetched.content_type, fetched.body):
            filename = Path(fetched.url.split("?", 1)[0]).name or "book.pdf"
            if not filename.lower().endswith(".pdf"):
                filename = "book.pdf"
            source_kind, pages = extract_upload(
                filename,
                fetched.body,
                page_cap=self._settings.page_cap,
                ocr=self._ocr,
                language=language,
            )
            resolved_title = title.strip() or Path(filename).stem or "book"
        else:
            text, html_title = html_to_text(fetched.body, fetched.content_type)
            source_kind = "link"
            pages = [PageText(page=1, text=text)]
            filename = "link.txt"
            resolved_title = title.strip() or html_title or fetched.url
        passages = chunk_pages(pages)
        if not passages:
            raise BookBankError("empty_book", "The link has no text to index.", 400)
        _check_chunk_cap(passages, max_chunks)
        vectors = self._embedder.embed_documents(resolved_title, [passage.text for passage in passages])
        if len(vectors) != len(passages):
            raise BookBankError("embed_failed", "The embedding service returned an unexpected body.", 502)
        return self._store(
            resolved_title,
            source_kind,
            filename,
            passages,
            vectors,
            source_url=fetched.url,
            trial_owner=trial_owner,
            trial_kind="link" if trial_owner is not None else "",
        )

    def _store(
        self,
        title: str,
        source_kind: str,
        filename: str,
        passages: list[Passage],
        vectors: list[list[float]],
        source_url: str,
        trial_owner: BookScope | None = None,
        trial_kind: str = "",
    ) -> dict:
        book_id = uuid.uuid4().hex
        with self._lock:
            self._insert(
                book_id, title, source_kind, filename, passages, vectors, source_url,
                trial_owner=trial_owner, trial_kind=trial_kind,
            )
            self._reload()
        return {
            "id": book_id,
            "title": title,
            "source_kind": source_kind,
            "source_url": source_url,
            "chunk_count": len(passages),
        }

    def list_books(self, scope: BookScope = OWNER_SCOPE) -> list[dict]:
        where, params = _scope_sql(scope, "books")
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT books.id, books.title, books.source_kind, books.source_url,
                       books.trial_owner, books.trial_cookie_hash, books.trial_fp_hash,
                       books.trial_ip_hash, books.trial_kind,
                       COUNT(chunks.id) AS chunk_count
                FROM books
                LEFT JOIN chunks ON chunks.book_id = books.id
                WHERE """ + where + """
                GROUP BY books.id
                ORDER BY books.created_at ASC
                """,
                params,
            ).fetchall()
        return [
            {
                "id": row["id"],
                "title": row["title"],
                "source_kind": row["source_kind"],
                "source_url": row["source_url"] or "",
                "chunk_count": row["chunk_count"],
                "trial": bool(row["trial_owner"]),
                "trial_kind": row["trial_kind"] or "",
                "trial_mine": bool(row["trial_owner"]) and scope.is_trial and scope.owns(row),
                "judge_mine": bool(row["trial_owner"]) and scope.is_judge and scope.owns(row),
            }
            for row in rows
        ]

    def trial_book_owner(self, book_id: str) -> dict | None:
        """Return the trial ownership row for a book, or None if missing / shared."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, trial_owner, trial_cookie_hash, trial_fp_hash, trial_ip_hash FROM books WHERE id = ?",
                (book_id,),
            ).fetchone()
        if row is None:
            raise BookBankError("not_found", "That book is not in the index.", 404)
        return dict(row) if row["trial_owner"] else None

    def purge_expired_trial_books(self, ttl_hours: int) -> int:
        """Delete trial books older than ttl_hours. Shared books are never touched."""
        cutoff = time.time() - ttl_hours * 3600
        with self._lock:
            with self._connect() as conn:
                ids = [
                    row["id"]
                    for row in conn.execute(
                        "SELECT id FROM books WHERE trial_owner <> '' AND trial_created_at > 0 AND trial_created_at < ?",
                        (cutoff,),
                    ).fetchall()
                ]
                for book_id in ids:
                    conn.execute("DELETE FROM chunks WHERE book_id = ?", (book_id,))
                    conn.execute("DELETE FROM books WHERE id = ?", (book_id,))
            if ids:
                self._reload()
        return len(ids)

    def delete(self, book_id: str, scope: BookScope = OWNER_SCOPE) -> None:
        """Delete a book. The owner can delete shared books only; a trial visitor only its own trial book."""
        with self._lock:
            with self._connect() as conn:
                found = conn.execute(
                    "SELECT id, trial_owner, trial_cookie_hash, trial_fp_hash, trial_ip_hash FROM books WHERE id = ?",
                    (book_id,),
                ).fetchone()
                if found is not None and scope.is_trial:
                    if not found["trial_owner"] or not scope.owns(found):
                        if scope.is_judge:
                            raise BookBankError(
                                "judge_forbidden",
                                "Judge access can delete only your own private book or link.",
                                403,
                            )
                        raise BookBankError(
                            "trial_forbidden",
                            "Trial mode can delete only your own trial book or link.",
                            403,
                        )
                elif found is not None and found["trial_owner"]:
                    raise BookBankError("not_found", "That book is not in the index.", 404)
                if found is None:
                    raise BookBankError("not_found", "That book is not in the index.", 404)
                conn.execute("DELETE FROM chunks WHERE book_id = ?", (book_id,))
                conn.execute("DELETE FROM books WHERE id = ?", (book_id,))
            self._reload()

    def retrieve(self, query: str, scope: BookScope | None = None) -> list[dict]:
        text = query.strip()
        if not text:
            raise BookBankError("empty_query", "Enter a query.", 400)
        if scope is None:
            scope = current_scope.get()
        vector = self._embedder.embed_query(text)
        query_vec = np.asarray(vector, dtype=np.float32)
        norm = float(np.linalg.norm(query_vec))
        if norm == 0:
            raise BookBankError("empty_vector", "The embedding service returned an empty vector.", 502)
        query_vec = query_vec / norm
        with self._lock:
            matrix = self._matrix
            ids = list(self._ids)
            dim = self._dim
            allowed = self._allowed_chunk_ids(scope)
        if allowed is not None and ids:
            keep = [i for i, chunk_id in enumerate(ids) if chunk_id in allowed]
            matrix = matrix[keep] if keep else np.zeros((0, 0), dtype=np.float32)
            ids = [ids[i] for i in keep]
        if matrix.size == 0 or not ids:
            return []
        if dim is not None and query_vec.shape[0] != dim:
            raise BookBankError(
                "vector_size",
                "The query embedding size does not match the index.",
                502,
            )
        scores = matrix @ query_vec
        order = np.argsort(-scores)[:TOP_K]
        chosen = [int(index) for index in order if float(scores[int(index)]) >= self._settings.bookbank_min_score]
        if not chosen:
            return []
        id_list = [ids[index] for index in chosen]
        score_by_id = {ids[index]: float(scores[index]) for index in chosen}
        placeholders = ",".join("?" for _ in id_list)
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT chunks.id, chunks.book_id, chunks.title, chunks.page,
                       chunks.span_start, chunks.span_end, chunks.text, chunks.source_kind,
                       books.source_url
                FROM chunks
                JOIN books ON books.id = chunks.book_id
                WHERE chunks.id IN ({placeholders})
                """,
                id_list,
            ).fetchall()
        by_id = {row["id"]: row for row in rows}
        spans = []
        for chunk_id in id_list:
            row = by_id[chunk_id]
            spans.append(
                {
                    "book_id": row["book_id"],
                    "title": row["title"],
                    "page": row["page"],
                    "span_start": row["span_start"],
                    "span_end": row["span_end"],
                    "text": row["text"],
                    "source_kind": row["source_kind"],
                    "source_url": row["source_url"] or "",
                    "score": score_by_id[chunk_id],
                }
            )
        return spans

    def _allowed_chunk_ids(self, scope: BookScope) -> set[int] | None:
        """Chunk ids visible to this viewer, or None when every chunk is visible (no trial books)."""
        with self._connect() as conn:
            if not conn.execute("SELECT 1 FROM books WHERE trial_owner <> '' LIMIT 1").fetchone():
                return None
            where, params = _scope_sql(scope, "books")
            rows = conn.execute(
                "SELECT chunks.id FROM chunks JOIN books ON books.id = chunks.book_id WHERE " + where,
                params,
            ).fetchall()
        return {int(row["id"]) for row in rows}

    def _insert(
        self,
        book_id: str,
        title: str,
        source_kind: str,
        filename: str,
        passages: list[Passage],
        vectors: list[list[float]],
        source_url: str,
        trial_owner: BookScope | None = None,
        trial_kind: str = "",
    ) -> None:
        width = len(vectors[0])
        if any(len(vector) != width for vector in vectors):
            raise BookBankError(
                "vector_size",
                "The embedding size does not match the index.",
                502,
            )
        if self._dim is not None and width != self._dim:
            raise BookBankError(
                "vector_size",
                "The embedding size does not match the index.",
                502,
            )
        created_at = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO books (
                    id, title, source_kind, filename, created_at, source_url,
                    trial_owner, trial_cookie_hash, trial_fp_hash, trial_ip_hash, trial_kind, trial_created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    book_id, title, source_kind, filename, created_at, source_url,
                    (trial_owner.owner_key if trial_owner is not None else ""),
                    (trial_owner.cookie_hash or "") if trial_owner is not None else "",
                    (trial_owner.fp_hash or "") if trial_owner is not None else "",
                    (trial_owner.ip_hash or "") if trial_owner is not None else "",
                    trial_kind if trial_owner is not None else "",
                    time.time() if trial_owner is not None else 0,
                ),
            )
            for passage, vector in zip(passages, vectors, strict=True):
                array = np.asarray(vector, dtype=np.float32)
                conn.execute(
                    """
                    INSERT INTO chunks (
                        book_id, title, page, span_start, span_end, text, source_kind, vector
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        book_id,
                        title,
                        passage.page,
                        passage.span_start,
                        passage.span_end,
                        passage.text,
                        source_kind,
                        array.tobytes(),
                    ),
                )

    def _reload(self) -> None:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, vector FROM chunks ORDER BY id ASC"
            ).fetchall()
        if not rows:
            self._matrix = np.zeros((0, 0), dtype=np.float32)
            self._ids = []
            self._dim = None
            np.save(self._vector_path, self._matrix)
            return
        vectors = [np.frombuffer(row["vector"], dtype=np.float32).copy() for row in rows]
        self._dim = int(vectors[0].shape[0])
        self._matrix = np.vstack(vectors)
        self._ids = [int(row["id"]) for row in rows]
        np.save(self._vector_path, self._matrix)

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS books (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    source_kind TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    source_url TEXT NOT NULL DEFAULT ''
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS chunks (
                    id INTEGER PRIMARY KEY,
                    book_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    page INTEGER NOT NULL,
                    span_start INTEGER NOT NULL,
                    span_end INTEGER NOT NULL,
                    text TEXT NOT NULL,
                    source_kind TEXT NOT NULL,
                    vector BLOB NOT NULL,
                    FOREIGN KEY (book_id) REFERENCES books(id)
                )
                """
            )
            columns = {row[1] for row in conn.execute("PRAGMA table_info(books)")}
            if "source_url" not in columns:
                conn.execute("ALTER TABLE books ADD COLUMN source_url TEXT NOT NULL DEFAULT ''")
            for column, decl in (
                ("trial_owner", "TEXT NOT NULL DEFAULT ''"),
                ("trial_cookie_hash", "TEXT NOT NULL DEFAULT ''"),
                ("trial_fp_hash", "TEXT NOT NULL DEFAULT ''"),
                ("trial_ip_hash", "TEXT NOT NULL DEFAULT ''"),
                ("trial_kind", "TEXT NOT NULL DEFAULT ''"),
                ("trial_created_at", "REAL NOT NULL DEFAULT 0"),
            ):
                if column not in columns:
                    conn.execute(f"ALTER TABLE books ADD COLUMN {column} {decl}")

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path)
        conn.row_factory = sqlite3.Row
        return conn


def _check_chunk_cap(passages: list[Passage], max_chunks: int | None) -> None:
    if max_chunks is not None and len(passages) > max_chunks:
        raise BookBankError(
            "trial_too_many_chunks",
            f"This book would make {len(passages)} chunks, but trial books are limited to "
            f"{max_chunks} chunks. Try a shorter book or enter the access secret.",
            413,
        )


def _scope_sql(scope: BookScope, alias: str) -> tuple[str, list]:
    """SQL filter: shared books, plus (for a trial viewer) that machine's own trial books."""
    if not scope.is_trial:
        return f"{alias}.trial_owner = ''", []
    clauses = [f"{alias}.trial_owner = ''"]
    params: list = []
    if scope.cookie_hash:
        clauses.append(f"{alias}.trial_cookie_hash = ?")
        params.append(scope.cookie_hash)
    if scope.fp_hash and scope.ip_hash:
        clauses.append(f"({alias}.trial_fp_hash = ? AND {alias}.trial_ip_hash = ?)")
        params.extend([scope.fp_hash, scope.ip_hash])
    return "(" + " OR ".join(clauses) + ")", params
