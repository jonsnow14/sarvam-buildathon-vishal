# Architecture

| | |
| --- | --- |
| Status | Phases 1 and 2 are implemented locally. Phases 3–5 are still design. |
| Plan | `docs/roadmap.md` |
| Branch | `dev` |
| Live | 30 December 2026, one public HTTPS URL |

This document is the design and the implementation shape of the project. The roadmap says when each piece ships. This file says how the pieces fit.

## What exists today

Phase 1 replaced `chat.py`. The process is `python -m app`. `app/settings.py` pins `sarvam-105b` and `embeddinggemma-2` and reads `SARVAM_API_KEY` from the environment. `app/sarvam_client.py` builds one `SarvamAI` client. `GET /health` returns `{"status":"ok"}`.

Phase 2 adds `app/bookbank/`. An upload or a public link is extracted, chunked, embedded, and stored in `data/bookbank.sqlite` with `data/vectors.npy`. PDF copies and linked pages are in that same index. `GET/POST/DELETE /api/bookbank/books` lists, adds, and removes books. `POST /api/bookbank/links` fetches a public URL. `POST /api/bookbank/retrieve` returns the top spans from every source at or above 0.45 and does not call `sarvam-105b`. The Book Bank region on the page is enabled. Situation, Explain, and Translate stay disabled. The flow modules in the table below are the later phases. `.env`, `.venv/`, and `data/` stay untracked. The records of why each phase is shaped this way are `docs/phase-1.md` and `docs/phase-2.md`.

## Product

One local Python app, one page, three flows, and a Book Bank.

| Flow | User input | Reading step | Model that answers | Book Bank |
| --- | --- | --- | --- | --- |
| Situation | Dictated circumstances, confusion, or doubts | Sarvam Dictate | `sarvam-105b` | RAG retrieval |
| Explain | Pasted citation, or a photo of the page | Document AI when the input is an image | `sarvam-105b` | The user supplies the passage |
| Example | A request after an explanation | The stored explanation | `sarvam-105b`, second call | The stored passage and explanation |
| Translate | Pasted passage or a page image, plus a target language | Document AI when the input is an image | `sarvam-translate:v1` | The user supplies the passage |

A situation with no close Book Bank span is answered from the model's training and knowledge, in the speaker's language, and labeled as model knowledge. An explanation contains a real-life example only after the user asks for one.

```mermaid
flowchart TD
  user[User]
  page[Single page]
  api[App API]
  dictate[Sarvam Dictate]
  rag[Book Bank RAG]
  docai[Document AI]
  llm[sarvam-105b]
  translate[sarvam-translate:v1]

  user --> page --> api
  api --> dictate --> rag --> llm
  api --> docai --> llm
  api --> docai --> translate
  llm --> page
  translate --> page
```

## Process model

The app is one process, started with `python -m app`.

| Module | Responsibility |
| --- | --- |
| `app/__main__.py` | Process entry. |
| `app/main.py` | HTTP app, static page, route wiring. |
| `app/settings.py` | Environment: API key, access secret, score cutoff, page cap, data directory. |
| `app/sarvam_client.py` | One `SarvamAI` client. Generation calls set `model="sarvam-105b"`. |
| `app/bookbank/` | RAG index and retrieval. |
| `app/services/dictate.py` | Clip transcription. |
| `app/services/situation.py` | Query-time RAG and the 105B answer. |
| `app/services/image_text.py` | One page image or one-page PDF to text. Shared by Explain and Translate. |
| `app/services/explain.py` | One explanation call. Stores the result for the example action. |
| `app/services/example.py` | Second 105B call. Loads a stored explanation. |
| `app/services/translate_flow.py` | Chunk the passage and call Sarvam Translate. |
| `app/static/index.html` | Four regions: Book Bank, Situation, Explain, Translate. |

Handlers stay synchronous. One developer, one laptop, then one host. The Sarvam key is read on the server. The browser never receives it.

## Book Bank RAG

Indexing runs on upload. Querying runs when a situation is submitted. `sarvam-105b` runs only at generation.

```mermaid
flowchart LR
  subgraph index [Index on upload]
    IN[Upload text or PDF] --> EX[Extract text]
    EX --> CH[Chunk with title and page]
    CH --> EM[Embed chunks]
    EM --> IX[(Vector index on disk)]
  end

  subgraph query [Query on a situation]
    Q[Situation text] --> QE[Embed the query]
    QE --> RT[Retrieve top spans]
    RT --> GATE{Score at or above 0.45?}
    GATE -->|yes| AUG[Augment the prompt]
    GATE -->|no| KNOW[No spans. Model knowledge]
    AUG --> GEN[sarvam-105b]
    KNOW --> GEN
    GEN --> CITE[Cite-check quotes]
  end

  IX --> RT
```

### Index path

1. **Ingest.** Accept UTF-8 text, a PDF copy of a book, a scanned PDF, or a public http(s) link. Private and loopback addresses are rejected. A linked PDF uses the PDF path. A linked page is stored as source kind `link` with its URL.
2. **Extract.** Read a text layer with `pypdf`, including books longer than the page cap. An encrypted PDF opens when the user password is empty. OCR a scan or an image-only PDF with Document AI, model `sarvam-vision-v1`. The page cap applies only to that OCR path.
3. **Chunk.** Overlapping passages. Each chunk stores book id, title, page, and character span.
4. **Embed.** `embeddinggemma-2` through `POST /v2/embeddings`, document prefix. The installed SDK has no embeddings method, so this call is a direct HTTP request with the same API key. Store unit vectors.
5. **Index.** Write chunk text, metadata, and vectors under the data directory. Rebuild the in-memory matrix under one lock with the write.

Deleting a book removes its chunks and vectors and rebuilds the matrix.

### Query path

1. **Embed query.** Same embedding model, query prefix.
2. **Retrieve.** Cosine similarity, top 5.
3. **Gate.** Drop every span under 0.45. Spans left: put them in the prompt as data. No spans: call 105B with an empty context and the model-knowledge label.
4. **Generate.** One `sarvam-105b` call. The answer is in the speaker's language. Retrieved text is fenced as data.
5. **Cite-check.** A quote is shown only when the normalized quote is a substring of a span retrieved for this call. Title and page are shown with it. The normalization is NFKC, removal of non-breaking and zero-width characters, and collapsed whitespace, applied to both the quote and the chunk. The displayed quote stays the model's original string.

The cutoff is configuration, default `0.45`. The server sets the grounding label. It does not take that label from the model text.

### Storage

| Store | Contents | Lifetime |
| --- | --- | --- |
| `data/bookbank.sqlite` | Books and chunks: id, title, page, span, text, source kind | Until the user deletes the book |
| Vector file next to the database | One unit vector per chunk | Rebuilt with the chunk table |
| In-memory matrix | Copy of the vectors for search | Rebuilt on startup and after each write |
| Explanation records | Passage, explanation, language, created time | Memory only, cap 50, oldest dropped, used by the example action |

The live host keeps `data/` on persistent disk.

## Situation

```mermaid
sequenceDiagram
  participant UI
  participant API
  participant Dictate
  participant RAG
  participant LLM as sarvam-105b

  UI->>API: Audio clip
  API->>Dictate: dictate-v1-2026-11-05
  Dictate-->>UI: Editable transcript
  UI->>API: Transcript and speaker language
  API->>RAG: Embed, retrieve, gate
  RAG->>LLM: Spans, or an empty context
  LLM-->>API: Answer
  API-->>UI: Answer, grounding label, citations
```

Dictate is the clip route, audio at most 30 seconds. The page records 16 kHz mono WAV and stops at 28 seconds. The user can edit the transcript before the RAG query. `degraded` stays on the dictate response.

## Explain and example

Explain accepts a pasted passage or one page image (JPEG, PNG, TIFF, or a one-page PDF). Multi-page files are rejected before Document AI is called. The image path uses `image_text`: Document AI Parse with `sarvam-vision-v1`, blocks in reading order. Page furniture (`header`, `footer`, `page number`, `folio`) is dropped. Unknown layout tags are kept.

One `sarvam-105b` call explains that text. The prompt forbids a real-life example. The response stores an explanation id.

The example action is a separate request. It loads that id and makes a second `sarvam-105b` call with the passage and the explanation. An unknown id returns 404. The explain request itself has no example field.

## Translate

Translate accepts a pasted passage or the same single-page image. The image is read with `image_text`. The text is split at sentence boundaries into pieces of at most 1,800 characters. Each piece is `client.text.translate` with `model="sarvam-translate:v1"` and `mode="formal"`. Pieces are joined in order. The response shows the source text beside the translation and names the model `sarvam-translate:v1`.

`sarvam-105b` is not called. `source_language_code="auto"` is not sent. The user may set the source. If they leave it blank, `identify_language` may supply one of its 11 codes. If that returns nothing, the API responds that a source language is required and does not call translate. The target must be one of the 23 Sarvam-Translate codes. `speaker_gender` is omitted, so Hindi agreement follows the API default. The page says that.

## HTTP interface

All JSON errors use `{ "error": { "code", "message" } }`. When `ACCESS_SECRET` is set, every `/api` route requires header `X-Access-Secret`. When it is empty, those routes stay open so the loopback page can call them. Health stays open either way.

| Method and path | Role |
| --- | --- |
| `GET /health` | Process is up. No secret. |
| `POST /api/bookbank/books` | Ingest one file, including a PDF copy, and run the index path. |
| `POST /api/bookbank/links` | Fetch a public http(s) link. A PDF is indexed as a book. A page is indexed as `link`. |
| `GET /api/bookbank/books` | List books and chunk counts. |
| `DELETE /api/bookbank/books/{id}` | Remove one book and rebuild the matrix. |
| `POST /api/bookbank/retrieve` | Top spans for a query. No `sarvam-105b` call. |
| `POST /api/dictate` | Audio clip to text. |
| `POST /api/flows/situation` | RAG query and 105B answer. |
| `POST /api/flows/explain` | Explanation of supplied text or one page. |
| `POST /api/flows/explain/{id}/example` | Real-life example for a stored explanation. |
| `POST /api/flows/translate` | Sarvam Translate of supplied text or one page. |

Situation response fields: `answer`, `grounding` (`book_bank` or `model_knowledge`), `citations` (quote, title, page). A model-knowledge answer starts with `This answer is from model knowledge, not the Book Bank.` The server writes that sentence when the model did not.

## Models

| Use | Model id | Call |
| --- | --- | --- |
| Situation, explanation, example | `sarvam-105b` | `client.chat.completions_v2` |
| Book and query embeddings | `embeddinggemma-2` | `POST /v2/embeddings` |
| Dictation | `dictate-v1-2026-11-05` | `client.dictate.transcribe` |
| Page images and scanned PDFs | `sarvam-vision-v1` | `client.doc_ai.parse`, then status and results |
| Translation | `sarvam-translate:v1` | `client.text.translate` |

`max_tokens` for 105B stays at 4096, with reasoning effort `low`. Chat requests set `max_retries` to 0 so a failed completion is not sent again by the SDK. Odia is `or-IN` for Dictate and `od-IN` for translate, language identification, and Document AI. That split lives in one language module.

## Page

One static page, no build step. Four regions match the four product areas. A region stays disabled until the phase that owns it has shipped. The situation region shows the transcript, the grounding label, and the citations. The explain region enables **Create a real-life example** only after an explanation returns. The translate region shows source text and translation.

Recording uses the Web Audio API in the browser, downsamples to 16 kHz mono, and posts WAV to the same origin.

## Deployment

Phase 5 puts this process on one public HTTPS URL.

| Item | Choice |
| --- | --- |
| Process | `python -m app` on one host |
| URL | One HTTPS name in front of that process |
| Secrets | `SARVAM_API_KEY` and the shared access secret in the host environment |
| Disk | Persistent `data/` for the SQLite index and vectors |
| Rollback | Redeploy the previous `dev` revision. The index files stay unless that deploy changed their schema. |

The access secret is checked on every `/api` route. Health stays open so the host can probe the process. The key is not written into the page, the repo, or log lines.

## Boundaries

The app does not search the Book Bank for Explain or Translate. It does not add a spoken reply, a second chat model, accounts, or a separate vector database. Whole-file document translation is out of scope. Dictate jobs longer than the clip limit, and the live Dictate socket, are out of scope. Scanned books enter through the index OCR path. A page photo enters through Explain or Translate.

## Build order

The modules above land in the roadmap order.

| Phase | Date | Architecture slice |
| --- | --- | --- |
| 1 Foundation | 26 December 2026 | Process, settings, Sarvam client, health, empty page |
| 2 RAG index | 27 December 2026 | Ingest, extract, chunk, embed, index, book routes |
| 3 RAG query and situation | 28 December 2026 | Dictate, retrieve, gate, generate, cite-check |
| 4 Explain | 29 December 2026 | `image_text`, explain, example action |
| 5 Translate and go-live | 30 December 2026 | Translate flow, access secret, HTTPS URL, persistent index |
