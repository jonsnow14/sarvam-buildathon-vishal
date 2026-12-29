# Private Judge Access

Everyone uses the same public URL (`https://vidyamitra-sarvam.onrender.com`). Alongside the public free trial (5 queries per page) and the private owner secret, विद्यामित्र supports a separate **Judge access** pass for hackathon evaluators.

> **Never commit real judge codes or signing keys.** All values below are placeholders.

## How Judges Sign In

1. **Fragment link (recommended for private submission forms):**
   ```
   https://vidyamitra-sarvam.onrender.com/#/judge=change-me
   ```
   - The code lives in the URL fragment (`#...`), so it is never sent in HTTP requests, Render server logs, or `Referer` headers.
   - On page load, the frontend reads the fragment, immediately strips it from the address bar with `history.replaceState` before any network request, and `POST`s the code once to `POST /api/judge/login`.
   - The server sets a signed `HttpOnly`, `Secure` (on HTTPS), `SameSite=Strict` cookie (`vm_judge`) valid for 7 days.

2. **Manual entry:**
   - Judges opening the plain public URL can enter the code in the **Judge access** box on the access panel.

## Permissions & Isolation

- **All four feature pages** (विद्यामित्र book search, परिस्थिति, व्याख्या + real-life examples, अनुवाद + Retranslate + all TTS voices) with **no per-page quota**.
- **Private judge books & links:** Judges can upload PDFs/text files (up to `JUDGE_BOOK_MAX_BYTES`, `JUDGE_BOOK_MAX_CHUNKS`) and public links (SSRF-safe). These books are scoped strictly to that judge's session cookie—invisible to the owner, trial visitors, and other judge sessions—excluded from deployment snapshots, and automatically purged after `JUDGE_BOOK_TTL_HOURS`.
- **No owner/admin powers:** Judges cannot delete or modify shared books (returns `403 judge_forbidden`), and any route not explicitly allowlisted is denied by default (`403`).
- **Guardrails remain active:** Prompt-injection filtering, content-safety checks, input size caps, and SSRF-safe link fetching still apply.

## Security & Spending Controls (Environment Variables)

Set these in Render's Environment settings (never in the repository):

| Variable | Default | Purpose |
| --- | --- | --- |
| `JUDGE_ACCESS_CODE` | *(unset — disabled)* | Secret judge code compared in constant time. Unsetting or rotating it immediately invalidates every active judge session. |
| `JUDGE_SIGNING_KEY` | *(HMAC-derived fallback)* | Dedicated signing key for `vm_judge` cookies and hashed IP/book-scope IDs. |
| `JUDGE_EXPIRES_AT` | *(unset — no expiry)* | Optional IST-aware ISO date (`YYYY-MM-DD`, end-of-day `UTC+05:30`) or ISO timestamp after which judge login stops working. |
| `JUDGE_DAILY_CAP` | `500` | Total judge queries per **IST calendar day (`UTC+05:30`)** across all judge sessions. Returns `429` when reached. |
| `JUDGE_DAILY_INGEST_CAP` | `20` | Total judge book/link additions per **IST calendar day (`UTC+05:30`)** across all judge sessions. |
| `JUDGE_SESSION_DAYS` | `7` | Lifetime of the `vm_judge` session cookie in days. |
| `JUDGE_LOGIN_MAX_FAILURES` | `5` | Failed login attempts per IP before temporary lockout (`429`). Failed codes are never logged. |
| `JUDGE_LOGIN_WINDOW_SEC` | `900` | Brute-force lockout window in seconds (15 minutes). |
| `JUDGE_BOOK_MAX_BYTES` | `20971520` | Max judge book upload size (20 MB). |
| `JUDGE_BOOK_MAX_CHUNKS` | `1500` | Max chunks per judge book. |
| `JUDGE_BOOK_TTL_HOURS` | `24` | Auto-cleanup TTL for private judge books. |
| `JUDGE_MAX_TEXT_CHARS` | `8000` | Max text length per judge query. |

## Turning Judge Access Off

Remove `JUDGE_ACCESS_CODE` (or rotate it) in Render's environment settings and restart/redeploy. Because every `vm_judge` cookie is bound to an HMAC tag of the active `JUDGE_ACCESS_CODE`, all existing judge sessions are invalidated immediately.
