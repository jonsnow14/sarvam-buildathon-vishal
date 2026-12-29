"""Fetch a public http(s) link for the विद्यामित्र book index.

PDF bytes go through the PDF extractor. HTML and plain text become one
document with source kind `link`. Private, loopback, and link-local
addresses are rejected before the request, including on each redirect.
"""

from __future__ import annotations

import ipaddress
import socket
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse, urlunparse

import httpx

from app.bookbank.errors import BookBankError
from app.bookbank.extract import MAX_UPLOAD_BYTES

_REDIRECTS = {301, 302, 303, 307, 308}
_MAX_REDIRECTS = 3
_BLOCKED_SUFFIXES = (".local", ".internal", ".localhost")


@dataclass(frozen=True)
class Fetched:
    url: str
    body: bytes
    content_type: str


def validate_public_http_url(url: str) -> str:
    parsed = urlparse(url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise BookBankError("invalid_url", "Use an http or https link.", 400)
    if parsed.username or parsed.password:
        raise BookBankError(
            "invalid_url",
            "The link must not include a username or password.",
            400,
        )
    _assert_public(parsed.hostname)
    path = parsed.path or "/"
    return urlunparse((parsed.scheme, parsed.netloc, path, "", parsed.query, ""))


def fetch_url(url: str, max_bytes: int | None = None) -> Fetched:
    current = validate_public_http_url(url)
    try:
        with httpx.Client(timeout=20.0, follow_redirects=False) as client:
            for _ in range(_MAX_REDIRECTS + 1):
                with client.stream(
                    "GET",
                    current,
                    headers={"User-Agent": "Vidyamitra/1.0"},
                ) as response:
                    if response.status_code in _REDIRECTS:
                        location = response.headers.get("location")
                        if not location:
                            raise BookBankError(
                                "fetch_failed",
                                "The link redirected without a destination.",
                                502,
                            )
                        current = validate_public_http_url(urljoin(current, location))
                        continue
                    if response.status_code != 200:
                        raise BookBankError(
                            "fetch_failed",
                            f"The link returned HTTP {response.status_code}.",
                            502,
                        )
                    body = _read_limited(response, max_bytes)
                    content_type = response.headers.get("content-type", "")
                    return Fetched(str(response.url), body, content_type)
    except BookBankError:
        raise
    except httpx.HTTPError as exc:
        raise BookBankError("fetch_failed", "The link could not be fetched.", 502) from exc
    raise BookBankError("fetch_failed", "The link redirected too many times.", 502)


def looks_like_pdf(url: str, content_type: str, body: bytes) -> bool:
    media = content_type.split(";", 1)[0].strip().lower()
    path = urlparse(url).path.lower()
    return media == "application/pdf" or path.endswith(".pdf") or body.startswith(b"%PDF")


def html_to_text(data: bytes, content_type: str) -> tuple[str, str]:
    charset = _charset(content_type)
    try:
        raw = data.decode(charset)
    except (LookupError, UnicodeDecodeError):
        raw = data.decode("utf-8", errors="replace")
    parser = _HTMLText()
    parser.feed(raw)
    parser.close()
    text = parser.text()
    if not text:
        raise BookBankError("empty_book", "The link has no text to index.", 400)
    return text, parser.title()


def _assert_public(hostname: str) -> None:
    host = hostname.strip().lower().rstrip(".")
    if host == "localhost" or host.endswith(_BLOCKED_SUFFIXES):
        raise BookBankError("blocked_url", "That address cannot be indexed.", 400)
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        if not ip.is_global:
            raise BookBankError("blocked_url", "That address cannot be indexed.", 400)
        return
    try:
        records = socket.getaddrinfo(host, None)
    except socket.gaierror as exc:
        raise BookBankError("fetch_failed", "The link could not be resolved.", 502) from exc
    if not records:
        raise BookBankError("fetch_failed", "The link could not be resolved.", 502)
    for record in records:
        resolved = ipaddress.ip_address(record[4][0])
        if not resolved.is_global:
            raise BookBankError("blocked_url", "That address cannot be indexed.", 400)


def _read_limited(response: httpx.Response, max_bytes: int | None = None) -> bytes:
    chunks: list[bytes] = []
    size = 0
    for chunk in response.iter_bytes():
        size += len(chunk)
        limit = MAX_UPLOAD_BYTES if max_bytes is None else min(MAX_UPLOAD_BYTES, max_bytes)
        if size > limit:
            if max_bytes is not None and limit == max_bytes and max_bytes < MAX_UPLOAD_BYTES:
                raise BookBankError(
                    "trial_file_too_large",
                    f"Trial mode limits a linked file to {max_bytes // (1024 * 1024)} MB.",
                    413,
                )
            raise BookBankError("file_too_large", "The link is larger than 25 MB.", 400)
        chunks.append(chunk)
    body = b"".join(chunks)
    if not body:
        raise BookBankError("empty_upload", "The link is empty.", 400)
    return body


def _charset(content_type: str) -> str:
    for part in content_type.split(";")[1:]:
        key, _, value = part.strip().partition("=")
        if key.lower() == "charset" and value:
            return value.strip().strip('"').strip("'")
    return "utf-8"


class _HTMLText(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip = 0
        self._parts: list[str] = []
        self._in_title = False
        self._title_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in {"script", "style", "noscript"}:
            self._skip += 1
        if tag == "title" and self._skip == 0:
            self._in_title = True
        if tag in {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "tr"}:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "noscript"} and self._skip:
            self._skip -= 1
        if tag == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        if self._in_title:
            self._title_parts.append(data)
        self._parts.append(data)

    def text(self) -> str:
        return "\n".join(line.strip() for line in "".join(self._parts).splitlines() if line.strip())

    def title(self) -> str:
        return " ".join("".join(self._title_parts).split())
