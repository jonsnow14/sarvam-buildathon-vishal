"""One Sarvam client for the process.

Generation later uses CHAT_MODEL. Embeddings later use EMBED_MODEL through
POST /v2/embeddings, because this SDK build has no embeddings method.
Phase 1 constructs the client and does not call either model.
"""

from sarvamai import SarvamAI

from app.settings import CHAT_MODEL, EMBED_MODEL, Settings

__all__ = ["CHAT_MODEL", "EMBED_MODEL", "build_client"]


def build_client(settings: Settings) -> SarvamAI:
    return SarvamAI(
        api_subscription_key=settings.api_subscription_key,
        timeout=120,
    )
