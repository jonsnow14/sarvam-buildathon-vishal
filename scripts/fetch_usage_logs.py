#!/usr/bin/env python3
"""Fetch and summarize Vidyamitra Sarvam token/cost telemetry logs.

Supports two modes:
1. Render production logs API (default):
     RENDER_API_KEY=... .venv/bin/python scripts/fetch_usage_logs.py --hours 24
   Pulls app log lines containing "sarvam_usage" from Render's /v1/logs API
   for service srv-dcojdl7lk1mc73f40cl0 (configurable via --service-id),
   auto-resolves ownerId via the Render API, writes a JSON report, and prints
   a summary by feature, model, and day (IST).

2. Local JSONL file:
     .venv/bin/python scripts/fetch_usage_logs.py --local
     .venv/bin/python scripts/fetch_usage_logs.py --local data/telemetry/sarvam_usage.jsonl --out report.json

RENDER_API_KEY is read from the environment at runtime and is never printed.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.telemetry import EVENT_NAME, IST, summarize_records

DEFAULT_SERVICE_ID = "srv-dcojdl7lk1mc73f40cl0"
DEFAULT_LOCAL_JSONL = ROOT / "data" / "telemetry" / "sarvam_usage.jsonl"
RENDER_API_BASE = "https://api.render.com/v1"


def extract_usage_record(message: str) -> dict[str, Any] | None:
    """Extract a sarvam_usage JSON object from a raw log line."""
    if not message or EVENT_NAME not in message:
        return None
    start = message.find("{")
    end = message.rfind("}")
    if start < 0 or end <= start:
        return None
    candidate = message[start : end + 1]
    try:
        parsed = json.loads(candidate)
    except ValueError:
        return None
    if isinstance(parsed, dict) and parsed.get("event") == EVENT_NAME:
        return parsed
    return None


def load_local_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    records: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            rec = extract_usage_record(line.strip())
            if rec is not None:
                records.append(rec)
    records.sort(key=lambda r: str(r.get("timestamp") or ""))
    return records


def resolve_owner_id(client: httpx.Client, service_id: str) -> str:
    """Fetch ownerId for the service via Render's API, falling back to /v1/owners."""
    resp = client.get(f"{RENDER_API_BASE}/services/{service_id}")
    if resp.status_code == 200:
        data = resp.json()
        owner_id = data.get("ownerId") or (data.get("service") or {}).get("ownerId")
        if isinstance(owner_id, str) and owner_id.strip():
            return owner_id.strip()
    owners_resp = client.get(f"{RENDER_API_BASE}/owners", params={"limit": 20})
    owners_resp.raise_for_status()
    owners = owners_resp.json()
    if isinstance(owners, list) and owners:
        first = owners[0]
        owner = first.get("owner") if isinstance(first, dict) else None
        owner_id = (owner or first).get("id") if isinstance(owner or first, dict) else None
        if isinstance(owner_id, str) and owner_id.strip():
            return owner_id.strip()
    raise RuntimeError("Could not resolve Render ownerId. Pass --owner-id explicitly.")


def parse_render_logs_payload(payload: dict[str, Any]) -> tuple[list[dict[str, Any]], bool, str | None, str | None]:
    logs = payload.get("logs") or []
    records: list[dict[str, Any]] = []
    for item in logs:
        if not isinstance(item, dict):
            continue
        rec = extract_usage_record(str(item.get("message") or ""))
        if rec is not None:
            records.append(rec)
    has_more = bool(payload.get("hasMore"))
    next_start = payload.get("nextStartTime")
    next_end = payload.get("nextEndTime")
    return records, has_more, next_start, next_end


def fetch_render_usage_logs(
    *,
    api_key: str,
    service_id: str,
    start_time: str,
    end_time: str,
    owner_id: str | None = None,
    max_pages: int = 50,
    transport: httpx.BaseTransport | None = None,
) -> list[dict[str, Any]]:
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Accept": "application/json",
    }
    records: list[dict[str, Any]] = []
    seen_keys: set[tuple[Any, ...]] = set()
    with httpx.Client(headers=headers, timeout=30.0, transport=transport) as client:
        resolved_owner = (owner_id or "").strip() or resolve_owner_id(client, service_id)
        cur_start: str | None = start_time
        cur_end: str | None = end_time
        for _ in range(max_pages):
            params: list[tuple[str, str]] = [
                ("ownerId", resolved_owner),
                ("resource", service_id),
                ("direction", "forward"),
                ("type", "app"),
                ("text", EVENT_NAME),
                ("limit", "100"),
            ]
            if cur_start:
                params.append(("startTime", cur_start))
            if cur_end:
                params.append(("endTime", cur_end))
            resp = client.get(f"{RENDER_API_BASE}/logs", params=params)
            if resp.status_code in (401, 403):
                raise RuntimeError(f"Render API authentication failed (HTTP {resp.status_code}). Check RENDER_API_KEY.")
            resp.raise_for_status()
            page_records, has_more, next_start, next_end = parse_render_logs_payload(resp.json())
            for rec in page_records:
                dedupe_key = (
                    rec.get("timestamp"),
                    rec.get("request_id"),
                    rec.get("endpoint"),
                    rec.get("model"),
                    rec.get("latency_ms"),
                )
                if dedupe_key not in seen_keys:
                    seen_keys.add(dedupe_key)
                    records.append(rec)
            if not has_more or (not next_start and not next_end):
                break
            if next_start == cur_start and next_end == cur_end:
                break
            cur_start = next_start or cur_start
            cur_end = next_end or cur_end
    records.sort(key=lambda r: str(r.get("timestamp") or ""))
    return records


def _format_summary(summary: dict[str, Any]) -> str:
    t = summary["totals"]
    lines = [
        "=== Sarvam Usage Summary ===",
        (
            f"Total calls: {t['calls']} (ok={t['ok_calls']}, error={t['error_calls']}) | "
            f"tokens={t['total_tokens']} (prompt={t['prompt_tokens']}, completion={t['completion_tokens']}) | "
            f"chars={t['input_chars']} | audio_s={t['audio_seconds']:.1f} | pages={t['pages']} | "
            f"est_cost_inr=INR {t['cost_inr']:.6f} (unknown_cost_calls={t['unknown_cost_calls']})"
        ),
    ]
    for title, key in (
        ("By Feature", "by_feature"),
        ("By Model", "by_model"),
        ("By Day (IST)", "by_day_ist"),
        ("By Access Type", "by_access_type"),
    ):
        buckets = summary.get(key) or {}
        if not buckets:
            continue
        lines.append(f"\n{title}:")
        for name, b in buckets.items():
            lines.append(
                f"  - {name}: calls={b['calls']} (err={b['error_calls']}), "
                f"tokens={b['total_tokens']}, chars={b['input_chars']}, "
                f"audio_s={b['audio_seconds']:.1f}, pages={b['pages']}, "
                f"cost=INR {b['cost_inr']:.6f}"
                + (f" (+{b['unknown_cost_calls']} unknown)" if b["unknown_cost_calls"] else "")
            )
    return "\n".join(lines)


def _to_rfc3339_utc(value: str) -> str:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Fetch and summarize Vidyamitra Sarvam usage telemetry.")
    parser.add_argument(
        "--local",
        nargs="?",
        const=str(DEFAULT_LOCAL_JSONL),
        default=None,
        help="Summarize a local JSONL file instead of querying Render (default: data/telemetry/sarvam_usage.jsonl).",
    )
    parser.add_argument(
        "--service-id",
        default=DEFAULT_SERVICE_ID,
        help=f"Render service ID (default: {DEFAULT_SERVICE_ID}).",
    )
    parser.add_argument(
        "--owner-id",
        default=os.environ.get("RENDER_OWNER_ID", ""),
        help="Render workspace/owner ID (auto-detected via API if omitted).",
    )
    parser.add_argument(
        "--hours",
        type=float,
        default=24.0,
        help="Lookback window in hours when --start is not given (default: 24).",
    )
    parser.add_argument("--start", default="", help="Start timestamp (ISO-8601 / RFC3339).")
    parser.add_argument("--end", default="", help="End timestamp (ISO-8601 / RFC3339; default: now).")
    parser.add_argument(
        "--out",
        default="",
        help="Output JSON file path (default for Render mode: data/telemetry/prod_usage_<ist>.json).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    now_ist = datetime.now(IST)

    if args.local is not None:
        path = Path(args.local)
        records = load_local_jsonl(path)
        source = f"local:{path}"
        time_range: dict[str, str | None] = {"start": None, "end": None}
    else:
        api_key = os.environ.get("RENDER_API_KEY", "").strip()
        if not api_key:
            print(
                "Error: RENDER_API_KEY environment variable is required to fetch production logs.\n"
                "Export RENDER_API_KEY or pass --local to summarize a local JSONL file.",
                file=sys.stderr,
            )
            return 2
        end_utc = (
            _to_rfc3339_utc(args.end)
            if args.end.strip()
            else datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        )
        start_utc = (
            _to_rfc3339_utc(args.start)
            if args.start.strip()
            else (datetime.now(timezone.utc) - timedelta(hours=args.hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
        )
        records = fetch_render_usage_logs(
            api_key=api_key,
            service_id=args.service_id,
            start_time=start_utc,
            end_time=end_utc,
            owner_id=args.owner_id or None,
        )
        source = f"render:{args.service_id}"
        time_range = {"start": start_utc, "end": end_utc}

    summary = summarize_records(records)
    report = {
        "generated_at_ist": now_ist.isoformat(timespec="seconds"),
        "source": source,
        "range": time_range,
        "count": len(records),
        "summary": summary,
        "records": records,
    }

    out_path_str = args.out.strip()
    if not out_path_str and args.local is None:
        stamp = now_ist.strftime("%Y%m%d_%H%M%S")
        out_path_str = str(ROOT / "data" / "telemetry" / f"prod_usage_{stamp}.json")

    if out_path_str:
        out_path = Path(out_path_str)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")
        print(f"Wrote {len(records)} record(s) to {out_path}")

    print(_format_summary(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
