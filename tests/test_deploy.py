import os

os.environ.setdefault("SARVAM_API_KEY", "test-key-not-a-secret")

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app import deploy
from app.main import create_app
from test_phase2 import DirectionalEmbedder, client_for, forbid_ocr, settings


def make_snapshot(tmp_path):
    source = tmp_path / "source"
    client = client_for(source, forbid_ocr)
    response = client.post(
        "/api/bookbank/books",
        files={"file": ("book.txt", b"Focused attention and diffuse thinking help learning.", "text/plain")},
    )
    assert response.status_code in (200, 201)
    key = Fernet.generate_key().decode()
    snapshot = tmp_path / "snapshot.enc"
    deploy.pack(source / "bookbank.sqlite", snapshot, key)
    return snapshot, key


def test_encrypted_snapshot_restores_and_keeps_existing_index(tmp_path):
    snapshot, key = make_snapshot(tmp_path)
    assert b"Focused attention" not in snapshot.read_bytes()
    target = tmp_path / "restored"
    deploy.restore(target, key, snapshot)
    app = create_app(settings(target), embedder=DirectionalEmbedder(), ocr=forbid_ocr)
    client = TestClient(app)
    assert len(client.get("/api/bookbank/books").json()["books"]) == 1
    spans = client.post("/api/bookbank/retrieve", json={"query": "learning"}).json()["spans"]
    assert spans and "Focused attention" in spans[0]["text"]
    book = client.get("/api/bookbank/books").json()["books"][0]
    assert client.delete("/api/bookbank/books/" + book["id"]).status_code == 200
    deploy.restore(target, key, snapshot)
    assert client.get("/api/bookbank/books").json()["books"] == []


def test_wrong_key_does_not_create_empty_index(tmp_path):
    snapshot, _ = make_snapshot(tmp_path)
    target = tmp_path / "restored"
    with pytest.raises(SystemExit):
        deploy.restore(target, Fernet.generate_key().decode(), snapshot)
    assert not (target / "bookbank.sqlite").exists()


def test_public_app_requires_access_secret(tmp_path, monkeypatch):
    snapshot, key = make_snapshot(tmp_path)
    monkeypatch.setenv("SARVAM_API_KEY", "test-key-not-a-secret")
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "public"))
    monkeypatch.setenv("INDEX_ENCRYPTION_KEY", key)
    monkeypatch.setenv("ACCESS_SECRET", "")
    with pytest.raises(SystemExit):
        deploy.create_deployed_app(snapshot)
    monkeypatch.setenv("ACCESS_SECRET", "shared-test-secret")
    client = TestClient(deploy.create_deployed_app(snapshot))
    assert client.get("/health").status_code == 200
    page = client.get("/")
    assert page.status_code == 200
    assert "shared-test-secret" not in page.text
    assert key not in page.text
    cfg = client.get("/access-config").json()
    assert cfg["required"] is True
    assert set(cfg.keys()) == {"required", "judge_enabled"}
    assert client.get("/api/bookbank/books").status_code == 401
    assert client.get("/api/bookbank/books", headers={"x-access-secret": "wrong"}).status_code == 401
    assert client.post("/api/flows/situation", json={"text": "hello"}).status_code == 401
    allowed = client.get("/api/bookbank/books", headers={"x-access-secret": "shared-test-secret"})
    assert allowed.status_code == 200
    assert len(allowed.json()["books"]) == 1


def test_local_page_reports_no_access_requirement(tmp_path):
    client = client_for(tmp_path, forbid_ocr)
    assert client.get("/access-config").json() == {"required": False, "judge_enabled": False}
