# Public Trial Mode ("Test Login")

Trial mode lets a public visitor test **विद्यामित्र (vidyāmitra)** without entering `ACCESS_SECRET`, while protecting the Sarvam API key budget and the shared book index against misuse.

## What Trial Visitors Can Do

When `ACCESS_SECRET` is configured and `TRIAL_ENABLED=true` (the default), the access screen offers **Try it free (5 queries per page)** next to the access-secret form. Each of the four feature pages allows **5 trial queries per machine** (`TRIAL_QUERIES_PER_FEATURE=5`).

| Page | Endpoint | Trial allowance | Notes |
| --- | --- | --- | --- |
| विद्यामित्र book index | `POST /api/bookbank/retrieve` | **5 searches** | Plus **1 PDF** (`POST /api/bookbank/books`) and **1 public link** (`POST /api/bookbank/links`). Trial books are private (see Isolation). |
| परिस्थिति (Situation) | `POST /api/flows/situation` | **5 answers** | Each परिस्थिति query may use **one dictation** (`POST /api/dictate`, ≤ 30 s, ≤ 2 MB). A dictation does not use up an answer; a second dictation before sending the situation is refused, and dictation is refused once all 5 answers are used. |
| व्याख्या (Explain) | `POST /api/flows/explain` | **5 queries** | A real-life example (`POST /api/flows/explain/{id}/example`) is allowed and **counts as one व्याख्या query**. |
| अनुवाद (Translation) | `POST /api/flows/translate` | **5 translations** | Retranslate / edited extracted text is a normal translate call and **counts as one translation**. Each successful translation allows **one default-voice** `POST /api/flows/translate/speech` for that exact translation (so up to 5 audio plays). Other voices and the voice list stay denied (`403`). |

Owners who provide the valid `X-Access-Secret` header keep full, unlimited access.

### Reserve-Then-Refund

Every counted trial call atomically reserves one use in SQLite (`BEGIN IMMEDIATE`) before calling Sarvam or fetching a link. If the call fails (validation error, upstream `5xx`, Render cold start, oversized book, blocked link), the reservation is refunded, including the global daily counters. A successful call confirms it.

## One-Machine Enforcement

Each trial is bound to three signals, all HMAC-SHA256 hashed with the server signing key before storage in `data/trial.sqlite` (no raw IPs, fingerprints, or cookie tokens are persisted):

1. **Signed trial cookie (`vm_trial`)** — `HttpOnly`, `SameSite=Strict`, `Secure` on HTTPS.
2. **Client device fingerprint (`X-Device-Fingerprint`)**.
3. **Client IP address** — from `X-Forwarded-For` using `TRUSTED_PROXY_HOPS` from the right (default `1` on Render), so a spoofed leftmost value is ignored.

Each use is one row in `trial_events` carrying all three hashes. **A machine's used count for a page is the MAX of the counts of its cookie id, fingerprint hash, and IP hash.** Clearing cookies, opening incognito, or switching browsers on the same network does not reset the count. The same rule applies to the 1-PDF and 1-link allowances, dictations, and translation audio grants. Rows from the earlier 1-query trial table are migrated once on startup.

### Honest Limitations

- **Ephemeral disk on Render Free:** the filesystem resets on every redeploy or restart, which resets `data/trial.sqlite` and deletes trial books.
- **Shared NAT / Wi-Fi:** visitors behind the same public IP share the IP signal, so they share query and upload allowances.
- **VPN + new browser:** changing both network and fingerprint can look like a new machine. The global daily caps bound the worst-case spend.

## Trial Books on the विद्यामित्र Page

- **1 PDF per trial machine.** Only `.pdf` files are accepted (text files need the access secret), up to **20 MB** (`TRIAL_BOOK_MAX_BYTES`).
- **1 public link per trial machine**, with the same size cap on the downloaded file.
- **1,500-chunk cap** (`TRIAL_BOOK_MAX_CHUNKS`) per trial PDF and per trial link. After text extraction and chunking, and **before** any embedding call, the chunk count is checked; more than 1,500 chunks returns `413 trial_too_many_chunks` with a clear message, so no embedding spend happens. The existing 20-page limit for scanned PDFs (Document AI OCR) still applies; note that OCR itself runs during extraction, before chunking.
- Deleting your own trial book **does not** give the upload allowance back.
- **Cleanup:** trial books older than **24 hours** (`TRIAL_BOOK_TTL_HOURS`) are deleted when the book list, search, or an upload runs. On Render Free a restart also wipes them.

### Isolation

- Trial books are stored in the same SQLite index but tagged with the uploading machine's hashed cookie, fingerprint, and IP (`books.trial_owner` and related columns).
- A trial book is visible only to the trial machine that added it: the request's signed cookie hash matches, or **both** its fingerprint and IP hashes match. The IP alone never reveals a trial book, so people sharing a Wi-Fi address do not see each other's uploads. The fingerprint is client-supplied, which is why it only counts together with the IP.
- Other trial visitors and the owner never see trial books in the book list, book search, or परिस्थिति retrieval. The owner cannot delete them (returns `404`).
- A trial visitor can delete only their own trial books; deleting or changing shared books (for example Learning-how-to-learn and The Bhagavad Gita) returns `403`.
- `python -m app.deploy --pack` removes all trial books and their chunks from the copy before compressing and encrypting, so they never enter `deployment/bookbank.sqlite.gz.enc`.

### Link Safety (SSRF)

Links must be `http` or `https` without credentials. `localhost`, `.local`/`.internal` names, and any host that resolves to a non-public address (loopback, private, link-local including the `169.254.169.254` metadata address, reserved) are rejected, and every redirect (max 3) is checked again. Downloads are limited to 20 MB for trial links, with a 20-second timeout.

## Guardrails Against Misuse

- **Default-deny route allowlist:** only the routes above (plus own-book delete and the example action) are open to trial cookies; everything else returns `403 trial_forbidden`.
- **Input limits:** text ≤ 1,500 characters (`TRIAL_MAX_TEXT_CHARS`); translate/explain page uploads ≤ 2 MB (`TRIAL_MAX_UPLOAD_BYTES`); dictation ≤ 2 MB and ≤ 30 s; `sarvam-105b` output ≤ 512 tokens (`TRIAL_MAX_OUTPUT_TOKENS`).
- **Per-IP burst limit:** 10 trial requests / 60 s (`TRIAL_IP_BURST_LIMIT`, `TRIAL_IP_BURST_WINDOW_SEC`).
- **Global daily caps (UTC day):**
  - **300 trial queries** across all visitors (`TRIAL_GLOBAL_DAILY_CAP`). Raised from 100 because each machine can now make up to 20 page queries (5 × 4 pages) plus examples, instead of 4; 300 keeps roughly the same number of trial visitors per day usable.
  - **20 trial book ingestions** (`TRIAL_GLOBAL_DAILY_INGEST_CAP`), separate because embedding a book of up to 1,500 chunks costs far more than one query.
- **Prompt-injection and abuse checks** run before any quota is used or Sarvam is called (`400 guardrail_blocked`). Unhandled errors return a generic `500 internal_error`.

## Environment Variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `TRIAL_ENABLED` | `true` | Enable public trial mode when `ACCESS_SECRET` is set. |
| `TRIAL_SIGNING_KEY` | *(derived from `ACCESS_SECRET`)* | Secret for cookie signing and identifier hashing. Set a random 32+ char string in production. |
| `TRIAL_QUERIES_PER_FEATURE` | `5` | Trial queries per feature page per machine. |
| `TRIAL_GLOBAL_DAILY_CAP` | `300` | Total trial queries per UTC day across all visitors. |
| `TRIAL_GLOBAL_DAILY_INGEST_CAP` | `20` | Total trial PDF + link ingestions per UTC day. |
| `TRIAL_BOOK_MAX_BYTES` | `20971520` (20 MB) | Maximum trial PDF size and trial link download size. |
| `TRIAL_BOOK_MAX_CHUNKS` | `1500` | Maximum chunks per trial PDF or link, checked before embedding. |
| `TRIAL_BOOK_TTL_HOURS` | `24` | Trial books are deleted after this many hours. |
| `TRIAL_IP_BURST_LIMIT` | `10` | Trial API requests per IP per burst window. |
| `TRIAL_IP_BURST_WINDOW_SEC` | `60` | Burst window length in seconds. |
| `TRIAL_MAX_TEXT_CHARS` | `1500` | Maximum characters for trial text inputs. |
| `TRIAL_MAX_UPLOAD_BYTES` | `2097152` (2 MB) | Maximum trial page image/PDF upload for translate/explain. |
| `TRIAL_MAX_AUDIO_BYTES` | `2097152` (2 MB) | Maximum trial audio upload. |
| `TRIAL_MAX_OUTPUT_TOKENS` | `512` | Maximum `sarvam-105b` output tokens in trial mode. |
| `TRUSTED_PROXY_HOPS` | `1` | Trusted reverse-proxy hops in `X-Forwarded-For`. |
