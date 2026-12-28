# विद्यामित्र (vidyāmitra) roadmap

| | |
| --- | --- |
| Start | 26 December 2026 |
| Live | 30 December 2026 |
| Branch | `dev` |
| Cadence | Five phases, one calendar day each |

विद्यामित्र (vidyāmitra) has three user flows. Its book index is a retrieval-augmented generation (RAG) pipeline that feeds the situation flow.

1. **परिस्थिति (paristhiti).** The user dictates present circumstances, confusion, or doubts (Sarvam Dictate). The RAG pipeline retrieves passages from the book index. Sarvam 105B answers from those passages. If nothing in the index is close enough, the model answers from its own training and knowledge, in the speaker's language, and the answer is labeled as model knowledge.
2. **व्याख्या (vyākhyā).** The user cites a book, paragraph, or passage, or uploads a photo of the page (Document AI). Sarvam 105B explains that supplied text. A real-life example is created only when the user asks for one.
3. **अनुवाद (anuvāda).** The user cites a passage or uploads a page image (Document AI) and names a language. `sarvam-translate:v1` returns the passage in that language.

व्याख्या and अनुवाद ground on the text the user just supplied. They do not search the book index. The public app is on a live HTTPS URL by the end of 30 December 2026.

## Book index

Indexing runs when a book is uploaded. Querying runs when a situation is asked. Generation is the last query step, and it is the only step that calls `sarvam-105b`.

```mermaid
flowchart LR
  subgraph index [Index on upload]
    IN[Upload text or PDF] --> EX[Extract text]
    EX --> CH[Chunk with title and page]
    CH --> EM[Embed chunks]
    EM --> IX[(Vector index)]
  end

  subgraph query [Query on a situation]
    Q[परिस्थिति text] --> QE[Embed the query]
    QE --> RT[Retrieve top spans]
    RT --> GATE{Score at or above cutoff?}
    GATE -->|yes| AUG[Augment the prompt with those spans]
    GATE -->|no| KNOW[No spans. Model knowledge]
    AUG --> GEN[Sarvam 105B]
    KNOW --> GEN
    GEN --> CITE[Keep quotes that appear in the spans]
  end

  IX --> RT
```

| Stage | When | What it does |
| --- | --- | --- |
| Ingest | Upload or link | Accept UTF-8 text, a PDF copy of a book, a scanned PDF, or a public http(s) link to a PDF or a web page. |
| Extract | Upload | Read a text layer locally, with no page cap. OCR a scan or image-only PDF with Document AI (`sarvam-vision-v1`), capped at 20 pages. |
| Chunk | Upload | Split into overlapping passages. Keep book id, title, page, and character span on every chunk. |
| Embed | Upload | Embed each chunk with `embeddinggemma-2` and the document prefix. Store unit vectors. |
| Index | Upload | Write chunk text, metadata, and vectors to local storage. Rebuild the in-memory matrix under one lock. |
| Embed query | परिस्थिति | Embed the dictated text with the query prefix. Same model, different prefix. |
| Retrieve | परिस्थिति | Cosine similarity across every indexed source, including PDF copies and links. Top 5. Drop every span under the cutoff (0.45). |
| Gate | परिस्थिति | Any span left: augmented prompt. No spans left: empty context and the model-knowledge label. |
| Generate | परिस्थिति | One `sarvam-105b` call. Answer in the speaker's language. Spans are data, fenced off from instructions. |
| Cite-check | परिस्थिति | Show a quote only when it is a substring of a span retrieved for this call, after whitespace normalization. Show title and page with it. |

Deleting a book removes its chunks and vectors and rebuilds the matrix. The index lives on disk so the live host keeps it across restarts.

## Phase 1 — Foundation

**26 December 2026**

Stand up the app shell on `dev` so later phases only add flows.

- Replace the `chat.py` smoke script with a small Python app (`python -m app`) and one Sarvam client.
- Read `SARVAM_API_KEY` from the environment. Keep `.env` untracked.
- Pin the generation model to `sarvam-105b` and the embedding model to `embeddinggemma-2`.
- Add a single-page UI with four regions, all disabled: विद्यामित्र, परिस्थिति, व्याख्या, अनुवाद.
- Add `GET /health`.
- Document local run steps in the README with a placeholder key.

**Done when:** the app boots, health returns 200, and the page shows the four regions.

## Phase 2 — RAG index

**27 December 2026**

Build the upload half of the pipeline: ingest, extract, chunk, embed, index.

- Ingest UTF-8 text, PDF copies of books, scanned PDFs, and public http(s) links. A link to a PDF uses the PDF path. A link to a page is indexed as text. Retrieval searches all of those sources.
- Extract a text layer locally. OCR scanned and image-only PDFs with Document AI. Cap pages per book.
- Chunk with overlap. Store title, page, and span on each chunk.
- Embed with `embeddinggemma-2` (`POST /v2/embeddings`, document prefix) and write vectors beside the chunk text.
- Retrieve by cosine for tests: top 5, drop scores under 0.45. No generation in this phase.
- Enable the विद्यामित्र region: upload, list, delete.

**Done when:** a text file and a scanned PDF both land in the index as chunks with title and page, a matching query returns those chunks, and a query under 0.45 returns no spans.

## Phase 3 — RAG query and परिस्थिति (paristhiti)

**28 December 2026**

Build the query half and connect it to dictation.

- Transcribe a short recording with Sarvam Dictate (`dictate-v1-2026-11-05`). The user can edit the transcript before sending.
- Run that text through embed-query, retrieve, gate, augment, generate, and cite-check.
- On a hit, `sarvam-105b` answers from the retrieved spans. Quotes that fail cite-check are dropped. Title and page stay on each citation.
- On a miss, call `sarvam-105b` with no spans, show no citations, and label the answer as model knowledge.
- Answer in the speaker's language.
- Enable the परिस्थिति region: record, transcript, grounding label, citations.

**Done when:** a dictated question against an indexed book returns a cited answer, and a question outside the index returns a labeled model-knowledge answer in the speaker's language.

## Phase 4 — व्याख्या (vyākhyā)

**29 December 2026**

The explanation path from the diagram works, including the optional example. This flow uses the passage the user supplied. It does not query the RAG index.

- Accept a pasted citation or one page image. Read images with Document AI.
- Call `sarvam-105b` once to explain the cited content. The explanation does not include a real-life example.
- Add a separate action, available only after an explanation exists: "Create a real-life example." That action is a second `sarvam-105b` call.
- Enable the व्याख्या region: paste or upload, explanation, then the example button.

**Done when:** a pasted passage and a page photo each return an explanation with no example, and the example appears only after the user asks for it.

## Phase 5 — अनुवाद (anuvāda) and go-live

**30 December 2026**

The translation path works, and the product is on a live URL. Translation uses the passage the user supplied.

- Accept a pasted passage or one page image. Read images with the same Document AI path as व्याख्या.
- Call `sarvam-translate:v1` for अनुवाद into the language the user picks.
- Show the source text next to the translation.
- Deploy the app to one public HTTPS URL. Store the API key and a single shared access secret in the host environment. Keep the RAG index on persistent disk.
- Enable the अनुवाद region and leave विद्यामित्र, परिस्थिति, and व्याख्या enabled on that URL.

**Done when:** a passage translates on the live URL, a situation still retrieves from the persisted index, and the Sarvam key is not in the page or the repo.

Status on 28 December 2026: the अनुवाद flow is implemented and verified locally. These translation changes have not been deployed. See [docs/phase-5.md](phase-5.md).

## Schedule

| Phase | Date | Ships |
| --- | --- | --- |
| 1 Foundation | 26 December 2026 | App shell and health check |
| 2 RAG index | 27 December 2026 | Ingest, extract, chunk, embed, index |
| 3 RAG query and परिस्थिति | 28 December 2026 | Dictate, retrieve, generate, cite |
| 4 व्याख्या | 29 December 2026 | Explanation and optional real-life example |
| 5 अनुवाद and go-live | 30 December 2026 | Translation and the public URL |

30 December 2026 is the last day. Phase 5 ends with the live URL.
