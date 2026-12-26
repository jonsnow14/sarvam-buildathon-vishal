import os
from io import BytesIO
from types import SimpleNamespace

os.environ.setdefault("SARVAM_API_KEY", "test-key-not-a-secret")

import numpy as np
from fastapi.testclient import TestClient
from pypdf import PdfReader, PdfWriter

from app.bookbank.chunk import PageText, chunk_pages
from app.bookbank.embed import SarvamEmbedder, document_input, query_input
from app.bookbank.ocr import pages_from_results
from app.main import create_app
from app.settings import Settings


class DirectionalEmbedder:
    """Parallel vectors score 1. An orthogonal query scores 0, under the 0.45 cutoff."""

    def embed_documents(self, title: str, texts: list[str]) -> list[list[float]]:
        return [[1.0, 0.0, 0.0, 0.0] for _ in texts]

    def embed_query(self, text: str) -> list[float]:
        if text.startswith("miss"):
            return [0.0, 1.0, 0.0, 0.0]
        return [1.0, 0.0, 0.0, 0.0]


def settings(tmp_path, secret: str = "") -> Settings:
    return Settings(
        api_subscription_key="test-key-not-a-secret",
        access_secret=secret,
        bookbank_min_score=0.45,
        page_cap=20,
        data_dir=tmp_path,
        host="127.0.0.1",
        port=8000,
    )


def blank_pdf(pages: int) -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=72, height=72)
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def text_pdf(sentence: str) -> bytes:
    safe = sentence.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    content = f"BT /F1 18 Tf 72 720 Td ({safe}) Tj ET".encode("ascii")
    objects = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj\n",
        b"4 0 obj << /Length %d >> stream\n" % len(content) + content + b"\nendstream endobj\n",
        b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(len(out))
        out.extend(obj)
    xref = len(out)
    out.extend(f"xref\n0 {len(offsets)}\n".encode())
    out.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        out.extend(f"{offset:010d} 00000 n \n".encode())
    out.extend(
        f"trailer << /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return bytes(out)


def forbid_ocr(*_args, **_kwargs):
    raise AssertionError("OCR should not run for a text file or a text-layer PDF")


def client_for(tmp_path, ocr, secret: str = ""):
    app = create_app(settings(tmp_path, secret), embedder=DirectionalEmbedder(), ocr=ocr)
    return TestClient(app)


def test_chunk_spans_match_page_text():
    page = "alpha " * 400
    passages = chunk_pages([PageText(page=3, text=page)])
    assert len(passages) > 1
    source = page.strip()
    for passage in passages:
        assert passage.page == 3
        assert passage.text == source[passage.span_start : passage.span_end]


def test_text_file_indexes_and_retrieval_respects_cutoff(tmp_path):
    client = client_for(tmp_path, forbid_ocr)
    response = client.post(
        "/api/bookbank/books",
        files={"file": ("river.txt", b"The river floods the lower fields.", "text/plain")},
        data={"title": "River"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["title"] == "River"
    assert body["source_kind"] == "text"
    assert body["chunk_count"] == 1

    listed = client.get("/api/bookbank/books")
    assert listed.status_code == 200
    assert listed.json()["books"][0]["chunk_count"] == 1

    hit = client.post("/api/bookbank/retrieve", json={"query": "floods"})
    assert hit.status_code == 200
    spans = hit.json()["spans"]
    assert len(spans) == 1
    assert spans[0]["title"] == "River"
    assert spans[0]["page"] == 1
    assert spans[0]["text"] == "The river floods the lower fields."
    assert spans[0]["score"] >= 0.45

    miss = client.post("/api/bookbank/retrieve", json={"query": "miss this topic"})
    assert miss.status_code == 200
    assert miss.json()["spans"] == []

    vector_file = tmp_path / "vectors.npy"
    assert vector_file.is_file()
    matrix = np.load(vector_file)
    assert matrix.shape == (1, 4)


def test_text_layer_pdf_skips_ocr(tmp_path):
    pdf = text_pdf("The river floods the lower fields.")
    extracted = PdfReader(BytesIO(pdf)).pages[0].extract_text() or ""
    assert "river" in extracted.lower()
    client = client_for(tmp_path, forbid_ocr)
    response = client.post(
        "/api/bookbank/books",
        files={"file": ("fields.pdf", pdf, "application/pdf")},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["source_kind"] == "pdf"
    assert body["title"] == "fields"
    hit = client.post("/api/bookbank/retrieve", json={"query": "fields"})
    span = hit.json()["spans"][0]
    assert span["page"] == 1
    assert "river" in span["text"].lower()


def test_scanned_pdf_uses_ocr_and_keeps_title_and_page(tmp_path):
    def ocr(data, filename, language):
        assert data.startswith(b"%PDF")
        assert filename == "scan.pdf"
        return [PageText(page=2, text="The scan says the river floods the lower fields.")]

    client = client_for(tmp_path, ocr)
    response = client.post(
        "/api/bookbank/books",
        files={"file": ("scan.pdf", blank_pdf(1), "application/pdf")},
        data={"title": "Scan"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["source_kind"] == "ocr"
    assert body["title"] == "Scan"
    hit = client.post("/api/bookbank/retrieve", json={"query": "scan"})
    span = hit.json()["spans"][0]
    assert span["title"] == "Scan"
    assert span["page"] == 2
    assert "scan says" in span["text"]


def test_text_layer_longer_than_the_cap_is_indexed(tmp_path):
    base = PdfReader(BytesIO(text_pdf("The river floods the lower fields in this long digital copy.")))
    writer = PdfWriter()
    for _ in range(21):
        writer.add_page(base.pages[0])
    buffer = BytesIO()
    writer.write(buffer)
    client = client_for(tmp_path, forbid_ocr)
    response = client.post(
        "/api/bookbank/books",
        files={"file": ("long.pdf", buffer.getvalue(), "application/pdf")},
        data={"title": "Long"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["source_kind"] == "pdf"
    assert body["chunk_count"] == 21


def test_page_cap_rejects_before_ocr(tmp_path):
    called = {"ocr": False}

    def ocr(*_args, **_kwargs):
        called["ocr"] = True
        return [PageText(page=1, text="should not be used")]

    client = client_for(tmp_path, ocr)
    response = client.post(
        "/api/bookbank/books",
        files={"file": ("long.pdf", blank_pdf(21), "application/pdf")},
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "too_many_pages"
    assert called["ocr"] is False


def test_delete_removes_the_book_from_retrieval(tmp_path):
    client = client_for(tmp_path, forbid_ocr)
    uploaded = client.post(
        "/api/bookbank/books",
        files={"file": ("note.txt", b"A short note about millet.", "text/plain")},
    )
    book_id = uploaded.json()["id"]
    deleted = client.delete(f"/api/bookbank/books/{book_id}")
    assert deleted.status_code == 200
    assert client.get("/api/bookbank/books").json()["books"] == []
    assert client.post("/api/bookbank/retrieve", json={"query": "millet"}).json()["spans"] == []
    missing = client.delete(f"/api/bookbank/books/{book_id}")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "not_found"


def test_access_secret_gates_api_routes(tmp_path):
    client = client_for(tmp_path, forbid_ocr, secret="local-secret")
    blocked = client.get("/api/bookbank/books")
    assert blocked.status_code == 401
    allowed = client.get("/api/bookbank/books", headers={"x-access-secret": "local-secret"})
    assert allowed.status_code == 200
    health = client.get("/health")
    assert health.status_code == 200


def test_embedder_posts_document_prefix(tmp_path, monkeypatch):
    assert document_input("River Tale", "water") == "title: River Tale | text: water"
    assert query_input("flood") == "task: search result | query: flood"
    captured = {}

    class FakeResponse:
        status_code = 200

        def json(self):
            return {"data": [{"index": 1, "embedding": [0.0, 4.0]}, {"index": 0, "embedding": [3.0, 0.0]}]}

    def fake_post(url, headers, json, timeout):
        captured["url"] = url
        captured["header"] = headers["api-subscription-key"]
        captured["body"] = json
        return FakeResponse()

    monkeypatch.setattr("app.bookbank.embed.httpx.post", fake_post)
    vectors = SarvamEmbedder(settings(tmp_path)).embed_documents("River", ["one", "two"])
    assert captured["url"] == "https://api.sarvam.ai/v2/embeddings"
    assert captured["header"] == "test-key-not-a-secret"
    assert captured["body"]["model"] == "embeddinggemma-2"
    assert captured["body"]["input"] == [
        "title: River | text: one",
        "title: River | text: two",
    ]
    assert vectors[0] == [1.0, 0.0]
    assert vectors[1] == [0.0, 1.0]


def test_parse_results_drop_page_furniture():
    header = SimpleNamespace(text="Running head", layout_tag="header", reading_order=1)
    body = SimpleNamespace(text="The river floods.", layout_tag="paragraph", reading_order=2)
    page = SimpleNamespace(page_num=4, blocks=[body, header])
    document = SimpleNamespace(pages=[page])
    results = SimpleNamespace(type="digitise", documents=[document])
    pages = pages_from_results(results)
    assert pages == [PageText(page=4, text="The river floods.")]
