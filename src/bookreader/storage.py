"""SQLite persistence. All processing state lives here, so any stage can resume.

One connection per thread (sqlite3 objects are not shareable), WAL journal so
the web server can read while the worker writes.
"""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .config import AppPaths, Settings
from .document import BookDocument

SCHEMA = """
CREATE TABLE IF NOT EXISTS books (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    author TEXT NOT NULL DEFAULT '',
    title_ru TEXT NOT NULL DEFAULT '',
    author_ru TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    language TEXT NOT NULL DEFAULT 'en',
    target_language TEXT NOT NULL DEFAULT 'ru',
    source_kind TEXT NOT NULL,
    source_uri TEXT NOT NULL,
    source_file TEXT NOT NULL DEFAULT '',
    site_name TEXT NOT NULL DEFAULT '',
    extraction_method TEXT NOT NULL DEFAULT '',
    cover_path TEXT NOT NULL DEFAULT '',
    analysis_json TEXT NOT NULL DEFAULT '',
    analysis_status TEXT NOT NULL DEFAULT 'pending',
    rights_confirmed INTEGER NOT NULL DEFAULT 0,
    youtube_playlist_id TEXT NOT NULL DEFAULT '',
    m4b_path TEXT NOT NULL DEFAULT '',
    m4b_info TEXT NOT NULL DEFAULT '',
    import_warnings TEXT NOT NULL DEFAULT '[]',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS chapters (
    id INTEGER PRIMARY KEY,
    book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    idx INTEGER NOT NULL,
    title TEXT NOT NULL,
    title_ru TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'chapter',
    selected INTEGER NOT NULL DEFAULT 1,
    source_ref TEXT NOT NULL DEFAULT '',
    content_hash TEXT NOT NULL DEFAULT '',
    extraction_method TEXT NOT NULL DEFAULT '',
    extracted_at REAL NOT NULL DEFAULT 0,
    word_count INTEGER NOT NULL DEFAULT 0,
    summary_en TEXT NOT NULL DEFAULT '',
    translation_status TEXT NOT NULL DEFAULT 'pending',
    translation_model TEXT NOT NULL DEFAULT '',
    validation_json TEXT NOT NULL DEFAULT '',
    review_status TEXT NOT NULL DEFAULT 'pending',
    audio_status TEXT NOT NULL DEFAULT 'pending',
    audio_path TEXT NOT NULL DEFAULT '',
    audio_duration REAL NOT NULL DEFAULT 0,
    audio_signature TEXT NOT NULL DEFAULT '',
    video_status TEXT NOT NULL DEFAULT 'pending',
    video_path TEXT NOT NULL DEFAULT '',
    youtube_video_id TEXT NOT NULL DEFAULT '',
    upload_status TEXT NOT NULL DEFAULT 'pending',
    upload_error TEXT NOT NULL DEFAULT '',
    playlist_item_id TEXT NOT NULL DEFAULT '',
    warnings TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS ix_chapters_book ON chapters(book_id, idx);
CREATE TABLE IF NOT EXISTS paragraphs (
    id INTEGER PRIMARY KEY,
    chapter_id INTEGER NOT NULL REFERENCES chapters(id) ON DELETE CASCADE,
    idx INTEGER NOT NULL,
    kind TEXT NOT NULL DEFAULT 'p',
    source TEXT NOT NULL,
    translation TEXT NOT NULL DEFAULT '',
    translation_model TEXT NOT NULL DEFAULT '',
    edited INTEGER NOT NULL DEFAULT 0,
    flags TEXT NOT NULL DEFAULT '[]',
    updated_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_paragraphs_chapter ON paragraphs(chapter_id, idx);
CREATE TABLE IF NOT EXISTS translation_history (
    id INTEGER PRIMARY KEY,
    paragraph_id INTEGER NOT NULL REFERENCES paragraphs(id) ON DELETE CASCADE,
    translation TEXT NOT NULL,
    model TEXT NOT NULL DEFAULT '',
    edited INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS glossary (
    id INTEGER PRIMARY KEY,
    book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    term TEXT NOT NULL,
    translation TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'term',
    gender TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    locked INTEGER NOT NULL DEFAULT 0,
    UNIQUE(book_id, term)
);
CREATE TABLE IF NOT EXISTS pronunciations (
    id INTEGER PRIMARY KEY,
    book_id INTEGER,  -- NULL = global
    pattern TEXT NOT NULL,
    replacement TEXT NOT NULL,
    is_regex INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    book_id INTEGER,
    chapter_id INTEGER,
    status TEXT NOT NULL DEFAULT 'queued',
    progress REAL NOT NULL DEFAULT 0,
    message TEXT NOT NULL DEFAULT '',
    payload TEXT NOT NULL DEFAULT '{}',
    error TEXT NOT NULL DEFAULT '',
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_jobs_status ON jobs(status, id);
CREATE TABLE IF NOT EXISTS bookmarks (
    id INTEGER PRIMARY KEY,
    book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    chapter_id INTEGER NOT NULL REFERENCES chapters(id) ON DELETE CASCADE,
    paragraph_idx INTEGER NOT NULL DEFAULT 0,
    note TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS reading_progress (
    book_id INTEGER PRIMARY KEY REFERENCES books(id) ON DELETE CASCADE,
    chapter_id INTEGER NOT NULL,
    paragraph_idx INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS web_cache (
    url TEXT PRIMARY KEY,
    final_url TEXT NOT NULL,
    status INTEGER NOT NULL,
    content_type TEXT NOT NULL DEFAULT '',
    etag TEXT NOT NULL DEFAULT '',
    last_modified TEXT NOT NULL DEFAULT '',
    body_path TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    method TEXT NOT NULL DEFAULT 'http',
    fetched_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS youtube_quota (
    day TEXT PRIMARY KEY,
    used INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS web_imports (
    id INTEGER PRIMARY KEY,
    url TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    preview_json TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    book_id INTEGER,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
"""


def _row(r: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(r) if r is not None else None


class Store:
    def __init__(self, paths: AppPaths):
        self.paths = paths
        self._local = threading.local()
        self.conn.executescript(SCHEMA)
        self._migrate()

    def _migrate(self) -> None:
        """Add columns introduced after a library was created (SQLite has no IF NOT EXISTS for columns)."""
        added = {"books": {"m4b_info": "TEXT NOT NULL DEFAULT ''"}}
        for table, cols in added.items():
            have = {r["name"] for r in self.conn.execute(f"PRAGMA table_info({table})").fetchall()}
            for name, decl in cols.items():
                if name not in have:
                    self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")

    # ---- connection -------------------------------------------------------
    @property
    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            c = sqlite3.connect(self.paths.db, timeout=30, isolation_level=None)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA foreign_keys=ON")
            c.execute("PRAGMA synchronous=NORMAL")
            self._local.conn = c
        return c

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        c = self.conn
        c.execute("BEGIN IMMEDIATE")
        try:
            yield c
            c.execute("COMMIT")
        except BaseException:
            c.execute("ROLLBACK")
            raise

    def q(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def q1(self, sql: str, *args: Any) -> dict[str, Any] | None:
        return _row(self.conn.execute(sql, args).fetchone())

    def x(self, sql: str, *args: Any) -> int:
        cur = self.conn.execute(sql, args)
        return cur.lastrowid or cur.rowcount

    # ---- settings -----------------------------------------------------------
    def settings(self) -> Settings:
        rows = self.q("SELECT key, value FROM settings")
        return Settings.from_mapping({r["key"]: json.loads(r["value"]) for r in rows})

    def save_settings(self, values: dict[str, Any]) -> Settings:
        merged = {**json.loads(self.settings().to_json()), **values}
        s = Settings.from_mapping(merged)
        data = json.loads(s.to_json())
        with self.tx() as c:
            for k, v in data.items():
                c.execute(
                    "INSERT INTO settings(key,value) VALUES(?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (k, json.dumps(v)),
                )
        return s

    # ---- books --------------------------------------------------------------
    def create_book(self, doc: BookDocument, source_file: str = "", chapter_selection: list[bool] | None = None) -> int:
        now = time.time()
        with self.tx() as c:
            cur = c.execute(
                "INSERT INTO books(title,author,description,language,source_kind,source_uri,source_file,"
                "site_name,extraction_method,import_warnings,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (doc.title, doc.author, doc.description, doc.language, doc.source.kind, doc.source.uri,
                 source_file, doc.source.site_name, doc.source.method, json.dumps(doc.warnings), now, now),
            )
            book_id = int(cur.lastrowid)
            for i, ch in enumerate(doc.chapters):
                sel = 1 if chapter_selection is None else int(chapter_selection[i])
                if chapter_selection is None and _is_title_page(ch, doc):
                    sel = 0  # a near-empty page that only repeats the book's title
                if chapter_selection is None and ch.kind == "front":
                    sel = 0
                ccur = c.execute(
                    "INSERT INTO chapters(book_id,idx,title,kind,selected,source_ref,content_hash,"
                    "extraction_method,extracted_at,word_count,warnings) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (book_id, i, ch.title, ch.kind, sel, ch.source_ref or "", ch.content_hash,
                     ch.extraction_method, now, ch.word_count, json.dumps(ch.warnings)),
                )
                chapter_id = int(ccur.lastrowid)
                c.executemany(
                    "INSERT INTO paragraphs(chapter_id,idx,kind,source,updated_at) VALUES(?,?,?,?,?)",
                    [(chapter_id, j, b.kind, b.text, now) for j, b in enumerate(ch.blocks)],
                )
        if doc.cover:
            ext = {"image/png": ".png", "image/webp": ".webp", "image/gif": ".gif"}.get(doc.cover_mime, ".jpg")
            p = self.book_dir(book_id) / f"cover{ext}"
            p.write_bytes(doc.cover)
            self.x("UPDATE books SET cover_path=? WHERE id=?", str(p), book_id)
        return book_id

    def book_dir(self, book_id: int) -> Path:
        return self.paths.book_dir(book_id, self.settings().output_dir)

    def book(self, book_id: int) -> dict[str, Any] | None:
        return self.q1("SELECT * FROM books WHERE id=?", book_id)

    def books(self) -> list[dict[str, Any]]:
        return self.q(
            """SELECT b.*,
              (SELECT COUNT(*) FROM chapters c WHERE c.book_id=b.id AND c.selected=1) AS n_chapters,
              (SELECT COUNT(*) FROM chapters c WHERE c.book_id=b.id AND c.selected=1 AND c.translation_status='done') AS n_translated,
              (SELECT COUNT(*) FROM chapters c WHERE c.book_id=b.id AND c.selected=1 AND c.review_status='approved') AS n_reviewed,
              (SELECT COUNT(*) FROM chapters c WHERE c.book_id=b.id AND c.selected=1 AND c.audio_status='done') AS n_audio,
              (SELECT COUNT(*) FROM chapters c WHERE c.book_id=b.id AND c.selected=1 AND c.video_status='done') AS n_video,
              (SELECT COUNT(*) FROM chapters c WHERE c.book_id=b.id AND c.selected=1 AND c.upload_status='done') AS n_uploaded,
              (SELECT COALESCE(SUM(word_count),0) FROM chapters c WHERE c.book_id=b.id AND c.selected=1) AS words
            FROM books b ORDER BY b.updated_at DESC"""
        )

    def update_book(self, book_id: int, **fields: Any) -> None:
        if not fields:
            return
        fields["updated_at"] = time.time()
        cols = ", ".join(f"{k}=?" for k in fields)
        self.x(f"UPDATE books SET {cols} WHERE id=?", *fields.values(), book_id)

    def delete_book(self, book_id: int) -> int:
        """Remove the book, everything derived from it and its files. Returns bytes freed."""
        from .cleanup import delete_book

        return delete_book(self, book_id)

    # ---- chapters -----------------------------------------------------------
    def chapters(self, book_id: int, selected_only: bool = False) -> list[dict[str, Any]]:
        sql = "SELECT * FROM chapters WHERE book_id=?" + (" AND selected=1" if selected_only else "") + " ORDER BY idx"
        return self.q(sql, book_id)

    def chapter(self, chapter_id: int) -> dict[str, Any] | None:
        return self.q1("SELECT * FROM chapters WHERE id=?", chapter_id)

    def update_chapter(self, chapter_id: int, **fields: Any) -> None:
        if not fields:
            return
        cols = ", ".join(f"{k}=?" for k in fields)
        self.x(f"UPDATE chapters SET {cols} WHERE id=?", *fields.values(), chapter_id)
        ch = self.chapter(chapter_id)
        if ch:
            self.x("UPDATE books SET updated_at=? WHERE id=?", time.time(), ch["book_id"])

    def chapter_number(self, chapter: dict[str, Any]) -> int:
        """1-based position among the selected chapters (used for file names / YouTube titles)."""
        r = self.q1(
            "SELECT COUNT(*) AS n FROM chapters WHERE book_id=? AND selected=1 AND idx<=?",
            chapter["book_id"], chapter["idx"],
        )
        return int(r["n"]) if r else 0

    # ---- paragraphs -------------------------------------------------------
    def paragraphs(self, chapter_id: int) -> list[dict[str, Any]]:
        return self.q("SELECT * FROM paragraphs WHERE chapter_id=? ORDER BY idx", chapter_id)

    def set_translation(self, paragraph_id: int, text: str, model: str, edited: bool = False,
                        flags: list[str] | None = None) -> None:
        now = time.time()
        with self.tx() as c:
            old = c.execute("SELECT translation, translation_model, edited FROM paragraphs WHERE id=?",
                            (paragraph_id,)).fetchone()
            if old and old["translation"] and old["translation"] != text:
                c.execute(
                    "INSERT INTO translation_history(paragraph_id,translation,model,edited,created_at) VALUES(?,?,?,?,?)",
                    (paragraph_id, old["translation"], old["translation_model"], old["edited"], now),
                )
            c.execute(
                "UPDATE paragraphs SET translation=?, translation_model=?, edited=?, flags=?, updated_at=? WHERE id=?",
                (text, model, int(edited), json.dumps(flags or []), now, paragraph_id),
            )

    def set_flags(self, paragraph_id: int, flags: list[str]) -> None:
        self.x("UPDATE paragraphs SET flags=? WHERE id=?", json.dumps(flags), paragraph_id)

    # ---- glossary -----------------------------------------------------------
    def glossary(self, book_id: int) -> list[dict[str, Any]]:
        return self.q("SELECT * FROM glossary WHERE book_id=? ORDER BY category, term", book_id)

    def upsert_glossary(self, book_id: int, term: str, translation: str, category: str = "term",
                        gender: str = "", notes: str = "", locked: bool = False, overwrite: bool = False) -> None:
        term = term.strip()
        translation = translation.strip()
        if not term or not translation:
            return
        existing = self.q1("SELECT * FROM glossary WHERE book_id=? AND term=?", book_id, term)
        if existing:
            if existing["locked"] and not overwrite:
                return
            if overwrite or not existing["translation"]:
                self.x("UPDATE glossary SET translation=?, category=?, gender=?, notes=?, locked=? WHERE id=?",
                       translation, category, gender, notes, int(locked or existing["locked"]), existing["id"])
            return
        self.x("INSERT INTO glossary(book_id,term,translation,category,gender,notes,locked) VALUES(?,?,?,?,?,?,?)",
               book_id, term, translation, category, gender, notes, int(locked))

    # ---- pronunciation ----------------------------------------------------
    def pronunciations(self, book_id: int | None) -> list[dict[str, Any]]:
        return self.q("SELECT * FROM pronunciations WHERE book_id IS NULL OR book_id=? ORDER BY book_id IS NULL DESC, id",
                      book_id)

    # ---- youtube quota ------------------------------------------------------
    def quota_used_today(self) -> int:
        day = _pacific_day()
        r = self.q1("SELECT used FROM youtube_quota WHERE day=?", day)
        return int(r["used"]) if r else 0

    def add_quota(self, units: int) -> None:
        day = _pacific_day()
        self.x("INSERT INTO youtube_quota(day,used) VALUES(?,?) ON CONFLICT(day) DO UPDATE SET used=used+excluded.used",
               day, units)


def _pacific_day() -> str:
    """YouTube quotas reset at midnight Pacific time."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    return datetime.now(ZoneInfo("America/Los_Angeles")).strftime("%Y-%m-%d")


def _is_title_page(ch, doc) -> bool:
    norm = lambda t: re.sub(r"[\W_]+", " ", (t or "").lower()).strip()
    return ch.word_count < 120 and len(doc.chapters) > 2 and bool(norm(ch.title)) and (
        norm(ch.title) == norm(doc.title) or norm(doc.title).startswith(norm(ch.title)) or norm(ch.title).startswith(norm(doc.title)))
