# Corpus ingest

Date: 26 December 2026. Branch: `dev`. Nothing was committed and nothing was pushed.

## What was ingested

The three PDFs in `book-bank-rag-data/` are in `data/bookbank.sqlite` and `data/vectors.npy`. Each one had a text layer, so Document AI was not called.

| Book | Pages with text | Chunks | Kind |
| --- | --- | --- | --- |
| Learning-how-to-learn | 72 | 227 | pdf |
| The Bhagavad Gita | 447 | 1141 | pdf |
| bengal1946_calcutta_noakhali_killing | 361 of 366 | 1161 | pdf |

Retrieval after the load:

| Query | Top span | Score |
| --- | --- | --- |
| focused and diffuse | Learning-how-to-learn, page 16 | 0.792 |
| Bhagavad Gita | The Bhagavad Gita, page 19 | 0.794 |
| Noakhali | bengal1946_calcutta_noakhali_killing, page 216 | 0.785 |

Restart `python -m app` so a process that was already running loads this index. The source PDFs stay in `book-bank-rag-data/`, which is gitignored along with `data/`.

## Thinking, step by step

1. The folder holds three PDFs. Two opened immediately. The Bengal file is AES-encrypted and `pypdf` refused it until `cryptography` was installed. The user password is empty, and `decrypt("")` opens it.
2. All three have a real text layer: about 167 thousand, 845 thousand, and 866 thousand characters. They are not scans.
3. The old extractor rejected any PDF over 20 pages before looking at the text. That cap exists so one scan cannot start an unbounded Document AI job. These books are 72, 366, and 447 pages, so the cap would have refused the corpus the user asked to index.
4. The text was read locally, chunked with the existing 1000-character windows, and embedded with `embeddinggemma-2`. The three books were written one after another into the same index. A query for a phrase from each book returned that book.

## Decisions and why

**The 20-page cap now applies only when OCR would run.** A digital book is the corpus. Refusing it to protect an API that is not called would leave the RAG empty. A scan over 20 pages is still rejected before Document AI. A text PDF longer than 20 pages is indexed in full. The new test covers a 21-page text PDF and the existing test still rejects a 21-page blank scan.

**Empty user password is tried once.** The Bengal PDF is marked encrypted, and the empty password opens it. A PDF that still does not open is rejected as encrypted. `cryptography==51.0.1` is in `requirements.txt` because AES needs it.

**The source folder is gitignored.** The index in `data/` was already ignored. The PDFs are the local corpus, not source code. Leaving them unignored would put the books in a later commit.

**No commit and no push.** The session rule stands.
