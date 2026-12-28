import io
import os
import struct
from types import SimpleNamespace

os.environ.setdefault("SARVAM_API_KEY", "test-key-not-a-secret")

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter

from app.bookbank.errors import BookBankError
from app.main import create_app
from app.services.explain import ExplanationRecord, ExplanationStore, remove_examples
from app.services.image_text import PageReader, check_page_file, detect_kind
from app.settings import Settings

PASSAGE = (
    "When you feel scattered, switch between focused and diffuse thinking. "
    "The diffuse mode lets the mind wander and connect ideas."
)
EXPLANATION = (
    "The passage says that attention works in two modes. Focused mode concentrates on one "
    "thing, and diffuse mode lets the mind wander so that ideas can connect."
)
EXAMPLE = "A student stuck on a maths problem goes for a walk, and the solution comes to mind on the way."

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 32


def tiff_bytes(pages: int) -> bytes:
    out = b"II*\x00" + struct.pack("<I", 8)
    offset = 8
    for i in range(pages):
        out += struct.pack("<H", 0)  # no entries
        offset += 6
        out += struct.pack("<I", offset if i < pages - 1 else 0)
    return out


def pdf_bytes(pages: int) -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


class FakeGenerator:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, messages, json_mode):
        self.calls.append({"messages": messages, "json_mode": json_mode})
        return self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]


class FakePageReader:
    def __init__(self, text="The page says that practice makes a skill steady."):
        self.text = text
        self.calls = []

    def __call__(self, data, language=""):
        self.calls.append((len(data), language))
        return self.text


class ForbiddenEmbedder:
    def embed_documents(self, title, texts):
        raise AssertionError("व्याख्या must not embed")

    def embed_query(self, text):
        raise AssertionError("व्याख्या must not search the book index")


def forbid(*_args, **_kwargs):
    raise AssertionError("must not be called")


def make_client(tmp_path, generator=None, page_reader=None, secret=""):
    settings = Settings(
        api_subscription_key="test-key-not-a-secret",
        access_secret=secret,
        bookbank_min_score=0.45,
        page_cap=20,
        data_dir=tmp_path,
        host="127.0.0.1",
        port=8000,
    )
    app = create_app(
        settings,
        embedder=ForbiddenEmbedder(),
        ocr=forbid,
        dictator=forbid,
        generator=generator or FakeGenerator([EXPLANATION]),
        page_reader=page_reader or FakePageReader(),
    )
    return TestClient(app), app


def headers(secret):
    return {"X-Access-Secret": secret} if secret else {}


def test_pasted_passage_returns_explanation_without_example(tmp_path):
    generator = FakeGenerator([EXPLANATION])
    client, _ = make_client(tmp_path, generator)
    response = client.post("/api/flows/explain", json={"text": PASSAGE})
    assert response.status_code == 200
    body = response.json()
    assert body["explanation"] == EXPLANATION
    assert body["passage"] == PASSAGE
    assert body["source"] == "pasted"
    assert body["model"] == "sarvam-105b"
    assert body["explanation_id"]
    assert "example" not in body
    assert len(generator.calls) == 1
    system = generator.calls[0]["messages"][0]["content"]
    assert "Do not include a real-life example" in system
    user = generator.calls[0]["messages"][1]["content"]
    assert "<passage>" in user and PASSAGE in user


def test_page_image_is_read_then_explained(tmp_path):
    generator = FakeGenerator([EXPLANATION])
    reader = FakePageReader()
    client, _ = make_client(tmp_path, generator, reader)
    response = client.post("/api/flows/explain", files={"file": ("page.png", PNG, "image/png")})
    assert response.status_code == 200
    body = response.json()
    assert body["source"] == "image"
    assert body["passage"] == reader.text
    assert body["explanation"] == EXPLANATION
    assert "example" not in body
    assert len(reader.calls) == 1
    assert len(generator.calls) == 1
    assert reader.text in generator.calls[0]["messages"][1]["content"]


def test_example_is_a_second_call_only_when_asked(tmp_path):
    generator = FakeGenerator([EXPLANATION, EXAMPLE])
    client, _ = make_client(tmp_path, generator)
    explained = client.post("/api/flows/explain", json={"text": PASSAGE}).json()
    assert len(generator.calls) == 1
    response = client.post("/api/flows/explain/" + explained["explanation_id"] + "/example")
    assert response.status_code == 200
    body = response.json()
    assert body["example"] == EXAMPLE
    assert body["explanation_id"] == explained["explanation_id"]
    assert len(generator.calls) == 2
    second = generator.calls[1]["messages"][1]["content"]
    assert PASSAGE in second
    assert EXPLANATION in second


def test_unknown_explanation_id_returns_404(tmp_path):
    generator = FakeGenerator([EXAMPLE])
    client, _ = make_client(tmp_path, generator)
    response = client.post("/api/flows/explain/does-not-exist/example")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "explanation_not_found"
    assert generator.calls == []


def test_example_written_by_the_model_is_removed_from_the_explanation(tmp_path):
    reply = EXPLANATION + " For example, a student might go for a walk.\n\nReal-life example:\nA cook tastes the soup."
    client, _ = make_client(tmp_path, FakeGenerator([reply]))
    body = client.post("/api/flows/explain", json={"text": PASSAGE}).json()
    assert body["explanation"] == EXPLANATION
    assert body["example_removed"] is True


def test_remove_examples_keeps_plain_explanation_and_hindi():
    assert remove_examples(EXPLANATION) == (EXPLANATION, False)
    hindi = "यह अनुच्छेद दो तरह के ध्यान की बात करता है। उदाहरण के लिए, छात्र टहलने जाता है।"
    cleaned, removed = remove_examples(hindi)
    assert removed is True
    assert cleaned == "यह अनुच्छेद दो तरह के ध्यान की बात करता है।"
    heading = "मुख्य विचार यह है।\n\n**उदाहरण:**\nकोई व्यक्ति"
    assert remove_examples(heading) == ("मुख्य विचार यह है।", True)


def test_empty_both_and_long_inputs_are_rejected_without_a_call(tmp_path):
    generator = FakeGenerator([EXPLANATION])
    reader = FakePageReader()
    client, _ = make_client(tmp_path, generator, reader)
    empty = client.post("/api/flows/explain", json={"text": "   "})
    assert empty.status_code == 400
    assert empty.json()["error"]["code"] == "empty_passage"
    both = client.post(
        "/api/flows/explain",
        data={"text": PASSAGE},
        files={"file": ("page.png", PNG, "image/png")},
    )
    assert both.status_code == 400
    assert both.json()["error"]["code"] == "one_input"
    long_text = client.post("/api/flows/explain", json={"text": "a" * 8001})
    assert long_text.status_code == 400
    assert generator.calls == []
    assert reader.calls == []


def test_multipart_text_field_is_accepted(tmp_path):
    client, _ = make_client(tmp_path)
    response = client.post("/api/flows/explain", data={"text": PASSAGE}, files={"file": ("", b"", "application/octet-stream")})
    assert response.status_code == 200
    assert response.json()["source"] == "pasted"


def test_multi_page_and_unsupported_files_are_rejected_before_document_ai(tmp_path):
    reader = FakePageReader()
    client, _ = make_client(tmp_path, page_reader=reader)
    multi_pdf = client.post("/api/flows/explain", files={"file": ("two.pdf", pdf_bytes(2), "application/pdf")})
    assert multi_pdf.status_code == 400
    assert multi_pdf.json()["error"]["code"] == "too_many_pages"
    multi_tiff = client.post("/api/flows/explain", files={"file": ("two.tiff", tiff_bytes(2), "image/tiff")})
    assert multi_tiff.status_code == 400
    assert multi_tiff.json()["error"]["code"] == "too_many_pages"
    text_file = client.post("/api/flows/explain", files={"file": ("notes.txt", b"hello there", "text/plain")})
    assert text_file.status_code == 400
    assert text_file.json()["error"]["code"] == "unsupported_type"
    assert reader.calls == []


def test_single_page_files_pass_the_check():
    assert detect_kind(JPEG) == "jpeg"
    assert check_page_file(PNG)[0] == "png"
    assert check_page_file(tiff_bytes(1))[2] == "image/tiff"
    assert check_page_file(pdf_bytes(1))[2] == "application/pdf"
    with pytest.raises(BookBankError):
        check_page_file(b"")


def test_page_reader_uses_vision_model_and_drops_furniture():
    calls = {}

    class DocAi:
        def parse(self, **kwargs):
            calls["parse"] = kwargs
            return SimpleNamespace(job_id="job-1")

        def get_status(self, job_id):
            return SimpleNamespace(status="completed")

        def get_results(self, job_id, format):
            blocks = [
                SimpleNamespace(layout_tag="header", text="Chapter 2", reading_order=1),
                SimpleNamespace(layout_tag="paragraph", text="Second line.", reading_order=3),
                SimpleNamespace(layout_tag="paragraph", text="First line.", reading_order=2),
                SimpleNamespace(layout_tag="page-number", text="17", reading_order=4),
            ]
            page = SimpleNamespace(page_num=1, blocks=blocks)
            return SimpleNamespace(type="digitise", documents=[SimpleNamespace(pages=[page])])

    reader = PageReader(SimpleNamespace(doc_ai=DocAi()))
    assert reader(JPEG) == "First line.\nSecond line."
    assert calls["parse"]["model"] == "sarvam-vision-v1"
    assert calls["parse"]["file"][0][2] == "image/jpeg"


def test_store_keeps_at_most_fifty_and_drops_the_oldest():
    store = ExplanationStore()
    for i in range(51):
        store.add(ExplanationRecord(id=str(i), passage="p", explanation="e", language="", source="pasted"))
    assert len(store) == 50
    assert store.get("0") is None
    assert store.get("50") is not None


def test_explain_routes_respect_the_access_secret(tmp_path):
    client, _ = make_client(tmp_path, secret="local-secret")
    denied = client.post("/api/flows/explain", json={"text": PASSAGE})
    assert denied.status_code == 401
    allowed = client.post("/api/flows/explain", json={"text": PASSAGE}, headers=headers("local-secret"))
    assert allowed.status_code == 200
    denied_example = client.post("/api/flows/explain/" + allowed.json()["explanation_id"] + "/example")
    assert denied_example.status_code == 401


def test_page_enables_explain_and_hides_example_until_explained(tmp_path):
    client, _ = make_client(tmp_path)
    body = client.get("/").text
    region = body.split('id="explain"', 1)[1].split("</section>", 1)[0]
    assert "<fieldset disabled>" not in region
    for marker in ('id="explain-text"', 'id="explain-file"', 'id="explain-output"', 'id="example-send" hidden'):
        assert marker in region
    assert "Create a real-life example" in region
    assert "/api/flows/explain" in body
    translate = body.split('id="translate"', 1)[1].split("</section>", 1)[0]
    assert "<fieldset disabled>" not in translate
