"""Who is looking at the book index: the owner, or one trial machine.

Shared (owner) books have books.trial_owner = ''. A trial book stores the
HMAC hashes of the uploading machine's signed cookie, device fingerprint, and IP.

A trial book is visible to a trial request when the request's signed cookie
hash matches, or when BOTH its fingerprint hash and IP hash match. The
fingerprint is supplied by the client, so it only counts together with the IP.
Visibility deliberately does not use the IP alone, so strangers sharing a
Wi-Fi / NAT address never see each other's trial books. The owner never sees
trial books.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class BookScope:
    is_trial: bool = False
    is_judge: bool = False
    cookie_hash: str | None = None
    fp_hash: str | None = None
    ip_hash: str | None = None

    @property
    def owner_key(self) -> str:
        return self.cookie_hash or self.fp_hash or self.ip_hash or "trial"

    def owns(self, row) -> bool:
        cookie = row["trial_cookie_hash"] or ""
        fp = row["trial_fp_hash"] or ""
        ip = row["trial_ip_hash"] or ""
        if self.cookie_hash and cookie and cookie == self.cookie_hash:
            return True
        if self.fp_hash and self.ip_hash and fp and ip and fp == self.fp_hash and ip == self.ip_hash:
            return True
        return False


OWNER_SCOPE = BookScope()


# Request-scoped viewer for code paths that call BookIndex.retrieve indirectly
# (परिस्थिति calls self._index.retrieve). Default: owner view (shared books only).
from contextvars import ContextVar  # noqa: E402

current_scope: ContextVar[BookScope] = ContextVar("book_scope", default=OWNER_SCOPE)
