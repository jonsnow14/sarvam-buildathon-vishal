"""Process settings.

The environment pins sarvam-105b and embeddinggemma-2. Phase 2 uses the
score cutoff and the page cap. The access secret is checked on /api routes
only when ACCESS_SECRET is set. An empty secret leaves loopback uploads open.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

CHAT_MODEL = "sarvam-105b"
EMBED_MODEL = "embeddinggemma-2"
TRANSLATE_MODEL = "sarvam-translate:v1"
TTS_MODEL = "bulbul:v4-pro"

_MISSING_KEY = (
    "SARVAM_API_KEY is required. Set it in the environment. "
    "The placeholder name is in .env.example."
)


def load_dotenv(path: Path) -> None:
    """Fill unset environment variables from a local file.

    An existing process environment wins, so a host can override .env.
    The file is optional. Values are never logged.
    """
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, value)


def require_api_key(value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise SystemExit(_MISSING_KEY)
    return cleaned


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


def _env_int(name: str, default: int, minimum: int = 0) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(minimum, value)


@dataclass(frozen=True)
class Settings:
    api_subscription_key: str
    access_secret: str
    bookbank_min_score: float
    page_cap: int
    data_dir: Path
    host: str
    port: int
    chat_model: str = CHAT_MODEL
    embed_model: str = EMBED_MODEL
    trial_enabled: bool = True
    trial_signing_key: str = ""
    trial_global_daily_cap: int = 300
    trial_queries_per_feature: int = 5
    trial_global_daily_ingest_cap: int = 20
    trial_book_max_bytes: int = 20 * 1024 * 1024
    trial_book_max_chunks: int = 1500
    trial_book_ttl_hours: int = 24
    trial_ip_burst_limit: int = 10
    trial_ip_burst_window_sec: int = 60
    trial_max_text_chars: int = 1500
    trial_max_upload_bytes: int = 2 * 1024 * 1024
    trial_max_audio_bytes: int = 2 * 1024 * 1024
    trial_max_output_tokens: int = 512
    trusted_proxy_hops: int = 1
    judge_access_code: str = ""
    judge_signing_key: str = ""
    judge_expires_at: str = ""
    judge_daily_cap: int = 500
    judge_daily_ingest_cap: int = 20
    judge_session_days: int = 7
    judge_login_max_failures: int = 5
    judge_login_window_sec: int = 900
    judge_book_max_bytes: int = 20 * 1024 * 1024
    judge_book_max_chunks: int = 1500
    judge_book_ttl_hours: int = 24
    judge_max_text_chars: int = 8000
    judge_max_upload_bytes: int = 20 * 1024 * 1024
    judge_max_audio_bytes: int = 10 * 1024 * 1024
    telemetry_enabled: bool = True


def get_settings() -> Settings:
    load_dotenv(ROOT / ".env")
    data_dir = Path(os.environ.get("DATA_DIR", str(ROOT / "data")))
    return Settings(
        api_subscription_key=require_api_key(os.environ.get("SARVAM_API_KEY", "")),
        access_secret=os.environ.get("ACCESS_SECRET", "").strip(),
        bookbank_min_score=float(os.environ.get("BOOKBANK_MIN_SCORE", "0.45")),
        page_cap=int(os.environ.get("BOOK_PAGE_CAP", "20")),
        data_dir=data_dir,
        host=os.environ.get("HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", "8000")),
        trial_enabled=_env_bool("TRIAL_ENABLED", True),
        trial_signing_key=os.environ.get("TRIAL_SIGNING_KEY", "").strip(),
        trial_global_daily_cap=_env_int("TRIAL_GLOBAL_DAILY_CAP", 300, minimum=1),
        trial_queries_per_feature=_env_int("TRIAL_QUERIES_PER_FEATURE", 5, minimum=1),
        trial_global_daily_ingest_cap=_env_int("TRIAL_GLOBAL_DAILY_INGEST_CAP", 20, minimum=1),
        trial_book_max_bytes=_env_int("TRIAL_BOOK_MAX_BYTES", 20 * 1024 * 1024, minimum=1024),
        trial_book_max_chunks=_env_int("TRIAL_BOOK_MAX_CHUNKS", 1500, minimum=1),
        trial_book_ttl_hours=_env_int("TRIAL_BOOK_TTL_HOURS", 24, minimum=1),
        trial_ip_burst_limit=_env_int("TRIAL_IP_BURST_LIMIT", 10, minimum=1),
        trial_ip_burst_window_sec=_env_int("TRIAL_IP_BURST_WINDOW_SEC", 60, minimum=1),
        trial_max_text_chars=_env_int("TRIAL_MAX_TEXT_CHARS", 1500, minimum=50),
        trial_max_upload_bytes=_env_int("TRIAL_MAX_UPLOAD_BYTES", 2 * 1024 * 1024, minimum=1024),
        trial_max_audio_bytes=_env_int("TRIAL_MAX_AUDIO_BYTES", 2 * 1024 * 1024, minimum=1024),
        trial_max_output_tokens=_env_int("TRIAL_MAX_OUTPUT_TOKENS", 512, minimum=64),
        trusted_proxy_hops=_env_int("TRUSTED_PROXY_HOPS", 1, minimum=0),
        judge_access_code=os.environ.get("JUDGE_ACCESS_CODE", "").strip(),
        judge_signing_key=os.environ.get("JUDGE_SIGNING_KEY", "").strip(),
        judge_expires_at=os.environ.get("JUDGE_EXPIRES_AT", "").strip(),
        judge_daily_cap=_env_int("JUDGE_DAILY_CAP", 500, minimum=1),
        judge_daily_ingest_cap=_env_int("JUDGE_DAILY_INGEST_CAP", 20, minimum=1),
        judge_session_days=_env_int("JUDGE_SESSION_DAYS", 7, minimum=1),
        judge_login_max_failures=_env_int("JUDGE_LOGIN_MAX_FAILURES", 5, minimum=1),
        judge_login_window_sec=_env_int("JUDGE_LOGIN_WINDOW_SEC", 900, minimum=60),
        judge_book_max_bytes=_env_int("JUDGE_BOOK_MAX_BYTES", 20 * 1024 * 1024, minimum=1024),
        judge_book_max_chunks=_env_int("JUDGE_BOOK_MAX_CHUNKS", 1500, minimum=1),
        judge_book_ttl_hours=_env_int("JUDGE_BOOK_TTL_HOURS", 24, minimum=1),
        judge_max_text_chars=_env_int("JUDGE_MAX_TEXT_CHARS", 8000, minimum=100),
        judge_max_upload_bytes=_env_int("JUDGE_MAX_UPLOAD_BYTES", 20 * 1024 * 1024, minimum=1024),
        judge_max_audio_bytes=_env_int("JUDGE_MAX_AUDIO_BYTES", 10 * 1024 * 1024, minimum=1024),
        telemetry_enabled=_env_bool("TELEMETRY_ENABLED", True),
    )
