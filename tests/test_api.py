"""HTTP API smoke tests through FastAPI's test client (no worker thread, no models)."""
import pytest
from fastapi.testclient import TestClient

from bookreader.config import AppPaths
from bookreader.pipeline import App
from bookreader.server import create_app
from tests.fixtures.make_books import build_all

H = {"X-BookReader": "1"}


@pytest.fixture
def client(tmp_path):
    core = App(AppPaths(tmp_path / "data"), start_worker=False)
    with TestClient(create_app(core), raise_server_exceptions=False) as c:
        c.core = core
        yield c


@pytest.fixture(scope="module")
def files(tmp_path_factory):
    return build_all(tmp_path_factory.mktemp("books"))


def upload(client, path, confirmed=True):
    with open(path, "rb") as f:
        return client.post("/api/books/import", headers=H, files={"file": (path.name, f)},
                           data={"rights_confirmed": "true" if confirmed else "false"})


def test_guards(client):
    assert client.post("/api/books/1/process", json={}).status_code == 403  # no CSRF header
    assert client.get("/api/books", headers={"host": "evil.example"}).status_code == 403  # DNS rebinding
    assert client.get("/api/books").status_code == 200


def test_import_requires_rights_confirmation(client, files):
    assert upload(client, files["epub"], confirmed=False).status_code in (400, 422)
    assert client.get("/api/books").json() == [] or client.get("/api/books").json().get("books") == []


def test_import_read_edit_search_bookmark(client, files):
    r = upload(client, files["epub"])
    assert r.status_code == 200, r.text
    bid = r.json()["id"]
    book = client.get(f"/api/books/{bid}").json()
    chapters = book["chapters"]
    body = [c for c in chapters if c["selected"]]
    assert len(body) == 4
    ch = client.get(f"/api/chapters/{body[1]['id']}").json()
    p = ch["paragraphs"][0]
    r = client.put(f"/api/paragraphs/{p['id']}", headers=H, json={"translation": "Смотритель поднялся на башню."})
    assert r.status_code == 200
    client.put(f"/api/paragraphs/{p['id']}", headers=H, json={"translation": "Смотритель взошёл на башню."})
    hist = client.get(f"/api/paragraphs/{p['id']}/history").json()
    assert any("поднялся" in (h.get("translation") or h.get("text") or "") for h in hist)  # replaced versions kept
    hits = client.get(f"/api/books/{bid}/search", params={"q": "lighthouse"}).json()
    assert hits
    assert client.post(f"/api/books/{bid}/bookmarks", headers=H,
                       json={"chapter_id": body[1]["id"], "paragraph_idx": 0, "note": "x"}).status_code == 200
    assert client.get(f"/api/books/{bid}/bookmarks").json()


def test_privacy_setting_cannot_be_changed(client):
    client.put("/api/settings", headers=H, json={"youtube_privacy": "public", "chunk_words": 300})
    s = client.get("/api/settings").json()
    assert s["youtube_privacy"] == "private" and s["chunk_words"] == 300


def test_reimport_of_translated_chapter_needs_confirmation(client, files):
    bid = upload(client, files["txt"]).json()["id"]
    ch = [c for c in client.get(f"/api/books/{bid}").json()["chapters"] if c["selected"]][0]
    client.core.store.update_chapter(ch["id"], translation_status="done")
    r = client.post(f"/api/chapters/{ch['id']}/reimport", headers=H, json={})
    assert r.status_code >= 400


def test_web_import_rejects_private_addresses(client):
    for url in ("http://127.0.0.1:8765/", "http://192.168.1.1/book", "file:///etc/passwd"):
        r = client.post("/api/web-imports", headers=H, json={"url": url, "rights_confirmed": True})
        assert r.status_code == 422, (url, r.text)
