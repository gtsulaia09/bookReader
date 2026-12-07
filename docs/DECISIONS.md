# Design decisions and evidence

Research and measurements behind BookReader's choices, recorded in December 2026 on a MacBook Pro M1 Pro with 16 GB. The numbers are from runs in this repository unless a source is linked. Where the evidence is thin, this document says so.

## Constraints that shaped everything

- **16 GB unified memory.** A 12B model at 4-bit is about 8 GB; macOS plus the app need about 4 GB. So only one large model can be resident at a time. The job queue (`jobs.py`) runs heavy work strictly one job at a time. Before switching resource it unloads the LLM (Ollama `keep_alive: 0`) or drops the TTS model.
- **Zero mandatory cost.** No cloud translation, TTS or hosting. YouTube's API is free within its quota.
- **Crash-safe long runs.** A novel is hours of work. Translation is saved per paragraph and narration is cached per paragraph, so a crash or a cancel loses at most the unit in flight. On start-up, jobs that were running are queued again.

## Translation

### Engine: Ollama

Ollama is free, MIT-licensed, has a native Metal backend on Apple Silicon and a simple HTTP API, and loads and unloads models on demand. It is started with `OLLAMA_FLASH_ATTENTION=1`, `OLLAMA_KV_CACHE_TYPE=q8_0` and `OLLAMA_MAX_LOADED_MODELS=1` to keep the KV cache small. Other back ends can be added behind `translate/llm.py`.

### Model: `gemma4:12b` (Q4_K_M, 7.7 GB)

Candidates that fit in 16 GB:

- **Gemma 4 12B (instruction-tuned):** strong multilingual model, good at following long literary prompts (glossary, style profile, story so far, numbered segments).
- **TranslateGemma 12B:** a Gemma 3 fine-tune for translation. Public benchmark comparisons rank it slightly above Yandex's 8B model on English→Russian news text. Its prompt format is rigid, and its model card states a 2K-token input context, which leaves no room for the book context this app relies on.
  - **Tested:** with Ollama 0.40.21 the model fails to load (`key not found in model: gemma3.attention.layer_norm_rms_epsilon`), so it cannot be used today. It remains selectable in Settings for when Ollama fixes the loader.
- **Qwen and Mistral 7–14B:** weaker Russian literary style in spot checks, and no advantage on memory.

The choice of Gemma 4 rests on prompt-following and context length, plus a small number of hand-checked chapters. **There is no large blind evaluation behind it.** The excerpt test exists so you can judge quality on your own book before committing.

### Method

- **Book analysis first.** Genre, setting, narration, register and character notes. The glossary covers names and recurring terms: candidates are taken from capitalised tokens and translated once with gender and declension notes. Locked entries are never changed by the model.
- **Chunking** (`translate/chunking.py`): whole paragraphs, about 320 words per chunk.
  - Never split inside a sentence. A paragraph is split only when it alone is far too long, then only at sentence boundaries, and it is rejoined afterwards.
  - Dialogue exchanges and headings stay with what follows, up to 1.6× the chunk size.
- **Context sent with every chunk:**
  - style profile
  - glossary entries that occur in the chunk
  - "story so far" (summaries of previous chapters)
  - the previous paragraphs with their Russian translations, to keep the voice
  - the next paragraph (not to be translated)
- **Numbered segment markers** (`<<n>>`) make the mapping back to paragraphs exact. Malformed or incomplete output is retried, then the chunk is split, down to single paragraphs.
- **Editor pass (refine): off by default.** On a 250-word test excerpt it doubled the time (31 s → 62 s). It changed little, and one change made things worse: it turned the correct «отвёл судно от скал» into the wrong «отдал судно от скал». One excerpt is too little to condemn it, so it remains a setting.
- **Dictionary proofreading: on.**
  - In 391 words of gemma4:12b output, a dictionary lookup (pymorphy3 + OpenCorpora) found 4 non-words, all of them real errors, and no false positives: «кряхтял», «окрыпляла», «спасная лодкака».
  - Paragraphs with such words get one short, targeted "fix only these words" request (about 5 s). The fix is kept only if it removes non-words, keeps the length within ±10 % and introduces no new problems.
  - In testing it produced «окрыляла» and «Спасательная лодка».

### Automatic checks and their limits

`translate/validate.py` flags:

- missing, untranslated or leftover English text
- foreign scripts
- length out of proportion
- model commentary
- changed numbers, truncation, repetition, duplicates
- glossary names not used (stem-matched, because Russian declines names)
- unknown words

**These detect mechanical failure, not mistranslation.** "Отдал судно от скал" passes every check. The UI says this explicitly and routes flagged paragraphs to review.

## Speech

### Candidates

| Engine | Licence | Russian quality / notes | Verdict |
|---|---|---|---|
| **Silero TTS v5** (`v5_6_ru`) | CC BY-NC 4.0 | Built-in stress and homograph handling, 48 kHz, very fast on CPU | **Default** |
| Piper (VITS) | GPL-3.0 code, per-voice cards | 22 kHz, robotic prosody, weaker stress | Optional (`uv sync --extra piper`) |
| XTTS-v2, F5-TTS Russian | non-commercial / CPML | Voice cloning, slow on M1, heavy | Not included |
| Qwen3-TTS | Apache-2.0 | Far too slow without CUDA for whole books | Not included |
| Chatterbox | — | No longer maintained | Not included |
| ESpeech | unclear | Licence could not be verified | Not included |

### Measurement: synthesis → Whisper → word error rate

`scripts/eval_tts.py` synthesises the same normalised Russian text with every voice and transcribes it with faster-whisper `small`. Lower WER means clearer speech. Whisper's own errors, especially on invented names, are included in every score, so compare voices with each other, not with zero.

Results on 381 words, the translated test book:

| Voice | Audio | Real-time factor (CPU) | WER |
|---|---|---|---|
| silero baya | 169 s | 0.031 | **0.129** |
| silero kseniya | 163 s | 0.033 | **0.131** |
| silero aidar | 170 s | 0.034 | **0.134** |
| silero xenia | 146 s | 0.035 | 0.139 |
| silero eugene | 126 s | 0.049 | 0.178 |
| piper irina | 183 s | 0.029 | 0.220 |
| piper denis | 148 s | 0.031 | 0.247 |
| piper dmitri | 129 s | 0.035 | 0.283 |

What this shows:

- Silero is clearly more intelligible than Piper.
- `eugene` speaks fastest and scores worst among the Silero voices.
- The default voice is therefore **aidar**, the clearest male voice.
- Listen to `samples/tts/*.mp3` before choosing; naturalness is not captured by WER.

### Text normalisation (`tts/normalize.py`)

The normaliser changes only how the text is read, never the stored translation:

- numbers, decimals and ordinals become words with case agreement ("в 1887 году" → "в тысяча восемьсот восемьдесят седьмом году")
- dates, centuries and Roman numerals; common abbreviations; symbols
- stray Latin words are transliterated
- pronunciation-dictionary rules apply first, and may carry `+` stress marks that Silero honours

The model's prompt also asks for numbers in prose to be written as words, which avoids agreement errors such as «сорок два мили».

## Audio

- **FFmpeg, two-pass EBU R128 `loudnorm`** to −18 LUFS integrated, true peak −1.5 dBTP, then `alimiter`.
  - Measured on the test book: −18.8 LUFS, true peak −1.8 dBFS.
  - A tone at 0.95 amplitude and one at 0.05 both land within 1.5 LU of the target (tests).
- MP3 (LAME, 128k) or M4A (AAC). The M4B concatenates the chapters with a chapter-marker metadata track and the cover.
- **Video:** a 1280×720 title card (cover, title, author, "NN / total", chapter title) rendered with Pillow. Encoded as 1 fps H.264 `stillimage` plus AAC: about 2 s per chapter, and small files.
- The installed ffmpeg 7.1.1 is an x86_64 build running under Rosetta. It works, but an arm64 `brew install ffmpeg` is faster.

## Website import

- **Fetching:** plain HTTP (httpx) first. A headless browser (Playwright Chromium) is used only when a page looks JavaScript-rendered, which keeps it fast and polite.
- **Discovery order:** adapter-specific (Gutenberg: download the official EPUB) → JSON-LD `hasPart` → on-page contents → single-page book → contents page from a chapter → next/previous chain → single chapter.
- **Contents detection** scores groups of links that share a container. Signals:
  - chapter-like text
  - shared URL shape at two granularities (exact pattern, and same folder plus file type)
  - an ordered-list or `toc` container hint
  - penalties for site chrome and navigation
- Nested sidebars (mdBook) are merged in document order. Download links (PDF, EPUB, images) are never chapters.
- **Main text:** the best of trafilatura, readability-lxml and a density heuristic. Navigation lines are stripped, and so is text repeated at the edges of most chapters ("Buy this book at…").
- **Validation before import:** empty, short, duplicate, navigation text, boundary and order issues, plus a completeness score. Imports with blocking issues need explicit acceptance.
- Site results are listed in the README. Wikimedia sites require a contact in the User-Agent; the user can add one in Settings. It is never added automatically, because it is personal data.

## YouTube

- The official Data API v3, OAuth installed-app flow on `127.0.0.1`, scope `youtube`. Tokens live in the macOS Keychain (`keyring`).
- `privacyStatus` is the constant `"private"`. A test asserts that no other privacy literal exists in the client module. After every upload the video is re-read; a mismatch raises `PrivacyViolation`, after trying to set it private.
- Resumable upload in 8 MB chunks with exponential back-off. The video id is saved immediately. A description marker allows de-duplication if the app crashes between the upload finishing and the id being saved.
- **Quota:** `videos.insert` costs 1,600 of 10,000 daily units. BookReader tracks usage per Pacific day; jobs wait as *Deferred* and resume after the reset.

## Storage and app shell

- **SQLite (WAL)** holds books, chapters, paragraphs (source, translation, flags, history), glossary, pronunciations, jobs, bookmarks, progress, settings, the web cache and import previews. Media files live in a per-book folder.
- **FastAPI on 127.0.0.1**, plus a plain ES-module UI with no build step, shown in a pywebview window.
- **Why not Electron or Tauri:** one language, no toolchain, fast iteration. The UI works in any browser too.

## Licences

| Component | Licence | Consequence |
|---|---|---|
| Gemma 4 weights | Gemma Terms of Use | Free use; follow Google's prohibited-use policy |
| Silero TTS models | **CC BY-NC 4.0** | **Audiobooks made with Silero are for non-commercial, personal use** |
| Piper | GPL-3.0 (code); voices per card | Optional extra |
| PyMuPDF | AGPL-3.0 | Fine for personal local use; distributing a modified app requires AGPL compliance |
| Ollama | MIT | — |
| FFmpeg | LGPL/GPL (build-dependent) | Called as an external program |
| pymorphy3 + OpenCorpora dictionaries | MIT / CC BY-SA | Dictionary used read-only |
| trafilatura, readability-lxml, Playwright, FastAPI, httpx, ebooklib, python-docx, BeautifulSoup, Pillow, num2words, keyring, Google API client | Apache-2.0 / MIT / BSD / AGPL-3.0 (ebooklib) | — |

BookReader is intended for personal use with books you have the right to convert.
