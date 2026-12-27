# Phase 4 implementation

Date: 27 December 2026. Branch: `dev`. Nothing was committed and nothing was pushed.

## What was implemented

व्याख्या (vyākhyā) is enabled. अनुवाद stays disabled. The earlier uncommitted `docs/phase-3.md` and `progress/` were left as they were.

| Path | What it does |
| --- | --- |
| `app/services/image_text.py` | Checks one page file by its bytes: JPEG, PNG, TIFF, or PDF. Rejects a multi-page PDF or TIFF before any call. `PageReader` runs Document AI Parse with `sarvam-vision-v1`, JSON blocks, printed text, and `auto_orient`, waits with the phase 2 poller, and joins blocks in reading order without page furniture. |
| `app/services/explain.py` | One `sarvam-105b` call that explains the supplied passage and is told not to add a real-life example. Removes an example the model still writes. Stores the record in `ExplanationStore`. |
| `app/services/example.py` | Loads a stored explanation by id and makes the second `sarvam-105b` call for a real-life example. Unknown id: 404. |
| `app/services/explain_routes.py` | `POST /api/flows/explain` (JSON `text`, or multipart `file`) and `POST /api/flows/explain/{id}/example`. Both follow the access-secret rule of the other `/api` routes. |
| `app/main.py` | Builds one `SarvamGenerator` shared by परिस्थिति and व्याख्या, the explanation store, and the page reader. Tests can pass a fake generator and a fake page reader. |
| `app/static/index.html` | व्याख्या region: passage box, one-page upload, **व्याख्या** button, text read from the page, explanation, **Create a real-life example** (hidden until an explanation returns), and the example. |
| `tests/test_phase4.py` | Offline tests with fake generation and a fake page reader. |
| `tests/test_phase1.py` | The page now has one disabled region, अनुवाद, instead of two. |

## Flow

1. The page sends pasted text as JSON. A chosen page file is sent as multipart. Choosing a file clears the text box, and typing clears the file, so only one input is sent. The server rejects both together, and rejects neither.
2. A page file is checked before Document AI: empty, over 20 MB, not JPEG, PNG, TIFF, or PDF, or more than one page. The type comes from the file's bytes, not its name.
3. Document AI reads the page. The text read from it is the passage, and the page shows it under **Text read from the page**.
4. One `sarvam-105b` call explains the passage. The passage is fenced in `<passage>` and marked as quoted book text, not instructions. The prompt asks for the main idea and difficult words or references, in the language of the passage, under 220 words, and forbids real-life examples, everyday illustrations, and phrases such as "for example", "imagine", and "उदाहरण के लिए".
5. The explanation is cleaned of any example, stored under a new id, and returned with `explanation_id`, `passage`, `explanation`, `source` (`pasted` or `image`), `language`, `model`, and `example_removed`. There is no example field.
6. **Create a real-life example** appears only after an explanation returns. It posts the id. The server loads the stored passage and explanation and makes a second `sarvam-105b` call, which returns one everyday example in the language of the explanation. A new explanation hides the old example and the button until the new explanation returns.

## Decisions and why

**Reasoning effort `none`.** Phase 3 found that `sarvam-105b` at `low` spent the whole 4096-token budget on reasoning and returned empty or cut-off answers. व्याख्या and the example use the same `SarvamGenerator`, so they use `none`, `max_tokens` 4096, and `max_retries` 0.

**One route for text and for a page.** The architecture names one route, `POST /api/flows/explain`. It reads JSON for pasted text and multipart for a page, chosen by the content type. The route is `async` only to read the request body; the Document AI and model calls run in the thread pool, so they do not block other requests.

**The example is a separate request.** The explain request has no example field, and the explain response has none either. The example can only be made from a stored id, so it cannot appear before an explanation exists. The page also hides the button until then.

**Examples are removed after generation as well as forbidden in the prompt.** The done check says the explanation has no example. The prompt is the first guard. As a second guard, a line that is an example heading ("Example:", "**Real-life example**", "उदाहरण:") and the lines under it up to a blank line are dropped, and a sentence that introduces an example ("for example", "imagine", "suppose", "उदाहरण के लिए", "मान लीजिए", and similar) is dropped. `example_removed` reports whether anything was removed. In the live checks nothing had to be removed.

**Language follows the passage.** The explanation is written in the language the passage is written in. The example follows the language of the explanation. An optional `language` code is passed as a hint and to Document AI when given; the page does not send one.

**One-page PDFs go to Document AI.** The architecture describes the image path as Document AI Parse for a page image or a one-page PDF, so a one-page PDF is read by Document AI even when it has a text layer. This keeps one reading path for pages, which अनुवाद will reuse.

**Memory store, cap 50.** As the architecture says, explanation records live in memory only. After a restart, or after 50 newer explanations, an old id returns 404 and the page asks the user to explain again.

**No book index.** व्याख्या never calls retrieval or embeddings. The phase 4 tests use an embedder that fails the test if it is called.

## Checked

- `pytest`: 50 passed, including 14 phase 4 tests. No network.
- Live, with this project's key, on a separate server on port 8002:
  - Pasted English passage (focused and diffuse modes, from Learning-how-to-learn): explanation with no example, `example_removed` false. The example came only after the example request.
  - Pasted Sanskrit verse (कर्मण्येवाधिकारस्ते): explanation in Sanskrit, no example. The example came only after the request, also in Sanskrit.
  - Page photo, English: page 16 of Learning-how-to-learn rendered to PNG. Document AI read the page, dropped the page number, and the explanation covered the page with no example. The example came only after the request.
  - Page photo, Hindi: a rendered Hindi paragraph. Document AI read it correctly, and the explanation was in Hindi with no example. The example came only after the request, in Hindi.
  - One-page PDF and JPEG of the same page: both read and explained, no example.
  - Two-page PDF: 400 `too_many_pages`, before Document AI. Unknown explanation id: 404.
- Headless Chrome on port 8002: at the start the example button was hidden and अनुवाद was disabled. After a pasted passage, the explanation showed and the button appeared, with no example. After the button, the example showed. The same held for the Hindi page photo, which also showed the text read from the page.
- The stored index `data/bookbank.sqlite` and `data/vectors.npy` were unchanged.

## Limits

- A Sanskrit passage is explained in Sanskrit, because the prompt follows the language of the passage. A reader who wants Hindi can paste a Hindi passage.
- The example filter is a text rule. An example written without a heading or an introducing phrase is not detected. An explanation sentence that uses "for example" to explain a word in the passage is dropped along with real examples.
- Explanation records are lost when the process restarts.
- TIFF uploads were checked offline only. Live page checks used PNG, JPEG, and a one-page PDF.
- The phase 3 limits still apply: unrelated questions can score above the 0.45 cutoff.

No commit and no push.
