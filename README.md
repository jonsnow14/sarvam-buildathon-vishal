# विद्यामित्र (vidyāmitra)

विद्यामित्र (vidyāmitra) is a Sarvam-powered app that helps build reading habits. It relates a day-to-day problem to a solution drawn from a book, and it quotes that book in the answer. The quotation is there so the reader goes on and reads further.

It has three reading flows. Its book index feeds परिस्थिति (paristhiti). व्याख्या (vyākhyā) and अनुवाद (anuvāda) use the passage the user just supplied. Development work is ongoing on the [`dev` branch](https://github.com/jonsnow14/sarvam-buildathon-vishal/tree/dev). The public app is live at [https://vidyamitra-sarvam.onrender.com](https://vidyamitra-sarvam.onrender.com).

The short architecture and the short roadmap are on this page: [README.md](README.md). The full architecture is [docs/architecture.md](docs/architecture.md). The full schedule is [docs/roadmap.md](docs/roadmap.md).

## Table of contents

- [Project structure](#project-structure)
- [Project description](#project-description)
- [How to clone](#how-to-clone)
- [Details about architecture](#details-about-architecture)
- [Sarvam models](#sarvam-models)
- [Deployment](#deployment)
- [Roadmap](#roadmap)

## Project structure

An overview of the repository. Some folders list only representative files; tests, migrations and other repetitive folders are summarized.

```text
.
├── .env.example                  # Template for environment configuration
├── .gitignore                    # Files kept out of Git
├── .python-version               # Python version for the project
├── README.md                     # Project overview, architecture summary and roadmap
├── app                           # Application code
│   ├── __main__.py               # Start the app locally
│   ├── bookbank                  # Book index: ingest, store and search books
│   │   ├── chunk.py              # Split pages into overlapping, citable passages
│   │   ├── embed.py              # Create embeddings for documents and queries
│   │   ├── errors.py             # Book-index errors returned as JSON
│   │   ├── extract.py            # Extract page text from text files and PDFs
│   │   ├── fetch.py              # Fetch books from public links
│   │   ├── index.py              # Store and search book passages in SQLite
│   │   ├── ocr.py                # Read scanned PDFs with Sarvam OCR
│   │   ├── routes.py             # HTTP routes for the book index
│   │   └── trial_scope.py        # Separate shared books from each trial's own books
│   ├── deploy.py                 # Public deployment entry point
│   ├── guardrails.py             # Input limits and abuse checks for trial mode
│   ├── judge.py                  # Private judge login
│   ├── main.py                   # HTTP app connecting the page and services
│   ├── pricing.py                # Sarvam pricing and cost estimates in rupees
│   ├── sarvam_client.py          # Shared Sarvam API client
│   ├── services                  # Reading flows: situation, explanation and translation
│   │   ├── dictate.py            # Transcribe dictated audio for परिस्थिति
│   │   ├── example.py            # Create an optional real-life example
│   │   ├── explain.py            # व्याख्या: explain a supplied passage
│   │   ├── explain_routes.py     # HTTP routes for explanations and examples
│   │   ├── image_text.py         # Read text from a page image or one-page PDF
│   │   ├── language.py           # Language codes and names
│   │   ├── routes.py             # HTTP routes for dictation and परिस्थिति
│   │   ├── situation.py          # परिस्थिति: answer from indexed books with citations
│   │   ├── speech.py             # Read translations aloud
│   │   ├── speech_routes.py      # HTTP route for translation audio
│   │   ├── translate.py          # अनुवाद: translate a supplied passage
│   │   └── translate_routes.py   # HTTP route for translation
│   ├── settings.py               # Process settings and environment configuration
│   ├── static                    # Frontend files
│   │   └── index.html            # Web interface for the book index and reading flows
│   ├── telemetry.py              # Record Sarvam API token usage and cost
│   └── trial.py                  # Public trial mode with usage limits
├── deployment                    # Data for the public deployment
│   └── bookbank.sqlite.gz.enc    # Compressed, encrypted book index restored at startup
├── docs                          # Architecture, deployment and implementation documentation
│   ├── architecture.md           # How the components fit together
│   ├── deployment.md             # Public deployment guide
│   ├── ingest-corpus.md          # How the initial book corpus was indexed
│   ├── roadmap.md                # Five-phase build plan and schedule
│   ├── telemetry.md              # Sarvam token and cost telemetry
│   └── trial-mode.md             # Public trial mode and its safeguards
├── requirements.txt              # Pinned Python dependencies
├── scripts                       # Maintenance scripts
│   └── fetch_usage_logs.py       # Fetch and summarize token and cost logs
├── tests                         # Tests for the app, book index, access modes and telemetry
├── transcript-example.md         # Illustrative sample of the prompt log format
└── user-agent-rule-example.md    # Example of user-defined agent rules
```

## Project description

विद्यामित्र (vidyāmitra) helps build reading habits. A person brings a day-to-day problem. परिस्थिति (paristhiti) looks through the indexed books, quotes the passage that speaks to that problem, and leaves the reader with a reason to read on. व्याख्या (vyākhyā) explains a passage the user supplies. अनुवाद (anuvāda) renders that passage in another language. Those two flows do not search the book index.

One Python process serves the app. The home page places विद्यामित्र in the center, surrounded by four buttons: विद्यामित्र (book index), परिस्थिति (paristhiti), व्याख्या (vyākhyā), and अनुवाद (anuvāda). Hovering over or focusing a button shows its description. Each button opens a separate view with a link back to home, and the center opens the app's vision, objectives, and explanation of how it works.

| Flow | What the user provides | What answers |
| --- | --- | --- |
| विद्यामित्र | A `.txt` file, a PDF, or a public link | The index stores passages. Search returns matching spans. |
| परिस्थिति (paristhiti) | Dictated circumstances, confusion, or doubts | `sarvam-105b`, using retrieved passages, or labeled model knowledge when nothing is close |
| व्याख्या (vyākhyā) | A pasted passage or a photo of one page | `sarvam-105b`. A real-life example is a second call, and only if the user asks. |
| अनुवाद (anuvāda) | A pasted passage or a page photo, plus a target language | `sarvam-translate:v1`, then `bulbul:v4-pro` for audio |

परिस्थिति is the only flow that searches the book index. व्याख्या and अनुवाद do not.

Phases 1 to 4 are on `dev`, and the phase 5 translation flow is implemented locally. The page can upload, list, delete, and search books. परिस्थिति (paristhiti) records or accepts a short clip, shows an editable transcript, and answers from the indexed books with verified quotes, or labels the answer as model knowledge. व्याख्या (vyākhyā) explains a pasted passage or a photo of one page, and creates a real-life example only when asked. अनुवाद (anuvāda) translates a pasted passage or a photo of one page into English or one of 22 Indian languages, and creates audio of the translation in supported languages.

In परिस्थिति, press **Record** and speak for up to 28 seconds, or upload a short audio clip. The transcript appears in a box you can edit. Press **Find a book for this**. The answer shows a grounding label, **From the book index** or **Model knowledge**, and each verified quote with its book title and page.

In व्याख्या, paste a passage or choose a photo of one page (JPEG, PNG, TIFF, or a one-page PDF) and press **व्याख्या**. A photo is read with Document AI, and the text read from it is shown above the explanation. The explanation uses only that text and leaves out real-life examples. The **Create a real-life example** button appears only after an explanation is shown, and the example appears only after you press it.

In अनुवाद, paste a passage of up to 8,000 characters, choose an image or PDF, or press **Take photo** on a phone. You can also paste a screenshot with Ctrl+V or Cmd+V, or drop a file onto the upload area. The page accepts JPEG, PNG, WebP, TIFF, and one-page PDFs, and converts HEIC when the browser can open it. A preview lets you check or remove the attachment before translating. Sarvam Vision extracts the text and Sarvam Translate translates it. Leave **From** on **Detect automatically**, or choose the source language. Choose the target language under **To** and press **अनुवाद**. The source text and the translation appear side by side on desktop and one above the other on mobile. You can copy the translation, or edit the source text beside it and press **Retranslate**.

## How to clone

```bash
git clone -b dev https://github.com/jonsnow14/sarvam-buildathon-vishal.git
cd sarvam-buildathon-vishal
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Put the Sarvam key in `.env` as `SARVAM_API_KEY`. `.env` stays untracked. A key already set in the environment wins over the file.

```bash
python -m app
```

To use the app, open the public URL: [https://vidyamitra-sarvam.onrender.com](https://vidyamitra-sarvam.onrender.com). The health check is [https://vidyamitra-sarvam.onrender.com/health](https://vidyamitra-sarvam.onrender.com/health).

## Details about architecture

The app is one process, `python -m app`. The server holds the Sarvam key. The browser never receives it.

Indexing runs when a book is added. A text file is page 1. A PDF with a text layer is read locally, with no page cap. A scan goes to Document AI (`sarvam-vision-v1`), capped at 20 pages. A public `http` or `https` link is fetched the same way: a PDF link uses the PDF path, and a web page is stored as text with its URL. Text is split into passages of about 1000 characters. Each passage keeps the book title, page, and character span. `embeddinggemma-2` embeds those passages, and the vectors are stored in `data/bookbank.sqlite` and `data/vectors.npy`.

A search embeds the query, keeps the top 5 passages with cosine score at or above 0.45, and returns title, page, source, and score. That route does not call `sarvam-105b`. परिस्थिति sends the edited transcript through the same retrieval. When spans remain, one `sarvam-105b` call answers from them and quotes are cite-checked: a quote that fails is left out of the citations, and a quotation in the answer that fails loses its quote marks. Verified quotations found in the answer are cited with title and page. When no span remains, one `sarvam-105b` call answers from model knowledge with no citations, and quotations in that answer lose their quote marks. व्याख्या takes a pasted passage, or one page read by Document AI (`sarvam-vision-v1`), and makes one `sarvam-105b` call that explains it without a real-life example. The explanation is kept in memory under an id. **Create a real-life example** sends that id, and a second `sarvam-105b` call writes the example from the stored passage and explanation. व्याख्या does not search the book index. अनुवाद reads a pasted passage or one page through the same Document AI path, detects or uses the chosen source language, and calls `sarvam-translate:v1` in formal mode. Passages are split into pieces of at most 1,800 characters and the translations are joined in order.

Phase 3 routes: `POST /api/dictate` takes an audio clip and returns the transcript and detected language. `POST /api/flows/situation` takes `text` and an optional `language` and returns `answer`, `grounding` (`book_bank` or `model_knowledge`), `citations`, and `retrieved`.

Phase 4 routes: `POST /api/flows/explain` takes JSON `text` for a pasted passage, or multipart form data with one page `file`, plus an optional `language`. It returns `explanation_id`, `passage`, `explanation`, `source` (`pasted` or `image`), and `model`, and no example. `POST /api/flows/explain/{id}/example` returns `example` for that stored explanation, or 404 when the id is unknown.

Phase 5 route: `POST /api/flows/translate` takes JSON `text` for a pasted passage, or multipart form data with one page `file`. Both require `target_language_code`. Optional `source_language_code` may be omitted or set to `auto` to detect the language. The response contains `passage`, `translation`, `source`, `source_language_code`, `target_language_code`, `source_language`, `target_language`, `source_detected`, `chunks`, `model`, and `ocr_model` (`sarvam-vision-v1` for an uploaded page, otherwise null). See [docs/phase-5.md](docs/phase-5.md).

Audio route: `POST /api/flows/translate/speech` takes JSON `text` (the translated text), `language_code`, and an optional `speaker`. It returns JSON with `available`, base64 `audio`, `mime_type` (`audio/wav`), `language_code`, `model`, `speaker`, `chunks`, and `duration_seconds`. For a translation language without audio support, it returns `available: false` and a `message`. `GET /api/flows/translate/speech/voices` lists the available voices by language. Both routes require the access secret when one is configured. After every translation or retranslation, the page displays the text immediately and then generates audio with Sarvam's beta `bulbul:v4-pro`. The user can play or download the WAV audio and optionally choose another voice. Audio supports English, Hindi, Bengali, Tamil, Telugu, Gujarati, Kannada, Malayalam, Marathi, Punjabi, and Odia; the other translation languages still return text.

Full design, modules, and routes: [docs/architecture.md](docs/architecture.md).

## Sarvam models

Each function uses one named Sarvam model. The key stays on the server. All of these calls are implemented.

| Model | Function | State |
| --- | --- | --- |
| `embeddinggemma-2` | Turns each indexed passage into a vector when a book or link is added, and turns a search query into a vector. Retrieval is cosine similarity on those vectors. This model does not write the answer. | Implemented |
| `sarvam-vision-v1` | Document AI reads a scanned or image-only PDF into text before that book is indexed. Printed pages, JSON blocks, at most 20 pages. A PDF that already has a text layer is read locally and does not call this model. | Implemented for the book index and for a page photo in व्याख्या. Implemented for a page photo in अनुवाद. |
| `sarvam-105b` | Writes the परिस्थिति answer from retrieved passages, or from its own knowledge when nothing in the index is close enough. व्याख्या is one call on a passage the user supplies. A real-life example is a second call, and only after the user asks. परिस्थिति calls it through `POST /v2/chat/completions` with reasoning effort `none`. व्याख्या uses the same call with reasoning effort `none`. The conversations model is not used. | Implemented for परिस्थिति and व्याख्या |
| `dictate-v1-2026-11-05` | Transcribes the परिस्थिति recording through `POST /v2/dictate`. Clips stay within 30 seconds. The user can edit the transcript before it is searched. | Implemented |
| `sarvam-translate:v1` | अनुवाद of the passage the user supplies, in the language they pick. Formal mode. व्याख्या and अनुवाद do not search the book index, and अनुवाद does not call `sarvam-105b`. | Implemented |
| `bulbul:v4-pro` | Sarvam TTS (beta text-to-speech) model used to generate audio from the extracted and translated text in अनुवाद, in the selected language, in pieces of at most 500 characters. | Implemented |

## Deployment

The public app runs on Render Free at [https://vidyamitra-sarvam.onrender.com](https://vidyamitra-sarvam.onrender.com) and requires the shared access secret. It restores the existing book index from an encrypted snapshot. See [docs/deployment.md](docs/deployment.md).

## Roadmap

Five phases, one day each, on `dev`. The product is due on a public HTTPS URL on 30 December 2026.

| Phase | Date | Ships | State on `dev` |
| --- | --- | --- | --- |
| 1 Foundation | 26 December 2026 | App shell, health check, model pins | Done |
| 2 RAG index | 27 December 2026 | Ingest text, PDFs, and public links; chunk, embed, retrieve | Done |
| 3 परिस्थिति (paristhiti) | 28 December 2026 | Dictate, retrieve, answer with `sarvam-105b`, cite-check | Done |
| 4 व्याख्या (vyākhyā) | 29 December 2026 | व्याख्या of a supplied passage; example only if asked | Done |
| 5 अनुवाद (anuvāda) and go-live | 30 December 2026 | `sarvam-translate:v1` and one public HTTPS URL | Public deployment done; translation implemented locally, not yet deployed |

Day-by-day scope and exit checks: [docs/roadmap.md](docs/roadmap.md).

## Token & Cost Telemetry

Every Sarvam API call emits one JSON line with `"event":"sarvam_usage"` to `stdout` (captured in Render logs) and appends to `data/telemetry/sarvam_usage.jsonl` (local/ephemeral). No secrets, user text, raw IPs, or cookies are logged. Set `TELEMETRY_ENABLED=false` to disable.

Pull and summarize production logs from Render:

```bash
export RENDER_API_KEY="rnd_..."
.venv/bin/python scripts/fetch_usage_logs.py --hours 24
```

Or summarize local logs with `.venv/bin/python scripts/fetch_usage_logs.py --local`. Full schema, pricing table, and owner-only endpoint details: [docs/telemetry.md](docs/telemetry.md).
