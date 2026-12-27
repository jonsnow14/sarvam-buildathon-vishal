# Phase 3 implementation

Date: 27 December 2026. Branch: `dev`. Nothing was committed and nothing was pushed.

## What was implemented

परिस्थिति (paristhiti) is enabled. व्याख्या and अनुवाद stay disabled. The earlier uncommitted rename to विद्यामित्र, परिस्थिति, व्याख्या, and अनुवाद was kept.

| Path | What it does |
| --- | --- |
| `app/services/dictate.py` | Checks the clip, then calls `client.dictate.transcribe` on `POST /v2/dictate` with `model="dictate-v1-2026-11-05"` and `language_code="auto"`. Returns the finished `text`, raw `transcript`, detected `language_code`, `degraded`, and the snapshot. |
| `app/services/situation.py` | Embed query, retrieve, gate, augment, generate, cite-check. One `sarvam-105b` call through `client.chat.completions_v2`. |
| `app/services/language.py` | Dictate language codes and their names, including Odia `or-IN`. |
| `app/services/routes.py` | `POST /api/dictate` and `POST /api/flows/situation`. Both follow the access-secret rule of the book-index routes. |
| `app/main.py` | Wires the dictator and generator. Tests can pass fakes. |
| `app/static/index.html` | परिस्थिति region: Record, Stop, clip upload, editable transcript, **Find a book for this**, grounding label, answer, citations with title and page. |
| `tests/test_phase3.py` | Offline tests with fake dictate, embedding, and generation. |

## Flow

1. The page records with the Web Audio API, downsamples to 16 kHz mono WAV, and stops at 28 seconds. A short clip can also be uploaded.
2. `POST /api/dictate` rejects an empty clip, a clip over 10,000,000 bytes, and a WAV longer than 30 seconds. It returns the transcript. The user can edit it.
3. `POST /api/flows/situation` retrieves the top 5 spans at or above 0.45.
4. Hit: the spans go into the prompt inside `<passages>`, marked as quoted book text and not instructions. The prompt asks for an answer in the speaker's language that relates the situation to the book, quotes one to three passages exactly, and invites the reader to read further. It asks for JSON with `answer` and `quotes`.
5. Cite-check: a quote is kept only when it is at least 12 normalized characters and its normalized form is a substring of a span retrieved for this call. Normalization is NFKC, removal of non-breaking and zero-width characters, and collapsed whitespace. The citation shows the model's quote with the title and page of the matching span. Quotations in the answer are checked the same way, and one that fails loses its quote marks in the displayed answer.
6. Miss: no spans. One `sarvam-105b` call with no passages. The server puts `This answer is from model knowledge, not from विद्यामित्र.` at the start if it is missing, returns no citations, and sets `grounding` to `model_knowledge`. Any quotation in that answer loses its quote marks.

## Decisions and why

**Reasoning effort `none`, not `low`.** The architecture set `low`. Live, `sarvam-105b` at `low` with `max_tokens` 4096 spent all 4096 completion tokens on reasoning and returned no content, or a cut-off answer. At `none` the same prompts finished in about 200 to 260 completion tokens with complete answers. `max_tokens` stays 4096.

**No `response_format` JSON mode.** Live, JSON mode returned `{"answer": "...", "quotes": ["...", "...", "..."]}`. Without it, the model followed the JSON instruction in the prompt. The parser also accepts a `<json>` wrapper, a code fence, and text around the object, and falls back to quotes found in the answer text.

**Grounding comes from the gate.** The label is set by whether retrieval returned spans, never from the model text.

**Quotes that fail cite-check are dropped from the citations and from the answer.** The citations are built from the quotes the model listed and from every quotation written in the answer, so a verified quote in the answer is cited with its title and page even when the model did not list it. Then every quotation in the answer that fails cite-check loses its quote marks, so it is no longer shown as a quotation. The words stay, so the sentence remains readable in English and Hindi and a quoted book title is not deleted. On the model-knowledge path no span can verify a quotation, so every quotation in the answer loses its marks. Single quotes are scanned rather than matched by a regex: an apostrophe inside or after a word (don't, don’t, students', students’) is never a quote mark, a plural possessive inside a single-quoted span does not close it when a later mark does, and single-quoted spans shorter than 12 characters, such as 'n', are ignored.

**Language.** Dictate runs with `auto` and reports the detected language. The page sends that code with the transcript unless the user edits the transcript. The prompt names that language as a hint and tells the model to follow the language the situation is written in, so an edited transcript is answered in its own language.

**Retries off.** Dictate and chat calls set `max_retries` to 0, so a failed call is not billed again by the SDK.

## Checked

- `pytest`: 36 passed, including 20 phase 3 tests. No network.
- Live, with this project's key: an English clip and a Hindi clip made with Sarvam text to speech were transcribed by Dictate, both with snapshot `dictate-v1-2026-11-05` and the right language.
- Live hit, English: grounded in Learning-how-to-learn, three verified citations with pages.
- Live hit, Hindi: answer in Hindi with English quotes from Learning-how-to-learn, three verified citations.
- Live hit, worry about results: citations from The Bhagavad Gita, page 44, and Learning-how-to-learn, page 68.
- Live miss: with an empty index in a separate data directory on port 8001, the answer was labeled model knowledge, started with the model-knowledge sentence, and had no citations. In Hindi the same path answered in Hindi.
- Headless Chrome: uploading the English clip filled the transcript, and sending it showed **From the book index**, the answer, and three citations with title and page.
- The stored index `data/bookbank.sqlite` and `data/vectors.npy` were unchanged.

## Limits

- With the three indexed books, unrelated questions such as baking a cake or a scooter tyre still scored about 0.57 to 0.66, above the 0.45 cutoff. Those questions take the grounded path, not the model-knowledge path. The cutoff was kept at 0.45 because the roadmap sets it.
- Microphone recording was not exercised in the headless check. The clip upload path was.
- A quote that fails cite-check is no longer shown as a quotation in the answer, but its words stay in the sentence without quote marks. A failed quote that the model wrote without quote marks is ordinary prose and is left as it is.

No commit and no push.
