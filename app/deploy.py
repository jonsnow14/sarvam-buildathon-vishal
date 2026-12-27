"""Public deployment entry point: python -m app.deploy.

Local development still uses python -m app. The public process refuses to
start without both the Sarvam key and a shared access secret. It restores an
encrypted snapshot of the book index when the data directory has no database.
"""

from __future__ import annotations

import argparse
import gzip
import hmac
import os
import sqlite3
import tempfile
from pathlib import Path

import uvicorn
from cryptography.fernet import Fernet, InvalidToken
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.settings import ROOT, get_settings

SNAPSHOT = ROOT / "deployment" / "bookbank.sqlite.gz.enc"


def required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise SystemExit(f"{name} is required for the public deployment.")
    return value


def pack(source: Path, destination: Path, key: str) -> None:
    """Write a consistent, compacted, compressed, encrypted copy of the index."""
    if not source.is_file():
        raise SystemExit("The source book index does not exist.")
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "bookbank.sqlite"
        src = sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)
        dst = sqlite3.connect(copy)
        try:
            src.backup(dst)
            dst.execute("VACUUM")
        finally:
            dst.close()
            src.close()
        compressed = gzip.compress(copy.read_bytes(), compresslevel=6, mtime=0)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(Fernet(key.encode()).encrypt(compressed))


def restore(data_dir: Path, key: str, snapshot: Path = SNAPSHOT) -> None:
    """Restore the snapshot unless a database already exists."""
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


def create_deployed_app(snapshot: Path = SNAPSHOT) -> FastAPI:
    settings = get_settings()
    secret = required("ACCESS_SECRET")
    key = required("INDEX_ENCRYPTION_KEY")
    restore(settings.data_dir, key, snapshot)

    from app.main import create_app

    app = create_app(settings)

    @app.middleware("http")
    async def protect_api(request: Request, call_next):
        path = request.url.path
        if path == "/api" or path.startswith("/api/"):
            supplied = request.headers.get("x-access-secret", "")
            if not hmac.compare_digest(supplied.encode("utf-8"), secret.encode("utf-8")):
                return JSONResponse(
                    status_code=401,
                    content={"error": {"code": "unauthorized", "message": "Access secret is required."}},
                    headers={"Cache-Control": "no-store"},
                )
        response = await call_next(request)
        if path == "/api" or path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the public app or pack an encrypted book index.")
    parser.add_argument("--pack", action="store_true", help="Encrypt the local index into the deployment snapshot.")
    args = parser.parse_args()
    if args.pack:
        settings = get_settings()
        pack(settings.data_dir / "bookbank.sqlite", SNAPSHOT, required("INDEX_ENCRYPTION_KEY"))
        print("Wrote the encrypted deployment snapshot.")
        return
    app = create_deployed_app()
    uvicorn.run(app, host=os.environ.get("HOST", "0.0.0.0"), port=int(os.environ.get("PORT", "8000")))


if __name__ == "__main__":
    main()
