"""Public deployment entry point: python -m app.deploy.

Local development still uses python -m app. The public process refuses to
start without both the Sarvam key and a shared access secret. It restores an
encrypted snapshot of the book index when the data directory has no database.

To prevent cold-start 502s on Render Free, python -m app.deploy binds the
HTTP port immediately with a lightweight ASGI warm-up wrapper and runs the
heavy imports, snapshot decryption/restore, and vector-index load in a
background daemon thread.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import uvicorn

from app.settings import ROOT, Settings, get_settings

if TYPE_CHECKING:
    from fastapi import FastAPI

logger = logging.getLogger(__name__)

SNAPSHOT = ROOT / "deployment" / "bookbank.sqlite.gz.enc"
STATIC_PAGE = ROOT / "app" / "static" / "index.html"
DEFAULT_RETRY_AFTER = 2


def required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise SystemExit(f"{name} is required for the public deployment.")
    return value


def _warmup_delay_seconds() -> float:
    raw = os.environ.get("STARTUP_WARMUP_DELAY_SECONDS", "").strip()
    if not raw:
        return 0.0
    try:
        delay = float(raw)
    except ValueError:
        return 0.0
    return max(0.0, delay)


def pack(source: Path, destination: Path, key: str) -> None:
    """Write a consistent, compacted, compressed, encrypted copy of the index."""
    import gzip
    import sqlite3
    import tempfile
    from cryptography.fernet import Fernet

    if not source.is_file():
        raise SystemExit("The source book index does not exist.")
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "bookbank.sqlite"
        src = sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)
        dst = sqlite3.connect(copy)
        try:
            src.backup(dst)
            # Trial visitors' private books never go into the deployment snapshot.
            columns = {row[1] for row in dst.execute("PRAGMA table_info(books)")}
            if "trial_owner" in columns:
                dst.execute(
                    "DELETE FROM chunks WHERE book_id IN (SELECT id FROM books WHERE trial_owner <> '')"
                )
                dst.execute("DELETE FROM books WHERE trial_owner <> ''")
            dst.commit()
            dst.execute("VACUUM")
        finally:
            dst.close()
            src.close()
        compressed = gzip.compress(copy.read_bytes(), compresslevel=6, mtime=0)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(Fernet(key.encode()).encrypt(compressed))


def restore(data_dir: Path, key: str, snapshot: Path = SNAPSHOT) -> None:
    """Restore the snapshot unless a database already exists."""
    import gzip
    import tempfile
    from cryptography.fernet import Fernet, InvalidToken

    data_dir.mkdir(parents=True, exist_ok=True)
    target = data_dir / "bookbank.sqlite"
    if target.exists():
        return
    if not snapshot.is_file():
        raise SystemExit("The encrypted book index snapshot is missing.")
    try:
        content = gzip.decompress(Fernet(key.encode()).decrypt(snapshot.read_bytes()))
    except (InvalidToken, ValueError, OSError):
        raise SystemExit("The book index snapshot could not be decrypted.") from None
    fd, name = tempfile.mkstemp(prefix=".restore-", dir=data_dir)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
        os.replace(name, target)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def _build_inner_app(settings: Settings, key: str, snapshot: Path) -> FastAPI:
    restore(settings.data_dir, key, snapshot)

    from app.main import create_app
    from app.trial import install_api_access_middleware

    app = create_app(settings)
    install_api_access_middleware(app, settings, app.state.trial)
    return app


async def _send_bytes(
    send: Any,
    *,
    status: int,
    body: bytes,
    content_type: str,
    extra_headers: list[tuple[bytes, bytes]] | None = None,
    head_only: bool = False,
) -> None:
    headers: list[tuple[bytes, bytes]] = [
        (b"content-type", content_type.encode("ascii")),
        (b"content-length", str(len(body)).encode("ascii")),
    ]
    if extra_headers:
        headers.extend(extra_headers)
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": b"" if head_only else body})


async def _send_json(
    send: Any,
    *,
    status: int,
    payload: dict[str, Any],
    extra_headers: list[tuple[bytes, bytes]] | None = None,
    head_only: bool = False,
) -> None:
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    headers: list[tuple[bytes, bytes]] = [(b"cache-control", b"no-store")]
    if extra_headers:
        headers.extend(extra_headers)
    await _send_bytes(
        send,
        status=status,
        body=body,
        content_type="application/json",
        extra_headers=headers,
        head_only=head_only,
    )


class WarmupApp:
    """Pure ASGI 3.0 wrapper that binds the port immediately and warms up in a background thread.

    While warming up:
      - GET /health returns 200 {"status": "ok"} so Render health checks pass.
      - GET / serves the static page immediately.
      - GET /ready returns 503 {"ready": false, "error": "warming_up", "retry_after": N}.
      - All /api/* routes (and /access-config) return 503 {"error": "warming_up", "retry_after": N}
        with Retry-After. No API handler runs before auth middleware is installed, so warm-up
        cannot bypass owner, judge, or trial access controls.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        key: str,
        snapshot: Path = SNAPSHOT,
        retry_after: int = DEFAULT_RETRY_AFTER,
        static_page: Path = STATIC_PAGE,
    ) -> None:
        self._settings = settings
        self._key = key
        self._snapshot = snapshot
        self._retry_after = max(1, int(retry_after))
        self._static_page = static_page
        self._inner_app: FastAPI | None = None
        self._startup_error: str | None = None
        self._ready_event = threading.Event()
        self._started_at = time.monotonic()
        self._thread = threading.Thread(
            target=self._run_setup,
            name="vidyamitra-warmup",
            daemon=True,
        )
        self._thread.start()

    @property
    def is_ready(self) -> bool:
        return self._inner_app is not None

    @property
    def startup_error(self) -> str | None:
        return self._startup_error

    def wait_until_ready(self, timeout: float | None = None) -> bool:
        return self._ready_event.wait(timeout=timeout) and self._inner_app is not None

    def _run_setup(self) -> None:
        try:
            delay = _warmup_delay_seconds()
            if delay > 0:
                time.sleep(delay)
            inner = _build_inner_app(self._settings, self._key, self._snapshot)
        except BaseException as exc:  # noqa: BLE001
            self._startup_error = "startup_failed"
            logger.error("Background startup failed: %s", type(exc).__name__)
        else:
            # Assign only after both create_app() and install_api_access_middleware() succeed.
            self._inner_app = inner
            elapsed = time.monotonic() - self._started_at
            logger.info("Background startup complete in %.2fs", elapsed)
        finally:
            self._ready_event.set()

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        scope_type = scope.get("type")
        if scope_type == "lifespan":
            while True:
                message = await receive()
                msg_type = message.get("type")
                if msg_type == "lifespan.startup":
                    await send({"type": "lifespan.startup.complete"})
                elif msg_type == "lifespan.shutdown":
                    await send({"type": "lifespan.shutdown.complete"})
                    return
            return

        if scope_type != "http":
            inner = self._inner_app
            if inner is not None:
                await inner(scope, receive, send)
            return

        inner = self._inner_app
        if inner is not None:
            await inner(scope, receive, send)
            return

        method = str(scope.get("method", "GET")).upper()
        path = str(scope.get("path", "/"))
        head_only = method == "HEAD"

        if path == "/health" and method in ("GET", "HEAD"):
            if self._startup_error:
                await _send_json(
                    send,
                    status=503,
                    payload={"status": "error", "error": "startup_failed"},
                    head_only=head_only,
                )
            else:
                await _send_json(
                    send,
                    status=200,
                    payload={"status": "ok"},
                    head_only=head_only,
                )
            return

        if path == "/" and method in ("GET", "HEAD"):
            html = self._static_page.read_bytes()
            await _send_bytes(
                send,
                status=200,
                body=html,
                content_type="text/html; charset=utf-8",
                extra_headers=[(b"cache-control", b"no-cache")],
                head_only=head_only,
            )
            return

        if path == "/static/book-bg.webp" and method in ("GET", "HEAD"):
            # Page background image: serve it during warm-up too, so the
            # warming-up screen shows the same background as the ready app.
            image = self._static_page.parent / "book-bg.webp"
            if image.is_file():
                await _send_bytes(
                    send,
                    status=200,
                    body=image.read_bytes(),
                    content_type="image/webp",
                    extra_headers=[(b"cache-control", b"public, max-age=86400")],
                    head_only=head_only,
                )
                return

        if path == "/ready" and method in ("GET", "HEAD"):
            if self._startup_error:
                await _send_json(
                    send,
                    status=503,
                    payload={"ready": False, "error": "startup_failed"},
                    head_only=head_only,
                )
            else:
                await _send_json(
                    send,
                    status=503,
                    payload={
                        "ready": False,
                        "error": "warming_up",
                        "retry_after": self._retry_after,
                    },
                    extra_headers=[(b"retry-after", str(self._retry_after).encode("ascii"))],
                    head_only=head_only,
                )
            return

        if self._startup_error:
            await _send_json(
                send,
                status=503,
                payload={
                    "error": "startup_failed",
                    "message": "The app failed to start. Please try again later.",
                },
                head_only=head_only,
            )
            return

        await _send_json(
            send,
            status=503,
            payload={
                "error": "warming_up",
                "retry_after": self._retry_after,
                "message": "The app is warming up. Please wait a few seconds.",
            },
            extra_headers=[(b"retry-after", str(self._retry_after).encode("ascii"))],
            head_only=head_only,
        )


def create_deployed_app(
    snapshot: Path = SNAPSHOT,
    *,
    background_startup: bool = False,
) -> FastAPI | WarmupApp:
    settings = get_settings()
    required("ACCESS_SECRET")
    key = required("INDEX_ENCRYPTION_KEY")
    if background_startup:
        return WarmupApp(settings, key=key, snapshot=snapshot)
    return _build_inner_app(settings, key, snapshot)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the public app or pack an encrypted book index.")
    parser.add_argument("--pack", action="store_true", help="Encrypt the local index into the deployment snapshot.")
    args = parser.parse_args()
    if args.pack:
        settings = get_settings()
        pack(settings.data_dir / "bookbank.sqlite", SNAPSHOT, required("INDEX_ENCRYPTION_KEY"))
        print("Wrote the encrypted deployment snapshot.")
        return
    app = create_deployed_app(background_startup=True)
    uvicorn.run(app, host=os.environ.get("HOST", "0.0.0.0"), port=int(os.environ.get("PORT", "8000")))


if __name__ == "__main__":
    main()
