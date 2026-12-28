import base64
import io
import json
import os
import wave
from types import SimpleNamespace

os.environ.setdefault("SARVAM_API_KEY", "test-key-not-a-secret")

import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.services import speech as speech_module
from app.services.language import TRANSLATE_LANGUAGES
from app.services.speech import MAX_SPEECH_CHARS, TTS_CHUNK_CHARS, VOICES, SarvamSpeech
from app.services.translate import SarvamTranslator, split_passage
from app.settings import Settings

URL = "/api/flows/translate/speech"
HINDI = "हर दिन थोड़ा पढ़ने से एक स्थायी आदत बनती है।"
SUPPORTED = {
    "hi-IN", "en-IN", "bn-IN", "ta-IN", "te-IN", "gu-IN",
    "kn-IN", "ml-IN", "mr-IN", "pa-IN", "od-IN",
}


def wav(value=1, frames=100, rate=22050):
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes([value, 0]) * frames)
    return out.getvalue()


def forbid(*args, **kwargs):
    raise AssertionError("Audio translation must not use the book index or sarvam-105b")


class ForbiddenEmbedder:
    embed_documents = forbid
    embed_query = forbid


@pytest.fixture
def make(tmp_path, monkeypatch):
    monkeypatch.setattr(speech_module.time, "sleep", lambda seconds: None)

    def build(secret=""):
        state = SimpleNamespace(calls=[], translations=[], responses=[], handler=None)

        def handler(request):
            assert str(request.url) == "https://api.sarvam.ai/text-to-speech"
            assert request.method == "POST"
            assert request.headers["api-subscription-key"] == "test-key-not-a-secret"
            body = json.loads(request.content)
            state.calls.append(body)
            if state.handler:
                return state.handler(request, body)
            if state.responses:
                item = state.responses.pop(0)
                if isinstance(item, Exception):
                    raise item
                return item
            clip = wav(len(state.calls))
            return httpx.Response(200, json={
                "request_id": "test-request",
                "audios": [base64.b64encode(clip).decode()],
                "warnings": None,
            })

        settings = Settings(
            api_subscription_key="test-key-not-a-secret",
            access_secret=secret,
            bookbank_min_score=0.45,
            page_cap=20,
            data_dir=tmp_path,
            host="127.0.0.1",
            port=8000,
        )
        service = SarvamSpeech(settings.api_subscription_key, transport=httpx.MockTransport(handler))
        app = create_app(
            settings,
            embedder=ForbiddenEmbedder(),
            ocr=forbid,
            dictator=forbid,
            generator=forbid,
            page_reader=lambda data, language="": "Reading every day is a good habit.",
            speech=service,
        )

        def translate(**kwargs):
            state.translations.append(kwargs)
            return SimpleNamespace(translated_text=HINDI)

        app.state.translate._translator = SarvamTranslator(SimpleNamespace(
            text=SimpleNamespace(
                translate=translate,
                identify_language=lambda **kwargs: SimpleNamespace(language_code="en-IN"),
            )
        ))
        state.client = TestClient(app)
        state.app = app
        return state

    return build


def audio_frames(payload):
    data = base64.b64decode(payload["audio"], validate=True)
    with wave.open(io.BytesIO(data)) as w:
        return w.getframerate(), w.readframes(w.getnframes())


@pytest.mark.parametrize("image", [False, True])
def test_text_and_image_translation_then_speech(make, image):
    env = make()
    if image:
        png = bytes([137, 80, 78, 71, 13, 10, 26, 10]) + bytes(32)
        translated = env.client.post(
            "/api/flows/translate",
            files={"file": ("page.png", png, "image/png")},
            data={"target_language_code": "hi-IN"},
        )
    else:
        translated = env.client.post(
            "/api/flows/translate",
            json={"text": "Reading every day is a good habit.", "target_language_code": "hi-IN"},
        )
    assert translated.status_code == 200
    result = translated.json()
    assert result["ocr_model"] == ("sarvam-vision-v1" if image else None)
    assert env.calls == []
    response = env.client.post(URL, json={
        "text": result["translation"],
        "language_code": result["target_language_code"],
    })
    assert response.status_code == 200
    body = response.json()
    assert body["available"] is True
    assert body["mime_type"] == "audio/wav"
    assert body["model"] == "bulbul:v4-pro"
    assert body["speaker"] == "shruti_hi_edtech"
    assert body["language_code"] == "hi-IN"
    assert body["chunks"] == 1
    assert body["duration_seconds"] > 0
    assert response.headers["cache-control"] == "no-store"
    assert env.calls == [{
        "text": HINDI,
        "language_code": "hi-IN",
        "model": "bulbul:v4-pro",
        "speaker": "shruti_hi_edtech",
        "output_audio_codec": "wav",
        "speech_sample_rate": 22050,
    }]
    assert audio_frames(body) == (22050, bytes([1, 0]) * 100)


@pytest.mark.parametrize("language", sorted(SUPPORTED))
def test_each_supported_language_uses_default_and_selected_voice(make, language):
    env = make()
    for choices in [None, VOICES[language][-1][0]]:
        body = {"text": "12345", "language_code": language}
        if choices:
            body["speaker"] = choices
        response = env.client.post(URL, json=body)
        assert response.status_code == 200
        expected = choices or VOICES[language][0][0]
        assert response.json()["speaker"] == expected
        assert env.calls[-1]["speaker"] == expected
        assert env.calls[-1]["language_code"] == language
        assert env.calls[-1]["model"] == "bulbul:v4-pro"
    assert set(VOICES) == SUPPORTED


def test_odia_alias(make):
    env = make()
    response = env.client.post(URL, json={"text": "ନମସ୍କାର", "language_code": "or-IN"})
    assert response.status_code == 200
    assert env.calls[0]["language_code"] == "od-IN"


@pytest.mark.parametrize("language", sorted(set(TRANSLATE_LANGUAGES) - SUPPORTED))
def test_unsupported_audio_language_keeps_translation(make, language):
    env = make()
    translated = env.client.post(
        "/api/flows/translate",
        json={"text": "Reading every day.", "source_language_code": "en-IN", "target_language_code": language},
    )
    assert translated.status_code == 200
    assert translated.json()["translation"]
    response = env.client.post(URL, json={
        "text": translated.json()["translation"],
        "language_code": language,
    })
    assert response.status_code == 200
    body = response.json()
    assert body["available"] is False
    assert TRANSLATE_LANGUAGES[language] in body["message"]
    assert "audio" not in body
    assert env.calls == []


@pytest.mark.parametrize("text", [
    (HINDI + " ") * 30,
    ("This is a long sentence without punctuation " * 30),
    ("First paragraph is here." + chr(10) * 2 + "Second paragraph follows. " * 25 + chr(10) * 2 + "Last line."),
    "क" * 1201,
])
def test_long_audio_is_chunked_and_joined_in_order(make, text):
    env = make()
    response = env.client.post(URL, json={"text": text, "language_code": "hi-IN"})
    assert response.status_code == 200
    body = response.json()
    assert len(env.calls) > 1
    assert body["chunks"] == len(env.calls)
    assert all(0 < len(call["text"]) <= TTS_CHUNK_CHARS for call in env.calls)
    assert "".join("".join(call["text"].split()) for call in env.calls) == "".join(text.split())
    assert {call["speaker"] for call in env.calls} == {"shruti_hi_edtech"}
    expected = b"".join(bytes([index, 0]) * 100 for index in range(1, len(env.calls) + 1))
    assert audio_frames(body) == (22050, expected)
    assert body["duration_seconds"] == round(100 * len(env.calls) / 22050, 3)


def test_chunking_prefers_sentences_and_accepts_exact_limit(make):
    env = make()
    text = (HINDI + " ") * 20
    pieces = [piece for piece, _ in split_passage(text, 500)]
    assert len(pieces) > 1
    assert all(piece.endswith("।") for piece in pieces)
    response = env.client.post(URL, json={"text": "a" * 500, "language_code": "en-IN"})
    assert response.status_code == 200
    assert len(env.calls) == 1


def test_multiple_audio_items_in_one_response_are_joined(make):
    env = make()
    env.responses = [httpx.Response(200, json={
        "audios": [base64.b64encode(wav(1)).decode(), base64.b64encode(wav(2)).decode()],
        "warnings": ["quality check"],
        "request_id": "r1",
    })]
    response = env.client.post(URL, json={"text": "Hello.", "language_code": "en-IN"})
    assert response.status_code == 200
    assert audio_frames(response.json())[1] == bytes([1, 0]) * 100 + bytes([2, 0]) * 100


@pytest.mark.parametrize("body,status,code", [
    ({"text": " ", "language_code": "hi-IN"}, 400, "empty_passage"),
    ({"text": "... !!!", "language_code": "hi-IN"}, 400, "empty_passage"),
    ({"text": "Hello"}, 400, "target_language_required"),
    ({"text": "Hello", "language_code": "xx-IN"}, 400, "unsupported_language"),
    ({"text": "Hello", "language_code": "hi-IN", "speaker": "payal_en_edtech"}, 400, "unsupported_speaker"),
    ({"text": "a" * (MAX_SPEECH_CHARS + 1), "language_code": "hi-IN"}, 400, "passage_too_long"),
    ({"text": 12, "language_code": "hi-IN"}, 422, "invalid_request"),
    ({"text": "Hello", "language_code": "hi-IN", "speaker": []}, 422, "invalid_request"),
    ([], 422, "invalid_request"),
])
def test_invalid_speech_requests(make, body, status, code):
    env = make()
    response = env.client.post(URL, json=body)
    assert response.status_code == status
    assert response.json()["error"]["code"] == code
    assert env.calls == []


def test_malformed_and_unsupported_bodies(make):
    env = make()
    assert env.client.post(URL, content=b"{", headers={"Content-Type": "application/json"}).status_code == 422
    assert env.client.post(URL, content=b"hello", headers={"Content-Type": "text/plain"}).status_code == 415
    assert env.client.post(URL, content=b"x" * 400001, headers={"Content-Type": "application/json"}).status_code == 400
    assert env.calls == []


def test_speech_routes_require_access_secret(make):
    env = make(secret="test-access")
    body = {"text": HINDI, "language_code": "hi-IN"}
    for headers in [{}, {"X-Access-Secret": "wrong"}]:
        assert env.client.post(URL, json=body, headers=headers).status_code == 401
        assert env.client.get(URL + "/voices", headers=headers).status_code == 401
    assert env.calls == []
    headers = {"X-Access-Secret": "test-access"}
    assert env.client.post(URL, json=body, headers=headers).status_code == 200
    voices = env.client.get(URL + "/voices", headers=headers)
    assert voices.status_code == 200
    assert voices.json()["model"] == "bulbul:v4-pro"
    assert set(voices.json()["languages"]) == SUPPORTED
    assert voices.json()["languages"]["hi-IN"][0]["id"] == "shruti_hi_edtech"


@pytest.mark.parametrize("upstream,status,code", [
    (400, 502, "speech_failed"),
    (403, 502, "speech_access_denied"),
    (422, 503, "speech_not_enabled"),
    (429, 503, "speech_busy"),
    (503, 503, "speech_busy"),
    (504, 504, "speech_timeout"),
    (500, 502, "speech_failed"),
])
def test_upstream_errors_are_reported_without_fallback(make, upstream, status, code):
    env = make()
    env.handler = lambda request, body: httpx.Response(upstream, json={"error": {"message": "private upstream detail"}})
    response = env.client.post(URL, json={"text": HINDI, "language_code": "hi-IN"})
    assert response.status_code == status
    assert response.json()["error"]["code"] == code
    assert "private upstream detail" not in response.text
    assert "audio" not in response.json()
    assert len(env.calls) == (2 if upstream in (429, 503) else 1)
    assert all(call["model"] == "bulbul:v4-pro" for call in env.calls)


def test_rate_limit_retry_can_succeed(make):
    env = make()
    env.responses = [httpx.Response(429, headers={"Retry-After": "1"})]
    response = env.client.post(URL, json={"text": HINDI, "language_code": "hi-IN"})
    assert response.status_code == 200
    assert len(env.calls) == 2


def test_long_retry_after_returns_to_user(make):
    env = make()
    env.responses = [httpx.Response(429, headers={"Retry-After": "60"})]
    response = env.client.post(URL, json={"text": HINDI, "language_code": "hi-IN"})
    assert response.status_code == 503
    assert len(env.calls) == 1


@pytest.mark.parametrize("error,status,code", [
    (httpx.ReadTimeout("timeout"), 504, "speech_timeout"),
    (httpx.ConnectError("connection"), 502, "speech_failed"),
])
def test_network_errors(make, error, status, code):
    env = make()
    env.responses = [error]
    response = env.client.post(URL, json={"text": HINDI, "language_code": "hi-IN"})
    assert response.status_code == status
    assert response.json()["error"]["code"] == code


@pytest.mark.parametrize("upstream", [
    httpx.Response(200, content=b"not json"),
    httpx.Response(200, json=[]),
    httpx.Response(200, json={"audios": []}),
    httpx.Response(200, json={"audios": ["%%%"]}),
    httpx.Response(200, json={"audios": [123]}),
    httpx.Response(200, json={"audios": [base64.b64encode(b"not a wav").decode()]}),
    httpx.Response(200, json={"audios": [base64.b64encode(wav(frames=0)).decode()]}),
    httpx.Response(200, json={"audios": [base64.b64encode(wav()[:-10]).decode()]}),
    httpx.Response(200, json={"audios": [
        base64.b64encode(wav()).decode(),
        base64.b64encode(wav(rate=16000)).decode(),
    ]}),
])
def test_invalid_audio_is_rejected(make, upstream):
    env = make()
    env.responses = [upstream]
    response = env.client.post(URL, json={"text": HINDI, "language_code": "hi-IN"})
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "speech_failed"


def test_later_chunk_failure_does_not_return_partial_audio(make):
    env = make()

    def handler(request, body):
        if len(env.calls) == 2:
            return httpx.Response(500)
        return httpx.Response(200, json={"audios": [base64.b64encode(wav()).decode()]})

    env.handler = handler
    response = env.client.post(URL, json={"text": (HINDI + " ") * 30, "language_code": "hi-IN"})
    assert response.status_code == 502
    assert "audio" not in response.json()


def test_default_app_wires_speech_service(tmp_path):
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
    assert isinstance(app.state.speech, SarvamSpeech)


def test_translation_page_contains_audio_ui(make):
    page = make().client.get("/").text
    for element in [
        'id="translate-audio-panel"',
        '<audio id="translate-audio" controls',
        'id="translate-audio-download"',
        "Download audio",
        'id="translate-audio-retry"',
        'id="translate-voice"',
        "Generating audio…",
        "/api/flows/translate/speech",
        "startTranslationAudio(payload)",
        "clearTranslationAudio();",
    ]:
        assert element in page
    assert "listen to or download the translation as audio" in page
    assert "Sarvam Text to Speech (<code>bulbul:v4-pro</code>, beta)" in page
