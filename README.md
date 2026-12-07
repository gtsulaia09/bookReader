<div align="center">

# 📚 BookReader

**AI book reader and audiobook studio: turn English books into Russian audiobooks, entirely on your Mac.**

![Python](https://img.shields.io/badge/Python-3.12+-3776ab?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-local%20API-009688?logo=fastapi&logoColor=white)
![Ollama](https://img.shields.io/badge/Ollama-local%20LLM-000000?logo=ollama&logoColor=white)
![FFmpeg](https://img.shields.io/badge/FFmpeg-MP3%20%C2%B7%20M4B%20%C2%B7%20MP4-007808?logo=ffmpeg&logoColor=white)
![macOS](https://img.shields.io/badge/macOS-Apple%20Silicon-000000?logo=apple&logoColor=white)
![Private](https://img.shields.io/badge/no%20paid%20APIs-100%25%20local-22c55e)

[What it does](#what-it-does) · [Install](#install) · [Run](#run) · [First book](#a-first-book-in-five-minutes) · [Website import](#website-import) · [YouTube](#youtube-setup-one-time-free)

</div>

```text
import → read → translate (local LLM) → review → narrate (local TTS) → MP3 / M4A / M4B → MP4 → private YouTube upload
```

Everything runs on your Mac. There are no paid APIs, subscriptions or trials. Book text never leaves the machine; only the videos you choose to upload go to YouTube, and only as **private** videos.

Built and tested on a MacBook Pro M1 Pro with 16 GB of memory.

---

## What it does

| Area | What you get |
|---|---|
| **Library** | Book cards with cover, progress and status; a book page showing every pipeline stage. You can continue from any stage, per chapter or for the whole book. |
| **Import** | EPUB (spine + table of contents; DRM-protected files are refused), PDF (reading order, running headers/footers removed, two columns, optional OCR), TXT, DOCX, Markdown, and **websites** (see below). |
| **Reader** | English, Russian, or side by side; chapter list; search; bookmarks; font size; dark theme; reading progress. |
| **Translation Studio** | Book analysis (genre, voice, characters); an editable glossary with locked names; chapter summaries carried forward as context; paragraph-level review and editing with history; retranslation of single paragraphs; automatic checks; an excerpt test before committing a whole book. |
| **Audiobook Studio** | Voice choice with previews, speed, pauses, volume, and a pronunciation dictionary (with `+` stress marks). Per-chapter regeneration; one voice per book; loudness-normalised MP3/M4A. The audiobook card shows whether the single **M4B** (chapter markers, cover) is ready, incomplete or out of date, builds it automatically once the last chapter is narrated, and offers it as a download, or every chapter as a ZIP. One player plays the book chapter after chapter, remembers where you stopped and works with the Mac's media keys. |
| **Deleting** | **Delete…** on a book, the **⋯** on a chapter and **Settings → Storage on this Mac** show what is stored and how big it is. Remove any part (M4B, chapter audio, videos, narration cache, translation, history, glossary, reading data), a chapter, a whole book, its private YouTube uploads, caches, website sign-ins, downloaded voices, job history, import drafts or Ollama models. Every removal is confirmed; running jobs for the book are stopped first; nothing outside BookReader's own folders is ever deleted. |
| **YouTube** | OAuth desktop sign-in (tokens in the macOS Keychain); resumable uploads; title-card MP4 per chapter; a private playlist in chapter order; quota tracking with automatic resume after the daily reset. |
| **Jobs** | One persistent background queue with progress, pause, resume, cancel and retry. It survives crashes and restarts, and at most one large model is in memory at a time. |

The original English text is never modified, and is only discarded when you delete its chapter or book. Translations, edits and earlier versions are kept in the local SQLite library until you choose to delete them.

---

## Install

Requirements: macOS on Apple Silicon, [Homebrew](https://brew.sh), about 15 GB of free disk (models included).

```bash
./scripts/setup.sh
```

The script installs `uv`, `ffmpeg`, `tesseract` and `ollama` via Homebrew, then:

- creates the Python environment (`uv sync`)
- installs the headless Chromium used for JavaScript-heavy websites (`uv run playwright install chromium`)
- pulls the translation model (`ollama pull gemma4:12b`, 7.7 GB)

The Silero voice model (about 140 MB) downloads on first narration.

Manual equivalent:

```bash
brew install uv ffmpeg tesseract tesseract-lang ollama
uv sync
uv run playwright install chromium
ollama pull gemma4:12b
```

## Run

```bash
bin/bookreader
```

This starts the local server on `127.0.0.1`, starts Ollama if it isn't running (with memory-saving flags), and opens the app window. Options:

- `--browser`: open in your default browser instead of a window
- `--headless`: server only
- `--port 8765`
- `--data <folder>`: library location (default `~/Library/Application Support/BookReader`)

## A first book in five minutes

1. **Library → Import → Local file**, choose an EPUB, and confirm you have the right to convert it.
2. On the book page, run **Analyse** (genre, characters, glossary). Then check the glossary in **Translation Studio → Glossary** and lock the names you care about.
3. **Translation Studio → Excerpt test**: translate a page you know well and judge the quality before committing hours of work.
4. **Process book** queues translation, narration and video for every selected chapter. You can close the window; the queue resumes when you reopen the app.
5. Review flagged paragraphs in **Translation Studio**. Editing a paragraph marks only that chapter's audio as out of date.
6. Pick a voice in **Audiobook Studio** (listen to the previews), then regenerate the audio where needed.
7. Optional: **YouTube Uploads** (setup below).

Rough speeds on an M1 Pro with 16 GB:

- Translation: about 250 words per 30 s, so roughly 2–3 hours for an 80,000-word novel.
- Narration: 20–50× faster than real time.
- MP4 rendering: a few seconds per chapter.

---

## Website import

**Library → Import → From website**: paste the URL of a book's contents page, a chapter page or a single-page book. BookReader works out the structure:

- a JSON-LD chapter list
- an on-page contents list, including nested documentation-style sidebars
- a whole book on one page, split by its headings
- a contents page reached from a chapter
- next/previous chains, including in-chapter pagination
- JavaScript-rendered pages (headless Chromium) and infinite scroll

Before anything is imported you get a **preview**:

- select, deselect, rename and reorder chapters; add URLs; edit text
- re-extract a chapter, and see a completeness score
- warnings for empty, short, duplicated or out-of-order chapters, navigation text, and broken boundaries

Imports with serious problems are blocked until you fix them or explicitly accept the warnings. Title pages, imprints, colophons, licences and similar sections are deselected automatically.

### Limits

- Only same-site, book-related links are followed, up to *Settings → Maximum pages per book*.
- Requests are rate-limited and cached, and `robots.txt` is respected.
- Private and loopback network addresses are always refused (SSRF protection).
- **Sign-in:** a site that needs an account can be opened in a visible, controlled browser where *you* sign in. BookReader keeps only the browser session, never your password.
- BookReader **never bypasses** CAPTCHAs, paywalls, DRM or anti-bot protection. Sites that refuse automated access are reported with an explanation.

### Tested real sites (December 2026)

| Site / architecture | Result |
|---|---|
| Standard Ebooks: contents page | ✅ 10 chapters; title page, imprint, colophon and licence deselected |
| Standard Ebooks: whole book on one page | ✅ split into 10 titled chapters |
| Project Gutenberg: book page or HTML file | ✅ via the official EPUB (Gutenberg adapter) |
| *The Rust Programming Language* (mdBook, nested sidebar) | ✅ 111 sections in order; very short section pages flagged for review |
| *Eloquent JavaScript* (plain-title contents list) | ✅ 22/22 chapters; PDF/EPUB download links ignored |
| *Crafting Interpreters* (contents page with parts) | ✅ 32 chapters |
| *Think Python 2e* (static HTML contents) | ✅ 22 chapters; repeated "Buy this book" line removed |
| Wikisource | ⚠️ HTTP 403 unless a contact is set in *Settings → Website import* (Wikimedia's User-Agent policy). With a contact: not yet tested. |
| Archive of Our Own, online-literature.com | ⛔ HTTP 403 (automated access refused); reported, not bypassed |

Offline tests also cover static contents pages, next/prev chains, pagination, JSON-LD, single-page books, nested sidebars, a JavaScript SPA and infinite scroll (`tests/fixtures/sites.py`).

**This is not universal.** Unusual layouts can still produce wrong boundaries or missing text, which is why the preview exists. Please check it.

---

## YouTube setup (one time, free)

BookReader uses the official YouTube Data API v3 with **your own** Google Cloud project. It never asks for your Google password.

1. Open the [Google Cloud Console](https://console.cloud.google.com/) and create a project, e.g. "BookReader".
2. **APIs & Services → Library**: enable **YouTube Data API v3**.
3. **APIs & Services → OAuth consent screen**:
   - User type **External**; fill in the app name and your email.
   - Add the scope `.../auth/youtube`.
   - Under **Test users**, add your own Google account.
4. **APIs & Services → Credentials → Create credentials → OAuth client ID**, application type **Desktop app**. Download the JSON file.
5. In BookReader, open **YouTube Uploads**: upload that JSON, then click **Connect**. Your browser opens Google's own sign-in page; approve access.

Things to know:

- **Privacy is fixed to private.**
  - Every upload is sent with `privacyStatus: "private"`; no code path sends another value.
  - After each upload, the video is read back from the API. If YouTube reports anything else, BookReader tries to make it private and shows a loud error.
  - The book's playlist is private too.
- **Quota:** each upload costs 1,600 of the default 10,000 daily units, so about **6 chapters a day**. When the quota runs out, upload jobs wait and continue automatically after midnight Pacific time.
- **Long videos:** chapters over 15 minutes need a phone-verified account ([youtube.com/verify](https://www.youtube.com/verify)). Otherwise YouTube rejects them; **Sync status** shows this.
- **7-day sign-in:** while your consent screen is in *Testing* mode, Google expires the sign-in after 7 days. Click **Connect** again, or publish the consent screen (your own app; no verification is needed for personal use with your own account).
- Tokens are stored in the macOS Keychain under "BookReader YouTube". **Disconnect** revokes and deletes them.

---

## Settings that matter on 16 GB

- **Translation model:** `gemma4:12b` (default). Smaller models are faster and worse; larger ones won't fit next to macOS.
- **Memory limit:** a model that would exceed it is refused with an explanation instead of swapping the machine to death.
- **Chunk size** (default 320 words): bigger chunks give more context but slower recovery from errors.
- **Editor pass:** off by default; see [docs/DECISIONS.md](docs/DECISIONS.md#translation).
- **Voice:** Silero `aidar` (male) is the default. `kseniya` and `xenia` (female) measured clearest; see [samples/tts](samples/tts) and the evaluation.

## Quality checks — and their limits

After translation, every paragraph is checked for:

- missing, untranslated or leftover English text
- foreign scripts
- output much shorter or longer than the source
- model commentary
- changed numbers, truncation, repetition, duplicates
- glossary names not used
- **words that do not exist in Russian**: typos from the model are fixed automatically by a targeted proofreading pass, and any that remain are flagged

These checks catch mechanical failures. **They cannot prove a translation is accurate.** A fluent sentence can still say the wrong thing. Please review the chapters you care about.

## Tests

```bash
uv run pytest                 # 76 tests: import, web, chunking, checks, TTS normaliser, jobs, audio/video, real Silero TTS, YouTube (fake API), HTTP API
uv run pytest -m llm          # + real translation with the local model (~4 min; needs Ollama + gemma4:12b)
uv run python scripts/eval_tts.py   # compare voices: synthesis → Whisper → word error rate (needs: uv sync --extra eval --extra piper)
```

## Layout

```
src/bookreader/
  ingest/        EPUB, PDF, TXT, DOCX → BookDocument
  web/           safe fetcher, extraction, discovery, adapters (generic, Gutenberg), import previews
  translate/     Ollama client, chunking, prompts, engine, validation
  tts/           Russian text normaliser, Silero/Piper engines
  audio/         narration, FFmpeg (loudness, MP3/M4A/M4B, MP4), title cards
  youtube/       OAuth, private uploads, playlists, quota
  jobs.py        persistent job queue          pipeline.py   wiring + job handlers
  cleanup.py     sizes, deletion, M4B status
  storage.py     SQLite library                server.py     local HTTP API
  ui/            the app (plain ES modules, no build step)
docs/            DECISIONS.md (research and choices), SECURITY.md
```

## Legal

Use BookReader only for books you have the right to convert: public-domain works, your own writing, or books whose rights holder agreed. A private upload is still a copy.

- BookReader does not remove DRM and does not download books from unauthorised sources.
- **Silero voices are CC BY-NC 4.0: audiobooks made with them are for personal, non-commercial use.**
- Other licences are listed in [docs/DECISIONS.md](docs/DECISIONS.md#licences).
