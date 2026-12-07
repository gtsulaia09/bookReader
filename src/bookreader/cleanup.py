"""What the library keeps on disk, the state of each book's audiobook, and how to remove anything.

Deleting is always explicit and scoped: a book, some of its chapters, or one kind of output
(translation, audio, videos, M4B, …). The original imported text is kept unless the chapter
or the whole book is removed. Nothing here touches YouTube; remote deletion lives in the
YouTube client and is only called when the user ticks it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .storage import Store

log = logging.getLogger(__name__)

BOOK_ITEMS = ("translation", "history", "analysis", "audio", "video", "m4b", "work", "reading")
CHAPTER_ITEMS = ("translation", "history", "audio", "video")
STORAGE_ITEMS = ("web_cache", "previews", "browser_sessions", "voices", "finished_jobs", "failed_jobs",
                 "web_imports", "leftovers")


# ---------------------------------------------------------------------------- sizes
def size_of(p: str | Path | None) -> int:
    if not p:
        return 0
    p = Path(p)
    try:
        if p.is_file():
            return p.stat().st_size
        if p.is_dir():
            return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())
    except OSError:
        pass
    return 0


def remove_path(p: str | Path | None) -> int:
    """Delete a file or folder; returns the bytes freed. Missing paths are fine."""
    if not p:
        return 0
    p = Path(p)
    n = size_of(p)
    try:
        if p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
        elif p.exists() or p.is_symlink():
            p.unlink()
    except OSError:
        return 0
    return n


def owned_roots(store: Store) -> list[Path]:
    """Folders BookReader writes to. Nothing outside them is ever deleted, whatever the database says."""
    roots = [store.paths.root.resolve()]
    out = store.settings().output_dir
    if out:
        roots.append(Path(out).expanduser().resolve())
    return roots


def remove_owned(store: Store, p: str | Path | None) -> int:
    """remove_path, but only for paths inside BookReader's own folders."""
    if not p:
        return 0
    target = Path(p).expanduser().resolve()
    if not any(target.is_relative_to(r) and target != r for r in owned_roots(store)):
        log.warning("Not deleting %s: outside BookReader's folders", target)
        return 0
    return remove_path(target)


def card_path(store: Store, ch: dict[str, Any]) -> Path | None:
    if not ch["video_path"]:
        return None
    return Path(ch["video_path"]).parent / f"card-{store.chapter_number(ch):03d}.png"


def book_dirs(store: Store, book_id: int) -> list[Path]:
    """The book's folder under the current output folder and under the default one (they differ after
    the output folder setting was changed)."""
    dirs = []
    for base in {Path(store.settings().output_dir).expanduser() if store.settings().output_dir else store.paths.books,
                 store.paths.books}:
        d = base / f"book-{book_id:05d}"
        if d.exists() and d not in dirs:
            dirs.append(d)
    return dirs


# ---------------------------------------------------------------------------- audiobook (M4B)
def chapter_mark(c: dict[str, Any]) -> str:
    """Fingerprint of one chapter as it appears in the M4B: its audio and its chapter-marker title."""
    return hashlib.sha256(f"{c['audio_signature']}:{c['title_ru'] or c['title']}".encode()).hexdigest()[:16]


def audiobook_status(store: Store, book_id: int) -> dict[str, Any]:
    """State of the single-file audiobook.

    none      no file yet
    building  an M4B job is queued or running
    ready     the file holds every selected chapter as currently narrated
    partial   chapters are missing from it (not narrated when it was built, or narrated since)
    stale     a chapter in it was re-narrated or renamed, or removed from the book, after it was built
    Deleting chapter audio to save space does not make a finished M4B stale: the file is self-contained."""
    book = store.book(book_id)
    assert book
    selected = store.chapters(book_id, selected_only=True)
    narrated = [c for c in selected if c["audio_status"] == "done" and c["audio_path"] and Path(c["audio_path"]).exists()]
    info = json.loads(book.get("m4b_info") or "{}")
    parts: dict[str, str] = info.get("parts", {})
    path = Path(book["m4b_path"]) if book["m4b_path"] else None
    exists = bool(path and path.exists())
    job = store.q1("SELECT status FROM jobs WHERE book_id=? AND kind='m4b_book' AND status IN ('queued','running') "
                   "ORDER BY id DESC LIMIT 1", book_id)
    out: dict[str, Any] = {
        "state": "none", "path": str(path) if exists else "", "file_name": path.name if exists else "",
        "bytes": size_of(path) if exists else 0, "duration": info.get("duration", 0) if exists else 0,
        "chapters_in_file": len(parts) if exists else 0, "chapters_total": len(selected),
        "chapters_narrated": len(narrated), "built_at": info.get("built_at", 0) if exists else 0, "reason": "",
        "audio_bytes": sum(size_of(c["audio_path"]) for c in narrated),
        "audio_duration": round(sum(c["audio_duration"] for c in narrated), 1),
    }
    if job:
        out["state"] = "building"
        return out
    if not exists:
        return out
    if not parts:
        out["state"], out["reason"] = "stale", "Built by an earlier version of BookReader: rebuild it to be sure it is complete."
        return out
    ids = {str(c["id"]) for c in selected}
    changed = [c for c in narrated if str(c["id"]) in parts and parts[str(c["id"])] != chapter_mark(c)]
    gone = [k for k in parts if k not in ids]
    missing = [c for c in selected if str(c["id"]) not in parts]
    if changed or gone:
        bits = []
        if changed:
            bits.append(f"{len(changed)} chapter(s) were narrated again or renamed")
        if gone:
            bits.append(f"{len(gone)} chapter(s) in it were removed or excluded")
        out["state"], out["reason"] = "stale", "; ".join(bits).capitalize() + " after it was built."
    elif missing:
        ready = sum(1 for c in missing if c in narrated)
        out["state"] = "partial"
        out["reason"] = (f"Contains {len(parts)} of {len(selected)} chapters. "
                         + (f"{ready} more are narrated now: rebuild to add them." if ready
                            else "The rest are not narrated yet."))
    else:
        out["state"] = "ready"
    return out


def record_m4b(store: Store, book_id: int, path: Path, chapters: list[dict[str, Any]], duration: float) -> None:
    store.update_book(book_id, m4b_path=str(path), m4b_info=json.dumps({
        "parts": {str(c["id"]): chapter_mark(c) for c in chapters}, "duration": round(duration, 1),
        "built_at": time.time()}))


def book_inventory(store: Store, book_id: int) -> dict[str, Any]:
    book = store.book(book_id)
    assert book
    chs = store.chapters(book_id)
    per = []
    for c in chs:
        tr = store.q1("SELECT COUNT(*) n, SUM(edited) e FROM paragraphs WHERE chapter_id=? AND translation!=''", c["id"])
        hist = store.q1("SELECT COUNT(*) n FROM translation_history WHERE paragraph_id IN "
                        "(SELECT id FROM paragraphs WHERE chapter_id=?)", c["id"])["n"]
        per.append({
            "id": c["id"], "title": c["title"], "selected": bool(c["selected"]),
            "paragraphs_translated": tr["n"] or 0, "paragraphs_edited": tr["e"] or 0, "history": hist,
            "audio_bytes": size_of(c["audio_path"]), "audio_duration": c["audio_duration"] if c["audio_path"] else 0,
            "video_bytes": size_of(c["video_path"]) + size_of(card_path(store, c)),
            "youtube_video_id": c["youtube_video_id"],
        })
    dirs = book_dirs(store, book_id)
    work = sum(size_of(d / "work") for d in dirs)
    total = sum(size_of(d) for d in dirs)
    for p in (book["source_file"], book["cover_path"], book["m4b_path"]):  # files kept outside the book folder
        if p and not any(Path(p).is_relative_to(d) for d in dirs):
            total += size_of(p)
    return {
        "book_id": book_id, "folders": [str(d) for d in dirs], "total_bytes": total,
        "source": {"file": book["source_file"], "bytes": size_of(book["source_file"])},
        "translation": {"chapters": sum(1 for c in chs if c["translation_status"] != "pending"),
                        "paragraphs": sum(p["paragraphs_translated"] for p in per),
                        "edited": sum(p["paragraphs_edited"] for p in per),
                        "history": sum(p["history"] for p in per)},
        "analysis": {"done": book["analysis_status"] == "done",
                     "glossary": store.q1("SELECT COUNT(*) n FROM glossary WHERE book_id=?", book_id)["n"]},
        "audio": {"files": sum(1 for p in per if p["audio_bytes"]), "bytes": sum(p["audio_bytes"] for p in per),
                  "duration": round(sum(p["audio_duration"] for p in per), 1)},
        "video": {"files": sum(1 for p in per if p["video_bytes"]), "bytes": sum(p["video_bytes"] for p in per)},
        "m4b": audiobook_status(store, book_id),
        "work": {"bytes": work},
        "reading": {"bookmarks": store.q1("SELECT COUNT(*) n FROM bookmarks WHERE book_id=?", book_id)["n"],
                    "progress": bool(store.q1("SELECT 1 FROM reading_progress WHERE book_id=?", book_id))},
        "youtube": {"videos": sum(1 for p in per if p["youtube_video_id"]), "playlist": book["youtube_playlist_id"]},
        "chapters": per,
    }


# ---------------------------------------------------------------------------- removal
def _chapters_in_scope(store: Store, book_id: int, chapter_ids: list[int] | None) -> list[dict[str, Any]]:
    chs = store.chapters(book_id)
    if chapter_ids is None:
        return chs
    wanted = {int(i) for i in chapter_ids}
    return [c for c in chs if c["id"] in wanted]


def clear_book_items(store: Store, book_id: int, items: Iterable[str], chapter_ids: list[int] | None = None) -> dict[str, Any]:
    """Remove the chosen kinds of data for a book (or only some of its chapters). Original text stays."""
    items = set(items)
    unknown = items - set(BOOK_ITEMS)
    if unknown:
        raise ValueError(f"Unknown item(s): {', '.join(sorted(unknown))}")
    if chapter_ids is not None and items - set(CHAPTER_ITEMS):
        raise ValueError("Only translation, history, audio and video can be removed for single chapters.")
    book = store.book(book_id)
    assert book
    chs = _chapters_in_scope(store, book_id, chapter_ids)
    freed = 0
    ids = [c["id"] for c in chs]
    marks = ",".join("?" * len(ids)) or "NULL"

    if "history" in items:
        store.x(f"DELETE FROM translation_history WHERE paragraph_id IN (SELECT id FROM paragraphs WHERE chapter_id IN ({marks}))", *ids)
    if "translation" in items:
        with store.tx() as c:
            c.execute(f"UPDATE paragraphs SET translation='', translation_model='', edited=0, flags='[]' "
                      f"WHERE chapter_id IN ({marks})", ids)
            c.execute(f"UPDATE chapters SET translation_status='pending', translation_model='', validation_json='', "
                      f"review_status='pending', title_ru='', summary_en='' WHERE id IN ({marks})", ids)
    if "video" in items:
        for c in chs:
            freed += remove_owned(store, card_path(store, c)) + remove_owned(store, c["video_path"])
            store.update_chapter(c["id"], video_status="pending", video_path="")
    if "audio" in items:
        for c in chs:
            freed += remove_owned(store, c["audio_path"])
            for d in book_dirs(store, book_id):
                freed += remove_owned(store, d / "work" / f"ch{c['idx']:04d}")
            store.update_chapter(c["id"], audio_status="pending", audio_path="", audio_duration=0, audio_signature="")
    if "m4b" in items:
        freed += remove_owned(store, book["m4b_path"])
        store.update_book(book_id, m4b_path="", m4b_info="")
    if "work" in items:
        for d in book_dirs(store, book_id):
            freed += remove_owned(store, d / "work")
    if "analysis" in items:
        store.x("DELETE FROM glossary WHERE book_id=?", book_id)
        store.update_book(book_id, analysis_json="", analysis_status="pending")
    if "reading" in items:
        store.x("DELETE FROM bookmarks WHERE book_id=?", book_id)
        store.x("DELETE FROM reading_progress WHERE book_id=?", book_id)
    return {"freed_bytes": freed, "items": sorted(items), "chapters": len(chs)}


def delete_chapter(store: Store, chapter_id: int) -> int:
    """Remove a chapter completely: text, translation, audio, video. Returns bytes freed."""
    ch = store.chapter(chapter_id)
    assert ch
    freed = remove_owned(store, ch["audio_path"]) + remove_owned(store, ch["video_path"]) + remove_owned(store, card_path(store, ch))
    for d in book_dirs(store, ch["book_id"]):
        freed += remove_owned(store, d / "work" / f"ch{ch['idx']:04d}")
    store.x("DELETE FROM jobs WHERE chapter_id=? AND status NOT IN ('running','cancelling')", chapter_id)
    store.x("DELETE FROM chapters WHERE id=?", chapter_id)  # paragraphs, history, bookmarks cascade
    return freed


def delete_book(store: Store, book_id: int) -> int:
    book = store.book(book_id)
    assert book
    freed = 0
    for p in [book["source_file"], book["cover_path"], book["m4b_path"]] + \
             [x for c in store.chapters(book_id) for x in (c["audio_path"], c["video_path"])]:
        if p and not any(Path(p).is_relative_to(d) for d in book_dirs(store, book_id)):
            freed += remove_owned(store, p)
    for d in book_dirs(store, book_id):
        freed += remove_owned(store, d)
    store.x("DELETE FROM jobs WHERE book_id=? AND status NOT IN ('running','cancelling')", book_id)
    store.x("DELETE FROM pronunciations WHERE book_id=?", book_id)
    store.x("DELETE FROM web_imports WHERE book_id=?", book_id)
    store.x("DELETE FROM books WHERE id=?", book_id)  # chapters, paragraphs, glossary, bookmarks cascade
    return freed


# ---------------------------------------------------------------------------- whole library
def storage_overview(store: Store) -> dict[str, Any]:
    paths = store.paths
    books = []
    known = set()
    for b in store.q("SELECT id, title FROM books ORDER BY id"):
        dirs = book_dirs(store, b["id"])
        known.update(dirs)
        books.append({"id": b["id"], "title": b["title"], "bytes": sum(size_of(d) for d in dirs)})
    leftovers = [d for base in {paths.books, Path(store.settings().output_dir).expanduser() if store.settings().output_dir else paths.books}
                 if base.exists() for d in base.glob("book-*") if d.is_dir() and d not in known]
    sessions = sorted(p.parent.name for p in paths.browser_profiles.glob("*/storage_state.json"))
    jobs = {r["status"]: r["n"] for r in store.q("SELECT status, COUNT(*) n FROM jobs GROUP BY status")}
    return {
        "data_dir": str(paths.root), "total_bytes": size_of(paths.root),
        "database_bytes": sum(size_of(p) for p in paths.root.glob("library.sqlite3*")),
        "books": books,
        "web_cache": {"entries": store.q1("SELECT COUNT(*) n FROM web_cache")["n"], "bytes": size_of(paths.web_cache)},
        "previews": {"files": len(list(paths.cache.glob("preview-*"))), "bytes": sum(size_of(p) for p in paths.cache.glob("preview-*"))},
        "browser_sessions": {"sites": sessions, "bytes": size_of(paths.browser_profiles)},
        "voices": {"files": len([p for p in paths.voices.rglob("*") if p.is_file()]), "bytes": size_of(paths.voices)},
        "jobs": {"finished": jobs.get("done", 0) + jobs.get("cancelled", 0), "failed": jobs.get("failed", 0)},
        "web_imports": {"drafts": store.q1("SELECT COUNT(*) n FROM web_imports WHERE book_id IS NULL")["n"]},
        "leftovers": {"folders": [str(d) for d in leftovers], "bytes": sum(size_of(d) for d in leftovers)},
    }


def clear_storage(store: Store, items: Iterable[str]) -> dict[str, Any]:
    items = set(items)
    unknown = items - set(STORAGE_ITEMS)
    if unknown:
        raise ValueError(f"Unknown item(s): {', '.join(sorted(unknown))}")
    paths = store.paths
    freed = 0
    if "web_cache" in items:
        freed += remove_path(paths.web_cache)
        store.x("DELETE FROM web_cache")
    if "previews" in items:
        for p in paths.cache.glob("preview-*"):
            freed += remove_path(p)
    if "browser_sessions" in items:
        for p in paths.browser_profiles.iterdir() if paths.browser_profiles.exists() else []:
            freed += remove_path(p)
    if "voices" in items:
        for p in paths.voices.iterdir() if paths.voices.exists() else []:
            freed += remove_path(p)
    if "finished_jobs" in items:
        store.x("DELETE FROM jobs WHERE status IN ('done','cancelled')")
    if "failed_jobs" in items:
        store.x("DELETE FROM jobs WHERE status='failed'")
    if "web_imports" in items:
        store.x("DELETE FROM web_imports WHERE book_id IS NULL")
    if "leftovers" in items:
        for d in storage_overview(store)["leftovers"]["folders"]:
            freed += remove_path(d)
    paths.web_cache.mkdir(parents=True, exist_ok=True)  # the importer expects the folder to exist
    return {"freed_bytes": freed, "items": sorted(items)}
