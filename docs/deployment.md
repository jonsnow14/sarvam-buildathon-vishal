# Public deployment

Date: 27 December 2026. Branch: `dev`.

विद्यामित्र runs as a separate free Render web service deployed from `dev`.

## Setup

- Runtime: Python. Build: `pip install -r requirements.txt`. Start: `python -m app.deploy`. Health check: `/health`.
- The host environment contains `SARVAM_API_KEY`, `ACCESS_SECRET`, and `INDEX_ENCRYPTION_KEY`. The public process refuses to start if any of them is missing.
- Enter the shared access secret on the page and press **Unlock**. The page keeps it in memory only, so reloading requires entering it again. API requests send it in the `X-Access-Secret` header.
- Local development still uses `python -m app`. If `ACCESS_SECRET` is present in the local `.env`, the local page also asks for it.

## Book index

Render's free service has no persistent disk. The existing index is stored as a compressed, encrypted snapshot in `deployment/bookbank.sqlite.gz.enc`. At startup, if the data directory has no database, the app decrypts this snapshot and restores the index. The original PDFs and the plaintext index remain untracked.

Render Free sleeps after inactivity and wakes on a request, which can take about a minute. Books added or deleted on the live app are lost when the service restarts or redeploys; the original snapshot is restored. To update the snapshot from the local index, run:

```bash
.venv/bin/python -m app.deploy --pack
```

Then commit and push the new snapshot and redeploy. Keep the same `INDEX_ENCRYPTION_KEY` on the host and locally.

Translation (अनुवाद) is not part of this deployment and remains disabled until the rest of phase 5.

## Decisions

1. A separate free Render service keeps this project independent of other deployments and costs nothing.
2. The repository is public, and the book index was intentionally ignored by Git. Encrypting the snapshot with Fernet lets the host restore the existing index without publishing readable book content or re-embedding the books.
3. Only the SQLite database is stored in the snapshot because it is the source of truth; the app rebuilds `vectors.npy` at startup.
4. The public entry point is separate so local development keeps its previous startup behavior. Public startup fails closed when the access secret is missing, and middleware checks every API request.
5. The existing frontend did not send the access secret. An unlock form lets the reader enter it without embedding any secret in the page.
