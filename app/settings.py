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
    )
