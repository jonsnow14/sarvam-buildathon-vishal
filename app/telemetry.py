"""Per-call Sarvam API token and cost telemetry.

Emits exactly one compact JSON line per Sarvam API call to stdout (for Render
production logs) and appends the same line to a local JSONL file
(data/telemetry/sarvam_usage.jsonl by default; Render Free disk is ephemeral).

Strict privacy rules:
- Never logs secrets (API keys, access secret, signing keys, judge codes).
- Never logs user text, prompts, passages, questions, answers, or raw error
  messages that might echo user input.
- Never logs raw IPs or raw cookies (only an optional 12-char keyed-HMAC session
  hash and an actor tag: owner | judge | trial | unknown, also mirrored as
  access_type).
- Telemetry failures are swallowed so they can never break an application call.
"""

from __future__ import annotations

import contextvars
import hashlib
import hmac
import json
import sys
import threading
import uuid
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request

from app.pricing import PRICING_SOURCE, PRICING_VERSION, estimate_cost_inr
from app.settings import Settings

IST = timezone(timedelta(hours=5, minutes=30))
EVENT_NAME = "sarvam_usage"


@dataclass
class RequestContext:
    request_id: str
    feature: str
    route: str
    access_type: str = "unknown"
    session_hash: str | None = None


_request_ctx: contextvars.ContextVar[RequestContext | None] = contextvars.ContextVar(
    "sarvam_telemetry_request_ctx",
    default=None,
)
_active_telemetry: contextvars.ContextVar[SarvamTelemetry | None] = contextvars.ContextVar(
    "sarvam_telemetry_active",
    default=None,
)


def hash_session_id(session_id: str | None, salt: bytes | str | None = None) -> str | None:
    """Keyed (HMAC-SHA256) 12-char session hash. Returns None when no salt is available."""
    if not session_id or not salt:
        return None
    key = salt.encode("utf-8") if isinstance(salt, str) else salt
    return hmac.new(key, b"telemetry-session:" + session_id.encode("utf-8"), hashlib.sha256).hexdigest()[:12]


def _session_salt(settings: Settings, actor: str) -> bytes | None:
    try:
        if actor == "judge":
            from app.judge import _derive_judge_signing_key

            return _derive_judge_signing_key(settings)
        if actor == "trial":
            from app.trial import _derive_signing_key

            return _derive_signing_key(settings)
    except Exception:
        return None
    return None


def infer_feature(path: str, method: str = "") -> str:
    p = (path or "").rstrip("/")
    if p == "/api/flows/situation":
        return "vidyamitra_situation"
    if p == "/api/dictate":
        return "vidyamitra_dictate"
    if p == "/api/flows/explain":
        return "vyakhya_explain"
    if p.startswith("/api/flows/explain/") and p.endswith("/example"):
        return "vyakhya_example"
    if p == "/api/flows/translate/speech":
        return "anuvaad_speech"
    if p == "/api/flows/translate":
        return "anuvaad_translate"
    if p == "/api/bookbank/books":
        return "vidyamitra_ingest_book" if method.upper() == "POST" else "vidyamitra_books"
    if p == "/api/bookbank/links":
        return "vidyamitra_ingest_link"
    if p == "/api/bookbank/retrieve":
        return "vidyamitra_retrieve"
    return "other"


def get_request_context() -> RequestContext:
    ctx = _request_ctx.get()
    if ctx is not None:
        return ctx
    return RequestContext(
        request_id=uuid.uuid4().hex[:16],
        feature="direct",
        route="",
        access_type="unknown",
        session_hash=None,
    )


def set_access_context(access_type: str, session_id: str | None = None) -> None:
    ctx = _request_ctx.get()
    if ctx is None:
        return
    if access_type in ("owner", "judge", "trial", "unknown"):
        ctx.access_type = access_type
    if session_id:
        ctx.session_hash = hash_session_id(session_id, "telemetry-direct")


def _safe_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = int(value)
    except (TypeError, ValueError):
        return None
    return num if num >= 0 else None


def _safe_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if num >= 0 else None


def _field(obj: Any, key: str) -> Any:
    if obj is None:
        return None
    if isinstance(obj, dict):
        return obj.get(key)
    return getattr(obj, key, None)


def extract_token_usage(response: Any) -> tuple[int | None, int | None, int | None, int | None]:
    """Read real token counts from an API response's usage field. Never guesses.

    Returns (prompt_tokens, cached_prompt_tokens, completion_tokens, total_tokens).
    """
    usage = _field(response, "usage")
    if usage is None:
        return None, None, None, None
    prompt = _safe_int(_field(usage, "prompt_tokens"))
    if prompt is None:
        prompt = _safe_int(_field(usage, "input_tokens"))
    completion = _safe_int(_field(usage, "completion_tokens"))
    if completion is None:
        completion = _safe_int(_field(usage, "output_tokens"))
    total = _safe_int(_field(usage, "total_tokens"))
    details = _field(usage, "prompt_tokens_details") or _field(usage, "input_tokens_details")
    cached = _safe_int(_field(details, "cached_tokens"))
    if cached is None:
        cached = _safe_int(_field(usage, "cached_tokens"))
    return prompt, cached, completion, total


def extract_dictate_seconds(response: Any, fallback_seconds: float | None = None) -> float | None:
    """Extract billed audio seconds from Dictate response.usage, or fallback WAV duration."""
    usage = _field(response, "usage")
    if usage is not None:
        for key in (
            "billed_seconds",
            "audio_seconds",
            "duration_seconds",
            "billable_seconds",
            "duration",
            "seconds",
        ):
            val = _safe_float(_field(usage, key))
            if val is not None:
                return round(val, 3)
        minutes = _safe_float(_field(usage, "billed_minutes") or _field(usage, "minutes"))
        if minutes is not None:
            return round(minutes * 60.0, 3)
    if fallback_seconds is not None and fallback_seconds >= 0:
        return round(float(fallback_seconds), 3)
    return None


def safe_error_type(exc: BaseException | None, http_status: int | None = None) -> str | None:
    if http_status is not None and http_status >= 400:
        return f"http_{http_status}"
    if exc is None:
        return None
    return type(exc).__name__[:64]


def _ist_timestamp() -> str:
    return datetime.now(IST).isoformat(timespec="milliseconds")


class SarvamTelemetry:
    def __init__(
        self,
        enabled: bool = True,
        jsonl_path: Path | None = None,
        stdout_stream: Any = None,
    ) -> None:
        self.enabled = bool(enabled)
        self.jsonl_path = jsonl_path
        self._stdout = stdout_stream
        self._lock = threading.Lock()

    @classmethod
    def from_settings(cls, settings: Settings) -> SarvamTelemetry:
        return cls(
            enabled=settings.telemetry_enabled,
            jsonl_path=settings.data_dir / "telemetry" / "sarvam_usage.jsonl",
        )

    def record(
        self,
        *,
        endpoint: str,
        model: str,
        status: str,
        latency_ms: float,
        http_status: int | None = None,
        error_type: str | None = None,
        feature: str | None = None,
        prompt_tokens: int | None = None,
        cached_prompt_tokens: int | None = None,
        completion_tokens: int | None = None,
        total_tokens: int | None = None,
        input_chars: int | None = None,
        output_chars: int | None = None,
        audio_seconds: float | None = None,
        pages: int | None = None,
        not_billed: bool = False,
    ) -> dict[str, Any] | None:
        if not self.enabled:
            return None
        try:
            ctx = get_request_context()
            cost_inr, cost_status = estimate_cost_inr(
                model=model,
                status=status,
                not_billed=not_billed,
                prompt_tokens=prompt_tokens,
                cached_prompt_tokens=cached_prompt_tokens,
                completion_tokens=completion_tokens,
                input_chars=input_chars,
                audio_seconds=audio_seconds,
                pages=pages,
            )
            entry: dict[str, Any] = {
                "event": EVENT_NAME,
                "timestamp": _ist_timestamp(),
                "request_id": ctx.request_id,
                "feature": feature or ctx.feature,
                "route": ctx.route,
                "endpoint": endpoint,
                "model": model,
                "actor": ctx.access_type,
                "access_type": ctx.access_type,
                "session_hash": ctx.session_hash,
                "status": "ok" if status == "ok" else "error",
                "http_status": _safe_int(http_status),
                "error_type": error_type[:64] if isinstance(error_type, str) and error_type else None,
                "latency_ms": round(max(0.0, float(latency_ms)), 2),
                "prompt_tokens": _safe_int(prompt_tokens),
                "cached_prompt_tokens": _safe_int(cached_prompt_tokens),
                "completion_tokens": _safe_int(completion_tokens),
                "total_tokens": _safe_int(total_tokens),
                "input_chars": _safe_int(input_chars),
                "output_chars": _safe_int(output_chars),
                "audio_seconds": round(float(audio_seconds), 3) if audio_seconds is not None else None,
                "pages": _safe_int(pages),
                "cost_inr": cost_inr,
                "cost_status": cost_status,
                "pricing_source": PRICING_SOURCE,
                "pricing_version": PRICING_VERSION,
            }
            line = json.dumps(entry, ensure_ascii=True, separators=(",", ":"))
            self._emit(line)
            return entry
        except Exception:
            # Telemetry must never break an application request.
            return None

    def _emit(self, line: str) -> None:
        with self._lock:
            try:
                stream = self._stdout if self._stdout is not None else sys.stdout
                stream.write(line + "\n")
                stream.flush()
            except Exception:
                pass
            if self.jsonl_path is not None:
                try:
                    self.jsonl_path.parent.mkdir(parents=True, exist_ok=True)
                    with self.jsonl_path.open("a", encoding="utf-8") as fh:
                        fh.write(line + "\n")
                except Exception:
                    pass

    def read_recent(self, limit: int = 50) -> list[dict[str, Any]]:
        if self.jsonl_path is None or not self.jsonl_path.is_file():
            return []
        capped = max(1, min(int(limit), 500))
        items: deque[dict[str, Any]] = deque(maxlen=capped)
        try:
            with self.jsonl_path.open("r", encoding="utf-8") as fh:
                for raw in fh:
                    raw = raw.strip()
                    if not raw:
                        continue
                    try:
                        parsed = json.loads(raw)
                    except ValueError:
                        continue
                    if isinstance(parsed, dict) and parsed.get("event") == EVENT_NAME:
                        items.append(parsed)
        except Exception:
            return []
        return list(items)


def summarize_records(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate calls, tokens, chars, audio seconds, pages, and INR cost."""
    def _bucket() -> dict[str, Any]:
        return {
            "calls": 0,
            "ok_calls": 0,
            "error_calls": 0,
            "prompt_tokens": 0,
            "cached_prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "input_chars": 0,
            "audio_seconds": 0.0,
            "pages": 0,
            "cost_inr": 0.0,
            "unknown_cost_calls": 0,
        }

    def _add(b: dict[str, Any], rec: dict[str, Any]) -> None:
        b["calls"] += 1
        if rec.get("status") == "ok":
            b["ok_calls"] += 1
        else:
            b["error_calls"] += 1
        b["prompt_tokens"] += int(rec.get("prompt_tokens") or 0)
        b["cached_prompt_tokens"] += int(rec.get("cached_prompt_tokens") or 0)
        b["completion_tokens"] += int(rec.get("completion_tokens") or 0)
        b["total_tokens"] += int(rec.get("total_tokens") or 0)
        b["input_chars"] += int(rec.get("input_chars") or 0)
        b["audio_seconds"] = round(b["audio_seconds"] + float(rec.get("audio_seconds") or 0.0), 3)
        b["pages"] += int(rec.get("pages") or 0)
        if rec.get("cost_inr") is not None:
            b["cost_inr"] = round(b["cost_inr"] + float(rec["cost_inr"]), 6)
        elif rec.get("cost_status") == "unknown":
            b["unknown_cost_calls"] += 1

    totals = _bucket()
    by_feature: dict[str, dict[str, Any]] = {}
    by_model: dict[str, dict[str, Any]] = {}
    by_day: dict[str, dict[str, Any]] = {}
    by_access_type: dict[str, dict[str, Any]] = {}

    for rec in records:
        _add(totals, rec)
        feat = str(rec.get("feature") or "unknown")
        mod = str(rec.get("model") or "unknown")
        ts = str(rec.get("timestamp") or "")
        day = ts[:10] if len(ts) >= 10 else "unknown"
        access = str(rec.get("actor") or rec.get("access_type") or "unknown")

        _add(by_feature.setdefault(feat, _bucket()), rec)
        _add(by_model.setdefault(mod, _bucket()), rec)
        _add(by_day.setdefault(day, _bucket()), rec)
        _add(by_access_type.setdefault(access, _bucket()), rec)

    return {
        "totals": totals,
        "by_feature": dict(sorted(by_feature.items())),
        "by_model": dict(sorted(by_model.items())),
        "by_day_ist": dict(sorted(by_day.items())),
        "by_access_type": dict(sorted(by_access_type.items())),
        "by_actor": dict(sorted(by_access_type.items())),
    }


def get_telemetry(explicit: SarvamTelemetry | None = None) -> SarvamTelemetry | None:
    if explicit is not None:
        return explicit
    return _active_telemetry.get()


def register_telemetry(app: FastAPI, settings: Settings, telemetry: SarvamTelemetry) -> None:
    """Register request-context middleware and the owner-only recent-usage route."""
    from app.trial import is_owner, resolve_access, TRIAL_COOKIE_NAME
    from app.judge import JUDGE_COOKIE_NAME

    @app.middleware("http")
    async def telemetry_context_middleware(request: Request, call_next):
        req_id = uuid.uuid4().hex[:16]
        access_type = "unknown"
        session_hash: str | None = None
        try:
            if is_owner(request, settings):
                access_type = "owner"
            else:
                judge_store = getattr(request.app.state, "judge", None)
                judge_sid = (
                    judge_store.verify_cookie(request.cookies.get(JUDGE_COOKIE_NAME))
                    if judge_store is not None
                    else None
                )
                if judge_sid:
                    access_type = "judge"
                    session_hash = hash_session_id(judge_sid, _session_salt(settings, "judge"))
                else:
                    trial_store = getattr(request.app.state, "trial", None)
                    trial_sid = (
                        trial_store.verify_cookie(request.cookies.get(TRIAL_COOKIE_NAME))
                        if trial_store is not None
                        else None
                    )
                    if trial_sid:
                        access_type = "trial"
                        session_hash = hash_session_id(trial_sid, _session_salt(settings, "trial"))
        except Exception:
            pass

        ctx = RequestContext(
            request_id=req_id,
            feature=infer_feature(request.url.path, request.method),
            route=request.url.path,
            access_type=access_type,
            session_hash=session_hash,
        )
        ctx_token = _request_ctx.set(ctx)
        tel_token = _active_telemetry.set(telemetry)
        try:
            response = await call_next(request)
            response.headers.setdefault("X-Request-Id", req_id)
            return response
        finally:
            _request_ctx.reset(ctx_token)
            _active_telemetry.reset(tel_token)

    @app.get("/api/telemetry/recent")
    def telemetry_recent(request: Request, limit: int = 50, actor: str | None = None):
        # Owner-only: trial and judge users receive 403, unauthenticated receives 401.
        resolve_access(request, settings, allow_trial=False, allow_judge=False)
        wanted = (actor or "").strip().lower() or None
        if wanted is not None and wanted not in ("owner", "judge", "trial", "unknown"):
            from fastapi.responses import JSONResponse

            return JSONResponse(
                status_code=400,
                content={"error": {"code": "invalid_actor", "message": "actor must be owner, judge, trial, or unknown."}},
            )
        if wanted is None:
            records = telemetry.read_recent(limit=limit)
        else:
            # Filter first, then keep the most recent matching records.
            records = [
                rec
                for rec in telemetry.read_recent(limit=500)
                if str(rec.get("actor") or rec.get("access_type") or "unknown") == wanted
            ]
            records = records[-max(1, min(int(limit), 500)):]
        return {
            "actor_filter": wanted,
            "enabled": telemetry.enabled,
            "count": len(records),
            "summary": summarize_records(records),
            "records": records,
        }
