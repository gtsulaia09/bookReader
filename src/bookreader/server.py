"""Local HTTP API + static UI. Bound to 127.0.0.1 only.

Browser-borne attacks on a localhost server are blocked two ways: the Host
header must be a loopback name (defeats DNS rebinding) and every non-GET
request must carry ``X-BookReader: 1`` (a custom header that cross-site pages
cannot send without a CORS preflight, which this server never approves).
"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from starlette.background import BackgroundTask
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from . import cleanup
from .ingest import SUPPORTED, DRMProtectedError
from .pipeline import App
from .web.fetch import AccessRestricted
from .web.importer import ImportBlocked
from .web.safety import UnsafeURLError
from .youtube import client as yt

STATIC = Path(__file__).parent / "ui"
ALLOWED_HOSTS = {"127.0.0.1", "localhost", "[::1]"}


def create_app(app: App | None = None) -> FastAPI:
    core = app or App()
    api = FastAPI(title="BookReader", docs_url=None, redoc_url=None, openapi_url=None)
    api.state.core = core
    state: dict[str, Any] = {"yt_connect": None, "login": None}

    @api.middleware("http")
    async def guard(request: Request, call_next):
        host = (request.headers.get("host") or "").rsplit(":", 1)[0]
        if host not in ALLOWED_HOSTS and host != "testserver":
            return JSONResponse({"detail": "Forbidden host"}, status_code=403)
        if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("x-bookreader") != "1":
            return JSONResponse({"detail": "Missing X-BookReader header"}, status_code=403)
        response = await call_next(request)
        if request.url.path.startswith("/ui/"):
            response.headers["Cache-Control"] = "no-cache"  # always revalidate the UI after an update
        return response

    @api.exception_handler(Exception)
    async def errors(request: Request, exc: Exception):
        code = 400
        if isinstance(exc, KeyError):
            code = 404
        elif isinstance(exc, (PermissionError, DRMProtectedError, AccessRestricted, ImportBlocked, UnsafeURLError)):
            code = 422
        elif isinstance(exc, yt.NotConnected):
            code = 401
        return JSONResponse({"detail": str(exc), "type": type(exc).__name__}, status_code=code)

    S = core.store

    def need(row: Any, what: str = "Not found") -> Any:
        if not row:
            raise HTTPException(404, what)
        return row

    # ------------------------------------------------------------------ system
    @api.get("/api/system")
    def system():
        s = S.settings()
        health = core.llm.health()
        models: list = []
        if health["ok"]:
            try:
                models = core.llm.models()
            except Exception:  # noqa: BLE001
                models = []
        from .audio.ffmpeg import FFmpegError, ffmpeg_bin

        try:
            ff = bool(ffmpeg_bin())
        except FFmpegError:
            ff = False
        from .web.render import playwright_available

        return {"ollama": health, "models": models, "translation_model": s.translation_model,
                "model_installed": any(m["name"] == s.translation_model for m in models),
                "ffmpeg": ff, "playwright": playwright_available(), "data_dir": str(core.paths.root),
                "voices": [v.__dict__ for v in core.tts.all_voices()], "queue_paused": core.queue.paused}

    @api.get("/api/settings")
    def get_settings():
        return json.loads(S.settings().to_json())

    @api.put("/api/settings")
    def put_settings(values: dict = Body(...)):
        values.pop("youtube_privacy", None)  # private is enforced; not user-changeable
        s = S.save_settings(values)
        core.llm.url = s.ollama_url.rstrip("/")
        return json.loads(s.to_json())

    # ------------------------------------------------------------------ library
    @api.get("/api/books")
    def books():
        return S.books()

    @api.post("/api/books/import")
    async def import_book(file: UploadFile = File(...), ocr: bool = Form(False), rights_confirmed: bool = Form(False)):
        name = Path(file.filename or "book").name
        if Path(name).suffix.lower() not in SUPPORTED:
            raise HTTPException(415, f"Unsupported file type. Supported: {', '.join(sorted(SUPPORTED))}")
        tmpdir = Path(tempfile.mkdtemp(prefix="bookreader-"))
        dest = tmpdir / name
        with dest.open("wb") as f:
            shutil.copyfileobj(file.file, f)
        try:
            book_id = await run_in_threadpool(core.import_local, dest, ocr=ocr, rights_confirmed=rights_confirmed)
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
        return {"id": book_id}

    @api.get("/api/books/{book_id}")
    def book(book_id: int):
        b = need(S.book(book_id))
        b["analysis"] = json.loads(b.pop("analysis_json") or "{}")
        b["import_warnings"] = json.loads(b["import_warnings"] or "[]")
        chs = S.chapters(book_id)
        for c in chs:
            c["validation"] = json.loads(c.pop("validation_json") or "{}")
            c["warnings"] = json.loads(c["warnings"] or "[]")
            c["number"] = S.chapter_number(c) if c["selected"] else None
        b["chapters"] = chs
        b["pipeline"] = core.pipeline_status(book_id)
        b["audiobook"] = b["pipeline"]["m4b"]
        b["progress"] = S.q1("SELECT * FROM reading_progress WHERE book_id=?", book_id)
        return b

    @api.patch("/api/books/{book_id}")
    def patch_book(book_id: int, values: dict = Body(...)):
        need(S.book(book_id))
        allowed = {k: str(v) for k, v in values.items() if k in ("title", "author", "title_ru", "author_ru", "description")}
        S.update_book(book_id, **allowed)
        return {"ok": True}

    @api.delete("/api/books/{book_id}")
    async def delete_book(book_id: int, youtube: bool = False):
        """Delete the book from this Mac. With ``youtube=true`` its uploaded videos and playlist are deleted too."""
        need(S.book(book_id))
        await run_in_threadpool(core.stop_jobs, book_id)
        removed = await run_in_threadpool(yt.Uploader(S).delete_book_uploads, book_id) if youtube else 0
        freed = await run_in_threadpool(S.delete_book, book_id)
        return {"ok": True, "freed_bytes": freed, "youtube_deleted": removed}

    @api.get("/api/books/{book_id}/files")
    def book_files(book_id: int):
        need(S.book(book_id))
        return cleanup.book_inventory(S, book_id)

    @api.post("/api/books/{book_id}/cleanup")
    async def book_cleanup(book_id: int, body: dict = Body(...)):
        """Remove chosen kinds of data: items ⊂ translation, history, analysis, audio, video, m4b, work, reading;
        optional chapter_ids limits it to those chapters; youtube=true also deletes their uploaded videos."""
        need(S.book(book_id))
        items = [str(i) for i in body.get("items", [])]
        chapter_ids = [int(i) for i in body["chapter_ids"]] if body.get("chapter_ids") is not None else None
        await run_in_threadpool(core.stop_jobs, book_id, chapter_ids)
        removed = 0
        if body.get("youtube"):
            removed = await run_in_threadpool(yt.Uploader(S).delete_book_uploads, book_id, chapter_ids)
        result = await run_in_threadpool(cleanup.clear_book_items, S, book_id, items, chapter_ids)
        result["youtube_deleted"] = removed
        return result

    @api.get("/api/books/{book_id}/audiobook")
    def audiobook(book_id: int):
        need(S.book(book_id))
        return cleanup.audiobook_status(S, book_id)

    @api.get("/api/books/{book_id}/download/audio.zip")
    def download_audio_zip(book_id: int):
        """All chapter audio files (and the M4B, if current) in one ZIP, named for the book."""
        import zipfile

        from .audio.narrate import safe_filename

        b = need(S.book(book_id))
        files = [Path(c["audio_path"]) for c in S.chapters(book_id, selected_only=True)
                 if c["audio_status"] == "done" and c["audio_path"] and Path(c["audio_path"]).exists()]
        if not files:
            raise HTTPException(404, "No chapter audio yet")
        name = safe_filename(b["title_ru"] or b["title"], 80)
        tmp = core.paths.cache / f"download-{book_id}-{int(time.time() * 1000)}.zip"
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_STORED) as z:  # MP3/M4A are already compressed
            for f in files:
                z.write(f, f"{name}/{f.name}")
        return FileResponse(tmp, filename=f"{name}.zip", media_type="application/zip",
                            background=BackgroundTask(tmp.unlink, missing_ok=True))

    @api.get("/api/books/{book_id}/cover")
    def cover(book_id: int):
        b = need(S.book(book_id))
        if not b["cover_path"] or not Path(b["cover_path"]).exists():
            raise HTTPException(404, "No cover")
        return FileResponse(b["cover_path"], headers={"Cache-Control": "max-age=3600"})

    @api.post("/api/books/{book_id}/cover")
    async def set_cover(book_id: int, file: UploadFile = File(...)):
        need(S.book(book_id))
        data = await file.read()
        from PIL import Image
        import io

        img = Image.open(io.BytesIO(data)).convert("RGB")
        p = S.book_dir(book_id) / "cover-custom.jpg"
        img.save(p, "JPEG", quality=92)
        S.update_book(book_id, cover_path=str(p))
        return {"ok": True}

    @api.post("/api/books/{book_id}/process")
    def process(book_id: int, body: dict = Body(default={})):
        stages = tuple(body.get("stages") or ("translate", "audio", "video"))
        return {"jobs": core.process_book(book_id, stages)}

    @api.post("/api/books/{book_id}/analyze")
    def analyze(book_id: int):
        S.update_book(book_id, analysis_status="pending")
        return {"job": core.queue.enqueue("analyze_book", book_id)}

    @api.get("/api/books/{book_id}/manifest")
    def manifest(book_id: int):
        return core.manifest(book_id)

    @api.post("/api/books/{book_id}/m4b")
    def m4b(book_id: int):
        return {"job": core.queue.enqueue("m4b_book", book_id)}

    @api.get("/api/books/{book_id}/m4b")
    def get_m4b(book_id: int):
        b = need(S.book(book_id))
        if not b["m4b_path"] or not Path(b["m4b_path"]).exists():
            raise HTTPException(404, "No M4B yet")
        return FileResponse(b["m4b_path"], filename=Path(b["m4b_path"]).name)

    @api.post("/api/books/{book_id}/reveal")
    def reveal(book_id: int):
        import subprocess

        dirs = cleanup.book_dirs(S, book_id) or [S.book_dir(book_id)]
        subprocess.run(["open", str(dirs[0])], check=False)
        return {"ok": True}

    # ------------------------------------------------------------------ glossary / pronunciation
    @api.get("/api/books/{book_id}/glossary")
    def glossary(book_id: int):
        return S.glossary(book_id)

    @api.post("/api/books/{book_id}/glossary")
    def add_glossary(book_id: int, e: dict = Body(...)):
        S.upsert_glossary(book_id, e["term"], e["translation"], e.get("category", "term"), e.get("gender", ""),
                          e.get("notes", ""), locked=True, overwrite=True)
        return {"ok": True}

    @api.delete("/api/glossary/{entry_id}")
    def del_glossary(entry_id: int):
        S.x("DELETE FROM glossary WHERE id=?", entry_id)
        return {"ok": True}

    @api.get("/api/pronunciations")
    def pron(book_id: int | None = None):
        return S.pronunciations(book_id)

    @api.post("/api/pronunciations")
    def add_pron(e: dict = Body(...)):
        if e.get("is_regex"):
            re.compile(e["pattern"])
        S.x("INSERT INTO pronunciations(book_id,pattern,replacement,is_regex) VALUES(?,?,?,?)",
            e.get("book_id"), e["pattern"], e["replacement"], int(bool(e.get("is_regex"))))
        return {"ok": True}

    @api.delete("/api/pronunciations/{rid}")
    def del_pron(rid: int):
        S.x("DELETE FROM pronunciations WHERE id=?", rid)
        return {"ok": True}

    # ------------------------------------------------------------------ chapters & paragraphs
    @api.get("/api/chapters/{chapter_id}")
    def chapter(chapter_id: int):
        c = need(S.chapter(chapter_id))
        c["validation"] = json.loads(c.pop("validation_json") or "{}")
        c["warnings"] = json.loads(c["warnings"] or "[]")
        paras = S.paragraphs(chapter_id)
        for p in paras:
            p["flags"] = json.loads(p["flags"] or "[]")
        c["paragraphs"] = paras
        c["number"] = S.chapter_number(c)
        return c

    @api.patch("/api/chapters/{chapter_id}")
    def patch_chapter(chapter_id: int, values: dict = Body(...)):
        need(S.chapter(chapter_id))
        fields: dict[str, Any] = {}
        if "selected" in values:
            fields["selected"] = int(bool(values["selected"]))
        if "title_ru" in values:
            fields["title_ru"] = str(values["title_ru"])[:200]
        if "title" in values:
            fields["title"] = str(values["title"])[:200]
        if values.get("review_status") in ("pending", "approved", "needs-attention"):
            fields["review_status"] = values["review_status"]
        S.update_chapter(chapter_id, **fields)
        return {"ok": True}

    @api.delete("/api/chapters/{chapter_id}")
    async def delete_chapter(chapter_id: int, youtube: bool = False):
        c = need(S.chapter(chapter_id))
        await run_in_threadpool(core.stop_jobs, c["book_id"], [chapter_id])
        removed = 0
        if youtube and c["youtube_video_id"]:
            removed = int(await run_in_threadpool(yt.Uploader(S).delete_video, chapter_id))
        freed = await run_in_threadpool(cleanup.delete_chapter, S, chapter_id)
        return {"ok": True, "freed_bytes": freed, "youtube_deleted": removed}

    @api.post("/api/chapters/{chapter_id}/translate")
    def translate(chapter_id: int, body: dict = Body(default={})):
        c = need(S.chapter(chapter_id))
        return {"job": core.queue.enqueue("translate_chapter", c["book_id"], chapter_id,
                                          {"retranslate": bool(body.get("retranslate")),
                                           "paragraph_ids": body.get("paragraph_ids")}, dedupe=not body.get("paragraph_ids"))}

    @api.post("/api/chapters/{chapter_id}/validate")
    def validate(chapter_id: int):
        return core.translator.validate_chapter(chapter_id)

    @api.post("/api/chapters/{chapter_id}/narrate")
    def narrate(chapter_id: int, body: dict = Body(default={})):
        c = need(S.chapter(chapter_id))
        return {"job": core.queue.enqueue("narrate_chapter", c["book_id"], chapter_id, {"force": bool(body.get("force"))})}

    @api.post("/api/chapters/{chapter_id}/video")
    def video(chapter_id: int):
        c = need(S.chapter(chapter_id))
        return {"job": core.queue.enqueue("video_chapter", c["book_id"], chapter_id)}

    @api.post("/api/chapters/{chapter_id}/upload")
    def upload(chapter_id: int):
        c = need(S.chapter(chapter_id))
        return {"job": core.queue.enqueue("upload_chapter", c["book_id"], chapter_id)}

    @api.post("/api/chapters/{chapter_id}/reimport")
    def reimport(chapter_id: int, body: dict = Body(default={})):
        return core_reimport(chapter_id, bool(body.get("confirm")))

    def core_reimport(chapter_id: int, confirm: bool) -> dict:
        from .web.adapters import adapter_for
        from .web.adapters.base import WebContext
        from .web.discovery import ChapterRef
        from .web.importer import make_fetcher

        c = need(S.chapter(chapter_id))
        b = need(S.book(c["book_id"]))
        if b["source_kind"] != "web" or not c["source_ref"].startswith("http"):
            raise HTTPException(400, "Only chapters imported from a website can be re-imported.")
        s = S.settings()
        adapter = adapter_for(c["source_ref"])
        ctx = WebContext(make_fetcher(S, s, core.web.allow_private), core.paths.browser_profiles,
                         allow_private=core.web.allow_private, max_pages=s.web_max_pages)
        doc = adapter.extract_chapter(ChapterRef(c["source_ref"], c["title"]), ctx, refresh=True)
        ctx.fetcher.close()
        if doc.content_hash == c["content_hash"]:
            return {"changed": False}
        translated = S.q1("SELECT COUNT(*) n FROM paragraphs WHERE chapter_id=? AND translation!=''", chapter_id)["n"]
        if translated and not confirm:
            return {"changed": True, "needs_confirmation": True, "translated_paragraphs": translated,
                    "new_words": doc.word_count, "old_words": c["word_count"]}
        now = time.time()
        with S.tx() as cx:
            cx.execute("DELETE FROM paragraphs WHERE chapter_id=?", (chapter_id,))
            cx.executemany("INSERT INTO paragraphs(chapter_id,idx,kind,source,updated_at) VALUES(?,?,?,?,?)",
                           [(chapter_id, j, bl.kind, bl.text, now) for j, bl in enumerate(doc.blocks)])
        S.update_chapter(chapter_id, content_hash=doc.content_hash, extracted_at=now, word_count=doc.word_count,
                         extraction_method=doc.extraction_method, translation_status="pending",
                         review_status="pending", audio_status="pending", video_status="pending", summary_en="")
        return {"changed": True, "replaced": True}

    @api.put("/api/paragraphs/{pid}")
    def edit_paragraph(pid: int, body: dict = Body(...)):
        p = need(S.q1("SELECT * FROM paragraphs WHERE id=?", pid))
        from .translate.validate import check_paragraph

        ch = S.chapter(p["chapter_id"])
        text = str(body.get("translation", "")).strip()
        flags = check_paragraph(p["source"], text, kind=p["kind"], glossary=S.glossary(ch["book_id"])) if text else ["missing"]
        S.set_translation(pid, text, "human", edited=True, flags=flags)
        return {"ok": True, "flags": flags}

    @api.get("/api/paragraphs/{pid}/history")
    def history(pid: int):
        return S.q("SELECT * FROM translation_history WHERE paragraph_id=? ORDER BY id DESC", pid)

    @api.post("/api/books/{book_id}/excerpt")
    async def excerpt(book_id: int, body: dict = Body(...)):
        text = str(body.get("text", "")).strip()
        if not text:
            raise HTTPException(400, "No text")
        if len(text.split()) > 900:
            raise HTTPException(400, "Excerpts are limited to ~900 words.")
        return await run_in_threadpool(core.translator.translate_excerpt, book_id, text)

    @api.get("/api/books/{book_id}/samples")
    def samples(book_id: int):
        """Representative excerpts from the beginning, middle and end, including dialogue."""
        out = []
        chs = [c for c in S.chapters(book_id, selected_only=True) if c["word_count"] > 50]
        if not chs:
            return out
        picks = sorted({0, len(chs) // 2, len(chs) - 1})
        for i in picks:
            paras = S.paragraphs(chs[i]["id"])
            dlg = next((k for k, p in enumerate(paras) if re.match(r"\s*[\"“‘]", p["source"])), 0)
            start = max(0, dlg - 1)
            chosen, words = [], 0
            for p in paras[start:]:
                chosen.append(p["source"])
                words += len(p["source"].split())
                if words > 180:
                    break
            out.append({"chapter": chs[i]["title"], "text": "\n\n".join(chosen)})
        return out

    @api.get("/api/books/{book_id}/search")
    def search(book_id: int, q: str, lang: str = "both"):
        like = f"%{q}%"
        cols = {"en": "p.source LIKE ?", "ru": "p.translation LIKE ?"}.get(lang, "(p.source LIKE ? OR p.translation LIKE ?)")
        args = [like] if lang in ("en", "ru") else [like, like]
        rows = S.q(f"SELECT p.id, p.idx, p.chapter_id, c.title, substr(p.source,1,300) source, substr(p.translation,1,300) "
                   f"translation FROM paragraphs p JOIN chapters c ON c.id=p.chapter_id WHERE c.book_id=? AND {cols} "
                   f"ORDER BY c.idx, p.idx LIMIT 200", book_id, *args)
        return rows

    @api.put("/api/books/{book_id}/progress")
    def progress(book_id: int, body: dict = Body(...)):
        S.x("INSERT INTO reading_progress(book_id,chapter_id,paragraph_idx,updated_at) VALUES(?,?,?,?) "
            "ON CONFLICT(book_id) DO UPDATE SET chapter_id=excluded.chapter_id, paragraph_idx=excluded.paragraph_idx, "
            "updated_at=excluded.updated_at", book_id, int(body["chapter_id"]), int(body.get("paragraph_idx", 0)), time.time())
        return {"ok": True}

    @api.get("/api/books/{book_id}/bookmarks")
    def bookmarks(book_id: int):
        return S.q("SELECT b.*, c.title FROM bookmarks b JOIN chapters c ON c.id=b.chapter_id WHERE b.book_id=? ORDER BY c.idx, b.paragraph_idx", book_id)

    @api.post("/api/books/{book_id}/bookmarks")
    def add_bookmark(book_id: int, body: dict = Body(...)):
        return {"id": S.x("INSERT INTO bookmarks(book_id,chapter_id,paragraph_idx,note,created_at) VALUES(?,?,?,?,?)",
                          book_id, int(body["chapter_id"]), int(body.get("paragraph_idx", 0)), str(body.get("note", "")), time.time())}

    @api.delete("/api/bookmarks/{bid}")
    def del_bookmark(bid: int):
        S.x("DELETE FROM bookmarks WHERE id=?", bid)
        return {"ok": True}

    # ------------------------------------------------------------------ media
    @api.get("/api/chapters/{chapter_id}/audio")
    def audio(chapter_id: int):
        c = need(S.chapter(chapter_id))
        if not c["audio_path"] or not Path(c["audio_path"]).exists():
            raise HTTPException(404, "No audio yet")
        return FileResponse(c["audio_path"])

    @api.get("/api/chapters/{chapter_id}/video-file")
    def video_file(chapter_id: int):
        c = need(S.chapter(chapter_id))
        if not c["video_path"] or not Path(c["video_path"]).exists():
            raise HTTPException(404, "No video yet")
        return FileResponse(c["video_path"])

    @api.get("/api/chapters/{chapter_id}/card")
    def card(chapter_id: int):
        c = need(S.chapter(chapter_id))
        if c["video_path"]:
            num = S.chapter_number(c)
            p = Path(c["video_path"]).parent / f"card-{num:03d}.png"
            if p.exists():
                return FileResponse(p)
        raise HTTPException(404, "No card")

    @api.get("/api/voices")
    def voices():
        return [v.__dict__ for v in core.tts.all_voices()]

    @api.post("/api/tts/preview")
    async def tts_preview(body: dict = Body(...)):
        text = str(body.get("text", "")).strip()[:1500]
        if not text:
            raise HTTPException(400, "No text")
        out = core.paths.cache / f"preview-{int(time.time() * 1000)}.mp3"
        for old in core.paths.cache.glob("preview-*.mp3"):
            if time.time() - old.stat().st_mtime > 3600:
                old.unlink(missing_ok=True)
        await run_in_threadpool(core.narrator.preview, text, out, engine=body.get("engine"), voice=body.get("voice"),
                                book_id=body.get("book_id"))
        return FileResponse(out, media_type="audio/mpeg")

    # ------------------------------------------------------------------ jobs
    @api.get("/api/jobs")
    def jobs():
        rows = core.queue.jobs()
        titles = {b["id"]: b["title"] for b in S.q("SELECT id, title FROM books")}
        ctitles = {c["id"]: c["title"] for c in S.q("SELECT id, title FROM chapters WHERE id IN (SELECT chapter_id FROM jobs)")}
        for r in rows:
            r["book_title"] = titles.get(r["book_id"], "")
            r["chapter_title"] = ctitles.get(r["chapter_id"], "")
        return {"jobs": rows, "paused": core.queue.paused}

    @api.post("/api/jobs/{job_id}/{action}")
    def job_action(job_id: int, action: str):
        fn = {"cancel": core.queue.cancel, "pause": core.queue.pause, "resume": core.queue.resume}.get(action)
        if not fn:
            raise HTTPException(404, "Unknown action")
        fn(job_id)
        return {"ok": True}

    @api.delete("/api/jobs/{job_id}")
    def delete_job(job_id: int):
        row = need(S.q1("SELECT status FROM jobs WHERE id=?", job_id))
        if row["status"] in ("running", "cancelling", "pausing"):
            raise HTTPException(409, "Cancel the job first; it is still running.")
        S.x("DELETE FROM jobs WHERE id=?", job_id)
        return {"ok": True}

    @api.get("/api/storage")
    async def storage():
        out = await run_in_threadpool(cleanup.storage_overview, S)
        try:
            models = await run_in_threadpool(core.llm.models)
        except Exception:  # noqa: BLE001 - Ollama not running
            models = []
        s = S.settings()
        out["models"] = [{"name": m["name"], "bytes": m.get("size", 0),
                          "in_use": m["name"] in (s.translation_model, s.analysis_model)} for m in models]
        return out

    @api.post("/api/storage/clear")
    async def storage_clear(body: dict = Body(...)):
        return await run_in_threadpool(cleanup.clear_storage, S, [str(i) for i in body.get("items", [])])

    @api.delete("/api/models")
    async def delete_model(name: str):
        running = S.q1("SELECT 1 FROM jobs WHERE status='running' AND kind IN ('translate_chapter','analyze_book')")
        if running:
            raise HTTPException(409, "A translation is running. Wait for it to finish or cancel it first.")
        await run_in_threadpool(core.llm.unload, name)
        await run_in_threadpool(core.llm.delete_model, name)
        return {"ok": True}

    @api.post("/api/queue/{action}")
    def queue_action(action: str):
        if action == "pause":
            core.queue.paused = True
        elif action == "resume":
            core.queue.paused = False
            core.queue._wake.set()
        elif action == "clear":
            core.queue.clear_finished()
        else:
            raise HTTPException(404, "Unknown action")
        return {"paused": core.queue.paused}

    # ------------------------------------------------------------------ web import
    @api.post("/api/web-imports")
    def web_create(body: dict = Body(...)):
        iid = core.web.create(str(body["url"]), force_browser=bool(body.get("force_browser")))
        job = core.queue.enqueue("web_analyze", payload={"import_id": iid}, dedupe=False)
        return {"id": iid, "job": job}

    @api.get("/api/web-imports")
    def web_list():
        rows = S.q("SELECT id, url, status, error, book_id, created_at, updated_at FROM web_imports ORDER BY id DESC LIMIT 30")
        return rows

    @api.get("/api/web-imports/{iid}")
    def web_get(iid: int):
        r = core.web.get(iid)
        job = S.q1("SELECT id, status, progress, message FROM jobs WHERE kind IN ('web_analyze','web_extract') AND "
                   "json_extract(payload,'$.import_id')=? ORDER BY id DESC LIMIT 1", iid)
        r["job"] = job
        return r

    @api.patch("/api/web-imports/{iid}")
    def web_patch(iid: int, changes: dict = Body(...)):
        r = core.web.update(iid, changes)
        if changes.get("add_urls"):
            core.queue.enqueue("web_extract", payload={"import_id": iid}, dedupe=False)
        return r

    @api.post("/api/web-imports/{iid}/extract")
    def web_extract(iid: int, body: dict = Body(default={})):
        return {"job": core.queue.enqueue("web_extract", payload={"import_id": iid, "indices": body.get("indices"),
                                                                  "refresh": bool(body.get("refresh"))}, dedupe=False)}

    @api.post("/api/web-imports/{iid}/commit")
    def web_commit(iid: int, body: dict = Body(default={})):
        return {"book_id": core.commit_web_import(iid, bool(body.get("accept_warnings")), bool(body.get("rights_confirmed")))}

    @api.delete("/api/web-imports/{iid}")
    def web_delete(iid: int):
        """Discard an import draft. A running analysis or extraction is cancelled first."""
        sel = ("FROM jobs WHERE kind IN ('web_analyze','web_extract') AND json_extract(payload,'$.import_id')=?")
        for j in S.q(f"SELECT id {sel} AND status IN ('queued','running','paused','waiting')", iid):
            core.queue.cancel(j["id"])
        deadline = time.time() + 30
        while S.q1(f"SELECT 1 {sel} AND status IN ('running','cancelling')", iid):
            if time.time() > deadline:
                raise HTTPException(409, "The import is still stopping. Try again in a moment.")
            time.sleep(0.25)
        S.x(f"DELETE {sel}", iid)
        S.x("DELETE FROM web_imports WHERE id=? AND book_id IS NULL", iid)
        return {"ok": True}

    @api.post("/api/web/login")
    def web_login(body: dict = Body(...)):
        from .web.render import open_login_window

        url = str(body["url"])
        if state["login"] and state["login"].is_alive():
            raise HTTPException(409, "A sign-in window is already open.")
        t = threading.Thread(target=open_login_window, args=(url,), kwargs={"profiles": core.paths.browser_profiles},
                             daemon=True)
        t.start()
        state["login"] = t
        return {"ok": True}

    @api.delete("/api/web/login")
    def web_logout(url: str):
        from .web.render import forget_login

        forget_login(url, profiles=core.paths.browser_profiles)
        return {"ok": True}

    # ------------------------------------------------------------------ youtube
    @api.get("/api/youtube/status")
    def yt_status():
        st = yt.status(S)
        t = state["yt_connect"]
        st["connecting"] = bool(t and t["thread"].is_alive())
        st["connect_error"] = (t or {}).get("error", "")
        return st

    @api.post("/api/youtube/client-secret")
    async def yt_secret(file: UploadFile = File(...)):
        yt.save_client_secret(S, await file.read())
        return {"ok": True}

    @api.post("/api/youtube/connect")
    def yt_connect():
        if state["yt_connect"] and state["yt_connect"]["thread"].is_alive():
            return {"ok": True, "already": True}
        info: dict[str, Any] = {"error": ""}

        def run():
            try:
                yt.connect(S)
            except Exception as e:  # noqa: BLE001 - shown in the UI
                info["error"] = str(e)

        info["thread"] = threading.Thread(target=run, daemon=True)
        info["thread"].start()
        state["yt_connect"] = info
        return {"ok": True}

    @api.delete("/api/youtube/client-secret")
    def yt_secret_delete():
        yt.remove_client_secret(S)
        return {"ok": True}

    @api.post("/api/youtube/disconnect")
    def yt_disconnect():
        yt.disconnect()
        return {"ok": True}

    @api.post("/api/books/{book_id}/upload")
    def upload_book(book_id: int):
        return {"jobs": core.upload_book(book_id)}

    @api.post("/api/books/{book_id}/youtube-sync")
    def yt_sync(book_id: int):
        return yt.Uploader(S).sync_processing(book_id)

    # ------------------------------------------------------------------ UI
    @api.get("/")
    def index():
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-store"})

    api.mount("/ui", StaticFiles(directory=STATIC), name="ui")

    @api.on_event("shutdown")
    def _stop():
        core.shutdown()

    return api

