"""Removing parts of a book, whole books and caches; the single-file audiobook's state; the guard that keeps
deletion inside BookReader's own folders."""
import json
import sqlite3
import threading
import time
import zipfile
from io import BytesIO

import pytest
from fastapi.testclient import TestClient

from bookreader import cleanup
from bookreader.config import AppPaths
from bookreader.ingest import import_file
from bookreader.pipeline import App
from bookreader.server import create_app
from bookreader.storage import Store
from tests.fixtures.make_books import make_txt

H = {"X-BookReader": "1"}


def narrate(store, book_id, chapters=None, sig="a"):
    """Pretend the chapters were narrated: a small audio file, a work folder and a signature each."""
    chs = chapters or store.chapters(book_id, selected_only=True)
    for c in chs:
        d = store.book_dir(book_id)
        f = d / "audio" / f"{c['idx']:03d}.mp3"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"\xff" * 2000)
        (d / "work" / f"ch{c['idx']:04d}").mkdir(parents=True, exist_ok=True)
        (d / "work" / f"ch{c['idx']:04d}" / "s1.wav").write_bytes(b"\x00" * 500)
        store.update_chapter(c["id"], audio_status="done", audio_path=str(f), audio_duration=60.0,
                             audio_signature=f"{sig}{c['id']}")
    return chs


def fake_m4b(store, book_id, chapters):
    out = store.book_dir(book_id) / "Книга.m4b"
    out.write_bytes(b"\x00" * 4000)
    cleanup.record_m4b(store, book_id, out, [store.chapter(c["id"]) for c in chapters], 60.0 * len(chapters))
    return out


def translate(store, chapter, text="Перевод.", edited=False):
    for p in store.paragraphs(chapter["id"]):
        store.set_translation(p["id"], text, "test-model", edited=edited)
    store.update_chapter(chapter["id"], translation_status="done", title_ru="Глава")


# ---------------------------------------------------------------------------- audiobook state
def test_audiobook_states(store, book):
    st = lambda: cleanup.audiobook_status(store, book)
    assert st()["state"] == "none"
    chs = store.chapters(book, selected_only=True)
    narrate(store, book, chs[:2])
    out = fake_m4b(store, book, chs[:2])
    s = st()
    assert s["state"] == "partial" and s["chapters_in_file"] == 2 and "not narrated yet" in s["reason"]

    narrate(store, book, chs[2:])
    s = st()
    assert s["state"] == "partial" and "more are narrated now" in s["reason"]

    fake_m4b(store, book, chs)
    s = st()
    assert s["state"] == "ready" and s["bytes"] == 4000 and s["file_name"] == out.name and s["duration"] == 240

    store.update_chapter(chs[1]["id"], audio_signature="re-narrated")
    assert st()["state"] == "stale"
    fake_m4b(store, book, chs)
    store.update_chapter(chs[1]["id"], title_ru="Новое название")  # chapter marks would be wrong
    assert st()["state"] == "stale"
    fake_m4b(store, book, chs)
    store.update_chapter(chs[3]["id"], selected=0)  # a chapter in the file is no longer part of the book
    s = st()
    assert s["state"] == "stale" and "removed or excluded" in s["reason"]


def test_removing_chapter_audio_keeps_a_finished_audiobook_ready(store, book):
    chs = narrate(store, book)
    fake_m4b(store, book, chs)
    cleanup.clear_book_items(store, book, ["audio", "video", "work"])
    s = cleanup.audiobook_status(store, book)
    assert s["state"] == "ready" and s["chapters_narrated"] == 0


def test_audiobook_from_an_earlier_version_asks_for_a_rebuild(store, book):
    out = store.book_dir(book) / "old.m4b"
    out.write_bytes(b"\x00" * 10)
    store.update_book(book, m4b_path=str(out))  # no m4b_info: built before it was recorded
    s = cleanup.audiobook_status(store, book)
    assert s["state"] == "stale" and "earlier version" in s["reason"]


def test_audiobook_building_while_job_queued(store, book):
    narrate(store, book)
    store.x("INSERT INTO jobs(kind, book_id, status, payload, created_at, updated_at) VALUES('m4b_book', ?, 'queued', '{}', 0, 0)", book)
    assert cleanup.audiobook_status(store, book)["state"] == "building"


# ---------------------------------------------------------------------------- removing parts
def test_inventory_and_clearing_each_part(store, book):
    chs = narrate(store, book)
    translate(store, chs[0], edited=True)
    translate(store, chs[0], text="Второй вариант.")  # creates history
    store.upsert_glossary(book, "Keeper", "Смотритель")
    store.update_book(book, analysis_status="done", analysis_json='{"genre": "x"}')
    store.x("INSERT INTO bookmarks(book_id, chapter_id, created_at) VALUES(?,?,0)", book, chs[0]["id"])
    fake_m4b(store, book, chs)

    inv = cleanup.book_inventory(store, book)
    n_paras = len(store.paragraphs(chs[0]["id"]))
    assert inv["translation"] == {"chapters": 1, "paragraphs": n_paras, "edited": 0, "history": n_paras}
    assert inv["audio"]["files"] == len(chs) and inv["audio"]["bytes"] == 2000 * len(chs)
    assert inv["work"]["bytes"] == 500 * len(chs)
    assert inv["analysis"] == {"done": True, "glossary": 1}
    assert inv["reading"]["bookmarks"] == 1

    r = cleanup.clear_book_items(store, book, ["audio"])
    assert r["freed_bytes"] == (2000 + 500) * len(chs)
    assert all(c["audio_status"] == "pending" and not c["audio_path"] for c in store.chapters(book, selected_only=True))
    assert not list((store.book_dir(book) / "audio").glob("*.mp3"))
    assert (store.book_dir(book) / "Книга.m4b").exists()  # the M4B is a separate item

    cleanup.clear_book_items(store, book, ["history", "translation", "analysis", "reading", "m4b"])
    assert store.q1("SELECT COUNT(*) n FROM translation_history")["n"] == 0
    assert all(not p["translation"] for p in store.paragraphs(chs[0]["id"]))
    ch0 = store.chapter(chs[0]["id"])
    assert ch0["translation_status"] == "pending" and ch0["title_ru"] == ""
    assert store.glossary(book) == [] and store.book(book)["analysis_status"] == "pending"
    assert store.q1("SELECT COUNT(*) n FROM bookmarks")["n"] == 0
    assert not (store.book_dir(book) / "Книга.m4b").exists() and store.book(book)["m4b_path"] == ""
    assert cleanup.audiobook_status(store, book)["state"] == "none"
    # the English original is never touched
    assert all(p["source"] for p in store.paragraphs(chs[0]["id"]))


def test_chapter_scope_touches_only_that_chapter(store, book):
    chs = narrate(store, book)
    for c in chs[:2]:
        translate(store, c)
    cleanup.clear_book_items(store, book, ["translation", "audio"], chapter_ids=[chs[0]["id"]])
    assert store.chapter(chs[0]["id"])["audio_status"] == "pending"
    assert store.chapter(chs[0]["id"])["translation_status"] == "pending"
    assert store.chapter(chs[1]["id"])["audio_status"] == "done"
    assert store.chapter(chs[1]["id"])["translation_status"] == "done"
    assert (store.book_dir(book) / "work" / f"ch{chs[1]['idx']:04d}").exists()
    with pytest.raises(ValueError):
        cleanup.clear_book_items(store, book, ["m4b"], chapter_ids=[chs[0]["id"]])
    with pytest.raises(ValueError):
        cleanup.clear_book_items(store, book, ["everything"])


def test_delete_chapter_and_book(store, book):
    chs = narrate(store, book)
    freed = cleanup.delete_chapter(store, chs[0]["id"])
    assert freed == 2500 and store.chapter(chs[0]["id"]) is None
    assert store.q1("SELECT COUNT(*) n FROM paragraphs WHERE chapter_id=?", chs[0]["id"])["n"] == 0
    folder = store.book_dir(book)
    assert store.delete_book(book) > 0
    assert not folder.exists() and store.book(book) is None
    assert store.q1("SELECT COUNT(*) n FROM chapters WHERE book_id=?", book)["n"] == 0


def test_nothing_outside_bookreader_folders_is_deleted(store, book, tmp_path):
    """Even if the database pointed at the user's own file, deleting the book must leave it alone."""
    precious = tmp_path / "Downloads" / "my-book.epub"
    precious.parent.mkdir()
    precious.write_bytes(b"original")
    ch = store.chapters(book)[0]
    store.update_book(book, source_file=str(precious), cover_path=str(precious))
    store.update_chapter(ch["id"], audio_path=str(precious), audio_status="done")
    cleanup.clear_book_items(store, book, ["audio"])
    store.delete_book(book)
    assert precious.read_bytes() == b"original"


def test_files_in_a_custom_output_folder_are_removed(store, book, tmp_path):
    out = tmp_path / "Audiobooks"
    store.save_settings({"output_dir": str(out)})
    f = out / "book" / "01.mp3"
    f.parent.mkdir(parents=True)
    f.write_bytes(b"\xff" * 100)
    ch = store.chapters(book)[0]
    store.update_chapter(ch["id"], audio_path=str(f), audio_status="done")
    assert cleanup.clear_book_items(store, book, ["audio"], chapter_ids=[ch["id"]])["freed_bytes"] == 100
    assert not f.exists()


# ---------------------------------------------------------------------------- library-wide
def test_storage_overview_and_clear(store, book):
    paths = store.paths
    (paths.cache / "preview-1.wav").write_bytes(b"\x00" * 300)
    (paths.browser_profiles / "example.org").mkdir(parents=True)
    (paths.browser_profiles / "example.org" / "storage_state.json").write_text("{}")
    leftover = paths.books / "book-09999"
    leftover.mkdir(parents=True)
    (leftover / "x.mp3").write_bytes(b"\x00" * 700)
    store.x("INSERT INTO web_imports(url, created_at, updated_at) VALUES('https://example.org', 0, 0)")
    store.x("INSERT INTO jobs(kind, status, payload, created_at, updated_at) VALUES('m4b_book', 'failed', '{}', 0, 0)")
    store.x("INSERT INTO jobs(kind, status, payload, created_at, updated_at) VALUES('m4b_book', 'done', '{}', 0, 0)")

    ov = cleanup.storage_overview(store)
    assert ov["previews"] == {"files": 1, "bytes": 300}
    assert ov["browser_sessions"]["sites"] == ["example.org"]
    assert ov["leftovers"]["folders"] == [str(leftover)] and ov["leftovers"]["bytes"] == 700
    assert ov["web_imports"]["drafts"] == 1 and ov["jobs"] == {"finished": 1, "failed": 1}
    assert [b["id"] for b in ov["books"]] == [book]

    r = cleanup.clear_storage(store, list(cleanup.STORAGE_ITEMS))
    assert r["freed_bytes"] >= 1000
    ov = cleanup.storage_overview(store)
    assert ov["previews"]["files"] == 0 and ov["browser_sessions"]["sites"] == [] and not leftover.exists()
    assert ov["web_imports"]["drafts"] == 0 and ov["jobs"] == {"finished": 0, "failed": 0}
    assert store.book(book) is not None  # books are never part of a cache clear
    with pytest.raises(ValueError):
        cleanup.clear_storage(store, ["books"])


def test_m4b_info_column_added_to_an_old_database(tmp_path):
    paths = AppPaths(tmp_path / "data")
    Store(paths)
    with sqlite3.connect(paths.root / "library.sqlite3") as db:
        db.execute("ALTER TABLE books DROP COLUMN m4b_info")
        assert "m4b_info" not in [r[1] for r in db.execute("PRAGMA table_info(books)")]
    store = Store(paths)
    assert "m4b_info" in [r["name"] for r in store.q("PRAGMA table_info(books)")]


# ---------------------------------------------------------------------------- pipeline
@pytest.fixture
def core(tmp_path):
    app = App(AppPaths(tmp_path / "data"), start_worker=False)
    src = tmp_path / "book.txt"
    make_txt(src)
    app.book_id = app.store.create_book(import_file(src))
    return app


def m4b_jobs(app):
    return app.store.q("SELECT status FROM jobs WHERE kind='m4b_book' AND book_id=?", app.book_id)


def test_audiobook_is_queued_when_the_last_chapter_is_narrated(core):
    s, b = core.store, core.book_id
    chs = s.chapters(b, selected_only=True)
    narrate(s, b, chs[:-1])
    core._maybe_queue_m4b(b)
    assert m4b_jobs(core) == []  # not every chapter has audio yet
    narrate(s, b, chs[-1:])
    s.x("INSERT INTO jobs(kind, book_id, chapter_id, status, payload, created_at, updated_at) "
        "VALUES('narrate_chapter', ?, ?, 'queued', '{}', 0, 0)", b, chs[0]["id"])
    core._maybe_queue_m4b(b)
    assert m4b_jobs(core) == []  # a narration is still waiting: build once, at the end
    s.x("DELETE FROM jobs")
    s.save_settings({"make_m4b": False})
    core._maybe_queue_m4b(b)
    assert m4b_jobs(core) == []
    s.save_settings({"make_m4b": True})
    core._maybe_queue_m4b(b)
    assert m4b_jobs(core) == [{"status": "queued"}]
    s.x("DELETE FROM jobs")
    fake_m4b(s, b, chs)
    core._maybe_queue_m4b(b)
    assert m4b_jobs(core) == []  # already up to date


def test_stop_jobs_cancels_and_waits_for_running_ones(core):
    s, b = core.store, core.book_id
    ch = s.chapters(b)[0]
    queued = core.queue.enqueue("narrate_chapter", b, ch["id"])
    s.x("INSERT INTO jobs(kind, book_id, chapter_id, status, payload, created_at, updated_at) "
        "VALUES('translate_chapter', ?, ?, 'running', '{}', 0, 0)", b, ch["id"])
    running = s.q1("SELECT id FROM jobs WHERE status='running'")["id"]
    with pytest.raises(RuntimeError):
        core.stop_jobs(b, timeout=0.5)  # nobody finishes the running job
    assert s.q1("SELECT status FROM jobs WHERE id=?", queued)["status"] == "cancelled"
    assert s.q1("SELECT status FROM jobs WHERE id=?", running)["status"] == "cancelling"

    def worker_notices():
        time.sleep(0.4)
        s.x("UPDATE jobs SET status='cancelled' WHERE id=?", running)
    threading.Thread(target=worker_notices).start()
    core.stop_jobs(b, timeout=5)  # returns once the worker has stopped it
    assert s.q1("SELECT status FROM jobs WHERE id=?", running)["status"] == "cancelled"


# ---------------------------------------------------------------------------- HTTP API
@pytest.fixture
def client(core):
    with TestClient(create_app(core), raise_server_exceptions=False) as c:
        c.core = core
        yield c


def test_api_files_cleanup_zip_and_deletes(client):
    s, b = client.core.store, client.core.book_id
    chs = narrate(s, b)
    inv = client.get(f"/api/books/{b}/files").json()
    assert inv["audio"]["files"] == len(chs)
    assert client.get(f"/api/books/{b}/audiobook").json()["state"] == "none"
    assert client.get(f"/api/books/{b}").json()["audiobook"]["chapters_narrated"] == len(chs)

    z = client.get(f"/api/books/{b}/download/audio.zip")
    assert z.status_code == 200 and "attachment" in z.headers["content-disposition"]
    assert len(zipfile.ZipFile(BytesIO(z.content)).namelist()) == len(chs)
    assert not list(s.paths.cache.glob("download-*"))  # the temporary ZIP is removed after sending

    assert client.post(f"/api/books/{b}/cleanup", json={"items": ["audio"]}).status_code == 403  # CSRF guard
    r = client.post(f"/api/books/{b}/cleanup", headers=H, json={"items": ["audio"], "chapter_ids": [chs[0]["id"]]})
    assert r.status_code == 200 and r.json()["freed_bytes"] == 2500 and r.json()["chapters"] == 1
    assert client.post(f"/api/books/{b}/cleanup", headers=H, json={"items": ["nope"]}).status_code == 400

    assert client.delete(f"/api/chapters/{chs[1]['id']}", headers=H).json()["freed_bytes"] == 2500
    assert client.get(f"/api/chapters/{chs[1]['id']}").status_code == 404

    job = client.core.queue.enqueue("narrate_chapter", b, chs[2]["id"])
    s.x("UPDATE jobs SET status='running' WHERE id=?", job)
    assert client.delete(f"/api/jobs/{job}", headers=H).status_code == 409
    s.x("UPDATE jobs SET status='done' WHERE id=?", job)
    assert client.delete(f"/api/jobs/{job}", headers=H).status_code == 200

    folder = s.book_dir(b)
    r = client.delete(f"/api/books/{b}", headers=H)
    assert r.status_code == 200 and r.json()["freed_bytes"] > 0 and r.json()["youtube_deleted"] == 0
    assert not folder.exists() and client.get(f"/api/books/{b}").status_code == 404


def test_api_storage_and_web_import_draft(client):
    s = client.core.store
    s.x("INSERT INTO web_imports(url, created_at, updated_at) VALUES('https://example.org', 0, 0)")
    iid = s.q1("SELECT id FROM web_imports")["id"]
    job = client.core.queue.enqueue("web_analyze", payload={"import_id": iid}, dedupe=False)
    st = client.get("/api/storage").json()
    assert st["web_imports"]["drafts"] == 1 and isinstance(st["models"], list)
    assert client.delete(f"/api/web-imports/{iid}", headers=H).status_code == 200
    assert s.q1("SELECT 1 FROM web_imports WHERE id=?", iid) is None
    assert s.q1("SELECT 1 FROM jobs WHERE id=?", job) is None
    r = client.post("/api/storage/clear", headers=H, json={"items": ["previews", "finished_jobs"]})
    assert r.status_code == 200 and r.json()["items"] == ["finished_jobs", "previews"]


def test_model_cannot_be_deleted_during_translation(client):
    s, b = client.core.store, client.core.book_id
    s.x("INSERT INTO jobs(kind, book_id, status, payload, created_at, updated_at) VALUES('translate_chapter', ?, 'running', '{}', 0, 0)", b)
    r = client.delete("/api/models", headers=H, params={"name": "bookreader-test-does-not-exist:0"})
    assert r.status_code == 409


def test_m4b_record_is_json(store, book):
    chs = narrate(store, book)
    fake_m4b(store, book, chs)
    info = json.loads(store.book(book)["m4b_info"])
    assert set(info) == {"parts", "duration", "built_at"} and len(info["parts"]) == len(chs)
