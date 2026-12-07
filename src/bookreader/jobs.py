"""Persistent, single-worker job queue.

Why one worker: on a 16 GB machine the translation LLM (~8 GB) and the TTS
model must never be resident together, so heavy work runs strictly in
sequence. Before a job that needs a different heavy resource, the previous one
is released (Ollama ``keep_alive=0``; TTS model dropped and MPS cache emptied).

Every handler is written to be idempotent at fine granularity (per paragraph
for translation, per segment for TTS), so a crash or a cancel loses at most the
unit that was in flight. On start-up, jobs left ``running`` are re-queued.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import traceback
from dataclasses import dataclass
from typing import Any, Callable

from .storage import Store

log = logging.getLogger("bookreader.jobs")


class Cancelled(Exception):
    pass


class Paused(Exception):
    pass


class TransientError(Exception):
    """Errors worth retrying automatically (network blips, model server restarts)."""


class Deferred(Exception):
    """Not an error: the job must wait (e.g. YouTube quota resets at midnight Pacific)."""

    def __init__(self, message: str, not_before: float):
        super().__init__(message)
        self.not_before = not_before


@dataclass
class JobSpec:
    handler: Callable[["JobContext"], None]
    resource: str | None = None  # "llm" | "tts" | None
    max_attempts: int = 3


class JobContext:
    def __init__(self, queue: "JobQueue", job: dict[str, Any]):
        self.queue = queue
        self.job = job
        self.store = queue.store
        self.payload: dict[str, Any] = json.loads(job.get("payload") or "{}")
        self._last = 0.0

    @property
    def book_id(self) -> int | None:
        return self.job.get("book_id")

    @property
    def chapter_id(self) -> int | None:
        return self.job.get("chapter_id")

    def progress(self, fraction: float, message: str = "") -> None:
        self.check()
        now = time.time()
        if now - self._last < 0.25 and fraction < 1:
            return
        self._last = now
        self.store.x("UPDATE jobs SET progress=?, message=?, updated_at=? WHERE id=?",
                     max(0.0, min(1.0, fraction)), message[:500], now, self.job["id"])

    def check(self) -> None:
        r = self.store.q1("SELECT status FROM jobs WHERE id=?", self.job["id"])
        if r is None or r["status"] == "cancelling":
            raise Cancelled()
        if r["status"] == "pausing":
            raise Paused()


class JobQueue:
    def __init__(self, store: Store):
        self.store = store
        self.specs: dict[str, JobSpec] = {}
        self.releasers: dict[str, Callable[[], None]] = {}
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._resource: str | None = None
        self.paused = False

    # ---- registration ---------------------------------------------------------
    def register(self, kind: str, handler: Callable[[JobContext], None], resource: str | None = None,
                 max_attempts: int = 3) -> None:
        self.specs[kind] = JobSpec(handler, resource, max_attempts)

    def register_releaser(self, resource: str, fn: Callable[[], None]) -> None:
        self.releasers[resource] = fn

    # ---- queue operations ------------------------------------------------------
    def enqueue(self, kind: str, book_id: int | None = None, chapter_id: int | None = None,
                payload: dict[str, Any] | None = None, dedupe: bool = True) -> int:
        if kind not in self.specs:
            raise ValueError(f"unknown job kind {kind}")
        if dedupe:
            r = self.store.q1(
                "SELECT id FROM jobs WHERE kind=? AND COALESCE(book_id,-1)=COALESCE(?,-1) AND "
                "COALESCE(chapter_id,-1)=COALESCE(?,-1) AND status IN ('queued','running','paused','pausing','waiting')",
                kind, book_id, chapter_id,
            )
            if r:
                return int(r["id"])
        now = time.time()
        jid = self.store.x(
            "INSERT INTO jobs(kind,book_id,chapter_id,payload,created_at,updated_at) VALUES(?,?,?,?,?,?)",
            kind, book_id, chapter_id, json.dumps(payload or {}), now, now,
        )
        self._wake.set()
        return int(jid)

    def cancel(self, job_id: int) -> None:
        self.store.x("UPDATE jobs SET status='cancelling' WHERE id=? AND status='running'", job_id)
        self.store.x("UPDATE jobs SET status='cancelled', updated_at=? WHERE id=? AND status IN ('queued','paused','waiting')",
                     time.time(), job_id)

    def pause(self, job_id: int) -> None:
        self.store.x("UPDATE jobs SET status='pausing' WHERE id=? AND status='running'", job_id)
        self.store.x("UPDATE jobs SET status='paused' WHERE id=? AND status='queued'", job_id)

    def resume(self, job_id: int) -> None:
        self.store.x("UPDATE jobs SET status='queued', error='' WHERE id=? AND status IN ('paused','failed','cancelled')",
                     job_id)
        self._wake.set()

    def cancel_book(self, book_id: int) -> None:
        for j in self.store.q("SELECT id FROM jobs WHERE book_id=? AND status IN ('queued','running','paused')", book_id):
            self.cancel(j["id"])

    def jobs(self, limit: int = 200) -> list[dict[str, Any]]:
        return self.store.q("SELECT * FROM jobs ORDER BY CASE status WHEN 'running' THEN 0 WHEN 'queued' THEN 1 "
                            "WHEN 'waiting' THEN 2 WHEN 'paused' THEN 2 WHEN 'failed' THEN 3 ELSE 4 END, id DESC LIMIT ?", limit)

    def clear_finished(self) -> None:
        self.store.x("DELETE FROM jobs WHERE status IN ('done','cancelled')")

    # ---- worker -------------------------------------------------------------------
    def start(self) -> None:
        # crash recovery: anything that was running when the app died goes back in line
        self.store.x("UPDATE jobs SET status='queued', message='Resumed after restart' "
                     "WHERE status IN ('running','cancelling','pausing')")
        self._thread = threading.Thread(target=self._loop, name="bookreader-worker", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout)
        self._release_all()

    def run_until_idle(self, timeout: float = 3600) -> None:
        """Synchronous processing (tests, CLI)."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            job = self._next()
            if job is None:
                return
            self._run(job)
        raise TimeoutError("queue did not drain")

    def _next(self) -> dict[str, Any] | None:
        if self.paused:
            return None
        now = time.time()
        for j in self.store.q("SELECT id, payload FROM jobs WHERE status='waiting'"):
            if json.loads(j["payload"] or "{}").get("not_before", 0) <= now:
                self.store.x("UPDATE jobs SET status='queued' WHERE id=? AND status='waiting'", j["id"])
        return self.store.q1("SELECT * FROM jobs WHERE status='queued' ORDER BY id LIMIT 1")

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                job = self._next()
            except Exception:  # pragma: no cover
                log.exception("queue poll failed")
                job = None
            if job is None:
                self._wake.wait(2.0)
                self._wake.clear()
                continue
            self._run(job)

    def _switch_resource(self, needed: str | None) -> None:
        if needed is None or needed == self._resource:
            return
        if self._resource and self._resource in self.releasers:
            try:
                self.releasers[self._resource]()
            except Exception:  # pragma: no cover
                log.exception("release %s failed", self._resource)
        self._resource = needed

    def _release_all(self) -> None:
        for name, fn in self.releasers.items():
            try:
                fn()
            except Exception:  # pragma: no cover
                log.exception("release %s failed", name)
        self._resource = None

    def _run(self, job: dict[str, Any]) -> None:
        spec = self.specs.get(job["kind"])
        now = time.time()
        if spec is None:
            self.store.x("UPDATE jobs SET status='failed', error=? WHERE id=?", f"unknown job kind {job['kind']}", job["id"])
            return
        claimed = self.store.x("UPDATE jobs SET status='running', attempts=attempts+1, updated_at=?, error='' "
                               "WHERE id=? AND status='queued'", now, job["id"])
        if not claimed:
            return
        job = self.store.q1("SELECT * FROM jobs WHERE id=?", job["id"]) or job
        self._switch_resource(spec.resource)
        ctx = JobContext(self, job)
        try:
            spec.handler(ctx)
            self.store.x("UPDATE jobs SET status='done', progress=1, updated_at=? WHERE id=?", time.time(), job["id"])
        except Cancelled:
            self.store.x("UPDATE jobs SET status='cancelled', message='Cancelled', updated_at=? WHERE id=?",
                         time.time(), job["id"])
        except Paused:
            self.store.x("UPDATE jobs SET status='paused', message='Paused', updated_at=? WHERE id=?",
                         time.time(), job["id"])
        except Deferred as e:
            payload = {**ctx.payload, "not_before": e.not_before}
            self.store.x("UPDATE jobs SET status='waiting', message=?, payload=?, attempts=attempts-1, updated_at=? "
                         "WHERE id=?", str(e)[:300], json.dumps(payload), time.time(), job["id"])
        except TransientError as e:
            if job["attempts"] < spec.max_attempts:
                self.store.x("UPDATE jobs SET status='queued', message=?, updated_at=? WHERE id=?",
                             f"Retrying after error: {e}", time.time(), job["id"])
                time.sleep(min(30, 2 ** job["attempts"]))
            else:
                self._fail(job, e)
        except Exception as e:  # noqa: BLE001 - surfaced to the user
            self._fail(job, e)

    def _fail(self, job: dict[str, Any], e: BaseException) -> None:
        log.error("job %s (%s) failed: %s", job["id"], job["kind"], e)
        self.store.x("UPDATE jobs SET status='failed', error=?, message=?, updated_at=? WHERE id=?",
                     f"{type(e).__name__}: {e}\n\n{traceback.format_exc()[-3000:]}", str(e)[:300], time.time(), job["id"])
