# Book Bank

Local app for the three Book Bank flows. Implementation work stays on `dev`.

## Run

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
export SARVAM_API_KEY=YOUR_SARVAM_API_KEY
python -m app
```

Open http://127.0.0.1:8000. The health check is http://127.0.0.1:8000/health.

A local `.env` file is loaded when `SARVAM_API_KEY` is not already set. `.env` stays untracked. Use the placeholder above in examples. Do not put a real key in the repo.

## Phase 1

The page shows Book Bank, Situation, Explain, and Translate. The generation model is pinned to `sarvam-105b`. The embedding model is pinned to `embeddinggemma-2`.

## Phase 2

The Book Bank region accepts a UTF-8 `.txt` file, a PDF copy of a book, or a public `http`/`https` link. A PDF with a text layer is read locally. A scan is sent to Document AI (`sarvam-vision-v1`). A link to a PDF uses that same path. A link to a web page is indexed as text and keeps the URL. Search returns passages from every indexed source at or above the cosine cutoff. It does not call `sarvam-105b`. Situation, Explain, and Translate stay disabled.
