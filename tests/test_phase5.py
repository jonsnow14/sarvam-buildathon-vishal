import io
import os
import struct
from types import SimpleNamespace

os.environ.setdefault("SARVAM_API_KEY", "test-key-not-a-secret")

import httpx
import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter

from app.bookbank.errors import BookBankError
from app.main import create_app
from app.services.language import TRANSLATE_LANGUAGES
from app.services.translate import CHUNK_CHARS, SarvamTranslator, split_passage
from app.settings import Settings

NL = chr(10)
PASSAGE = "Reading a little every day builds a lasting habit."
HINDI = "हर दिन थोड़ा पढ़ने से एक स्थायी आदत बनती है।"
PNG = bytes([137, 80, 78, 71, 13, 10, 26, 10]) + bytes(32)
JPEG = bytes([255, 216, 255, 224]) + bytes(32)
URL = "/api/flows/translate"


def tiff_bytes(pages=1):
    out = b"II*" + bytes([0]) + struct.pack("<I", 8)
    offset = 8
    for i in range(pages):
        out += struct.pack("<H", 0)
        offset += 6
        out += struct.pack("<I", offset if i < pages - 1 else 0)
    return out


def pdf_bytes(pages=1):
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


class ApiError(Exception):
    def __init__(self, status_code):
        self.status_code = status_code


class FakeText:
    def __init__(self):
        self.calls = []
        self.detections = []
        self.detected = "en-IN"
        self.detect_error = None
        self.error = None
        self.fail_at = 1
        self.empty = False

    def identify_language(self, **kwargs):
        self.detections.append(kwargs)
        if self.detect_error:
            raise self.detect_error
        return SimpleNamespace(language_code=self.detected)

    def translate(self, **kwargs):
        self.calls.append(kwargs)
        if self.error and len(self.calls) >= self.fail_at:
            raise self.error
        if self.empty:
            return SimpleNamespace(translated_text="  ", source_language_code=kwargs["source_language_code"])
        return SimpleNamespace(
            translated_text=f"[{kwargs['target_language_code']} {len(self.calls)}] " + kwargs["input"],
            source_language_code=kwargs["source_language_code"],
        )


class FakePageReader:
    def __init__(self):
        self.text = "The page says that practice makes a skill steady."
        self.calls = []
        self.error = None

    def __call__(self, data, language=""):
        self.calls.append((data, language))
        if self.error:
            raise self.error
        return self.text


def forbid(*args, **kwargs):
    raise AssertionError("अनुवाद must not use the book index or sarvam-105b")


class ForbiddenEmbedder:
    embed_documents = forbid
    embed_query = forbid


@pytest.fixture
def setup(tmp_path):
    def make(secret="", default_reader=False):
        settings = Settings(
            api_subscription_key="test-key-not-a-secret",
            access_secret=secret,
            bookbank_min_score=0.45,
            page_cap=20,
            data_dir=tmp_path,
            host="127.0.0.1",
            port=8000,
        )
        reader = FakePageReader()
        app = create_app(
            settings,
            embedder=ForbiddenEmbedder(),
            ocr=forbid,
            dictator=forbid,
            generator=forbid,
            page_reader=None if default_reader else reader,
        )
        text = FakeText()
        app.state.sarvam = SimpleNamespace(text=text)
        app.state.translate._translator = SarvamTranslator(app.state.sarvam)
        return SimpleNamespace(client=TestClient(app), app=app, text=text, reader=reader)
    return make


def post(env, **fields):
    body = {"text": PASSAGE, "target_language_code": "hi-IN"}
    body.update(fields)
    return env.client.post(URL, json=body)


def test_pasted_passage_detects_source_and_translates(setup):
    env = setup()
    response = post(env, text="  " + PASSAGE + "  ")
    assert response.status_code == 200
    body = response.json()
    assert body["passage"] == PASSAGE
    assert body["translation"] == "[hi-IN 1] " + PASSAGE
    assert body["source"] == "pasted"
    assert body["source_language_code"] == "en-IN"
    assert body["target_language_code"] == "hi-IN"
    assert body["source_language"] == "English"
    assert body["target_language"] == "Hindi"
    assert body["source_detected"] is True
    assert body["chunks"] == 1
    assert body["model"] == "sarvam-translate:v1"
    assert env.text.calls == [{
        "input": PASSAGE,
        "source_language_code": "en-IN",
        "target_language_code": "hi-IN",
        "mode": "formal",
        "model": "sarvam-translate:v1",
        "request_options": {"max_retries": 0},
    }]
    assert len(env.text.detections) == 1
    assert env.reader.calls == []


def test_explicit_source_skips_detection(setup):
    env = setup()
    response = post(env, text=HINDI, source_language_code="hi-IN", target_language_code="en-IN")
    assert response.status_code == 200
    assert response.json()["source_detected"] is False
    assert env.text.detections == []
    assert env.text.calls[0]["source_language_code"] == "hi-IN"
    assert env.text.calls[0]["target_language_code"] == "en-IN"


@pytest.mark.parametrize("source", [None, "", "auto", "AUTO"])
def test_blank_or_auto_source_uses_detection(setup, source):
    env = setup()
    env.text.detected = "hi-IN"
    response = post(env, text=HINDI, source_language_code=source, target_language_code="en-IN")
    assert response.status_code == 200
    assert response.json()["source_language_code"] == "hi-IN"
    assert env.text.calls[0]["source_language_code"] == "hi-IN"


def test_all_supported_languages_and_odia_alias(setup):
    env = setup()
    assert len(TRANSLATE_LANGUAGES) == 23
    for code in TRANSLATE_LANGUAGES:
        response = post(env, source_language_code=code, target_language_code=code)
        assert response.status_code == 200, code
        assert env.text.calls[-1]["target_language_code"] == code
    response = post(env, source_language_code="or-IN", target_language_code="or-IN")
    assert response.status_code == 200
    assert env.text.calls[-1]["source_language_code"] == "od-IN"
    assert env.text.calls[-1]["target_language_code"] == "od-IN"


@pytest.mark.parametrize("name,data,mime", [
    ("page.png", PNG, "image/png"),
    ("page.jpg", JPEG, "image/jpeg"),
    ("page.tiff", tiff_bytes(), "image/tiff"),
    ("page.pdf", pdf_bytes(), "application/pdf"),
])
def test_page_upload_is_read_then_translated(setup, name, data, mime):
    env = setup()
    response = env.client.post(URL, data={"target_language_code": "ta-IN"}, files={"file": (name, data, mime)})
    assert response.status_code == 200
    body = response.json()
    assert body["source"] == "image"
    assert body["passage"] == env.reader.text
    assert env.reader.text in body["translation"]
    assert env.reader.calls == [(data, "")]
    assert env.text.calls[0]["input"] == env.reader.text
    assert env.text.calls[0]["target_language_code"] == "ta-IN"


def test_explicit_image_language_is_passed_to_ocr(setup):
    env = setup()
    response = env.client.post(
        URL,
        data={"source_language_code": "hi-IN", "target_language_code": "en-IN"},
        files={"file": ("page.png", PNG, "image/png")},
    )
    assert response.status_code == 200
    assert env.reader.calls == [(PNG, "hi-IN")]
    assert env.text.detections == []


def test_default_image_path_uses_document_ai(tmp_path, monkeypatch):
    calls = []

    class DocAi:
        def parse(self, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(job_id="job-1")

        def get_status(self, job_id):
            return SimpleNamespace(status="completed")

        def get_results(self, job_id, format):
            blocks = [
                SimpleNamespace(layout_tag="header", text="Chapter 2", reading_order=1),
                SimpleNamespace(layout_tag="paragraph", text=PASSAGE, reading_order=2),
            ]
            return SimpleNamespace(
                type="digitise",
                documents=[SimpleNamespace(pages=[SimpleNamespace(page_num=1, blocks=blocks)])],
            )

    text = FakeText()
    monkeypatch.setattr("app.main.build_client", lambda settings: SimpleNamespace(doc_ai=DocAi(), text=text))
    settings = Settings(
        api_subscription_key="test-key-not-a-secret",
        access_secret="",
        bookbank_min_score=0.45,
        page_cap=20,
        data_dir=tmp_path,
        host="127.0.0.1",
        port=8000,
    )
    app = create_app(settings, embedder=ForbiddenEmbedder(), ocr=forbid, dictator=forbid, generator=forbid)
    response = TestClient(app).post(
        URL, data={"target_language_code": "hi-IN"}, files={"file": ("page.png", PNG, "image/png")}
    )
    assert response.status_code == 200
    assert response.json()["passage"] == PASSAGE
    assert calls[0]["model"] == "sarvam-vision-v1"
    assert text.calls[0]["input"] == PASSAGE
    assert app.state.translate._page_reader is app.state.explain._page_reader


@pytest.mark.parametrize("fields,code", [
    ({"text": "   "}, "empty_passage"),
    ({"text": None}, "empty_passage"),
    ({"target_language_code": ""}, "target_language_required"),
    ({"target_language_code": "fr-FR"}, "unsupported_language"),
    ({"target_language_code": "auto"}, "unsupported_language"),
    ({"source_language_code": "xx-IN"}, "unsupported_language"),
    ({"text": "a" * 8001}, "passage_too_long"),
])
def test_invalid_translation_requests_make_no_calls(setup, fields, code):
    env = setup()
    response = post(env, **fields)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == code
    assert env.text.calls == []
    assert env.text.detections == []
    assert env.reader.calls == []


@pytest.mark.parametrize("data,code", [
    (pdf_bytes(2), "too_many_pages"),
    (tiff_bytes(2), "too_many_pages"),
    (b"not an image", "unsupported_type"),
    (b"", "empty_upload"),
    (b"%PDF-broken", "invalid_pdf"),
])
def test_invalid_files_are_rejected_before_ocr(setup, data, code):
    env = setup()
    response = env.client.post(
        URL, data={"target_language_code": "hi-IN"}, files={"file": ("page.png", data, "image/png")}
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == code
    assert env.reader.calls == []
    assert env.text.calls == []


def test_oversized_upload_is_rejected(setup, monkeypatch):
    env = setup()
    monkeypatch.setattr("app.services.image_text.MAX_IMAGE_BYTES", 10)
    response = env.client.post(
        URL, data={"target_language_code": "hi-IN"}, files={"file": ("page.png", PNG, "image/png")}
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "file_too_large"
    assert env.reader.calls == []


def test_both_inputs_and_multiple_files_are_rejected(setup):
    env = setup()
    both = env.client.post(
        URL,
        data={"text": PASSAGE, "target_language_code": "hi-IN"},
        files={"file": ("page.png", PNG, "image/png")},
    )
    assert both.status_code == 400
    assert both.json()["error"]["code"] == "one_input"
    multiple = env.client.post(
        URL,
        data={"target_language_code": "hi-IN"},
        files=[("file", ("a.png", PNG, "image/png")), ("file", ("b.png", PNG, "image/png"))],
    )
    assert multiple.status_code == 422
    invalid_language = env.client.post(
        URL, data={"target_language_code": "fr-FR"}, files={"file": ("page.png", PNG, "image/png")}
    )
    assert invalid_language.status_code == 400
    assert env.reader.calls == []


def test_multipart_text_and_empty_file_field(setup):
    env = setup()
    response = env.client.post(
        URL,
        data={"text": PASSAGE, "target_language_code": "hi-IN"},
        files={"file": ("", b"", "application/octet-stream")},
    )
    assert response.status_code == 200
    assert response.json()["source"] == "pasted"


@pytest.mark.parametrize("content", [
    b"{bad",
    b"[]",
    b'{"text": 12, "target_language_code": "hi-IN"}',
    b'{"text": "hello", "target_language_code": ["hi-IN"]}',
    b'{"text": "hello", "source_language_code": 3, "target_language_code": "hi-IN"}',
    b'{"file": "page.png", "target_language_code": "hi-IN"}',
])
def test_malformed_json_is_rejected(setup, content):
    env = setup()
    response = env.client.post(URL, content=content, headers={"Content-Type": "application/json"})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"
    assert env.text.calls == []


def test_unsupported_media_and_oversized_json(setup):
    env = setup()
    response = env.client.post(URL, content=b"hello", headers={"Content-Type": "text/plain"})
    assert response.status_code == 415
    response = env.client.post(URL, content=b" " * 200001, headers={"Content-Type": "application/json"})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "passage_too_long"


@pytest.mark.parametrize("text,error,status,code", [
    ("", None, 422, "no_text"),
    ("a" * 8001, None, 400, "passage_too_long"),
    ("", BookBankError("ocr_failed", "Document AI could not read this page.", 502), 502, "ocr_failed"),
    ("", BookBankError("ocr_timeout", "Document AI did not finish within 90 seconds.", 504), 504, "ocr_timeout"),
])
def test_ocr_failures_stop_translation(setup, text, error, status, code):
    env = setup()
    env.reader.text = text
    env.reader.error = error
    response = env.client.post(
        URL, data={"target_language_code": "hi-IN"}, files={"file": ("page.png", PNG, "image/png")}
    )
    assert response.status_code == status
    assert response.json()["error"]["code"] == code
    assert env.text.calls == []
    assert env.text.detections == []


@pytest.mark.parametrize("detected", [None, "", "fr-FR"])
def test_unknown_detected_language_asks_for_source(setup, detected):
    env = setup()
    env.text.detected = detected
    response = post(env)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "source_language_required"
    assert env.text.calls == []


@pytest.mark.parametrize("error,status,code", [
    (ApiError(429), 503, "translation_busy"),
    (ApiError(500), 502, "language_detection_failed"),
    (httpx.ReadTimeout("timeout"), 504, "translation_timeout"),
])
def test_detection_errors(setup, error, status, code):
    env = setup()
    env.text.detect_error = error
    response = post(env)
    assert response.status_code == status
    assert response.json()["error"]["code"] == code
    assert env.text.calls == []


@pytest.mark.parametrize("error,status,code", [
    (ApiError(429), 503, "translation_busy"),
    (ApiError(500), 502, "translation_failed"),
    (httpx.ReadTimeout("timeout"), 504, "translation_timeout"),
])
def test_translation_failure_does_not_return_partial_result(setup, error, status, code):
    env = setup()
    env.text.error = error
    env.text.fail_at = 2
    response = post(env, text=(PASSAGE + " ") * 60)
    assert response.status_code == status
    assert response.json()["error"]["code"] == code
    assert "translation" not in response.json()
    assert len(env.text.calls) == 2


def test_empty_translation_is_an_error(setup):
    env = setup()
    env.text.empty = True
    response = post(env)
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "translation_failed"


@pytest.mark.parametrize("text", [
    (PASSAGE + " ") * 100,
    (HINDI + " ") * 120,
    ("पहला वाक्य है॥ " * 90) + NL + NL + ("दूसरा वाक्य है। " * 90),
    "word " * 1500,
    "a" * 8000,
    ("क" + chr(0x093E)) * 4000,
    "First paragraph. " * 70 + NL + NL + "Second paragraph. " * 70,
])
def test_chunking_is_lossless_and_bounded(text):
    chunks = split_passage(text)
    assert len(chunks) > 1
    assert all(0 < len(chunk) <= CHUNK_CHARS for chunk, _ in chunks)
    assert "".join(chunk + separator for chunk, separator in chunks) == text.strip()


def test_chunking_prefers_sentence_and_paragraph_boundaries():
    english = split_passage((PASSAGE + " ") * 100)
    assert all(chunk.endswith(".") for chunk, _ in english)
    hindi = split_passage((HINDI + " ") * 100)
    assert all(chunk.endswith("।") for chunk, _ in hindi)
    first = ("First paragraph sentence. " * 40).strip()
    second = ("Second paragraph sentence. " * 40).strip()
    chunks = split_passage(first + NL + NL + second)
    assert [chunk for chunk, _ in chunks] == [first, second]
    assert split_passage("a" * CHUNK_CHARS) == [("a" * CHUNK_CHARS, "")]
    assert split_passage("   ") == []


def test_long_passage_translates_in_order_and_preserves_paragraphs(setup):
    env = setup()
    first = ("First paragraph sentence. " * 100).strip()
    second = ("Second paragraph sentence. " * 100).strip()
    text = first + NL + NL + second
    response = post(env, text=text)
    assert response.status_code == 200
    body = response.json()
    chunks = split_passage(text)
    assert body["chunks"] == len(chunks) == len(env.text.calls)
    assert [call["input"] for call in env.text.calls] == [chunk for chunk, _ in chunks]
    expected = "".join(
        f"[hi-IN {i + 1}] " + chunk + (separator if i < len(chunks) - 1 else "")
        for i, (chunk, separator) in enumerate(chunks)
    )
    assert body["translation"] == expected
    assert NL + NL in body["translation"]
    assert len(env.text.detections) == 1
    assert len(env.text.detections[0]["input"]) == 1000


def test_long_image_text_is_chunked(setup):
    env = setup()
    env.reader.text = (PASSAGE + " ") * 80
    response = env.client.post(
        URL, data={"target_language_code": "hi-IN"}, files={"file": ("page.png", PNG, "image/png")}
    )
    assert response.status_code == 200
    assert response.json()["chunks"] == len(env.text.calls) > 1


def test_translate_route_wiring_and_access_secret(setup):
    env = setup(secret="local-secret")
    routes = [route for route in env.app.routes if getattr(route, "path", "") == URL]
    assert len(routes) == 1
    assert routes[0].methods == {"POST"}
    assert post(env).status_code == 401
    wrong = env.client.post(
        URL, json={"text": PASSAGE, "target_language_code": "hi-IN"}, headers={"X-Access-Secret": "wrong"}
    )
    assert wrong.status_code == 401
    denied_file = env.client.post(
        URL, data={"target_language_code": "hi-IN"}, files={"file": ("page.png", PNG, "image/png")}
    )
    assert denied_file.status_code == 401
    assert env.text.calls == [] and env.reader.calls == []
    allowed = env.client.post(
        URL, json={"text": PASSAGE, "target_language_code": "hi-IN"}, headers={"X-Access-Secret": "local-secret"}
    )
    assert allowed.status_code == 200
    assert env.client.get(URL).status_code == 405


def test_page_enables_translation(setup):
    env = setup()
    body = env.client.get("/").text
    region = body.split('id="translate"', 1)[1].split("</section>", 1)[0]
    assert "<fieldset disabled>" not in region
    for marker in ("translate-text", "translate-file", "translate-source", "translate-target",
                   "translate-original", "translate-output", "translation-columns"):
        assert marker in region
    for code in TRANSLATE_LANGUAGES:
        assert region.count(f'<option value="{code}"') == 2
    assert URL in body
    assert '"#/translate": "translate"' in body
    assert "Not yet available" not in body
    assert "when translation becomes available" not in body


@pytest.mark.parametrize("data,message", [
    (b"RIFF" + struct.pack("<I", 12) + b"WEBPVP8 " + bytes(8), "WebP"),
    (struct.pack(">I", 24) + b"ftypheic" + bytes(16), "HEIC"),
])
def test_direct_browser_convertible_formats_get_clear_error(setup, data, message):
    env = setup()
    response = env.client.post(
        URL,
        data={"target_language_code": "hi-IN"},
        files={"file": ("screenshot", data, "application/octet-stream")},
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "unsupported_type"
    assert message in response.json()["error"]["message"]
    assert "PNG" in response.json()["error"]["message"]
    assert env.reader.calls == []
    assert env.text.calls == []
    assert env.text.detections == []


@pytest.mark.parametrize("name,data,mime", [
    ("screenshot.png", PNG, "image/png"),
    ("IMG_2048.JPG", JPEG, "application/octet-stream"),
    ("blob", PNG, ""),
])
def test_screenshot_and_mobile_upload_report_vision_and_translation(setup, name, data, mime):
    env = setup()
    response = env.client.post(
        URL,
        data={"target_language_code": "hi-IN", "source_language_code": "auto"},
        files={"file": (name, data, mime)},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["ocr_model"] == "sarvam-vision-v1"
    assert body["model"] == "sarvam-translate:v1"
    assert body["passage"] == env.reader.text


def test_corrected_extracted_text_can_be_retranslated_without_ocr(setup):
    env = setup()
    first = env.client.post(
        URL, data={"target_language_code": "hi-IN"},
        files={"file": ("screenshot.png", PNG, "image/png")},
    )
    assert first.status_code == 200
    corrected = "The page says that regular practice makes a skill steady."
    second = post(env, text=corrected, source_language_code="en-IN")
    assert second.status_code == 200
    assert second.json()["passage"] == corrected
    assert second.json()["ocr_model"] is None
    assert len(env.reader.calls) == 1
    assert env.text.calls[-1]["input"] == corrected


def test_translation_page_supports_mobile_photos_and_screenshots(setup):
    env = setup()
    body = env.client.get("/").text
    region = body.split('id="translate"', 1)[1].split("</section>", 1)[0]
    picker = region.split('id="translate-file"', 1)[1].split(">", 1)[0]
    camera = region.split('id="translate-camera"', 1)[1].split(">", 1)[0]
    assert 'accept="image/*,.pdf' in picker
    assert 'capture="environment"' in camera
    assert 'accept="image/*"' in camera
    for marker in ("translate-text", "translate-dropzone", "translate-choose", "translate-camera-button",
                   "translate-preview", "translate-preview-image", "translate-remove",
                   "translate-edit-text", "translate-retranslate"):
        assert f'id="{marker}"' in region
    assert "Sarvam Vision" in region
    assert "Sarvam Translate" in region
    assert 'document.addEventListener("paste"' in body
    assert 'translateDropzone.addEventListener("drop"' in body
