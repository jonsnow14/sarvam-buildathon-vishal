"""Tests for Sarvam token & cost telemetry, pricing, privacy, safety, and log fetcher."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import struct
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from app.bookbank.embed import SarvamEmbedder
from app.bookbank.ocr import SarvamOcr
from app.main import create_app
from app.pricing import PRICING_SOURCE, PRICING_VERSION, estimate_cost_inr
from app.services.dictate import SarvamDictator
from app.services.image_text import PageReader
from app.services.situation import SarvamGenerator
from app.services.speech import SarvamSpeech
from app.services.translate import SarvamTranslator
from app.settings import Settings
from app.telemetry import (
    EVENT_NAME,
    SarvamTelemetry,
    extract_dictate_seconds,
    extract_token_usage,
    summarize_records,
)
from scripts.fetch_usage_logs import (
    extract_usage_record,
    fetch_render_usage_logs,
    load_local_jsonl,
    main as fetch_main,
)


def _make_wav(seconds: float = 1.0, rate: int = 16000) -> bytes:
    n_samples = int(seconds * rate)
    pcm = b"\x00\x00" * n_samples
    data_size = len(pcm)
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + data_size,
        b"WAVE",
        b"fmt ",
        16,
        1,
        1,
        rate,
        rate * 2,
        2,
        16,
        b"data",
        data_size,
    )
    return header + pcm


def _make_settings(tmp_path: Path, **overrides) -> Settings:
    base = dict(
        api_subscription_key="sk-test-secret-never-log-me",
        access_secret="owner-secret-never-log-me",
        bookbank_min_score=0.45,
        page_cap=20,
        data_dir=tmp_path,
        host="127.0.0.1",
        port=8000,
        trial_enabled=True,
        trial_signing_key="trial-sign-secret-never-log-me",
        judge_access_code="judge-code-never-log-me",
        judge_signing_key="judge-sign-secret-never-log-me",
        telemetry_enabled=True,
    )
    base.update(overrides)
    return Settings(**base)


def test_extract_token_usage_objects_dicts_and_missing():
    # SDK-like object with cached tokens
    resp_obj = SimpleNamespace(
        usage=SimpleNamespace(
            prompt_tokens=1000,
            completion_tokens=200,
            total_tokens=1200,
            prompt_tokens_details=SimpleNamespace(cached_tokens=400),
        )
    )
    assert extract_token_usage(resp_obj) == (1000, 400, 200, 1200)

    # Dict payload (e.g. /v2/embeddings)
    resp_dict = {"usage": {"prompt_tokens": 350, "total_tokens": 350}}
    assert extract_token_usage(resp_dict) == (350, None, None, 350)

    # Missing usage must return None (never guess)
    assert extract_token_usage(SimpleNamespace()) == (None, None, None, None)
    assert extract_token_usage({}) == (None, None, None, None)


def test_extract_dictate_seconds():
    resp = SimpleNamespace(usage=SimpleNamespace(billed_seconds=4.5))
    assert extract_dictate_seconds(resp, fallback_seconds=2.0) == 4.5
    assert extract_dictate_seconds(SimpleNamespace(), fallback_seconds=3.25) == 3.25
    assert extract_dictate_seconds(SimpleNamespace(), fallback_seconds=None) is None


def test_pricing_cost_math_and_unknown_models(monkeypatch):
    # sarvam-105b: 10/1M input, 0.25/1M cached, 25/1M output
    # 600 uncached + 400 cached + 200 output => (0.006 + 0.0001 + 0.005) = 0.0111
    cost, status = estimate_cost_inr(
        model="sarvam-105b",
        prompt_tokens=1000,
        cached_prompt_tokens=400,
        completion_tokens=200,
    )
    assert status == "estimated"
    assert cost == pytest.approx(0.0111, abs=1e-6)

    # sarvam-105b with missing tokens => unknown (never guess)
    assert estimate_cost_inr(model="sarvam-105b", prompt_tokens=None, completion_tokens=None) == (None, "unknown")

    # embeddinggemma-2: 2/1M input only
    cost, status = estimate_cost_inr(model="embeddinggemma-2", prompt_tokens=500_000)
    assert status == "estimated"
    assert cost == pytest.approx(1.0, abs=1e-6)

    # sarvam-translate:v1: 2.00 / 1,000 chars
    cost, status = estimate_cost_inr(model="sarvam-translate:v1", input_chars=500)
    assert status == "estimated"
    assert cost == pytest.approx(1.0, abs=1e-6)

    # text-lid: 0.35 / 1,000 chars
    cost, status = estimate_cost_inr(model="text-lid", input_chars=1000)
    assert status == "estimated"
    assert cost == pytest.approx(0.35, abs=1e-6)

    # dictate-v1-2026-11-05: 0.50 / min
    cost, status = estimate_cost_inr(model="dictate-v1-2026-11-05", audio_seconds=30.0)
    assert status == "estimated"
    assert cost == pytest.approx(0.25, abs=1e-6)

    # degraded/failed dictate is not billed
    assert estimate_cost_inr(
        model="dictate-v1-2026-11-05", audio_seconds=30.0, not_billed=True
    ) == (0.0, "not_billed")
    assert estimate_cost_inr(model="sarvam-105b", status="error", prompt_tokens=100, completion_tokens=50) == (
        0.0,
        "not_billed",
    )

    # sarvam-vision-v1: 0.50 / page
    cost, status = estimate_cost_inr(model="sarvam-vision-v1", pages=3)
    assert status == "estimated"
    assert cost == pytest.approx(1.5, abs=1e-6)

    # bulbul:v4-pro has no public price => None / unknown
    assert estimate_cost_inr(model="bulbul:v4-pro", input_chars=500) == (None, "unknown")

    # Env override allows plugging in a rate for bulbul:v4-pro
    monkeypatch.setenv("SARVAM_PRICING_OVERRIDES_JSON", json.dumps({"bulbul:v4-pro": {"per_1k_chars_inr": 3.0}}))
    cost, status = estimate_cost_inr(model="bulbul:v4-pro", input_chars=500)
    assert status == "estimated"
    assert cost == pytest.approx(1.5, abs=1e-6)


def test_telemetry_disabled_emits_nothing(tmp_path):
    buf = io.StringIO()
    jsonl = tmp_path / "sarvam_usage.jsonl"
    tel = SarvamTelemetry(enabled=False, jsonl_path=jsonl, stdout_stream=buf)
    res = tel.record(endpoint="/translate", model="sarvam-translate:v1", status="ok", latency_ms=12.0, input_chars=100)
    assert res is None
    assert buf.getvalue() == ""
    assert not jsonl.exists()


def test_telemetry_failure_safety(tmp_path):
    class BrokenStream:
        def write(self, _data):
            raise OSError("stdout broken")

        def flush(self):
            raise OSError("flush broken")

    # Point jsonl_path at a directory so opening it as a file raises IsADirectoryError
    bad_path = tmp_path / "is_a_dir"
    bad_path.mkdir()
    tel = SarvamTelemetry(enabled=True, jsonl_path=bad_path, stdout_stream=BrokenStream())
    # Must never raise
    entry = tel.record(endpoint="/translate", model="sarvam-translate:v1", status="ok", latency_ms=5.0, input_chars=50)
    assert entry is not None
    assert entry["event"] == EVENT_NAME


def test_no_secrets_or_user_text_logged(tmp_path):
    buf = io.StringIO()
    jsonl = tmp_path / "sarvam_usage.jsonl"
    tel = SarvamTelemetry(enabled=True, jsonl_path=jsonl, stdout_stream=buf)

    secret_text = "SUPER_SECRET_USER_PASSAGE_DO_NOT_LOG_12345"
    secret_answer = "SUPER_SECRET_MODEL_ANSWER_DO_NOT_LOG_67890"

    fake_client = SimpleNamespace(
        chat=SimpleNamespace(
            completions_v2=lambda **kwargs: SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=secret_answer), finish_reason="stop")],
                usage=SimpleNamespace(prompt_tokens=120, completion_tokens=45, total_tokens=165),
            )
        ),
        text=SimpleNamespace(
            identify_language=lambda **kwargs: SimpleNamespace(language_code="hi-IN"),
            translate=lambda **kwargs: SimpleNamespace(translated_text=secret_answer),
        ),
        dictate=SimpleNamespace(
            with_raw_response=SimpleNamespace(
                transcribe=lambda **kwargs: SimpleNamespace(
                    data=SimpleNamespace(
                        text=secret_answer,
                        transcript=secret_text,
                        language_code="hi-IN",
                        degraded=None,
                        usage=SimpleNamespace(billed_seconds=2.0),
                    )
                )
            )
        ),
    )

    gen = SarvamGenerator(fake_client, telemetry=tel)
    assert gen([{"role": "user", "content": secret_text}]) == secret_answer

    tr = SarvamTranslator(fake_client, telemetry=tel)
    assert tr.identify(secret_text) == "hi-IN"
    assert tr(secret_text, "hi-IN", "en-IN") == secret_answer

    dic = SarvamDictator(fake_client, telemetry=tel)
    dic("clip.wav", _make_wav(1.5), "audio/wav")

    wav_b64 = base64.b64encode(_make_wav(1.2)).decode("ascii")
    tts_transport = httpx.MockTransport(lambda req: httpx.Response(200, json={"audios": [wav_b64]}))
    speech = SarvamSpeech("sk-secret-api-key-xyz", transport=tts_transport, telemetry=tel)
    speech.synthesize(secret_text, "en-IN")

    raw_stdout = buf.getvalue()
    raw_jsonl = jsonl.read_text(encoding="utf-8")
    assert raw_stdout == raw_jsonl

    for forbidden in (secret_text, secret_answer, "sk-secret-api-key-xyz"):
        assert forbidden not in raw_stdout

    lines = [json.loads(line) for line in raw_stdout.strip().splitlines()]
    assert len(lines) == 5
    for rec in lines:
        assert rec["event"] == EVENT_NAME
        assert rec["timestamp"].endswith("+05:30")
        assert rec["pricing_source"] == PRICING_SOURCE
        assert rec["pricing_version"] == PRICING_VERSION

    # Verify chat tokens & cost
    chat_rec = lines[0]
    assert chat_rec["model"] == "sarvam-105b"
    assert chat_rec["prompt_tokens"] == 120
    assert chat_rec["completion_tokens"] == 45
    assert chat_rec["total_tokens"] == 165
    assert chat_rec["cost_status"] == "estimated"
    assert chat_rec["cost_inr"] > 0

    # Verify TTS has unknown cost and captured audio seconds
    tts_rec = lines[4]
    assert tts_rec["model"] == "bulbul:v4-pro"
    assert tts_rec["cost_inr"] is None
    assert tts_rec["cost_status"] == "unknown"
    assert tts_rec["audio_seconds"] == pytest.approx(1.2, abs=0.05)


def test_embedder_and_ocr_telemetry(tmp_path, monkeypatch):
    buf = io.StringIO()
    tel = SarvamTelemetry(enabled=True, jsonl_path=tmp_path / "u.jsonl", stdout_stream=buf)
    settings = _make_settings(tmp_path)

    def fake_post(url, headers=None, json=None, timeout=None):
        return httpx.Response(
            200,
            json={
                "data": [{"index": 0, "embedding": [1.0, 0.0]}],
                "usage": {"prompt_tokens": 250, "total_tokens": 250},
            },
        )

    monkeypatch.setattr("app.bookbank.embed.httpx.post", fake_post)
    emb = SarvamEmbedder(settings, telemetry=tel)
    vec = emb.embed_query("how to stay calm")
    assert len(vec) == 2

    fake_doc_client = SimpleNamespace(
        doc_ai=SimpleNamespace(
            parse=lambda **kwargs: SimpleNamespace(job_id="job-1"),
            get_status=lambda job_id: SimpleNamespace(status="completed"),
            get_results=lambda job_id, format="json": SimpleNamespace(
                type="digitise",
                documents=[
                    SimpleNamespace(
                        pages=[
                            SimpleNamespace(
                                page_num=1,
                                blocks=[SimpleNamespace(reading_order=1, layout_tag="body", text="Hello page 1")],
                            ),
                            SimpleNamespace(
                                page_num=2,
                                blocks=[SimpleNamespace(reading_order=1, layout_tag="body", text="Hello page 2")],
                            ),
                        ]
                    )
                ],
            ),
        )
    )
    ocr = SarvamOcr(fake_doc_client, telemetry=tel)
    pages = ocr(b"%PDF-1.4 fake", "scan.pdf", "en-IN")
    assert len(pages) == 2

    # Minimal valid PNG header for PageReader
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    reader = PageReader(fake_doc_client, telemetry=tel)
    text = reader(png_bytes, "en-IN")
    assert "Hello page 1" in text

    lines = [json.loads(l) for l in buf.getvalue().strip().splitlines()]
    assert len(lines) == 3
    assert lines[0]["endpoint"] == "/v2/embeddings"
    assert lines[0]["prompt_tokens"] == 250
    assert lines[0]["cost_inr"] == pytest.approx(0.0005, abs=1e-6)
    assert lines[1]["endpoint"] == "/doc-ai/parse"
    assert lines[1]["pages"] == 2
    assert lines[1]["cost_inr"] == pytest.approx(1.0, abs=1e-6)
    assert lines[2]["endpoint"] == "/doc-ai/parse"
    assert lines[2]["pages"] == 1
    assert lines[2]["cost_inr"] == pytest.approx(0.5, abs=1e-6)


def test_owner_only_recent_endpoint_and_access_types(tmp_path):
    settings = _make_settings(tmp_path)
    fake_sarvam = SimpleNamespace(
        text=SimpleNamespace(
            identify_language=lambda **kwargs: SimpleNamespace(language_code="hi-IN"),
            translate=lambda **kwargs: SimpleNamespace(translated_text="Hello world"),
        )
    )
    app = create_app(
        settings=settings,
        translator=SarvamTranslator(fake_sarvam),
    )
    client = TestClient(app)

    # 1. Owner call to translate records access_type=owner and feature=anuvaad_translate
    r = client.post(
        "/api/flows/translate",
        headers={"x-access-secret": settings.access_secret},
        json={"text": "नमस्ते दुनिया", "source_language_code": "hi-IN", "target_language_code": "en-IN"},
    )
    assert r.status_code == 200
    assert r.headers.get("X-Request-Id")

    # 2. Unauthenticated cannot access /api/telemetry/recent
    assert client.get("/api/telemetry/recent").status_code == 401

    # 3. Trial user gets 403 on /api/telemetry/recent
    trial_client = TestClient(app)
    assert trial_client.post("/api/trial/start").status_code == 200
    assert trial_client.get("/api/telemetry/recent").status_code == 403

    # Trial call to translate records access_type=trial and hashed session (not raw cookie)
    tr_resp = trial_client.post(
        "/api/flows/translate",
        json={"text": "नमस्ते", "source_language_code": "hi-IN", "target_language_code": "en-IN"},
    )
    assert tr_resp.status_code == 200

    # 4. Judge user gets 403 on /api/telemetry/recent
    judge_client = TestClient(app)
    j_login = judge_client.post("/api/judge/login", json={"code": settings.judge_access_code})
    assert j_login.status_code == 200
    assert judge_client.get("/api/telemetry/recent").status_code == 403

    # 5. Owner gets 200 with records and summary
    rec_resp = client.get(
        "/api/telemetry/recent?limit=10",
        headers={"x-access-secret": settings.access_secret},
    )
    assert rec_resp.status_code == 200
    body = rec_resp.json()
    assert body["enabled"] is True
    assert body["count"] == 2
    access_types = [row["access_type"] for row in body["records"]]
    assert access_types == ["owner", "trial"]
    assert body["records"][0]["feature"] == "anuvaad_translate"
    assert body["records"][1]["session_hash"] is not None
    assert len(body["records"][1]["session_hash"]) == 12
    # Raw cookie value must not appear anywhere in serialized response
    raw_body = json.dumps(body)
    for secret_val in (
        settings.api_subscription_key,
        settings.access_secret,
        settings.trial_signing_key,
        settings.judge_access_code,
        settings.judge_signing_key,
    ):
        assert secret_val not in raw_body


def _translate_app(tmp_path):
    settings = _make_settings(tmp_path)
    fake_sarvam = SimpleNamespace(
        text=SimpleNamespace(
            identify_language=lambda **kwargs: SimpleNamespace(language_code="hi-IN"),
            translate=lambda **kwargs: SimpleNamespace(translated_text="Hello world"),
        )
    )
    app = create_app(settings=settings, translator=SarvamTranslator(fake_sarvam))
    # Mirror production (python -m app.deploy): access middleware wraps the app.
    from app.trial import install_api_access_middleware

    install_api_access_middleware(app, settings, app.state.trial)
    return settings, app


_TRANSLATE_BODY = {"text": "नमस्ते दुनिया", "source_language_code": "hi-IN", "target_language_code": "en-IN"}


def test_actor_attribution_owner_trial_judge(tmp_path):
    settings, app = _translate_app(tmp_path)

    owner = TestClient(app)
    assert owner.post(
        "/api/flows/translate",
        headers={"x-access-secret": settings.access_secret},
        json=_TRANSLATE_BODY,
    ).status_code == 200

    trial = TestClient(app)
    assert trial.post("/api/trial/start").status_code == 200
    assert trial.post("/api/flows/translate", json=_TRANSLATE_BODY).status_code == 200
    trial_cookie = trial.cookies.get("vm_trial")

    judge = TestClient(app)
    assert judge.post("/api/judge/login", json={"code": settings.judge_access_code}).status_code == 200
    assert judge.post("/api/flows/translate", json=_TRANSLATE_BODY).status_code == 200
    judge_cookie = judge.cookies.get("vm_judge")

    # A public visitor without any session cannot reach Sarvam at all.
    assert TestClient(app).post("/api/flows/translate", json=_TRANSLATE_BODY).status_code == 401

    resp = owner.get("/api/telemetry/recent?limit=50", headers={"x-access-secret": settings.access_secret})
    assert resp.status_code == 200
    body = resp.json()
    records = body["records"]
    assert [r["actor"] for r in records] == ["owner", "trial", "judge"]
    assert [r["access_type"] for r in records] == ["owner", "trial", "judge"]
    for rec in records:
        assert rec["feature"] == "anuvaad_translate"
        assert rec["route"] == "/api/flows/translate"
    assert records[0]["session_hash"] is None
    assert records[1]["session_hash"] and len(records[1]["session_hash"]) == 12
    assert records[2]["session_hash"] and len(records[2]["session_hash"]) == 12
    assert set(body["summary"]["by_actor"]) == {"owner", "trial", "judge"}

    raw = json.dumps(body)
    for sensitive in (
        trial_cookie,
        judge_cookie,
        settings.judge_access_code,
        settings.access_secret,
        settings.api_subscription_key,
        "नमस्ते",
    ):
        if sensitive:
            assert sensitive not in raw

    hdr = {"x-access-secret": settings.access_secret}
    only_judge = owner.get("/api/telemetry/recent?actor=judge", headers=hdr).json()
    assert [r["actor"] for r in only_judge["records"]] == ["judge"]
    assert only_judge["actor_filter"] == "judge"
    only_trial = owner.get("/api/telemetry/recent?actor=trial", headers=hdr).json()
    assert [r["actor"] for r in only_trial["records"]] == ["trial"]
    assert owner.get("/api/telemetry/recent?actor=bogus", headers=hdr).status_code == 400
    assert judge.get("/api/telemetry/recent?actor=judge").status_code == 403


def test_session_hash_is_salted_and_optional():
    from app.telemetry import hash_session_id

    sid = "0123456789abcdef0123456789abcdef"
    assert hash_session_id(sid) is None
    a = hash_session_id(sid, b"salt-a")
    b = hash_session_id(sid, b"salt-b")
    assert a and b and a != b and len(a) == 12
    assert a != hashlib.sha256(sid.encode()).hexdigest()[:12]
    assert sid not in a


def test_fetch_usage_logs_script_render_and_local(tmp_path):
    rec1 = {
        "event": EVENT_NAME,
        "timestamp": "2026-12-29T15:00:00.000+05:30",
        "request_id": "req1",
        "feature": "vidyamitra_situation",
        "route": "/api/flows/situation",
        "endpoint": "/v2/chat/completions",
        "model": "sarvam-105b",
        "access_type": "owner",
        "status": "ok",
        "latency_ms": 500.0,
        "prompt_tokens": 1000,
        "completion_tokens": 200,
        "total_tokens": 1200,
        "cost_inr": 0.015,
        "cost_status": "estimated",
    }
    rec2 = {
        "event": EVENT_NAME,
        "timestamp": "2026-12-29T15:05:00.000+05:30",
        "request_id": "req2",
        "feature": "anuvaad_speech",
        "route": "/api/flows/translate/speech",
        "endpoint": "/text-to-speech",
        "model": "bulbul:v4-pro",
        "access_type": "judge",
        "status": "ok",
        "latency_ms": 300.0,
        "input_chars": 150,
        "audio_seconds": 3.5,
        "cost_inr": None,
        "cost_status": "unknown",
    }

    assert extract_usage_record("INFO " + json.dumps(rec1)) == rec1
    assert extract_usage_record("normal log line without json") is None

    # Mock Render API pagination + ownerId auto-resolution
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if request.url.path.endswith("/services/srv-test"):
            return httpx.Response(200, json={"id": "srv-test", "ownerId": "tea-owner-123"})
        if request.url.path.endswith("/logs"):
            if request.url.params.get("startTime") == "2026-12-29T09:32:00Z":
                return httpx.Response(
                    200,
                    json={
                        "hasMore": False,
                        "logs": [{"id": "2", "message": json.dumps(rec2), "timestamp": "2026-12-29T09:35:00Z"}],
                    },
                )
            return httpx.Response(
                200,
                json={
                    "hasMore": True,
                    "nextStartTime": "2026-12-29T09:32:00Z",
                    "nextEndTime": "2026-12-29T10:00:00Z",
                    "logs": [
                        {"id": "1", "message": json.dumps(rec1), "timestamp": "2026-12-29T09:30:00Z"},
                        {"id": "noise", "message": "GET /health 200", "timestamp": "2026-12-29T09:31:00Z"},
                    ],
                },
            )
        return httpx.Response(404)

    fetched = fetch_render_usage_logs(
        api_key="rnd-fake-key",
        service_id="srv-test",
        start_time="2026-12-29T09:00:00Z",
        end_time="2026-12-29T10:00:00Z",
        transport=httpx.MockTransport(handler),
    )
    assert len(fetched) == 2
    assert fetched[0]["request_id"] == "req1"
    assert fetched[1]["request_id"] == "req2"

    # Local JSONL CLI mode + JSON output
    jsonl = tmp_path / "local.jsonl"
    jsonl.write_text(json.dumps(rec1) + "\n" + json.dumps(rec2) + "\n", encoding="utf-8")
    out_json = tmp_path / "report.json"
    rc = fetch_main(["--local", str(jsonl), "--out", str(out_json)])
    assert rc == 0
    report = json.loads(out_json.read_text(encoding="utf-8"))
    assert report["count"] == 2
    assert report["summary"]["totals"]["calls"] == 2
    assert report["summary"]["totals"]["total_tokens"] == 1200
    assert report["summary"]["totals"]["cost_inr"] == pytest.approx(0.015, abs=1e-6)
    assert report["summary"]["totals"]["unknown_cost_calls"] == 1
    assert "2026-12-29" in report["summary"]["by_day_ist"]
    assert len(load_local_jsonl(jsonl)) == 2
    assert summarize_records([rec1, rec2])["by_model"]["bulbul:v4-pro"]["unknown_cost_calls"] == 1
