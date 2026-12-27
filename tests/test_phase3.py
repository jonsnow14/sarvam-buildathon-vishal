import json
import os
import struct
from types import SimpleNamespace

os.environ.setdefault("SARVAM_API_KEY", "test-key-not-a-secret")

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.services.dictate import DICTATE_MODEL, SarvamDictator, wav_duration_seconds
from app.services.situation import (
    MODEL_KNOWLEDGE_PREFIX,
    SarvamGenerator,
    cite_check,
    normalize,
    parse_grounded,
)
from app.settings import Settings

PASSAGE = (
    "When you feel scattered, switch between focused and diffuse thinking. "
    "The diffuse mode lets the mind wander and connect ideas."
)
FENCE = "\x60\x60\x60"


class DirectionalEmbedder:
    def embed_documents(self, title, texts):
        return [[1.0, 0.0, 0.0, 0.0] for _ in texts]

    def embed_query(self, text):
        if text.startswith("miss"):
            return [0.0, 1.0, 0.0, 0.0]
        return [1.0, 0.0, 0.0, 0.0]


class FakeGenerator:
    def __init__(self, reply):
        self.reply = reply
        self.calls = []

    def __call__(self, messages, json_mode):
        self.calls.append({"messages": messages, "json_mode": json_mode})
        return self.reply


class FakeDictator:
    def __init__(self, text="I feel scattered and cannot focus.", language="en-IN", degraded=None):
        self.result = SimpleNamespace(
            text=text, transcript=text, language_code=language, degraded=degraded, model=DICTATE_MODEL
        )
        self.calls = []

    def __call__(self, filename, data, content_type, language=""):
        self.calls.append((filename, len(data), content_type, language))
        return self.result


def forbid_ocr(*_args, **_kwargs):
    raise AssertionError("OCR should not run")


def make_client(tmp_path, generator=None, dictator=None, secret="", indexed=True):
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
        embedder=DirectionalEmbedder(),
        ocr=forbid_ocr,
        dictator=dictator or FakeDictator(),
        generator=generator or FakeGenerator("unused"),
    )
    client = TestClient(app)
    if indexed:
        added = client.post(
            "/api/bookbank/books",
            files={"file": ("learn.txt", PASSAGE.encode("utf-8"), "text/plain")},
            data={"title": "Learning how to learn"},
            headers={"X-Access-Secret": secret} if secret else {},
        )
        assert added.status_code == 200
    return client


def wav_bytes(seconds: float, rate: int = 16000) -> bytes:
    frames = int(seconds * rate)
    data = b"\x00\x00" * frames
    header = b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVE"
    header += b"fmt " + struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16)
    header += b"data" + struct.pack("<I", len(data))
    return header + data


def test_dictate_returns_editable_text_and_language(tmp_path):
    dictator = FakeDictator(language="hi-IN", degraded=None)
    client = make_client(tmp_path, dictator=dictator)
    response = client.post("/api/dictate", files={"file": ("situation.wav", wav_bytes(2.0), "audio/wav")})
    assert response.status_code == 200
    body = response.json()
    assert body["text"] == "I feel scattered and cannot focus."
    assert body["language_code"] == "hi-IN"
    assert body["degraded"] is None
    assert body["model"] == DICTATE_MODEL
    assert dictator.calls[0][2] == "audio/wav"


def test_dictate_rejects_clips_over_30_seconds_and_empty_audio(tmp_path):
    dictator = FakeDictator()
    client = make_client(tmp_path, dictator=dictator)
    long_clip = client.post("/api/dictate", files={"file": ("long.wav", wav_bytes(31.0), "audio/wav")})
    assert long_clip.status_code == 400
    assert long_clip.json()["error"]["code"] == "audio_too_long"
    empty = client.post("/api/dictate", files={"file": ("empty.wav", b"", "audio/wav")})
    assert empty.status_code == 400
    assert dictator.calls == []
    assert wav_duration_seconds(wav_bytes(3.0)) == pytest.approx(3.0)
    assert wav_duration_seconds(b"not a wav") is None


def test_dictate_reports_silence(tmp_path):
    client = make_client(tmp_path, dictator=FakeDictator(text=""))
    response = client.post("/api/dictate", files={"file": ("quiet.wav", wav_bytes(1.0), "audio/wav")})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "no_speech"


def test_hit_answers_from_spans_and_keeps_verified_quotes(tmp_path):
    reply = json.dumps(
        {
            "answer": 'Try letting your mind wander: "The diffuse mode lets the mind wander and connect ideas." Read that chapter further.',
            "quotes": [
                "The diffuse mode lets the mind wander and connect ideas.",
                "Focus is a muscle that never tires.",
            ],
        }
    )
    generator = FakeGenerator(reply)
    client = make_client(tmp_path, generator=generator)
    response = client.post(
        "/api/flows/situation",
        json={"text": "I feel scattered and cannot focus.", "language": "en-IN"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["grounding"] == "book_bank"
    assert [c["quote"] for c in body["citations"]] == ["The diffuse mode lets the mind wander and connect ideas."]
    assert body["citations"][0]["title"] == "Learning how to learn"
    assert body["citations"][0]["page"] == 1
    assert not body["answer"].startswith(MODEL_KNOWLEDGE_PREFIX)

    assert len(generator.calls) == 1
    call = generator.calls[0]
    assert call["json_mode"] is True
    user = call["messages"][1]["content"]
    assert "<passages>" in user
    assert PASSAGE in user
    assert "Learning how to learn" in user
    assert "English" in user


def test_hit_falls_back_to_quotes_in_the_answer_text(tmp_path):
    generator = FakeGenerator("Read this: \u201cswitch between focused and diffuse thinking\u201d and keep going.")
    client = make_client(tmp_path, generator=generator)
    body = client.post("/api/flows/situation", json={"text": "scattered"}).json()
    assert body["grounding"] == "book_bank"
    assert body["citations"][0]["quote"] == "switch between focused and diffuse thinking"


def test_miss_is_labeled_model_knowledge_with_no_citations(tmp_path):
    generator = FakeGenerator("Take a short walk and write down what worries you.")
    client = make_client(tmp_path, generator=generator)
    response = client.post("/api/flows/situation", json={"text": "miss: how do I fix my bicycle chain?"})
    assert response.status_code == 200
    body = response.json()
    assert body["grounding"] == "model_knowledge"
    assert body["citations"] == []
    assert body["retrieved"] == []
    assert body["answer"].startswith(MODEL_KNOWLEDGE_PREFIX)
    call = generator.calls[0]
    assert call["json_mode"] is False
    assert "<passages>" not in call["messages"][1]["content"]
    assert "own training" in call["messages"][0]["content"]


def test_empty_situation_is_rejected_without_a_model_call(tmp_path):
    generator = FakeGenerator("unused")
    client = make_client(tmp_path, generator=generator)
    response = client.post("/api/flows/situation", json={"text": "   "})
    assert response.status_code == 400
    assert generator.calls == []


def test_situation_routes_respect_the_access_secret(tmp_path):
    client = make_client(tmp_path, generator=FakeGenerator("x"), secret="shared")
    assert client.post("/api/flows/situation", json={"text": "scattered"}).status_code == 401
    assert client.post("/api/dictate", files={"file": ("a.wav", wav_bytes(1), "audio/wav")}).status_code == 401


def test_cite_check_normalizes_whitespace_and_unicode():
    spans = [{"text": "The diffuse\u00a0mode lets the mind\nwander and connect ideas.", "title": "T", "page": 4}]
    kept = cite_check(["The diffuse mode  lets the mind wander", "a quote that is not there at all"], spans)
    assert len(kept) == 1
    assert kept[0]["quote"] == "The diffuse mode  lets the mind wander"
    assert kept[0]["page"] == 4
    assert cite_check(["mind"], spans) == []
    assert normalize("\ufeffA\u200b  B") == "A B"


def test_parse_grounded_reads_fenced_json():
    answer, quotes = parse_grounded(FENCE + 'json\n{"answer": "Hello", "quotes": ["Hello"]}\n' + FENCE)
    assert answer == "Hello"
    assert quotes == ["Hello"]


def test_generator_pins_model_and_disables_retries():
    seen = {}

    class Chat:
        def completions_v2(self, **kwargs):
            seen.update(kwargs)
            message = SimpleNamespace(content="ok")
            return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    generator = SarvamGenerator(SimpleNamespace(chat=Chat()))
    assert generator([{"role": "user", "content": "hi"}], json_mode=True) == "ok"
    assert seen["model"] == "sarvam-105b"
    assert seen["max_tokens"] == 4096
    assert seen["reasoning_effort"] == "none"
    assert seen["request_options"] == {"max_retries": 0}
    assert "response_format" not in seen


def test_dictator_pins_snapshot_and_auto_language():
    seen = {}

    class Raw:
        def transcribe(self, **kwargs):
            seen.update(kwargs)
            return SimpleNamespace(
                data=SimpleNamespace(
                    text="नमस्ते", transcript="नमस्ते", language_code="hi-IN", degraded=None, model=DICTATE_MODEL
                )
            )

    client = SimpleNamespace(dictate=SimpleNamespace(with_raw_response=Raw()))
    result = SarvamDictator(client)("clip.wav", wav_bytes(1), "audio/wav", "")
    assert seen["model"] == "dictate-v1-2026-11-05"
    assert seen["language_code"] == "auto"
    assert seen["request_options"] == {"max_retries": 0}
    assert result.language_code == "hi-IN"
    assert result.text == "नमस्ते"


def test_page_has_record_transcript_label_and_citations(tmp_path):
    client = make_client(tmp_path, indexed=False)
    body = client.get("/").text
    for marker in ('id="record-start"', 'id="situation-text"', 'id="grounding-label"', 'id="situation-citations"'):
        assert marker in body
    assert "/api/dictate" in body
    assert "/api/flows/situation" in body


def test_parse_grounded_reads_json_tag_wrapper():
    raw = '<json>\n{\n  "answer": "Read on.",\n  "quotes": ["switch between focused and diffuse thinking"]\n}\n</json>'
    answer, quotes = parse_grounded(raw)
    assert answer == "Read on."
    assert quotes == ["switch between focused and diffuse thinking"]


def test_single_quoted_phrases_are_candidates_but_still_cite_checked():
    from app.services.situation import quotes_in_text

    found = quotes_in_text("The book says 'study it hard by focusing intently' and 'Practice makes permanent'.")
    assert "study it hard by focusing intently" in found
    assert "Practice makes permanent" in found
    spans = [{"text": "When learning, study it hard by focusing intently.", "title": "L", "page": 12}]
    kept = cite_check(found, spans)
    assert [c["quote"] for c in kept] == ["study it hard by focusing intently"]


def test_unverified_quotation_is_not_shown_as_a_quote_in_the_answer(tmp_path):
    reply = json.dumps(
        {
            "answer": (
                'Try this: "The diffuse mode lets the mind wander and connect ideas." '
                'The book also says "Focus is a muscle that never tires." Read on.'
            ),
            "quotes": [
                "The diffuse mode lets the mind wander and connect ideas.",
                "Focus is a muscle that never tires.",
            ],
        }
    )
    client = make_client(tmp_path, generator=FakeGenerator(reply))
    body = client.post("/api/flows/situation", json={"text": "scattered"}).json()
    assert [c["quote"] for c in body["citations"]] == ["The diffuse mode lets the mind wander and connect ideas."]
    assert '"The diffuse mode lets the mind wander and connect ideas."' in body["answer"]
    assert '"Focus is a muscle that never tires."' not in body["answer"]
    assert "Focus is a muscle that never tires." in body["answer"]


def test_valid_quote_in_the_answer_is_cited_even_when_not_listed(tmp_path):
    reply = json.dumps(
        {
            "answer": 'Remember: "switch between focused and diffuse thinking" and keep going.',
            "quotes": ["Focus is a muscle that never tires."],
        }
    )
    client = make_client(tmp_path, generator=FakeGenerator(reply))
    body = client.post("/api/flows/situation", json={"text": "scattered"}).json()
    assert [c["quote"] for c in body["citations"]] == ["switch between focused and diffuse thinking"]
    assert body["citations"][0]["title"] == "Learning how to learn"
    assert body["citations"][0]["page"] == 1
    assert '"switch between focused and diffuse thinking"' in body["answer"]


def test_model_knowledge_answer_shows_no_quotations(tmp_path):
    generator = FakeGenerator('You could read \u201cDeep Work\u201d. It says "focus on one thing".')
    client = make_client(tmp_path, generator=generator)
    body = client.post("/api/flows/situation", json={"text": "miss: bicycle chain"}).json()
    assert body["grounding"] == "model_knowledge"
    assert body["citations"] == []
    assert body["answer"].startswith(MODEL_KNOWLEDGE_PREFIX)
    assert "\u201c" not in body["answer"] and "\u201d" not in body["answer"] and '"' not in body["answer"]
    assert "Deep Work" in body["answer"]
    assert "focus on one thing" in body["answer"]


def test_hindi_answer_keeps_verified_quote_and_drops_unverified_marks(tmp_path):
    reply = json.dumps(
        {
            "answer": (
                '\u0915\u093f\u0924\u093e\u092c \u0915\u0939\u0924\u0940 \u0939\u0948: "The diffuse mode lets the mind wander and connect ideas." '
                '\u0914\u0930 "\u092f\u0939 \u090f\u0915 \u091d\u0942\u0920\u093e \u0909\u0926\u094d\u0927\u0930\u0923 \u0939\u0948 \u091c\u094b \u0915\u093f\u0924\u093e\u092c \u092e\u0947\u0902 \u0928\u0939\u0940\u0902 \u0939\u0948\u0964" \u0906\u0917\u0947 \u092a\u0922\u093c\u0947\u0902\u0964'
            ),
            "quotes": [],
        },
        ensure_ascii=False,
    )
    client = make_client(tmp_path, generator=FakeGenerator(reply))
    body = client.post("/api/flows/situation", json={"text": "scattered", "language": "hi-IN"}).json()
    assert [c["quote"] for c in body["citations"]] == ["The diffuse mode lets the mind wander and connect ideas."]
    assert '"The diffuse mode lets the mind wander and connect ideas."' in body["answer"]
    assert body["answer"].count('"') == 2
    assert "\u091d\u0942\u0920\u093e \u0909\u0926\u094d\u0927\u0930\u0923" in body["answer"]
    assert "\u0906\u0917\u0947 \u092a\u0922\u093c\u0947\u0902\u0964" in body["answer"]


def test_apostrophes_are_not_treated_as_quotation_marks():
    from app.services.situation import drop_unverified_quotations, quotes_in_text

    text = "You don't have to hurry; the students' notes and the readers' plans say it's fine."
    assert quotes_in_text(text) == []
    assert drop_unverified_quotations(text, []) == text

    curly = "Don\u2019t stop, it\u2019s the students\u2019 turn."
    assert quotes_in_text(curly) == []
    assert drop_unverified_quotations(curly, []) == curly

    quoted = "He said 'the students' books are on the desk' and didn't move."
    assert quotes_in_text(quoted) == ["the students' books are on the desk"]
    assert drop_unverified_quotations(quoted, []) == "He said the students' books are on the desk and didn't move."

    spans = [{"text": "When learning, study it hard by focusing intently.", "title": "L", "page": 12}]
    kept = "Read 'study it hard by focusing intently' and don't stop."
    assert drop_unverified_quotations(kept, spans) == kept
