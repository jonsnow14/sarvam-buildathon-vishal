import os

os.environ.setdefault("SARVAM_API_KEY", "test-key-not-a-secret")

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.settings import CHAT_MODEL, EMBED_MODEL, Settings, require_api_key
from app.sarvam_client import build_client


def test_missing_api_key_stops_startup():
    with pytest.raises(SystemExit):
        require_api_key("  ")


def test_models_are_pinned():
    assert CHAT_MODEL == "sarvam-105b"
    assert EMBED_MODEL == "embeddinggemma-2"


def test_health_and_disabled_regions(tmp_path):
    settings = Settings(
        api_subscription_key="test-key-not-a-secret",
        access_secret="",
        bookbank_min_score=0.45,
        page_cap=20,
        data_dir=tmp_path,
        host="127.0.0.1",
        port=8000,
    )
    client = TestClient(create_app(settings))

    health = client.get("/health")
    assert health.status_code == 200
    assert health.json() == {"status": "ok"}

    page = client.get("/")
    assert page.status_code == 200
    body = page.text
    assert body.count("<fieldset disabled>") == 0
    book_bank = body.split('id="book-bank"', 1)[1].split("</section>", 1)[0]
    assert "<fieldset disabled>" not in book_bank
    situation = body.split('id="situation"', 1)[1].split("</section>", 1)[0]
    assert "<fieldset disabled>" not in situation
    explain = body.split('id="explain"', 1)[1].split("</section>", 1)[0]
    assert "<fieldset disabled>" not in explain
    translate = body.split('id="translate"', 1)[1].split("</section>", 1)[0]
    assert "<fieldset disabled>" not in translate
    assert "<title>विद्यामित्र (vidyāmitra)</title>" in body
    for region in ("विद्यामित्र", "परिस्थिति (paristhiti)", "व्याख्या (vyākhyā)", "अनुवाद (anuvāda)"):
        assert region in body

    built = build_client(settings)
    assert built is not None
