# Sarvam Token & Cost Telemetry

Vidyamitra emits one compact JSON log line per Sarvam API call to `stdout` (captured automatically by Render logs) and appends the same line to `data/telemetry/sarvam_usage.jsonl` (gitignored; note that Render Free's filesystem is ephemeral across restarts/deploys).

## Enabling / Disabling

- `TELEMETRY_ENABLED=true` (default). Set `TELEMETRY_ENABLED=false` to disable emission.
- Telemetry errors are caught internally and never break an application request.
- No secrets, user prompts/passages/answers, raw IPs, or raw cookies are ever logged.

## Who Made the Call (`actor`)

Every record carries `actor` (mirrored in the older `access_type` field), decided per request from the access path:

| `actor` | Who | How it is detected |
| --- | --- | --- |
| `owner` | The owner / full-access user | Valid `x-access-secret` header |
| `judge` | A judge using the private judge link | Valid signed `vm_judge` session cookie (set by judge login) |
| `trial` | A public trial visitor on the public URL | Valid signed `vm_trial` cookie (set by `/api/trial/start`) |
| `unknown` | No request context (direct/background call) | Nothing matched |

This covers both the public user URL and the judge URL, since both are served by the same app. The endpoint is recorded in `route` and the app flow in `feature` (for example `anuvaad_translate`, `vidyamitra_situation`, `vyakhya_explain`). `session_hash` is an optional 12-character HMAC-SHA256 of the random judge/trial session id, keyed with the existing judge/trial signing key, so repeat calls from one session can be grouped without revealing the cookie. It is null for the owner.

The attribution is stored in a request-scoped context variable set by telemetry middleware, so the Sarvam service functions need no extra arguments.

## JSON Log Schema

Every line has `"event": "sarvam_usage"` so it is easy to filter in Render logs or with `jq`:

```json
{"event":"sarvam_usage","timestamp":"2026-12-29T15:15:00.123+05:30","request_id":"a1b2c3d4e5f60708","feature":"vidyamitra_situation","route":"/api/flows/situation","endpoint":"/v2/chat/completions","model":"sarvam-105b","actor":"owner","access_type":"owner","session_hash":null,"status":"ok","http_status":200,"error_type":null,"latency_ms":642.15,"prompt_tokens":410,"cached_prompt_tokens":0,"completion_tokens":128,"total_tokens":538,"input_chars":null,"output_chars":512,"audio_seconds":null,"pages":null,"cost_inr":0.0073,"cost_status":"estimated","pricing_source":"https://docs.sarvam.ai/api-reference-docs/pricing","pricing_version":"2026-12-29"}
```

## Pricing Table (Pay-as-you-go, INR, excl. GST)

Checked on **2026-12-29** from [docs.sarvam.ai/api-reference-docs/pricing](https://docs.sarvam.ai/api-reference-docs/pricing) and [sarvam.ai/api-pricing](https://www.sarvam.ai/api-pricing/):

| Model | Endpoint | Billing Unit | Public Rate (INR) | Notes |
| --- | --- | --- | --- | --- |
| `sarvam-105b` | `/v2/chat/completions` | Tokens | ₹10 / 1M input, ₹0.25 / 1M cached input, ₹25 / 1M output | Introductory serverless pricing through end of 2026 |
| `embeddinggemma-2` | `/v2/embeddings` | Tokens | ₹2 / 1M input tokens | Input tokens only |
| `sarvam-translate:v1` | `/translate` | Characters | ₹2.00 / 1,000 chars | Formal & colloquial |
| `text-lid` | `/text-lid` | Characters | ₹0.35 / 1,000 chars | Language identification |
| `dictate-v1-2026-11-05` | `/v2/dictate` | Audio minutes | ₹0.50 / min | Failed/degraded clips logged as `not_billed` (₹0) |
| `sarvam-vision-v1` | `/doc-ai/parse` | Pages | ₹0.50 / page | Document AI Parse |
| `bulbul:v4-pro` | `/text-to-speech` | Characters | **Unknown (`null`)** | Beta model; not listed on Sarvam's public pricing page as of 2026-12-29 |

You can override or supply rates (for example, once `bulbul:v4-pro` pricing is published) via the `SARVAM_PRICING_OVERRIDES_JSON` environment variable:

```bash
export SARVAM_PRICING_OVERRIDES_JSON='{"bulbul:v4-pro": {"per_1k_chars_inr": 3.0}}'
```

## Pulling Production Logs from Render

Export your Render API key at runtime (never commit it) and run:

```bash
export RENDER_API_KEY="rnd_..."
.venv/bin/python scripts/fetch_usage_logs.py --hours 24
```

Options:
- `--hours 48` or `--start 2026-12-29T00:00:00+05:30 --end 2026-12-29T23:59:59+05:30`
- `--service-id srv-dcojdl7lk1mc73f40cl0` (default)
- `--out data/telemetry/prod_usage.json`
- `--local` (summarize `data/telemetry/sarvam_usage.jsonl` without calling Render)

## Owner-Only Recent Usage Endpoint

When `ACCESS_SECRET` is set, the owner can inspect recent in-instance records (ephemeral on Render Free) via:

```bash
curl -H "x-access-secret: $ACCESS_SECRET" "https://vidyamitra-sarvam.onrender.com/api/telemetry/recent?limit=50"
```

Judge and trial sessions receive `403`; unauthenticated requests receive `401`.

Add `actor=judge`, `actor=trial`, `actor=owner`, or `actor=unknown` to see only that group's most recent records, for example `?limit=50&actor=judge`. The summary includes `by_actor` (same data as `by_access_type`).
