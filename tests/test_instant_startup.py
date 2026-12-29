import os
import threading
import time

os.environ.setdefault("SARVAM_API_KEY", "test-key-not-a-secret")

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app import deploy
from test_deploy import make_snapshot


def test_instant_startup_serves_page_and_health_while_warming_up_then_enforces_auth(tmp_path, monkeypatch):
    snapshot, key = make_snapshot(tmp_path)
    monkeypatch.setenv("SARVAM_API_KEY", "test-key-not-a-secret")
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "public"))
    monkeypatch.setenv("INDEX_ENCRYPTION_KEY", key)
    monkeypatch.setenv("ACCESS_SECRET", "shared-test-secret")
    monkeypatch.setenv("JUDGE_ACCESS_CODE", "judge-test-code-123456")
    monkeypatch.setenv("TRIAL_ENABLED", "1")

    entered_restore = threading.Event()
    release_restore = threading.Event()
    real_restore = deploy.restore

    def gated_restore(data_dir, restore_key, snap=deploy.SNAPSHOT):
        entered_restore.set()
        assert release_restore.wait(timeout=10), "timed out waiting to release restore"
        return real_restore(data_dir, restore_key, snap)

    monkeypatch.setattr(deploy, "restore", gated_restore)

    t0 = time.monotonic()
    app = deploy.create_deployed_app(snapshot, background_startup=True)
    assert time.monotonic() - t0 < 1.0
    assert entered_restore.wait(timeout=5)
    assert not app.is_ready

    client = TestClient(app, base_url="https://testserver")

    # 1. Liveness and static page respond 200 immediately during warm-up
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json() == {"status": "ok"}
    assert client.head("/health").status_code == 200

    page = client.get("/")
    assert page.status_code == 200
    assert "text/html" in page.headers["content-type"]
    assert 'id="warmup-overlay"' in page.text
    assert "Warming up, this takes a few seconds" in page.text
    assert "shared-test-secret" not in page.text
    assert "judge-test-code-123456" not in page.text
    assert key not in page.text

    # 2. Readiness and all API/auth routes return clean 503 warming_up with Retry-After
    ready = client.get("/ready")
    assert ready.status_code == 503
    assert ready.headers.get("retry-after") == "2"
    assert ready.json() == {"ready": False, "error": "warming_up", "retry_after": 2}

    for method, path, kwargs in [
        ("GET", "/access-config", {}),
        ("GET", "/api/bookbank/books", {}),
        ("GET", "/api/bookbank/books", {"headers": {"x-access-secret": "shared-test-secret"}}),
        ("POST", "/api/judge/login", {"json": {"code": "judge-test-code-123456"}}),
        ("GET", "/api/judge/status", {}),
        ("POST", "/api/trial/start", {}),
        ("POST", "/api/flows/translate", {"json": {"text": "नमस्ते", "target_language": "en-IN"}}),
    ]:
        resp = client.request(method, path, **kwargs)
        assert resp.status_code == 503, f"{method} {path} returned {resp.status_code}"
        assert resp.headers.get("retry-after") == "2"
        assert resp.headers.get("cache-control") == "no-store"
        body = resp.json()
        assert body["error"] == "warming_up"
        assert body["retry_after"] == 2
        assert "set-cookie" not in resp.headers

    # 3. Release setup and wait for readiness
    release_restore.set()
    assert app.wait_until_ready(timeout=10)
    assert app.is_ready

    # 4. After ready, /ready returns 200 and all access controls are enforced
    assert client.get("/ready").status_code == 200
    assert client.get("/ready").json() == {"ready": True}
    assert client.get("/access-config").json() == {"required": True, "judge_enabled": True}

    # Unauthenticated API call is rejected with 401 (no warm-up bypass)
    assert client.get("/api/bookbank/books").status_code == 401

    # Owner access works and sees restored snapshot book
    owner_books = client.get("/api/bookbank/books", headers={"x-access-secret": "shared-test-secret"})
    assert owner_books.status_code == 200
    books = owner_books.json()["books"]
    assert len(books) == 1
    shared_book_id = books[0]["id"]

    # Judge login rejects bad code and accepts valid code with proper gating
    bad_judge = client.post("/api/judge/login", json={"code": "wrong-code"})
    assert bad_judge.status_code == 401

    good_judge = client.post("/api/judge/login", json={"code": "judge-test-code-123456"})
    assert good_judge.status_code == 200
    assert good_judge.json()["active"] is True

    judge_books = client.get("/api/bookbank/books")
    assert judge_books.status_code == 200
    assert len(judge_books.json()["books"]) == 1

    # Judge cannot delete shared snapshot book
    del_shared = client.delete(f"/api/bookbank/books/{shared_book_id}")
    assert del_shared.status_code == 403


def test_instant_startup_reports_startup_failed_without_leaking_secrets(tmp_path, monkeypatch):
    snapshot, _ = make_snapshot(tmp_path)
    wrong_key = Fernet.generate_key().decode()
    monkeypatch.setenv("SARVAM_API_KEY", "test-key-not-a-secret")
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "broken"))
    monkeypatch.setenv("INDEX_ENCRYPTION_KEY", wrong_key)
    monkeypatch.setenv("ACCESS_SECRET", "shared-test-secret")

    app = deploy.create_deployed_app(snapshot, background_startup=True)
    assert not app.wait_until_ready(timeout=10)
    assert app.startup_error == "startup_failed"

    client = TestClient(app)
    ready = client.get("/ready")
    assert ready.status_code == 503
    assert ready.json() == {"ready": False, "error": "startup_failed"}
    assert wrong_key not in ready.text

    health = client.get("/health")
    assert health.status_code == 503
    assert health.json()["error"] == "startup_failed"

    api = client.get("/api/bookbank/books")
    assert api.status_code == 503
    assert api.json()["error"] == "startup_failed"
    assert wrong_key not in api.text


def test_warmup_delay_env_flag_delays_readiness(tmp_path, monkeypatch):
    snapshot, key = make_snapshot(tmp_path)
    monkeypatch.setenv("SARVAM_API_KEY", "test-key-not-a-secret")
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "delayed"))
    monkeypatch.setenv("INDEX_ENCRYPTION_KEY", key)
    monkeypatch.setenv("ACCESS_SECRET", "shared-test-secret")
    monkeypatch.setenv("STARTUP_WARMUP_DELAY_SECONDS", "0.4")

    app = deploy.create_deployed_app(snapshot, background_startup=True)
    client = TestClient(app)
    assert client.get("/health").status_code == 200
    assert client.get("/ready").status_code == 503
    assert app.wait_until_ready(timeout=10)
    assert client.get("/ready").status_code == 200
