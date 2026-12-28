# Architecture

| | |
| --- | --- |
| Name | विद्यामित्र (vidyāmitra) |
| Status | Phases 1 to 4 and the phase 5 translation flow are implemented locally. The phase 5 translation changes are not deployed. |
| Plan | `docs/roadmap.md` |
| Branch | `dev` |
| Live | 30 December 2026, one public HTTPS URL |

This document is the design and the implementation shape of the project. The roadmap says when each piece ships. This file says how the pieces fit.

## What exists today

Phase 1 replaced `chat.py`. The process is `python -m app`. `app/settings.py` pins `sarvam-105b` and `embeddinggemma-2` and reads `SARVAM_API_KEY` from the environment. `app/sarvam_client.py` builds one `SarvamAI` client. `GET /health` returns `{"status":"ok"}`.

Phase 2 adds `app/bookbank/`. An upload or a public link is extracted, chunked, embedded, and stored in `data/bookbank.sqlite` with `data/vectors.npy`. PDF copies and linked pages are in that same index. `GET/POST/DELETE /api/bookbank/books` lists, adds, and removes books. `POST /api/bookbank/links` fetches a public URL. `POST /api/bookbank/retrieve` returns the top spans from every source at or above 0.45 and does not call `sarvam-105b`. The विद्यामित्र region on the page is enabled.

Phase 3 adds `app/services/`. `POST /api/dictate` sends a clip of at most 30 seconds to `client.dictate.transcribe` with `model="dictate-v1-2026-11-05"` and `language_code="auto"`, and returns the finished `text`, the raw `transcript`, the detected `language_code`, and `degraded`. A WAV clip longer than 30 seconds is rejected before the call. `POST /api/flows/situation` takes the edited transcript and runs embed query, retrieve, gate, augment, generate, and cite-check through `app/services/situation.py`. The gate is the retrieval cutoff: spans at or above 0.45 remain. On a hit, one `sarvam-105b` call receives the spans fenced in `<passages>` and is asked for JSON with `answer` and `quotes`. Each quote is kept as a citation only when its normalized form is a substring of a span retrieved for that call. The citations also include verified quotations found in the answer itself, and a quotation in the answer that fails cite-check loses its quote marks, so it is not shown as a quotation. On a miss, one `sarvam-105b` call receives no spans, the answer starts with `This answer is from model knowledge, not from विद्यामित्र.`, and `citations` is empty. Every quotation in a model-knowledge answer loses its quote marks, because no span can verify it. The server sets `grounding` from the gate. The परिस्थिति region is enabled. व्याख्या and अनुवाद stay disabled. The implementation note is `docs/phase-3.md`.

Phase 4 adds `app/services/image_text.py`, `app/services/explain.py`, `app/services/example.py`, and `app/services/explain_routes.py`. `POST /api/flows/explain` takes a pasted passage as JSON `text`, or one page as multipart `file`. A page is a JPEG, PNG, TIFF, or one-page PDF, checked by its bytes. A multi-page PDF or TIFF is rejected before Document AI is called. The page is read by `PageReader`, which runs Document AI Parse with `sarvam-vision-v1`, JSON blocks in reading order, and drops page furniture. A one-page PDF goes to Document AI as well, even when it has a text layer. One `sarvam-105b` call explains the passage, with the passage fenced in `<passage>` as quoted text. The prompt forbids a real-life example. If the model writes one anyway, an example heading and the lines under it, or a sentence that introduces an example, are removed before the explanation is stored. The record holds the passage, explanation, language, source, and created time, in memory, at most 50, oldest dropped. The response returns `explanation_id` and has no example field. `POST /api/flows/explain/{id}/example` loads that record and makes a second `sarvam-105b` call with the passage and the explanation. An unknown id returns 404. Neither route touches the book index. The व्याख्या region is enabled, and **Create a real-life example** is hidden until an explanation returns. अनुवाद stays disabled. The implementation note is `docs/phase-4.md`. `.env`, `.venv/`, and `data/` stay untracked. The records of why each phase is shaped this way are `docs/phase-1.md` and `docs/phase-2.md`.

Phase 5 adds `app/services/translate.py` and `app/services/translate_routes.py`. `POST /api/flows/translate` takes a pasted passage as JSON `text`, or one page as multipart `file`, with a required `target_language_code` and an optional `source_language_code`. It shares the व्याख्या `PageReader`. `sarvam-translate:v1` translates the passage in formal mode, in pieces of at most 1,800 characters. The अनुवाद region is enabled and shows the source beside the translation. `app/services/speech.py` and `app/services/speech_routes.py` add audio for the translation with `bulbul:v4-pro`. The implementation note is `docs/phase-5.md`.

## Product

विद्यामित्र (vidyāmitra) is one local Python app, one page, and three flows. The first region is the book index.

| Flow | User input | Reading step | Model that answers | Book index |
| --- | --- | --- | --- | --- |
| परिस्थिति (paristhiti) | Dictated circumstances, confusion, or doubts | Sarvam Dictate | `sarvam-105b` | RAG retrieval |
| व्याख्या (vyākhyā) | Pasted citation, or a photo of the page | Document AI when the input is an image | `sarvam-105b` | The user supplies the passage |
| Example | A request after an explanation | The stored explanation | `sarvam-105b`, second call | The stored passage and explanation |
| अनुवाद (anuvāda) | Pasted passage or a page image, plus a target language | Document AI when the input is an image | `sarvam-translate:v1`, then `bulbul:v4-pro` | The user supplies the passage |

A situation with no close span in the book index is answered from the model's training and knowledge, in the speaker's language, and labeled as model knowledge. An explanation contains a real-life example only after the user asks for one.

```mermaid
flowchart TD
  user[User]
  page[Single page]
  api[App API]
  dictate[Sarvam Dictate]
  rag[Book index]
  docai[Document AI]
  llm[sarvam-105b]
  translate[sarvam-translate:v1]
  speech[bulbul:v4-pro]

  user --> page --> api
  api --> dictate --> rag --> llm
  api --> docai --> llm
  api --> docai --> translate
  llm --> page
  translate --> page
  api --> speech --> page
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
| `app/services/image_text.py` | One page image or one-page PDF to text. Shared by व्याख्या and अनुवाद. |
| `app/services/explain.py` | One explanation call. Stores the result for the example action. |
| `app/services/example.py` | Second 105B call. Loads a stored explanation. |
| `app/services/explain_routes.py` | व्याख्या routes: JSON or multipart explanation, and the example action. |
| `app/services/translate.py` | Chunk the passage and call `sarvam-translate:v1`. |
| `app/services/translate_routes.py` | अनुवाद route: JSON or multipart translation. |
| `app/services/speech.py` | Split translated text, call `bulbul:v4-pro`, and join WAV audio. |
| `app/services/speech_routes.py` | अनुवाद audio and voice-list routes. |
| `app/static/index.html` | Four regions: विद्यामित्र, परिस्थिति, व्याख्या, अनुवाद. |

Handlers stay synchronous. One developer, one laptop, then one host. The Sarvam key is read on the server. The browser never receives it.

## Book index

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
    Q[परिस्थिति text] --> QE[Embed the query]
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
5. **Cite-check.** A quote is shown only when the normalized quote is a substring of a span retrieved for this call. Title and page are shown with it. The normalization is NFKC, removal of non-breaking and zero-width characters, and collapsed whitespace, applied to both the quote and the chunk. The displayed quote stays the model's original string. The same check runs on quotations written in the answer. One that fails loses its quote marks in the displayed answer, on both the book-index path and the model-knowledge path, while its words stay so the sentence remains readable. Apostrophes are not quote marks.

The cutoff is configuration, default `0.45`. The server sets the grounding label. It does not take that label from the model text.

### Storage

| Store | Contents | Lifetime |
| --- | --- | --- |
| `data/bookbank.sqlite` | Books and chunks: id, title, page, span, text, source kind | Until the user deletes the book |
| Vector file next to the database | One unit vector per chunk | Rebuilt with the chunk table |
| In-memory matrix | Copy of the vectors for search | Rebuilt on startup and after each write |
| Explanation records | Passage, explanation, language, created time | Memory only, cap 50, oldest dropped, used by the example action |

The live host keeps `data/` on persistent disk.

## परिस्थिति (paristhiti)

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

Dictate is the clip route, audio at most 30 seconds. The page records with the Web Audio API, downsamples to 16 kHz mono WAV, and stops at 28 seconds. A clip can also be uploaded. The page sends the detected language with the transcript unless the user edits the transcript, in which case the language is left to the text itself. The user can edit the transcript before the RAG query. `degraded` stays on the dictate response.

## व्याख्या (vyākhyā) and example

व्याख्या accepts a pasted passage or one page image (JPEG, PNG, TIFF, or a one-page PDF). Multi-page files are rejected before Document AI is called. The image path uses `image_text`: Document AI Parse with `sarvam-vision-v1`, blocks in reading order. Page furniture (`header`, `footer`, `page number`, `folio`) is dropped. Unknown layout tags are kept.

One `sarvam-105b` call explains that text. The prompt forbids a real-life example. The response stores an explanation id.

The example action is a separate request. It loads that id and makes a second `sarvam-105b` call with the passage and the explanation. An unknown id returns 404. The explain request itself has no example field.

## अनुवाद (anuvāda)

अनुवाद accepts a pasted passage or the same single-page image. The image is read with `image_text`. The text is split at sentence boundaries into pieces of at most 1,800 characters. Each piece is `client.text.translate` with `model="sarvam-translate:v1"` and `mode="formal"`. Pieces are joined in order. The response shows the source text beside the translation and names the model `sarvam-translate:v1`.

`sarvam-105b` is not called. `source_language_code="auto"` is not sent. The user may set the source. If they leave it blank, `identify_language` may supply one of its 11 codes. If that returns nothing, the API responds that a source language is required and does not call translate. The target must be one of the 23 Sarvam-Translate codes. `speaker_gender` is omitted, so Hindi agreement follows the API default. The page says that.

### Translation audio

The page shows the translation as soon as it arrives, then requests audio in a separate call, including after **Retranslate**. This keeps a speech failure from hiding the text translation. The server splits the translated text at paragraph, line, or sentence boundaries into pieces of at most 500 characters, falling back to words or characters for an oversized sentence. It sends each piece in order to `POST https://api.sarvam.ai/text-to-speech` with `model="bulbul:v4-pro"`, the target `language_code`, an explicit `speaker`, and `output_audio_codec="wav"` at 22,050 Hz. Each request has a 90-second timeout. The base64 WAV responses are decoded and their PCM frames are joined with Python's `wave` module. If any piece fails, no partial audio is returned.

The service uses direct HTTP because the pinned `sarvamai==0.1.52` does not list this beta model; Sarvam documents SDK support in the alpha release `0.1.54a1`. No dependency was changed. Audio is not stored on the server.

Audio route: `POST /api/flows/translate/speech` takes JSON `text` (the translated text), `language_code`, and an optional `speaker`. It returns JSON with `available`, base64 `audio`, `mime_type` (`audio/wav`), `language_code`, `model`, `speaker`, `chunks`, and `duration_seconds`. For a translation language without audio support, it returns `available: false` and a `message`. `GET /api/flows/translate/speech/voices` lists the available voices by language. Both routes require the access secret when one is configured.

The whole passage is limited to 8,000 characters, as in व्याख्या. Language identification reads at most the first 1,000 characters, once per request. Chunks prefer paragraph breaks, then sentence boundaries, and fall back to words or characters for an oversized sentence. Original separators join the translated pieces. If any piece fails, the request returns an error and no partial translation.

The अनुवाद page accepts a chosen file, a photo taken with the phone's camera, a pasted screenshot, or a dropped file, and shows a preview. Before uploading, the browser converts WebP, and HEIC when the browser can decode it, to PNG or JPEG. It also resizes images larger than 2,400 pixels on the longest side or larger than 4 MB, and applies JPEG EXIF orientation. Sarvam Document AI accepts PDF, PNG, JPEG, and TIFF for this page reader, so the server rejects direct WebP and HEIC uploads with a message asking for PNG or JPEG. The response includes `ocr_model`: `sarvam-vision-v1` for a page, or null for pasted text. The user can edit the extracted text in the result and retranslate it without another OCR call.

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
| `POST /api/flows/translate` | अनुवाद of supplied text or one page. |

परिस्थिति response fields: `answer`, `grounding` (`book_bank` or `model_knowledge`), `citations` (quote, title, page). A model-knowledge answer starts with `This answer is from model knowledge, not from विद्यामित्र.` The server writes that sentence when the model did not.

## Models

| Use | Model id | Call |
| --- | --- | --- |
| परिस्थिति, व्याख्या, example | `sarvam-105b` | `client.chat.completions_v2` |
| Book and query embeddings | `embeddinggemma-2` | `POST /v2/embeddings` |
| Dictation | `dictate-v1-2026-11-05` | `client.dictate.transcribe` |
| Page images and scanned PDFs | `sarvam-vision-v1` | `client.doc_ai.parse`, then status and results |
| Translation | `sarvam-translate:v1` | `client.text.translate` |
| Translation audio | `bulbul:v4-pro` | `POST /text-to-speech` |

`max_tokens` for 105B stays at 4096. The design set reasoning effort `low`, but live `sarvam-105b` calls at `low` spent all 4096 completion tokens on reasoning and returned no answer, so परिस्थिति sends reasoning effort `none`. Chat requests set `max_retries` to 0 so a failed completion is not sent again by the SDK. Odia is `or-IN` for Dictate and `od-IN` for translate, language identification, and Document AI. That split lives in one language module.

## Page

One static page, no build step. Four regions match the four product areas. A region stays disabled until the phase that owns it has shipped. The परिस्थिति region shows the transcript, the grounding label, and the citations. The व्याख्या region enables **Create a real-life example** only after an explanation returns. The अनुवाद region shows source text and translation, with a player and download link for the translated audio.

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

The app does not search the book index for व्याख्या or अनुवाद. It does not add a spoken reply, a second chat model, accounts, or a separate vector database. Whole-file document translation is out of scope. Dictate jobs longer than the clip limit, and the live Dictate socket, are out of scope. Scanned books enter through the index OCR path. A page photo enters through व्याख्या or अनुवाद.

## Build order

The modules above land in the roadmap order.

| Phase | Date | Architecture slice |
| --- | --- | --- |
| 1 Foundation | 26 December 2026 | Process, settings, Sarvam client, health, empty page |
| 2 RAG index | 27 December 2026 | Ingest, extract, chunk, embed, index, book routes |
| 3 RAG query and situation | 28 December 2026 | Dictate, retrieve, gate, generate, cite-check |
| 4 व्याख्या | 29 December 2026 | `image_text`, explain, example action |
| 5 अनुवाद and go-live | 30 December 2026 | अनुवाद flow, access secret, HTTPS URL, persistent index |
