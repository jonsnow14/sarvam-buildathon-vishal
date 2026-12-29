"""Public trial ("test login") mode for विद्यामित्र (vidyāmitra).

Allows a visitor without ACCESS_SECRET to try each of the 4 core feature pages
TRIAL_QUERIES_PER_FEATURE times (default 5) per machine:
  - bookbank  : POST /api/bookbank/retrieve (5 searches). On this page a trial
                machine may also add 1 PDF and 1 public link (private trial books).
  - situation : POST /api/flows/situation   (5 answers; plus at most 1 /api/dictate per answer)
  - explain   : POST /api/flows/explain     (5 explanations; a real-life example counts as 1 explain query)
  - translate : POST /api/flows/translate   (5 translations, retranslate/edited text included;
                plus 1 default-voice POST /api/flows/translate/speech per successful translation)

One-machine enforcement layers 3 signals (each HMAC-SHA256 hashed before storage):
  1. Signed HttpOnly/SameSite=Strict trial cookie (vm_trial)
  2. Client device fingerprint hash (X-Device-Fingerprint header)
  3. Client IP address (honoring TRUSTED_PROXY_HOPS on X-Forwarded-For)

Each use is one row in trial_events carrying all three signal hashes. A machine's
used count for a feature is the MAX count across its cookie id, fingerprint hash,
and IP hash, so clearing cookies or switching browsers on the same network does
not reset it. Reservations are atomic (BEGIN IMMEDIATE) and refunded if the
request fails.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import logging
import re
import secrets
import sqlite3
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from app.bookbank.errors import BookBankError
from app.services.speech import VOICES
from app.settings import Settings

logger = logging.getLogger(__name__)

TRIAL_COOKIE_NAME = "vm_trial"
TRIAL_COOKIE_MAX_AGE = 30 * 24 * 3600  # 30 days
FINGERPRINT_HEADER = "x-device-fingerprint"

CORE_FEATURES = ("bookbank", "situation", "explain", "translate")
UPLOAD_FEATURES = ("book_pdf", "book_link")
DAILY_FEATURES = CORE_FEATURES + ("example",)
FEATURE_LABELS = {
    "bookbank": "Book index search",
    "situation": "परिस्थिति (Situation)",
    "explain": "व्याख्या (Explain)",
    "translate": "अनुवाद (Translation)",
    "dictate": "Voice dictation",
    "translate_speech": "Translation audio",
    "example": "व्याख्या real-life example",
    "book_pdf": "trial PDF",
    "book_link": "trial public link",
}

_COOKIE_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_FP_RE = re.compile(r"^[0-9a-fA-F]{16,128}$")

# Default-deny allowlist of (HTTP method, exact path) permitted in trial mode.
TRIAL_ALLOWED_ROUTES: set[tuple[str, str]] = {
    ("GET", "/api/trial/status"),
    ("POST", "/api/trial/start"),
    ("GET", "/api/bookbank/books"),
    ("POST", "/api/bookbank/retrieve"),
    ("POST", "/api/dictate"),
    ("POST", "/api/flows/situation"),
    ("POST", "/api/flows/explain"),
    ("POST", "/api/flows/translate"),
    ("POST", "/api/flows/translate/speech"),
    ("POST", "/api/bookbank/books"),
    ("POST", "/api/bookbank/links"),
}


def trial_route_allowed(method: str, path: str) -> bool:
    """Exact allowlist plus the two dynamic trial routes (own-book delete, example)."""
    if (method, path) in TRIAL_ALLOWED_ROUTES:
        return True
    parts = path.split("/")
    # DELETE /api/bookbank/books/{book_id} — the route itself only deletes the caller's own trial book.
    if method == "DELETE" and len(parts) == 5 and parts[1:4] == ["api", "bookbank", "books"] and parts[4]:
        return True
    # POST /api/flows/explain/{id}/example — counted as one व्याख्या query.
    if method == "POST" and len(parts) == 6 and parts[1:4] == ["api", "flows", "explain"] and parts[4] and parts[5] == "example":
        return True
    return False

_PROCESS_FALLBACK_KEY = secrets.token_bytes(32)


def _derive_signing_key(settings: Settings) -> bytes:
    if settings.trial_signing_key:
        return hashlib.sha256(settings.trial_signing_key.encode("utf-8")).digest()
    if settings.access_secret:
        return hmac.new(
            settings.access_secret.encode("utf-8"),
            b"vidyamitra-trial-signing-v1",
            hashlib.sha256,
        ).digest()
    return _PROCESS_FALLBACK_KEY


def extract_client_ip(request: Request, trusted_proxy_hops: int = 1) -> str:
    """Return the client IP, honoring X-Forwarded-For from the right by trusted_proxy_hops.

    With trusted_proxy_hops=1 (e.g. Render's reverse proxy), a spoofed header
    like "1.2.3.4, 203.0.113.5" resolves to "203.0.113.5" (the IP appended by
    the trusted proxy), not the client-spoofed leftmost value.
    """
    raw = ""
    if trusted_proxy_hops > 0:
        xff = request.headers.get("x-forwarded-for", "")
        if xff:
            parts = [p.strip() for p in xff.split(",") if p.strip()]
            if parts:
                idx = max(0, len(parts) - trusted_proxy_hops)
                raw = parts[idx]
    if not raw:
        client = request.client
        raw = client.host if client and client.host else "unknown"
    try:
        addr = ipaddress.ip_address(raw)
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
            return str(addr.ipv4_mapped)
        return str(addr)
    except ValueError:
        return raw[:64]


def is_https_request(request: Request) -> bool:
    proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    if proto == "https":
        return True
    return request.url.scheme == "https"


def default_voice_for(language_code: str) -> str:
    choices = VOICES.get((language_code or "").strip(), [])
    return choices[0][0] if choices else ""


@dataclass(frozen=True)
class TrialIdentities:
    cookie_hash: str | None
    fp_hash: str | None
    ip_hash: str

    def pairs(self) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        if self.cookie_hash:
            out.append(("cookie", self.cookie_hash))
        if self.fp_hash:
            out.append(("fp", self.fp_hash))
        out.append(("ip", self.ip_hash))
        return out


@dataclass
class Reservation:
    feature: str
    pairs: list[tuple[str, str]]
    day_utc: str
    daily_kind: str  # "query", "ingest", or "" (dictation: not counted globally)
    event_id: int = 0


class TrialStore:
    """SQLite-backed one-machine trial quota and global daily cap store."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._key = _derive_signing_key(settings)
        self._db_path: Path = settings.data_dir / "trial.sqlite"
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._burst: dict[str, deque[float]] = {}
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
                CREATE TABLE IF NOT EXISTS trial_usage (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    feature TEXT NOT NULL,
                    id_type TEXT NOT NULL,
                    id_hash TEXT NOT NULL,
                    state TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    UNIQUE(feature, id_type, id_hash)
                );
                CREATE INDEX IF NOT EXISTS idx_trial_usage_lookup
                    ON trial_usage(feature, id_type, id_hash);

                CREATE TABLE IF NOT EXISTS trial_daily_counts (
                    day_utc TEXT PRIMARY KEY,
                    count INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS trial_ingest_daily_counts (
                    day_utc TEXT PRIMARY KEY,
                    count INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS trial_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    feature TEXT NOT NULL,
                    cookie_hash TEXT,
                    fp_hash TEXT,
                    ip_hash TEXT NOT NULL,
                    state TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_trial_events_cookie ON trial_events(feature, cookie_hash);
                CREATE INDEX IF NOT EXISTS idx_trial_events_fp ON trial_events(feature, fp_hash);
                CREATE INDEX IF NOT EXISTS idx_trial_events_ip ON trial_events(feature, ip_hash);

                CREATE TABLE IF NOT EXISTS trial_speech_grants (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    id_type TEXT NOT NULL,
                    id_hash TEXT NOT NULL,
                    text_hash TEXT NOT NULL,
                    language_code TEXT NOT NULL,
                    used INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_trial_speech_lookup
                    ON trial_speech_grants(id_type, id_hash, text_hash, language_code);
                """
            )
            self._migrate_legacy_usage(conn)
        finally:
            conn.close()

    def _migrate_legacy_usage(self, conn: sqlite3.Connection) -> None:
        """Carry one-use rows from the earlier 1-query trial into trial_events (once)."""
        done = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'trial_usage_migrated'"
        ).fetchone()
        if done:
            return
        rows = conn.execute(
            "SELECT feature, id_type, id_hash, state, created_at FROM trial_usage"
        ).fetchall()
        groups: dict[tuple, dict] = {}
        for feature, id_type, id_hash, state, created_at in rows:
            key = (feature, round(float(created_at), 3))
            g = groups.setdefault(key, {"cookie": None, "fp": None, "ip": None, "state": state, "t": created_at})
            g[id_type] = id_hash
        for (feature, _t), g in groups.items():
            conn.execute(
                "INSERT INTO trial_events(feature, cookie_hash, fp_hash, ip_hash, state, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (feature, g["cookie"], g["fp"], g["ip"] or "", g["state"], g["t"]),
            )
        conn.execute("CREATE TABLE IF NOT EXISTS trial_usage_migrated (done INTEGER)")

    def limit_for(self, feature: str) -> int:
        if feature in UPLOAD_FEATURES:
            return 1
        return max(1, int(self._settings.trial_queries_per_feature))

    def _count_for_signal(self, conn: sqlite3.Connection, feature: str, id_type: str, id_hash: str) -> int:
        column = {"cookie": "cookie_hash", "fp": "fp_hash", "ip": "ip_hash"}[id_type]
        row = conn.execute(
            f"SELECT COUNT(*) FROM trial_events WHERE feature = ? AND {column} = ?",
            (feature, id_hash),
        ).fetchone()
        return int(row[0]) if row else 0

    def used_count(self, feature: str, identities: TrialIdentities, conn: sqlite3.Connection | None = None) -> int:
        """Machine used count = MAX over its cookie, fingerprint, and IP signal counts."""
        own = conn is None
        if conn is None:
            conn = self._connect()
        try:
            return max(self._count_for_signal(conn, feature, t, h) for t, h in identities.pairs())
        finally:
            if own:
                conn.close()

    def hash_id(self, namespace: str, value: str) -> str:
        msg = f"{namespace}:{value}".encode("utf-8")
        return hmac.new(self._key, msg, hashlib.sha256).hexdigest()

    def sign_cookie(self, trial_id: str) -> str:
        sig = hmac.new(self._key, f"cookie:{trial_id}".encode("utf-8"), hashlib.sha256).hexdigest()
        return f"{trial_id}.{sig}"

    def verify_cookie(self, raw: str | None) -> str | None:
        if not raw or "." not in raw:
            return None
        trial_id, sig = raw.split(".", 1)
        if not _COOKIE_ID_RE.match(trial_id):
            return None
        expected = hmac.new(self._key, f"cookie:{trial_id}".encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            return None
        return trial_id

    def mint_cookie(self) -> tuple[str, str]:
        trial_id = secrets.token_hex(16)
        return trial_id, self.sign_cookie(trial_id)

    def identities_for(self, request: Request, trial_id: str | None = None) -> TrialIdentities:
        cid = trial_id if trial_id is not None else self.verify_cookie(request.cookies.get(TRIAL_COOKIE_NAME))
        cookie_hash = self.hash_id("cookie", cid) if cid else None
        raw_fp = request.headers.get(FINGERPRINT_HEADER, "").strip()
        fp_hash = self.hash_id("fp", raw_fp.lower()) if _FP_RE.match(raw_fp) else None
        ip = extract_client_ip(request, self._settings.trusted_proxy_hops)
        ip_hash = self.hash_id("ip", ip)
        return TrialIdentities(cookie_hash=cookie_hash, fp_hash=fp_hash, ip_hash=ip_hash)

    def check_ip_burst(self, ip_hash: str) -> None:
        now = time.monotonic()
        window = float(self._settings.trial_ip_burst_window_sec)
        limit = self._settings.trial_ip_burst_limit
        with self._lock:
            bucket = self._burst.get(ip_hash)
            if bucket is None:
                bucket = deque()
                self._burst[ip_hash] = bucket
            cutoff = now - window
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= limit:
                logger.info("trial_event action=burst_blocked feature=any status=429")
                raise BookBankError(
                    "trial_rate_limited",
                    "Too many trial requests from this network. Please wait a minute and try again.",
                    429,
                )
            bucket.append(now)
            if len(self._burst) > 4096:
                stale = [k for k, q in self._burst.items() if not q or q[-1] <= cutoff]
                for k in stale:
                    del self._burst[k]

    def _today_utc(self) -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d")

    def feature_used(self, feature: str, identities: TrialIdentities) -> bool:
        """True when the machine has no remaining uses of this feature."""
        return self.used_count(feature, identities) >= self.limit_for(feature)

    def status_for(self, identities: TrialIdentities, active: bool) -> dict:
        limit = self.limit_for("bookbank")
        features = {}
        conn = self._connect()
        try:
            for feat in CORE_FEATURES:
                used = self.used_count(feat, identities, conn)
                features[feat] = {
                    "used": used >= limit,
                    "used_count": min(used, limit),
                    "remaining": max(0, limit - used),
                    "limit": limit,
                }
            uploads = {}
            for feat in UPLOAD_FEATURES:
                used = self.used_count(feat, identities, conn)
                uploads[feat] = {"used": used >= 1, "remaining": 0 if used >= 1 else 1, "limit": 1}
            dictate_used = self.used_count("dictate", identities, conn)
            row = conn.execute(
                "SELECT count FROM trial_daily_counts WHERE day_utc = ?",
                (self._today_utc(),),
            ).fetchone()
            daily_used = int(row[0]) if row else 0
        finally:
            conn.close()
        return {
            "enabled": bool(self._settings.trial_enabled and self._settings.access_secret),
            "active": active,
            "queries_per_feature": limit,
            "features": features,
            "uploads": uploads,
            "dictations_used": dictate_used,
            "global_cap_reached": daily_used >= self._settings.trial_global_daily_cap,
            "limits": {
                "max_text_chars": self._settings.trial_max_text_chars,
                "max_upload_bytes": self._settings.trial_max_upload_bytes,
                "max_audio_bytes": self._settings.trial_max_audio_bytes,
                "max_audio_seconds": 30,
                "book_max_bytes": self._settings.trial_book_max_bytes,
                "book_max_chunks": self._settings.trial_book_max_chunks,
                "book_ttl_hours": self._settings.trial_book_ttl_hours,
            },
        }

    def reserve(self, feature: str, identities: TrialIdentities, *, check_burst: bool = True) -> Reservation:
        if check_burst:
            self.check_ip_burst(identities.ip_hash)
        pairs = identities.pairs()
        day = self._today_utc()
        if feature in DAILY_FEATURES:
            daily_kind = "query"
        elif feature in UPLOAD_FEATURES:
            daily_kind = "ingest"
        else:
            daily_kind = ""
        limit = self.limit_for(feature)
        now = time.time()
        hashes = {"cookie": None, "fp": None, "ip": identities.ip_hash}
        for id_type, id_hash in pairs:
            hashes[id_type] = id_hash
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            if feature == "dictate":
                # At most one dictation per परिस्थिति query.
                answers = self.used_count("situation", identities, conn)
                dictated = self.used_count("dictate", identities, conn)
                if answers >= limit or dictated >= limit or dictated > answers:
                    conn.execute("ROLLBACK")
                    logger.info("trial_event action=quota_blocked feature=dictate status=429")
                    if answers >= limit:
                        msg = (
                            f"You have used all {limit} free परिस्थिति (Situation) queries on this machine. "
                            "Enter the access secret for unlimited access."
                        )
                    else:
                        msg = (
                            "Trial mode allows one dictation per परिस्थिति query. "
                            "Send your current situation first, or type it instead."
                        )
                    raise BookBankError("trial_quota_exceeded", msg, 429)
            else:
                used = self.used_count(feature, identities, conn)
                if used >= limit:
                    conn.execute("ROLLBACK")
                    logger.info("trial_event action=quota_blocked feature=%s status=429", feature)
                    label = FEATURE_LABELS.get(feature, feature)
                    if feature in UPLOAD_FEATURES:
                        message = (
                            f"You have already added your 1 {label} on this machine. "
                            "Deleting it does not give the upload back. Enter the access secret for full access."
                        )
                    else:
                        message = (
                            f"You have used all {limit} free trial queries for {label} on this machine. "
                            "Enter the access secret for unlimited access."
                        )
                    raise BookBankError("trial_quota_exceeded", message, 429)
            if daily_kind:
                table = "trial_daily_counts" if daily_kind == "query" else "trial_ingest_daily_counts"
                cap = (
                    self._settings.trial_global_daily_cap
                    if daily_kind == "query"
                    else self._settings.trial_global_daily_ingest_cap
                )
                row = conn.execute(f"SELECT count FROM {table} WHERE day_utc = ?", (day,)).fetchone()
                current = int(row[0]) if row else 0
                if current >= cap:
                    conn.execute("ROLLBACK")
                    logger.info("trial_event action=global_cap_blocked feature=%s status=429", feature)
                    what = "trial queries" if daily_kind == "query" else "trial book uploads"
                    raise BookBankError(
                        "trial_global_cap",
                        f"Today's free {what} capacity has been reached across all visitors. "
                        "Please try again tomorrow or enter the access secret.",
                        429,
                    )
                conn.execute(
                    f"INSERT INTO {table}(day_utc, count) VALUES (?, 1) "
                    "ON CONFLICT(day_utc) DO UPDATE SET count = count + 1",
                    (day,),
                )
            cur = conn.execute(
                "INSERT INTO trial_events(feature, cookie_hash, fp_hash, ip_hash, state, created_at) "
                "VALUES (?, ?, ?, ?, 'reserved', ?)",
                (feature, hashes["cookie"], hashes["fp"], hashes["ip"], now),
            )
            event_id = int(cur.lastrowid)
            conn.execute("COMMIT")
            logger.info("trial_event action=reserved feature=%s status=200", feature)
            return Reservation(
                feature=feature,
                pairs=pairs,
                day_utc=day,
                daily_kind=daily_kind,
                event_id=event_id,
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

    def confirm(self, reservation: Reservation) -> None:
        conn = self._connect()
        try:
            conn.execute(
                "UPDATE trial_events SET state = 'consumed' WHERE id = ? AND state = 'reserved'",
                (reservation.event_id,),
            )
            logger.info("trial_event action=consumed feature=%s status=200", reservation.feature)
        finally:
            conn.close()

    def refund(self, reservation: Reservation) -> None:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.execute(
                "DELETE FROM trial_events WHERE id = ? AND state = 'reserved'",
                (reservation.event_id,),
            )
            if reservation.daily_kind and cur.rowcount > 0:
                table = "trial_daily_counts" if reservation.daily_kind == "query" else "trial_ingest_daily_counts"
                conn.execute(
                    f"UPDATE {table} SET count = MAX(0, count - 1) WHERE day_utc = ?",
                    (reservation.day_utc,),
                )
            conn.execute("COMMIT")
            logger.info("trial_event action=refunded feature=%s status=502", reservation.feature)
        finally:
            conn.close()

    def grant_translation_speech(
        self,
        identities: TrialIdentities,
        translated_text: str,
        language_code: str,
    ) -> None:
        """Allow 1 default-voice TTS call for this machine's completed translation."""
        text_hash = self.hash_id("tts", (translated_text or "").strip())
        lang = (language_code or "").strip()
        now = time.time()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            for id_type, id_hash in identities.pairs():
                conn.execute(
                    "INSERT INTO trial_speech_grants(id_type, id_hash, text_hash, language_code, used, created_at) "
                    "VALUES (?, ?, ?, ?, 0, ?)",
                    (id_type, id_hash, text_hash, lang, now),
                )
            conn.execute("COMMIT")
        finally:
            conn.close()

    def reserve_translation_speech(
        self,
        identities: TrialIdentities,
        text: str,
        language_code: str,
        speaker: str,
    ) -> tuple[str, str]:
        """Validate and atomically claim the 1 allowed default-voice TTS call."""
        self.check_ip_burst(identities.ip_hash)
        lang = (language_code or "").strip()
        allowed_default = default_voice_for(lang)
        chosen = (speaker or "").strip()
        if chosen and allowed_default and chosen != allowed_default:
            raise BookBankError(
                "trial_forbidden",
                "Trial mode uses the default voice only. Enter the access secret to switch voices.",
                403,
            )
        text_hash = self.hash_id("tts", (text or "").strip())
        pairs = identities.pairs()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            # Each successful translation grants one default-voice audio. Grants are rows
            # per signal; count grants and used grants per signal and take the MAX across
            # signals so clearing cookies does not unlock extra audio.
            grants_max = 0
            used_max = 0
            for id_type, id_hash in pairs:
                rows = conn.execute(
                    "SELECT used FROM trial_speech_grants "
                    "WHERE id_type = ? AND id_hash = ? AND text_hash = ? AND language_code = ?",
                    (id_type, id_hash, text_hash, lang),
                ).fetchall()
                grants_max = max(grants_max, len(rows))
                used_max = max(used_max, sum(1 for (used,) in rows if used))
            if grants_max == 0:
                conn.execute("ROLLBACK")
                raise BookBankError(
                    "trial_forbidden",
                    "Trial audio is only available for your own trial translations.",
                    403,
                )
            if used_max >= grants_max:
                conn.execute("ROLLBACK")
                raise BookBankError(
                    "trial_quota_exceeded",
                    "Audio for this trial translation has already been generated.",
                    429,
                )
            # Claim one unused grant row per signal (insert a used marker if a signal lacks rows).
            for id_type, id_hash in pairs:
                row = conn.execute(
                    "SELECT id FROM trial_speech_grants "
                    "WHERE id_type = ? AND id_hash = ? AND text_hash = ? AND language_code = ? AND used = 0 "
                    "ORDER BY id ASC LIMIT 1",
                    (id_type, id_hash, text_hash, lang),
                ).fetchone()
                if row is not None:
                    conn.execute("UPDATE trial_speech_grants SET used = 1 WHERE id = ?", (row[0],))
                else:
                    conn.execute(
                        "INSERT INTO trial_speech_grants(id_type, id_hash, text_hash, language_code, used, created_at) "
                        "VALUES (?, ?, ?, ?, 1, ?)",
                        (id_type, id_hash, text_hash, lang, time.time()),
                    )
            conn.execute("COMMIT")
            return text_hash, lang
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

    def refund_translation_speech(self, identities: TrialIdentities, text_hash: str, lang: str) -> None:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            for id_type, id_hash in identities.pairs():
                row = conn.execute(
                    "SELECT id FROM trial_speech_grants "
                    "WHERE id_type = ? AND id_hash = ? AND text_hash = ? AND language_code = ? AND used = 1 "
                    "ORDER BY id DESC LIMIT 1",
                    (id_type, id_hash, text_hash, lang),
                ).fetchone()
                if row is not None:
                    conn.execute("UPDATE trial_speech_grants SET used = 0 WHERE id = ?", (row[0],))
            conn.execute("COMMIT")
        finally:
            conn.close()


def is_owner(request: Request, settings: Settings) -> bool:
    secret = settings.access_secret
    if not secret:
        return True
    supplied = request.headers.get("x-access-secret", "")
    return hmac.compare_digest(supplied.encode("utf-8"), secret.encode("utf-8"))


def get_trial_store(request: Request) -> TrialStore:
    return request.app.state.trial


def resolve_access(
    request: Request,
    settings: Settings,
    *,
    allow_trial: bool = False,
    allow_judge: bool = False,
) -> str:
    """Authorize a route. Returns 'owner', 'judge', or 'trial'."""
    if is_owner(request, settings):
        return "owner"
    judge_store = getattr(request.app.state, "judge", None)
    if judge_store is not None:
        from app.judge import JUDGE_COOKIE_NAME
        if judge_store.verify_cookie(request.cookies.get(JUDGE_COOKIE_NAME)):
            if not allow_judge:
                raise BookBankError(
                    "judge_forbidden",
                    "This action is not available in judge mode.",
                    403,
                )
            return "judge"
    if not settings.trial_enabled:
        raise BookBankError("unauthorized", "Access secret is required.", 401)
    store = get_trial_store(request)
    trial_id = store.verify_cookie(request.cookies.get(TRIAL_COOKIE_NAME))
    if not trial_id:
        raise BookBankError("unauthorized", "Access secret is required.", 401)
    if not allow_trial:
        raise BookBankError(
            "trial_forbidden",
            "This action is not available in trial mode. Enter the access secret for full access.",
            403,
        )
    return "trial"


def require_access_or_trial(request: Request, settings: Settings, *, allow_trial: bool) -> bool:
    """Authorize a route. Returns True if running in trial mode, False if owner mode."""
    return resolve_access(request, settings, allow_trial=allow_trial, allow_judge=False) == "trial"


def run_with_trial_reservation(
    request: Request,
    feature: str,
    fn: Callable[[], dict],
    *,
    check_burst: bool = True,
) -> dict:
    """Reserve a trial feature slot, run fn(), confirm on success, refund on 5xx/unexpected error."""
    store = get_trial_store(request)
    identities = store.identities_for(request)
    reservation = store.reserve(feature, identities, check_burst=check_burst)
    try:
        result = fn()
    except BookBankError as exc:
        if exc.status >= 500:
            store.refund(reservation)
        else:
            # 4xx client/validation error after reserve (e.g. empty page OCR) — refund so user isn't penalized
            store.refund(reservation)
        raise
    except Exception:
        store.refund(reservation)
        raise
    store.confirm(reservation)
    return result


def register_trial_routes(app: FastAPI, settings: Settings, store: TrialStore) -> None:
    @app.get("/api/trial/status")
    def trial_status(request: Request) -> JSONResponse:
        if is_owner(request, settings):
            return JSONResponse(
                {
                    "enabled": bool(settings.trial_enabled and settings.access_secret),
                    "active": False,
                    "owner": True,
                },
                headers={"Cache-Control": "no-store"},
            )
        trial_id = store.verify_cookie(request.cookies.get(TRIAL_COOKIE_NAME))
        identities = store.identities_for(request, trial_id=trial_id)
        payload = store.status_for(identities, active=bool(trial_id))
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

    @app.post("/api/trial/start")
    def trial_start(request: Request) -> JSONResponse:
        if not settings.access_secret:
            return JSONResponse(
                {"enabled": False, "active": False, "owner": True},
                headers={"Cache-Control": "no-store"},
            )
        if not settings.trial_enabled:
            raise BookBankError("trial_disabled", "Free trial mode is currently disabled.", 403)
        existing = store.verify_cookie(request.cookies.get(TRIAL_COOKIE_NAME))
        if existing:
            trial_id = existing
            signed = None
        else:
            trial_id, signed = store.mint_cookie()
        identities = store.identities_for(request, trial_id=trial_id)
        store.check_ip_burst(identities.ip_hash)
        payload = store.status_for(identities, active=True)
        response = JSONResponse(payload, headers={"Cache-Control": "no-store"})
        if signed is not None:
            response.set_cookie(
                key=TRIAL_COOKIE_NAME,
                value=signed,
                max_age=TRIAL_COOKIE_MAX_AGE,
                httponly=True,
                secure=is_https_request(request),
                samesite="strict",
                path="/",
            )
        logger.info("trial_event action=started feature=none status=200")
        return response


def install_api_access_middleware(app: FastAPI, settings: Settings, store: TrialStore) -> None:
    """Default-deny /api/* middleware enforcing owner secret or allowlisted trial routes."""

    @app.middleware("http")
    async def protect_api(request: Request, call_next):
        path = request.url.path
        if path == "/api" or path.startswith("/api/"):
            if not is_owner(request, settings):
                method = request.method.upper()
                judge_store = getattr(request.app.state, "judge", None)
                from app.judge import JUDGE_COOKIE_NAME, judge_route_allowed
                if (method, path) in (
                    ("GET", "/api/judge/status"),
                    ("POST", "/api/judge/login"),
                    ("POST", "/api/judge/logout"),
                ):
                    pass
                elif judge_store is not None and judge_store.verify_cookie(request.cookies.get(JUDGE_COOKIE_NAME)):
                    if not judge_route_allowed(method, path):
                        return JSONResponse(
                            status_code=403,
                            content={
                                "error": {
                                    "code": "judge_forbidden",
                                    "message": "This action is not available in judge mode.",
                                }
                            },
                            headers={"Cache-Control": "no-store"},
                        )
                elif settings.trial_enabled and (method, path) in (
                    ("GET", "/api/trial/status"),
                    ("POST", "/api/trial/start"),
                ):
                    pass
                elif settings.trial_enabled and store.verify_cookie(request.cookies.get(TRIAL_COOKIE_NAME)):
                    if not trial_route_allowed(method, path):
                        return JSONResponse(
                            status_code=403,
                            content={
                                "error": {
                                    "code": "trial_forbidden",
                                    "message": "This action is not available in trial mode. Enter the access secret for full access.",
                                }
                            },
                            headers={"Cache-Control": "no-store"},
                        )
                else:
                    return JSONResponse(
                        status_code=401,
                        content={"error": {"code": "unauthorized", "message": "Access secret is required."}},
                        headers={"Cache-Control": "no-store"},
                    )
        response: Response = await call_next(request)
        if path == "/api" or path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response
