# Phase 5 implementation — अनुवाद (anuvāda)

Date: 28 December 2026. Branch: `dev`. Nothing was committed, pushed, or deployed.

## What was implemented

अनुवाद is enabled alongside विद्यामित्र, परिस्थिति, and व्याख्या. Earlier uncommitted changes to the book snapshot and the walkthrough video were left as they were.

| Path | What it does |
| --- | --- |
| `app/services/translate.py` | Validates the input, reads a page through the shared `PageReader`, detects the source language when needed, splits the passage, calls `sarvam-translate:v1`, and joins the result. |
| `app/services/translate_routes.py` | `POST /api/flows/translate`, with JSON or multipart input and the existing access-secret check. |
| `app/services/language.py` | The 23 translation language codes. Maps Dictate's Odia code `or-IN` to `od-IN`. |
| `app/settings.py` | Pins `TRANSLATE_MODEL` to `sarvam-translate:v1`. |
| `app/main.py` | Shares one page reader between व्याख्या and अनुवाद and registers the translation route. |
| `app/static/index.html` | अनुवाद form, language selectors, side-by-side result, copy action, and editing of extracted text. Home and How it works now describe translation as available. |
| `tests/test_phase5.py` | Offline tests for text, pages, languages, validation, chunking, service errors, access control, and route wiring. |
| `tests/test_phase1.py`, `tests/test_phase4.py` | Expect all four regions to be enabled. |

## Flow

1. The page sends pasted text as JSON with `text`, `target_language_code`, and `source_language_code`. A chosen page is sent as multipart `file` with the same language fields.
2. The server requires exactly one input and a supported target language. Languages are validated before any Sarvam call, so an invalid request does not spend an OCR call.
3. A page must be a JPEG, PNG, TIFF, or one-page PDF of at most 20 MB. The shared `PageReader` reads it with Document AI. A selected source language is passed to Document AI as a hint; automatic detection leaves Document AI on its default.
4. The passage, pasted or extracted, must be at most 8,000 characters.
5. If the source is blank or `auto`, `client.text.identify_language` reads the first 1,000 characters once. If it cannot identify a supported language, the API returns 422 `source_language_required` and asks the user to choose one.
6. The passage is split into pieces of at most 1,800 characters. Each piece goes in order to `client.text.translate` with `model="sarvam-translate:v1"` and `mode="formal"`.
7. The translated pieces are joined with the original separators. The response returns the source passage and the translation. The page shows them side by side on desktop and stacked on screens up to 760 pixels wide.

## Supported languages

English, Assamese, Bengali, Bodo, Dogri, Gujarati, Hindi, Kannada, Kashmiri, Konkani, Maithili, Malayalam, Manipuri, Marathi, Nepali, Odia, Punjabi, Sanskrit, Santali, Sindhi, Tamil, Telugu, and Urdu.

Codes: `en-IN`, `as-IN`, `bn-IN`, `brx-IN`, `doi-IN`, `gu-IN`, `hi-IN`, `kn-IN`, `ks-IN`, `kok-IN`, `mai-IN`, `ml-IN`, `mni-IN`, `mr-IN`, `ne-IN`, `od-IN`, `pa-IN`, `sa-IN`, `sat-IN`, `sd-IN`, `ta-IN`, `te-IN`, `ur-IN`.

## Decisions and why

**Separate language identification.** The installed `sarvamai==0.1.52` SDK documents automatic `auto` detection only for `mayura:v1`. The architecture therefore calls for a separate identification request, and अनुवाद never sends `auto` to `sarvam-translate:v1`. Detecting once keeps all pieces of a passage in the same source language. The identification endpoint accepts at most 1,000 characters.

**Formal mode only.** `sarvam-translate:v1` supports only formal mode and does not support transliteration. `speaker_gender` is omitted, as the architecture specifies.

**1,800-character pieces.** The SDK documents a maximum of 2,000 characters per `sarvam-translate:v1` request. Pieces of 1,800 leave a margin. A paragraph break is preferred when it fills at least half of a piece; otherwise the piece ends at a sentence or line. An oversized sentence is split at words, and an oversized word is split as a last resort, avoiding a break before combining marks where possible. The overall limit of 8,000 characters matches व्याख्या and bounds the number of calls.

**Sequential calls and no partial result.** Sequential calls preserve order and reduce the chance of rate limiting. If one piece fails, the whole request fails rather than showing an incomplete translation. Rate limits return 503, timeouts 504, and other translation failures 502. SDK retries are disabled, as for generation.

**Module names.** `translate.py` and `translate_routes.py` follow the phase 4 naming of `explain.py` and `explain_routes.py`. The earlier design named the service `translate_flow.py`; the architecture now records the implemented names.

**No storage and no book index.** Translation has no follow-up action that needs a stored record, so the server does not keep translations. It does not call `sarvam-105b` or search the book index.

**Reuse extracted text in the browser.** When the user translates the same uploaded page into another target language without changing the source language, the page sends the text already read from that page. This avoids another Document AI call. **Edit extracted text** moves that text into the passage box for correction.

## Verification

- Full offline test suite: 115 passed.
- Live English to Hindi, with automatic source detection: 200, detected `en-IN`, returned Hindi.
- Live Hindi to English, with automatic source detection: 200, detected `hi-IN`, returned English.
- Live PNG of page 16 of Learning-how-to-learn, automatic source, to Hindi: 200. Document AI read the page and the translation was returned in 3 pieces.
- Live long pasted passage, over 1,800 characters: 200, translated in 2 pieces.
- Headless Chrome with mocked API responses: the translation view opened through hash navigation, displayed text safely, showed two columns on desktop and one on a 390-pixel mobile screen without horizontal overflow, and reused extracted page text. No JavaScript errors occurred.

## Limits

- Automatic language identification supports 11 languages. For the other translation languages, the user should select the source language. Mixed-language passages use the language detected from the beginning.
- Chunks are translated independently, so context does not carry across a chunk boundary.
- Gendered wording follows the translation service's default. The live Hindi output used feminine forms for the reader in some sentences.
- JPEG, TIFF, and PDF uploads were checked for translation with offline tests. The live translation upload was a PNG.
- The existing public deployment does not include this change until it is deployed again.

## Mobile photos and screenshots

Added 28 December 2026. The अनुवाद page has one upload area with **Choose image / PDF** and **Take photo**. The camera input uses `capture="environment"` to open the rear camera on supported phones. The user can also paste a screenshot anywhere in the अनुवाद view or drop one file onto the upload area. Pasting ordinary text still works, and pasting an image in another view does not attach it to अनुवाद. An attachment shows a thumbnail (or a PDF/TIFF label), its name, its size, and **Remove**. The pasted-passage box remains available.

The browser converts WebP, and HEIC when it can decode it, into PNG or JPEG before upload. It resizes images whose longest side exceeds 2,400 pixels or whose size exceeds 4 MB. A JPEG with a non-default EXIF orientation is redrawn so the uploaded pixels are upright. Screenshots are converted to PNG unless that PNG exceeds 4 MB, in which case JPEG is used. Photos are converted to JPEG. The browser accepts original images up to 50 MB; the uploaded file and PDFs remain limited to 20 MB.

Sarvam Document AI Parse accepts PDF, PNG, JPEG, and TIFF, among other document formats, but does not list WebP or HEIC ([Sarvam formats and limits](https://docs.sarvam.ai/doc-ai/api/document-intelligence/languages-formats-limits)). The project environment has no Pillow, so conversion happens in the browser and no server dependency was added. A direct API upload of WebP or HEIC returns 400 `unsupported_type` with instructions to convert it. TIFF and PDF files are uploaded unchanged.

Sarvam Vision (`sarvam-vision-v1`, through Document AI) extracts the text, and Sarvam Translate (`sarvam-translate:v1`) translates it. The response now includes `ocr_model`. **Edit extracted text** opens an editor in the source column; **Retranslate** sends the corrected text without repeating OCR.

Verification of this update:
- Full offline test suite: 122 passed.
- Headless Chrome on desktop (1280 pixels) and mobile (390 pixels), with mocked API responses: clipboard paste, WebP drop and conversion, removal, multiple-file rejection, normal text pasting, ignoring image paste on the home page, resizing a 3200×2000 photo to 2400×1500, correcting a JPEG with EXIF orientation 6, an undecodable HEIC error, PDF preview, and inline editing all worked. No JavaScript errors or horizontal overflow occurred.
- Live: a PNG screenshot of a library reading article, and the PNG produced by the browser from a WebP version of that screenshot, each returned 200. Sarvam Vision extracted the article and Sarvam Translate returned Hindi. A corrected text passage also translated successfully.

Limits: HEIC conversion depends on browser support; Chrome on desktop generally cannot decode HEIC. Very tall screenshots are reduced to 2,400 pixels on their longest side, which can make small text harder to read. Testing used browser emulation, not a physical phone camera.

No commit and no push.

## Translated audio

Added 28 December 2026. अनुवाद now completes the flow: pasted text, or a photo, screenshot, or one-page PDF read by Sarvam Vision (`sarvam-vision-v1`) → Sarvam Translate (`sarvam-translate:v1`) → Sarvam beta text to speech (`bulbul:v4-pro`). The audio uses the target language returned by the translation.

Audio route: `POST /api/flows/translate/speech` takes JSON `text` (the translated text), `language_code`, and an optional `speaker`. It returns JSON with `available`, base64 `audio`, `mime_type` (`audio/wav`), `language_code`, `model`, `speaker`, `chunks`, and `duration_seconds`. For a translation language without audio support, it returns `available: false` and a `message`. `GET /api/flows/translate/speech/voices` lists the available voices by language. Both routes require the access secret when one is configured.

The page starts audio generation automatically after translation and after **Retranslate**. The text appears immediately, and the audio area shows **Generating audio…**. The result is an HTML5 audio player and a **Download audio** link. Each language has a default voice, and the user can choose another voice to regenerate the audio. If generation fails, **Retry audio** repeats only the audio request. Clearing the result or starting another translation aborts the browser's pending audio request and discards stale responses. The audio is labeled as an AI-generated voice.

Audio languages are Hindi (`hi-IN`), English (`en-IN`), Bengali (`bn-IN`), Tamil (`ta-IN`), Telugu (`te-IN`), Gujarati (`gu-IN`), Kannada (`kn-IN`), Malayalam (`ml-IN`), Marathi (`mr-IN`), Punjabi (`pa-IN`), and Odia (`od-IN`). Defaults are `shruti_hi_edtech`, `payal_en_edtech`, `roopa_bn_conversational`, `gokul_ta_narration`, `kavitha_te_narration`, `pooja_gu_conversational`, `suchitra_kn_narration`, `payal_en_edtech` (Malayalam), `mrunal_mr_narration`, `harpreet_pa_narration`, and `payal_en_edtech` (Odia). For the other 12 translation languages, the text remains available and the audio area explains that audio is not available yet.

Decisions:
- **Direct REST calls.** The project pins `sarvamai==0.1.52`, which does not list `bulbul:v4-pro`. The beta documentation requires the alpha SDK `0.1.54a1`. Calling the documented HTTP endpoint avoids changing dependencies.
- **WAV output.** WAV is the REST default and can be joined losslessly with the Python standard library. The REST API is used rather than HTTP streaming, which Sarvam enables separately.
- **500-character pieces.** This is the model's limit per request. The existing translation splitter prefers paragraph, line, and sentence boundaries. Pieces are sent sequentially with the same voice. The audio endpoint accepts up to 32,000 characters because a translation can be longer than its 8,000-character source.
- **Explicit voices.** If no speaker is sent, Pro uses an English voice for every language. The app always sends a speaker.
- **No added emotion tags.** The audio reads the translation as returned.
- **Limited retry.** A 429 or 503 is retried once when the requested delay is at most five seconds. Other failures are shown to the user with a retry button. There is no fallback to another TTS model.

Limitations: Bulbul v4 Pro is a limited-access beta model. Long translations take longer because each piece is generated in sequence, and WAV files are larger than compressed audio. If the browser aborts a request, the server may still finish the Sarvam calls already started.

Verification of translated audio:
- Full offline test suite: 188 passed, including the speech tests in `tests/test_tts.py`.
- Live English to Hindi, Hindi to English, and a PNG screenshot through Sarvam Vision to Hindi all returned valid WAV audio. A two-piece Hindi passage was joined into one WAV file.
- Headless Chrome at 1280 and 390 pixels, with mocked API responses: loading state, playback, download, voice selection, retranslation, retry, unsupported language, image upload, and clearing during generation worked without JavaScript errors or horizontal overflow.

In one live test, a long passage consisting of the same sentence repeated many times produced unusually long audio. The beta model can occasionally produce unexpected speech.
