"""Private judge login for विद्यामित्र (vidyāmitra).

Everyone shares the same public URL. Judges receive an extra pass:
  - Fragment link: https://vidyamitra-sarvam.onrender.com/#/judge=<CODE>
    (read client-side, POSTed once to /api/judge/login, then stripped via history.replaceState)
  - Or typed directly into the Judge access box on the access panel.

Security properties:
  - Constant-time comparison against JUDGE_ACCESS_CODE (disabled if unset/empty).
  - Optional JUDGE_EXPIRES_AT (ISO date or datetime, IST-aware).
  - Per-IP failed-login lockout (default 5 failures / 15 min -> 429); failed codes are never logged.
  - Signed HttpOnly, Secure (over HTTPS), SameSite=Strict cookie (vm_judge), valid 7 days.
  - Session bound to an HMAC tag of the current JUDGE_ACCESS_CODE, so rotating or removing
    JUDGE_ACCESS_CODE invalidates every active judge session immediately.
  - Default-deny allowlist of routes: all four feature pages, all voices, Retranslate,
    व्याख्या examples, and private judge books/links. Never allowed to delete/change shared
    books or reach any owner/admin route.
  - Shared daily spending caps across all judge sessions (IST day boundary, UTC+05:30):
    JUDGE_DAILY_CAP (default 500 queries/day) and JUDGE_DAILY_INGEST_CAP (default 20 books/day).
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.bookbank.errors import BookBankError
from app.bookbank.trial_scope import BookScope
from app.settings import Settings
from app.trial import extract_client_ip, is_https_request, is_owner

logger = logging.getLogger(__name__)

JUDGE_COOKIE_NAME = "vm_judge"
IST = timezone(timedelta(hours=5, minutes=30))

_SESSION_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_HEX16_RE = re.compile(r"^[0-9a-f]{16}$")
_HEX32_RE = re.compile(r"^[0-9a-f]{32}$")
_DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_PROCESS_FALLBACK_KEY = secrets.token_bytes(32)

# Default-deny allowlist of (HTTP method, exact path) permitted in judge mode.
JUDGE_ALLOWED_ROUTES: set[tuple[str, str]] = {
    ("GET", "/api/judge/status"),
    ("POST", "/api/judge/login"),
    ("POST", "/api/judge/logout"),
    ("GET", "/api/trial/status"),
    ("GET", "/api/bookbank/books"),
    ("POST", "/api/bookbank/books"),
    ("POST", "/api/bookbank/links"),
    ("POST", "/api/bookbank/retrieve"),
    ("POST", "/api/dictate"),
    ("POST", "/api/flows/situation"),
    ("POST", "/api/flows/explain"),
    ("POST", "/api/flows/translate"),
    ("GET", "/api/flows/translate/speech/voices"),
    ("POST", "/api/flows/translate/speech"),
}


def judge_route_allowed(method: str, path: str) -> bool:
    """Exact allowlist plus dynamic judge routes (own-book delete, व्याख्या example)."""
    if (method, path) in JUDGE_ALLOWED_ROUTES:
        return True
    parts = path.split("/")
    # DELETE /api/bookbank/books/{book_id} — route enforces judge can delete only own private books.
    if method == "DELETE" and len(parts) == 5 and parts[1:4] == ["api", "bookbank", "books"] and parts[4]:
        return True
    # POST /api/flows/explain/{id}/example
    if (
        method == "POST"
        and len(parts) == 6
        and parts[1:4] == ["api", "flows", "explain"]
        and parts[4]
        and parts[5] == "example"
    ):
        return True
    return False


def _derive_judge_signing_key(settings: Settings) -> bytes:
    if settings.judge_signing_key:
        return hashlib.sha256(settings.judge_signing_key.encode("utf-8")).digest()
    if settings.access_secret:
        return hmac.new(
            settings.access_secret.encode("utf-8"),
            b"vidyamitra-judge-signing-v1",
            hashlib.sha256,
        ).digest()
    return _PROCESS_FALLBACK_KEY


def parse_expires_at(raw: str) -> datetime | None:
    """Parse JUDGE_EXPIRES_AT as an IST-aware datetime.

    - Empty string -> None (no expiry).
    - YYYY-MM-DD -> end of that calendar day in IST (23:59:59+05:30).
    - ISO datetime with Z or explicit offset -> respected as-is.
    - Naive ISO datetime -> interpreted in IST (UTC+05:30).
    - Invalid string -> raises ValueError (caller fails closed).
    """
    cleaned = (raw or "").strip()
    if not cleaned:
        return None
    if _DATE_ONLY_RE.match(cleaned):
        year, month, day = (int(part) for part in cleaned.split("-"))
        return datetime(year, month, day, 23, 59, 59, tzinfo=IST)
    normalized = cleaned[:-1] + "+00:00" if cleaned.endswith(("Z", "z")) else cleaned
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST)
    return dt


def current_ist_day(now: float | None = None) -> str:
    ts = time.time() if now is None else now
    return datetime.fromtimestamp(ts, tz=IST).strftime("%Y-%m-%d")


@dataclass
class JudgeReservation:
    kind: str  # "query" or "ingest"
    day_ist: str


class JudgeStore:
    """SQLite-backed judge login brute-force limiter, session signer, and daily cap store."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._key = _derive_judge_signing_key(settings)
        self._db_path: Path = settings.data_dir / "judge.sqlite"
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path, timeout=10.0, isolation_level=None)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def _init_db(self) -> None:
        conn = self._connect()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS judge_login_failures (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ip_hash TEXT NOT NULL,
                    failed_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_judge_login_failures_ip
                    ON judge_login_failures(ip_hash, failed_at);

                CREATE TABLE IF NOT EXISTS judge_daily_counts (
                    day_ist TEXT PRIMARY KEY,
                    count INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS judge_ingest_daily_counts (
                    day_ist TEXT PRIMARY KEY,
                    count INTEGER NOT NULL
                );
                """
            )
        finally:
            conn.close()

    def hash_id(self, namespace: str, value: str) -> str:
        msg = f"{namespace}:{value}".encode("utf-8")
        return hmac.new(self._key, msg, hashlib.sha256).hexdigest()

    def is_configured(self) -> bool:
        return bool(self._settings.judge_access_code)

    def is_expired(self, now: datetime | None = None) -> bool:
        raw = self._settings.judge_expires_at
        if not raw:
            return False
        try:
            expires_dt = parse_expires_at(raw)
        except ValueError:
            logger.warning("judge_event action=invalid_expires_at status=403")
            return True
        if expires_dt is None:
            return False
        current = datetime.now(IST) if now is None else now
        if current.tzinfo is None:
            current = current.replace(tzinfo=IST)
        return current >= expires_dt

    def is_enabled(self) -> bool:
        return self.is_configured() and not self.is_expired()

    def _code_binding_tag(self) -> str:
        return hmac.new(
            self._key,
            b"judge-code-bind:" + self._settings.judge_access_code.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()[:16]

    def _sign_payload(self, payload: str) -> str:
        return hmac.new(self._key, b"judge-session:" + payload.encode("ascii"), hashlib.sha256).hexdigest()[:32]

    def mint_cookie(self, now: float | None = None) -> tuple[str, str]:
        ts = time.time() if now is None else now
        session_id = secrets.token_hex(16)
        exp = int(ts) + self._settings.judge_session_days * 86400
        code_tag = self._code_binding_tag()
        payload = f"{session_id}.{exp}.{code_tag}"
        sig = self._sign_payload(payload)
        return session_id, f"{payload}.{sig}"

    def verify_cookie(self, raw: str | None, now: float | None = None) -> str | None:
        if not raw or not self.is_enabled():
            return None
        parts = raw.split(".")
        if len(parts) != 4:
            return None
        session_id, exp_str, code_tag, sig = parts
        if not (
            _SESSION_ID_RE.match(session_id)
            and exp_str.isdigit()
            and _HEX16_RE.match(code_tag)
            and _HEX32_RE.match(sig)
        ):
            return None
        payload = f"{session_id}.{exp_str}.{code_tag}"
        expected_sig = self._sign_payload(payload)
        if not hmac.compare_digest(sig, expected_sig):
            return None
        ts = time.time() if now is None else now
        if int(exp_str) <= int(ts):
            return None
        if not hmac.compare_digest(code_tag, self._code_binding_tag()):
            return None
        return session_id

    def verify_code(self, supplied: str) -> bool:
        expected = self._settings.judge_access_code
        if not expected:
            return False
        candidate = (supplied or "").strip()
        if not candidate:
            return False
        return hmac.compare_digest(candidate.encode("utf-8"), expected.encode("utf-8"))

    def ip_hash_for(self, request: Request) -> str:
        ip = extract_client_ip(request, self._settings.trusted_proxy_hops)
        return self.hash_id("judge_ip", ip)

    def check_login_lockout(self, ip_hash: str, now: float | None = None) -> None:
        ts = time.time() if now is None else now
        cutoff = ts - self._settings.judge_login_window_sec
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "DELETE FROM judge_login_failures WHERE ip_hash = ? AND failed_at < ?",
                (ip_hash, cutoff),
            )
            row = conn.execute(
                "SELECT COUNT(*) FROM judge_login_failures WHERE ip_hash = ? AND failed_at >= ?",
                (ip_hash, cutoff),
            ).fetchone()
            count = int(row[0]) if row else 0
            conn.execute("COMMIT")
            if count >= self._settings.judge_login_max_failures:
                logger.warning("judge_event action=login_locked_out status=429")
                minutes = max(1, (self._settings.judge_login_window_sec + 59) // 60)
                raise BookBankError(
                    "judge_rate_limited",
                    f"Too many failed judge login attempts. Please wait {minutes} minutes and try again.",
                    429,
                )
        except BookBankError:
            raise
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    def record_login_failure(self, ip_hash: str, now: float | None = None) -> None:
        ts = time.time() if now is None else now
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT INTO judge_login_failures(ip_hash, failed_at) VALUES (?, ?)",
                (ip_hash, ts),
            )
            conn.execute("COMMIT")
            logger.warning("judge_event action=login_failed status=401")
        finally:
            conn.close()

    def clear_login_failures(self, ip_hash: str) -> None:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DELETE FROM judge_login_failures WHERE ip_hash = ?", (ip_hash,))
            conn.execute("COMMIT")
        finally:
            conn.close()

    def daily_usage(self, now: float | None = None) -> dict[str, int]:
        day = current_ist_day(now)
        conn = self._connect()
        try:
            q_row = conn.execute(
                "SELECT count FROM judge_daily_counts WHERE day_ist = ?", (day,)
            ).fetchone()
            i_row = conn.execute(
                "SELECT count FROM judge_ingest_daily_counts WHERE day_ist = ?", (day,)
            ).fetchone()
            q_used = int(q_row[0]) if q_row else 0
            i_used = int(i_row[0]) if i_row else 0
            return {
                "daily_cap": self._settings.judge_daily_cap,
                "daily_used": q_used,
                "daily_remaining": max(0, self._settings.judge_daily_cap - q_used),
                "ingest_daily_cap": self._settings.judge_daily_ingest_cap,
                "ingest_daily_used": i_used,
                "ingest_daily_remaining": max(0, self._settings.judge_daily_ingest_cap - i_used),
            }
        finally:
            conn.close()

    def reserve(self, kind: str = "query", now: float | None = None) -> JudgeReservation:
        if kind not in ("query", "ingest"):
            raise ValueError(f"Unsupported judge reservation kind: {kind}")
        day = current_ist_day(now)
        table = "judge_daily_counts" if kind == "query" else "judge_ingest_daily_counts"
        cap = (
            self._settings.judge_daily_cap
            if kind == "query"
            else self._settings.judge_daily_ingest_cap
        )
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(f"SELECT count FROM {table} WHERE day_ist = ?", (day,)).fetchone()
            current = int(row[0]) if row else 0
            if current >= cap:
                conn.execute("ROLLBACK")
                logger.info("judge_event action=daily_cap_blocked kind=%s status=429", kind)
                what = "judge queries" if kind == "query" else "judge book additions"
                raise BookBankError(
                    "judge_daily_cap",
                    f"Today's {what} capacity has been reached. Please try again tomorrow.",
                    429,
                )
            conn.execute(
                f"INSERT INTO {table}(day_ist, count) VALUES (?, 1) "
                "ON CONFLICT(day_ist) DO UPDATE SET count = count + 1",
                (day,),
            )
            conn.execute("COMMIT")
            return JudgeReservation(kind=kind, day_ist=day)
        except BookBankError:
            raise
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    def refund(self, reservation: JudgeReservation) -> None:
        table = "judge_daily_counts" if reservation.kind == "query" else "judge_ingest_daily_counts"
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                f"UPDATE {table} SET count = MAX(0, count - 1) WHERE day_ist = ?",
                (reservation.day_ist,),
            )
            conn.execute("COMMIT")
        finally:
            conn.close()

    def book_scope_for(self, session_id: str) -> BookScope:
        # Prefix with "judge:" so a judge scope hash can never collide with a trial cookie hash.
        scope_hash = "judge:" + self.hash_id("book_scope", session_id)
        return BookScope(
            is_trial=True,
            is_judge=True,
            cookie_hash=scope_hash,
            fp_hash=None,
            ip_hash=None,
        )


def get_judge_store(request: Request) -> JudgeStore:
    return request.app.state.judge


def judge_session_id(request: Request) -> str | None:
    store = getattr(request.app.state, "judge", None)
    if store is None:
        return None
    return store.verify_cookie(request.cookies.get(JUDGE_COOKIE_NAME))


def is_judge(request: Request) -> bool:
    return judge_session_id(request) is not None


def judge_scope_for(request: Request) -> BookScope:
    sid = judge_session_id(request)
    if not sid:
        raise BookBankError("unauthorized", "Judge session is required.", 401)
    return get_judge_store(request).book_scope_for(sid)


def run_with_judge_reservation(
    request: Request,
    fn: Callable[[], dict],
    *,
    kind: str = "query",
) -> dict:
    """Reserve a judge daily-cap slot, run fn(), and refund if fn() raises."""
    store = get_judge_store(request)
    reservation = store.reserve(kind=kind)
    try:
        return fn()
    except Exception:
        store.refund(reservation)
        raise


class JudgeLoginRequest(BaseModel):
    code: str


def register_judge_routes(app: FastAPI, settings: Settings, store: JudgeStore) -> None:
    @app.get("/api/judge/status")
    def judge_status(request: Request) -> JSONResponse:
        owner = is_owner(request, settings)
        configured = store.is_configured()
        expired = configured and store.is_expired()
        enabled = configured and not expired
        sid = None if owner else store.verify_cookie(request.cookies.get(JUDGE_COOKIE_NAME))
        payload: dict = {
            "enabled": enabled,
            "expired": expired,
            "active": bool(sid),
            "owner": owner,
        }
        if sid:
            payload.update(store.daily_usage())
            payload["limits"] = {
                "book_max_bytes": settings.judge_book_max_bytes,
                "book_max_chunks": settings.judge_book_max_chunks,
                "book_ttl_hours": settings.judge_book_ttl_hours,
                "max_text_chars": settings.judge_max_text_chars,
            }
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

    @app.post("/api/judge/login")
    def judge_login(request: Request, body: JudgeLoginRequest) -> JSONResponse:
        if not store.is_configured():
            raise BookBankError("judge_disabled", "Judge access is not enabled.", 404)
        ip_hash = store.ip_hash_for(request)
        store.check_login_lockout(ip_hash)
        if store.is_expired():
            raise BookBankError("judge_expired", "Judge access has expired.", 403)
        if not store.verify_code(body.code):
            store.record_login_failure(ip_hash)
            raise BookBankError("judge_invalid_code", "The judge access code is not valid.", 401)
        store.clear_login_failures(ip_hash)
        _sid, signed = store.mint_cookie()
        usage = store.daily_usage()
        payload = {
            "enabled": True,
            "expired": False,
            "active": True,
            "owner": False,
            **usage,
            "limits": {
                "book_max_bytes": settings.judge_book_max_bytes,
                "book_max_chunks": settings.judge_book_max_chunks,
                "book_ttl_hours": settings.judge_book_ttl_hours,
                "max_text_chars": settings.judge_max_text_chars,
            },
        }
        response = JSONResponse(payload, headers={"Cache-Control": "no-store"})
        response.set_cookie(
            key=JUDGE_COOKIE_NAME,
            value=signed,
            max_age=settings.judge_session_days * 86400,
            httponly=True,
            secure=is_https_request(request),
            samesite="strict",
            path="/",
        )
        logger.info("judge_event action=login_success status=200")
        return response

    @app.post("/api/judge/logout")
    def judge_logout() -> JSONResponse:
        response = JSONResponse({"active": False}, headers={"Cache-Control": "no-store"})
        response.delete_cookie(key=JUDGE_COOKIE_NAME, path="/")
        return response
