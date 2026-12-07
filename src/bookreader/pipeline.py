"""Application service: wires storage, job queue and every processing stage.

The UI/API talk only to this class. Stages communicate through the database,
so any stage can be (re)run on its own and processing resumes after a crash.
"""

from __future__ import annotations

import json
import shutil
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from .audio import ffmpeg
from .audio.narrate import Narrator, safe_filename
from .audio.video import chapter_video
from .cleanup import audiobook_status, record_m4b, remove_path
from .config import AppPaths
from .document import BookDocument
from .ingest import import_file
from .jobs import Deferred, JobContext, JobQueue
from .storage import Store
from .translate.engine import TranslationEngine
from .translate.llm import OllamaBackend
from .tts.engines import EngineRegistry
from .web.importer import WebImportService
from .youtube import client as yt


def _next_pacific_midnight() -> float:
    tz = ZoneInfo("America/Los_Angeles")
    now = datetime.now(tz)
    return (now + timedelta(days=1)).replace(hour=0, minute=5, second=0, microsecond=0).timestamp()


class App:
    def __init__(self, paths: AppPaths | None = None, *, allow_private_web: bool = False, start_worker: bool = True):
        self.paths = paths or AppPaths()
        self.store = Store(self.paths)
        s = self.store.settings()
        self.llm = OllamaBackend(s.ollama_url)
        self.translator = TranslationEngine(self.store, self.llm)
        self.tts = EngineRegistry(self.paths.voices, device="cpu" if s.torch_device == "auto" else s.torch_device)
        self.narrator = Narrator(self.store, self.tts)
        self.web = WebImportService(self.store, allow_private=allow_private_web)
        self.queue = JobQueue(self.store)
        self._register()
        if start_worker:
            self.queue.start()

    # ------------------------------------------------------------------ jobs
    def _register(self) -> None:
        q = self.queue
        q.register("web_analyze", self._job_web_analyze)
        q.register("web_extract", self._job_web_extract)
        q.register("analyze_book", self._job_analyze, resource="llm")
        q.register("translate_chapter", self._job_translate, resource="llm")
        q.register("narrate_chapter", self._job_narrate, resource="tts")
        q.register("video_chapter", self._job_video)
        q.register("m4b_book", self._job_m4b)
        q.register("upload_chapter", self._job_upload, max_attempts=4)
        q.register_releaser("llm", lambda: self.llm.unload(self.store.settings().translation_model))
        q.register_releaser("tts", self.tts.unload_all)

    def _check_memory(self) -> None:
        s = self.store.settings()
        try:
            models = {m["name"]: m for m in self.llm.models()}
        except Exception:  # noqa: BLE001 - reported later by the request itself
            return
        m = models.get(s.translation_model)
        if m is None:
            raise RuntimeError(f"Translation model '{s.translation_model}' is not installed in Ollama. "
                               f"Run: ollama pull {s.translation_model}")
        size_gb = m["size"] / 1e9 * 1.15  # weights + KV cache headroom
        if size_gb > s.memory_limit_gb:
            raise RuntimeError(f"{s.translation_model} needs about {size_gb:.1f} GB, above the memory limit of "
                               f"{s.memory_limit_gb} GB set in Settings. Choose a smaller model or raise the limit.")

    def _job_web_analyze(self, ctx: JobContext) -> None:
        self.web.analyze(ctx.payload["import_id"], progress=ctx.progress, check=ctx.check)

    def _job_web_extract(self, ctx: JobContext) -> None:
        self.web.extract_pending(ctx.payload["import_id"], indices=ctx.payload.get("indices"),
                                 refresh=bool(ctx.payload.get("refresh")), progress=ctx.progress)

    def _job_analyze(self, ctx: JobContext) -> None:
        self._check_memory()
        self.translator.analyze_book(ctx.book_id, ctx.progress)  # type: ignore[arg-type]

    def _job_translate(self, ctx: JobContext) -> None:
        self._check_memory()
        try:
            self.translator.translate_chapter(ctx.chapter_id, ctx.progress,  # type: ignore[arg-type]
                                              retranslate=bool(ctx.payload.get("retranslate")),
                                              paragraph_ids=ctx.payload.get("paragraph_ids"))
        except BaseException:
            ch = self.store.chapter(ctx.chapter_id)  # type: ignore[arg-type]
            if ch and ch["translation_status"] == "running":
                done = self.store.q1("SELECT COUNT(*) n FROM paragraphs WHERE chapter_id=? AND translation!=''", ch["id"])["n"]
                self.store.update_chapter(ch["id"], translation_status="partial" if done else "pending")
            raise
        if ctx.payload.get("chain"):
            self._chain_after_translation(ctx.chapter_id)  # type: ignore[arg-type]

    def _job_narrate(self, ctx: JobContext) -> None:
        try:
            self.narrator.narrate_chapter(ctx.chapter_id, ctx.progress, force=bool(ctx.payload.get("force")))  # type: ignore[arg-type]
        except BaseException:
            ch = self.store.chapter(ctx.chapter_id)  # type: ignore[arg-type]
            if ch and ch["audio_status"] == "running":
                self.store.update_chapter(ch["id"], audio_status="pending")
            raise
        if ctx.payload.get("chain"):
            self.queue.enqueue("video_chapter", ctx.book_id, ctx.chapter_id, {"chain": True})
        self._maybe_queue_m4b(ctx.book_id, ctx.job["id"])  # type: ignore[arg-type]

    def _maybe_queue_m4b(self, book_id: int, running_job: int | None = None) -> None:
        """Rebuild the single-file audiobook once every selected chapter has audio and no narration is pending."""
        if not self.store.settings().make_m4b:
            return
        chs = self.store.chapters(book_id, selected_only=True)
        if not chs or any(c["audio_status"] != "done" for c in chs):
            return
        pending = self.store.q1("SELECT 1 FROM jobs WHERE book_id=? AND kind='narrate_chapter' AND "
                                "status IN ('queued','running','paused','waiting') AND id!=COALESCE(?, -1)", book_id, running_job)
        if pending:
            return
        if audiobook_status(self.store, book_id)["state"] in ("ready", "building"):
            return
        self.queue.enqueue("m4b_book", book_id)

    def _job_video(self, ctx: JobContext) -> None:
        ctx.progress(0.1, "Rendering title card and MP4")
        chapter_video(self.store, ctx.chapter_id)  # type: ignore[arg-type]
        if ctx.payload.get("chain"):
            s = self.store.settings()
            if s.auto_upload and yt._load_creds() is not None:
                ch = self.store.chapter(ctx.chapter_id)  # type: ignore[arg-type]
                if ch and ch["upload_status"] != "done":
                    self.queue.enqueue("upload_chapter", ctx.book_id, ctx.chapter_id)
            book_chs = self.store.chapters(ctx.book_id, selected_only=True)  # type: ignore[arg-type]
            if s.make_m4b and all(c["audio_status"] == "done" for c in book_chs):
                self.queue.enqueue("m4b_book", ctx.book_id)

    def _job_m4b(self, ctx: JobContext) -> None:
        self.build_m4b(ctx.book_id)  # type: ignore[arg-type]

    def _job_upload(self, ctx: JobContext) -> None:
        try:
            yt.Uploader(self.store).upload_chapter(ctx.chapter_id, ctx.progress)  # type: ignore[arg-type]
        except yt.QuotaExhausted as e:
            self.store.update_chapter(ctx.chapter_id, upload_status="waiting", upload_error=str(e))  # type: ignore[arg-type]
            raise Deferred(str(e), _next_pacific_midnight()) from e
        except BaseException as e:
            ch = self.store.chapter(ctx.chapter_id)  # type: ignore[arg-type]
            if ch and ch["upload_status"] in ("running", "pending"):
                self.store.update_chapter(ch["id"], upload_status="error", upload_error=str(e)[:500])
            raise

    def _chain_after_translation(self, chapter_id: int) -> None:
        ch = self.store.chapter(chapter_id)
        if ch and ch["translation_status"] == "done":
            self.queue.enqueue("narrate_chapter", ch["book_id"], chapter_id, {"chain": True})

    # ------------------------------------------------------------------ import
    def import_local(self, path: Path, *, ocr: bool = False, rights_confirmed: bool = False) -> int:
        if not rights_confirmed:
            raise PermissionError("Confirm that you have the right to convert this book.")
        doc = import_file(path, ocr=ocr)
        return self._store_document(doc, path)

    def _store_document(self, doc: BookDocument, source_file: Path | None = None) -> int:
        book_id = self.store.create_book(doc)
        if source_file is not None:
            dest = self.store.book_dir(book_id) / "source" / source_file.name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source_file, dest)  # the original file is preserved untouched
            self.store.update_book(book_id, source_file=str(dest), rights_confirmed=1)
        else:
            self.store.update_book(book_id, rights_confirmed=1)
        if self.store.settings().auto_process:
            self.process_book(book_id)
        return book_id

    def commit_web_import(self, import_id: int, accept_warnings: bool = False, rights_confirmed: bool = False) -> int:
        if not rights_confirmed:
            raise PermissionError("Confirm that you have the right to convert this book.")
        book_id = self.web.commit(import_id, accept_warnings)
        self.store.update_book(book_id, rights_confirmed=1)
        if self.store.settings().auto_process:
            self.process_book(book_id)
        return book_id

    # ------------------------------------------------------------------ processing
    def process_book(self, book_id: int, stages: tuple[str, ...] = ("translate", "audio", "video")) -> list[int]:
        """Queue every incomplete stage. Translation of all chapters runs first (one model load),
        then narration (one TTS load), then videos; uploads follow if enabled."""
        jobs: list[int] = []
        book = self.store.book(book_id)
        assert book
        chs = self.store.chapters(book_id, selected_only=True)
        if "translate" in stages:
            if book["analysis_status"] != "done":
                jobs.append(self.queue.enqueue("analyze_book", book_id))
            for c in chs:
                if c["translation_status"] != "done":
                    jobs.append(self.queue.enqueue("translate_chapter", book_id, c["id"]))
        if "audio" in stages:
            for c in chs:
                if c["audio_status"] != "done" or c["audio_signature"] != self.narrator.chapter_signature(c["id"]):
                    jobs.append(self.queue.enqueue("narrate_chapter", book_id, c["id"], {"chain": "video" in stages}))
        if "video" in stages:
            for c in chs:
                if c["audio_status"] == "done" and c["video_status"] != "done":
                    jobs.append(self.queue.enqueue("video_chapter", book_id, c["id"], {"chain": True}))
        if "upload" in stages:
            jobs += self.upload_book(book_id)
        return jobs

    def upload_book(self, book_id: int) -> list[int]:
        out = []
        for c in self.store.chapters(book_id, selected_only=True):
            if c["upload_status"] != "done" and c["video_status"] == "done":
                out.append(self.queue.enqueue("upload_chapter", book_id, c["id"]))
        return out

    def build_m4b(self, book_id: int) -> Path:
        book = self.store.book(book_id)
        assert book
        chs = [c for c in self.store.chapters(book_id, selected_only=True) if c["audio_status"] == "done"]
        if not chs:
            raise RuntimeError("No chapter audio yet.")
        title = book["title_ru"] or book["title"]
        out = self.store.book_dir(book_id) / f"{safe_filename(title, 80)}.m4b"
        cover = Path(book["cover_path"]) if book["cover_path"] else None
        ffmpeg.build_m4b([(Path(c["audio_path"]), c["title_ru"] or c["title"]) for c in chs], out, title=title,
                         author=book["author_ru"] or book["author"], cover=cover,
                         bitrate=self.store.settings().audio_bitrate)
        if book["m4b_path"] and Path(book["m4b_path"]) != out:
            remove_path(book["m4b_path"])  # the title changed: don't leave the old file behind
        record_m4b(self.store, book_id, out, chs, ffmpeg.duration(out))
        return out

    def stop_jobs(self, book_id: int, chapter_ids: list[int] | None = None, timeout: float = 120) -> None:
        """Cancel the book's (or chapters') jobs and wait until none of them is running, so files can be
        removed safely. Raises if a job does not stop in time."""
        rows = self.store.q("SELECT id, chapter_id, status FROM jobs WHERE book_id=? AND "
                            "status IN ('queued','running','paused','waiting','pausing','cancelling')", book_id)
        scope = [r for r in rows if chapter_ids is None or r["chapter_id"] in chapter_ids or r["chapter_id"] is None]
        for r in scope:
            self.queue.cancel(r["id"])
        ids = [r["id"] for r in scope]
        deadline = time.time() + timeout
        while ids and time.time() < deadline:
            marks = ",".join("?" * len(ids))
            if not self.store.q1(f"SELECT 1 FROM jobs WHERE id IN ({marks}) AND status IN ('running','cancelling','pausing')", *ids):
                return
            time.sleep(0.3)
        if ids and self.store.q1(f"SELECT 1 FROM jobs WHERE id IN ({','.join('?' * len(ids))}) AND "
                                 "status IN ('running','cancelling','pausing')", *ids):
            raise RuntimeError("A running job for this book did not stop in time. Try again in a moment.")

    # ------------------------------------------------------------------ status
    def pipeline_status(self, book_id: int) -> dict[str, Any]:
        book = self.store.book(book_id)
        assert book
        chs = self.store.chapters(book_id, selected_only=True)
        n = len(chs)

        def count(field: str, value: str = "done") -> int:
            return sum(1 for c in chs if c[field] == value)

        return {
            "extraction": {"state": "done", "detail": f"{n} chapters, {sum(c['word_count'] for c in chs):,} words"},
            "analysis": {"state": book["analysis_status"],
                         "detail": f"{len(self.store.glossary(book_id))} glossary entries"},
            "translation": {"done": count("translation_status"), "total": n},
            "review": {"done": count("review_status", "approved"), "total": n,
                       "attention": count("review_status", "needs-attention")},
            "audio": {"done": count("audio_status"), "total": n,
                      "duration": round(sum(c["audio_duration"] for c in chs))},
            "video": {"done": count("video_status"), "total": n},
            "upload": {"done": count("upload_status"), "total": n,
                       "errors": sum(1 for c in chs if c["upload_status"] in ("error", "privacy-error", "rejected"))},
            "m4b": audiobook_status(self.store, book_id),
        }

    def manifest(self, book_id: int) -> dict[str, Any]:
        """The audiobook manifest: everything needed to find and verify every output."""
        book = self.store.book(book_id)
        assert book
        chapters = []
        for c in self.store.chapters(book_id, selected_only=True):
            chapters.append({
                "number": self.store.chapter_number(c), "title": c["title"], "title_ru": c["title_ru"],
                "kind": c["kind"], "source": c["source_ref"], "words": c["word_count"],
                "translation_status": c["translation_status"], "translation_model": c["translation_model"],
                "review_status": c["review_status"], "audio_status": c["audio_status"],
                "duration_seconds": round(c["audio_duration"], 1), "audio_file": c["audio_path"],
                "video_file": c["video_path"], "youtube_video_id": c["youtube_video_id"],
                "youtube_url": f"https://www.youtube.com/watch?v={c['youtube_video_id']}" if c["youtube_video_id"] else "",
                "upload_status": c["upload_status"], "upload_error": c["upload_error"],
            })
        m = {
            "title": book["title"], "author": book["author"], "title_ru": book["title_ru"], "author_ru": book["author_ru"],
            "source": {"kind": book["source_kind"], "uri": book["source_uri"], "site": book["site_name"],
                       "method": book["extraction_method"], "original_file": book["source_file"]},
            "m4b": book["m4b_path"], "m4b_status": audiobook_status(self.store, book_id)["state"],
            "youtube_playlist": f"https://www.youtube.com/playlist?list={book['youtube_playlist_id']}"
            if book["youtube_playlist_id"] else "",
            "chapters": chapters, "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        path = self.store.book_dir(book_id) / "manifest.json"
        path.write_text(json.dumps(m, ensure_ascii=False, indent=2), encoding="utf-8")
        return m

    def shutdown(self) -> None:
        self.queue.stop()
