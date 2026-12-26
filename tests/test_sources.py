import os
import socket

os.environ.setdefault("SARVAM_API_KEY", "test-key-not-a-secret")

import pytest
from fastapi.testclient import TestClient

from app.bookbank.errors import BookBankError
from app.bookbank.fetch import Fetched, validate_public_http_url
from app.main import create_app
from app.settings import Settings
from tests.test_phase2 import DirectionalEmbedder, forbid_ocr, text_pdf


def _settings(tmp_path) -> Settings:
    return Settings(
        api_subscription_key="test-key-not-a-secret",
        access_secret="",
        bookbank_min_score=0.45,
        page_cap=20,
        data_dir=tmp_path,
        host="127.0.0.1",
        port=8000,
    )


def _client(tmp_path, fetcher):
    app = create_app(_settings(tmp_path), embedder=DirectionalEmbedder(), ocr=forbid_ocr, fetcher=fetcher)
    return TestClient(app)


def test_retrieval_returns_pdf_copy_and_online_link(tmp_path):
    pdf_url = "https://books.example/river.pdf"
    page_url = "https://books.example/river"

    def fetcher(url: str) -> Fetched:
        if url == pdf_url:
            return Fetched(pdf_url, text_pdf("The river floods the lower fields in the pdf copy."), "application/pdf")
        if url == page_url:
            html = (
                b"<html><head><title>Online River</title></head>"
                b"<body><p>The river floods the lower fields on the linked page.</p>"
                b"<script>secret token</script></body></html>"
            )
            return Fetched(page_url, html, "text/html; charset=utf-8")
        raise AssertionError(url)

    client = _client(tmp_path, fetcher)
    pdf = client.post("/api/bookbank/links", json={"url": pdf_url})
    assert pdf.status_code == 200
    assert pdf.json()["source_kind"] == "pdf"
    assert pdf.json()["source_url"] == pdf_url

    page = client.post("/api/bookbank/links", json={"url": page_url})
    assert page.status_code == 200
    assert page.json()["source_kind"] == "link"
    assert page.json()["title"] == "Online River"
    assert page.json()["source_url"] == page_url

    spans = client.post("/api/bookbank/retrieve", json={"query": "floods"}).json()["spans"]
    kinds = {span["source_kind"] for span in spans}
    urls = {span["source_url"] for span in spans}
    assert kinds == {"pdf", "link"}
    assert urls == {pdf_url, page_url}
    assert all(span["score"] >= 0.45 for span in spans)
    assert all("secret" not in span["text"] for span in spans)
    assert any("pdf copy" in span["text"] for span in spans)
    assert any("linked page" in span["text"] for span in spans)


def test_uploaded_pdf_copy_is_retrieved(tmp_path):
    def fetcher(_url: str) -> Fetched:
        raise AssertionError("a file upload must not fetch a link")

    client = _client(tmp_path, fetcher)
    uploaded = client.post(
        "/api/bookbank/books",
        files={"file": ("copy.pdf", text_pdf("Millet grows in the dry fields."), "application/pdf")},
        data={"title": "Millet"},
    )
    assert uploaded.status_code == 200
    assert uploaded.json()["source_kind"] == "pdf"
    assert uploaded.json()["source_url"] == ""
    spans = client.post("/api/bookbank/retrieve", json={"query": "millet"}).json()["spans"]
    assert spans[0]["title"] == "Millet"
    assert spans[0]["source_kind"] == "pdf"
    assert "Millet" in spans[0]["text"] or "millet" in spans[0]["text"].lower()


def test_private_and_non_http_links_are_rejected(monkeypatch):
    with pytest.raises(BookBankError) as file_url:
        validate_public_http_url("file:///tmp/book.pdf")
    assert file_url.value.code == "invalid_url"

    with pytest.raises(BookBankError) as loopback:
        validate_public_http_url("http://127.0.0.1/book.pdf")
    assert loopback.value.code == "blocked_url"

    def private_dns(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.1.1.1", 0))]

    monkeypatch.setattr("app.bookbank.fetch.socket.getaddrinfo", private_dns)
    with pytest.raises(BookBankError) as private:
        validate_public_http_url("https://intranet.example/book.pdf")
    assert private.value.code == "blocked_url"
