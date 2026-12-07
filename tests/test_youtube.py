"""YouTube uploads against a fake API client: privacy is always private and verified."""
import json

import pytest

from bookreader.youtube import client as ytc
from bookreader.youtube.client import PrivacyViolation, QuotaExhausted, Uploader


class Req:
    def __init__(self, fn):
        self.fn = fn

    def execute(self):
        return self.fn()


class InsertReq:
    def __init__(self, response):
        self.response = response

    def next_chunk(self):
        return None, self.response


class FakeYouTube:
    """Records every request body; the reported privacy of uploaded videos is configurable."""

    def __init__(self, reported_privacy="private"):
        self.reported_privacy = reported_privacy
        self.inserted, self.updates, self.created_playlists, self.items = [], [], [], []
        self.deleted: list[str] = []
        self.gone: set[str] = set()  # ids already deleted on YouTube by hand
        self.playlist_order: list[str] = []  # simulates YouTube's ordering by "position"
        self._n = 0

    # resource accessors -------------------------------------------------
    def videos(self):
        return self

    def playlists(self):
        return _Playlists(self)

    def playlistItems(self):
        return _Items(self)

    def channels(self):
        return _Channels()

    # videos() methods ---------------------------------------------------
    def insert(self, part, body, media_body):
        self._n += 1
        self.inserted.append(json.loads(json.dumps(body)))
        return InsertReq({"id": f"vid{self._n}"})

    def list(self, part, id):
        return Req(lambda: {"items": [{"id": i, "status": {"privacyStatus": self.reported_privacy,
                                                            "uploadStatus": "processed"}, "snippet": {}}
                                      for i in id.split(",")]})

    def update(self, part, body):
        self.updates.append(body)
        return Req(lambda: body)

    def delete(self, id):
        self.deleted.append(id)
        return Req(lambda: _gone() if id in self.gone else "")


class _Playlists:
    def __init__(self, yt):
        self.yt = yt

    def insert(self, part, body):
        self.yt.created_playlists.append(body)
        return Req(lambda: {"id": "PL1", "status": body["status"]})

    def list(self, part, id):
        return Req(lambda: {"items": [{"id": id, "status": {"privacyStatus": "private"}}]})

    def delete(self, id):
        self.yt.deleted.append(id)
        return Req(lambda: "")


def _gone():
    import httplib2
    from googleapiclient.errors import HttpError

    raise HttpError(httplib2.Response({"status": 404}), b'{"error": {"errors": [{"reason": "videoNotFound"}]}}')


class _Items:
    def __init__(self, yt):
        self.yt = yt

    def insert(self, part, body):
        self.yt.items.append(body)
        sn = body["snippet"]
        self.yt.playlist_order.insert(sn["position"], sn["resourceId"]["videoId"])
        return Req(lambda: {"id": f"PLI{len(self.yt.items)}"})

    def list(self, **kw):
        return Req(lambda: {"items": []})


class _Channels:
    def list(self, **kw):
        return Req(lambda: {"items": [{"id": "UC1", "snippet": {"title": "Me"},
                                       "contentDetails": {"relatedPlaylists": {"uploads": "UU1"}}}]})


@pytest.fixture
def ready(store, book, tmp_path):
    """Book with every selected chapter marked as having a finished video file."""
    chs = store.chapters(book, selected_only=True)
    for c in chs:
        f = tmp_path / f"ch{c['id']}.mp4"
        f.write_bytes(b"\x00" * 1024)
        store.update_chapter(c["id"], video_status="done", video_path=str(f), audio_signature="sig" + str(c["id"]),
                             title_ru=f"Глава {c['idx']}")
    store.update_book(book, title_ru="Дочь смотрителя маяка", author_ru="Тестовый Автор")
    return chs


def test_upload_is_private_verified_and_playlisted_in_order(store, ready):
    fake = FakeYouTube()
    up = Uploader(store, fake)
    for c in reversed(ready):  # even when uploaded out of order...
        up.upload_chapter(c["id"])
    assert len(fake.inserted) == len(ready)
    for body in fake.inserted:
        assert body["status"]["privacyStatus"] == "private"
        assert "<" not in body["snippet"]["title"]
    assert len(fake.created_playlists) == 1 and fake.created_playlists[0]["status"]["privacyStatus"] == "private"
    for c in ready:
        row = store.chapter(c["id"])
        assert row["upload_status"] == "done" and row["youtube_video_id"] and row["playlist_item_id"]
    assert store.quota_used_today() >= 1600 * len(ready)
    assert fake.playlist_order == [store.chapter(c["id"])["youtube_video_id"] for c in ready]


def test_already_uploaded_chapter_is_not_reuploaded(store, ready):
    fake = FakeYouTube()
    up = Uploader(store, fake)
    up.upload_chapter(ready[0]["id"])
    up.upload_chapter(ready[0]["id"])
    assert len(fake.inserted) == 1


def test_public_report_raises_privacy_violation_and_tries_to_fix(store, ready):
    fake = FakeYouTube(reported_privacy="public")
    with pytest.raises(PrivacyViolation):
        Uploader(store, fake).upload_chapter(ready[0]["id"])
    assert fake.updates and fake.updates[0]["status"]["privacyStatus"] == "private"
    row = store.chapter(ready[0]["id"])
    assert row["upload_status"] == "privacy-error" and "not private" in row["upload_error"]


def test_non_private_setting_is_refused(store, ready):
    store.x("INSERT OR REPLACE INTO settings(key, value) VALUES('youtube_privacy', '\"unlisted\"')")
    fake = FakeYouTube()
    with pytest.raises(PrivacyViolation):
        Uploader(store, fake).upload_chapter(ready[0]["id"])
    assert fake.inserted == []


def test_quota_checked_before_upload(store, ready):
    store.save_settings({"youtube_daily_quota": 1000})
    fake = FakeYouTube()
    with pytest.raises(QuotaExhausted):
        Uploader(store, fake).upload_chapter(ready[0]["id"])
    assert fake.inserted == []


def test_no_code_path_sends_another_privacy_value():
    src = open(ytc.__file__, encoding="utf-8").read()
    for bad in ('"public"', "'public'", '"unlisted"', "'unlisted'"):
        assert bad not in src


def test_delete_uploads_of_chapters_and_book(store, ready):
    fake = FakeYouTube()
    up = Uploader(store, fake)
    for c in ready:
        up.upload_chapter(c["id"])
    first = store.chapter(ready[0]["id"])["youtube_video_id"]
    assert up.delete_book_uploads(store.book(ready[0]["book_id"])["id"], [ready[0]["id"]]) == 1
    assert fake.deleted == [first]
    row = store.chapter(ready[0]["id"])
    assert row["youtube_video_id"] == "" and row["upload_status"] == "pending"
    assert store.book(ready[0]["book_id"])["youtube_playlist_id"] == "PL1"  # a chapter scope keeps the playlist

    fake.gone.add(store.chapter(ready[1]["id"])["youtube_video_id"])  # removed on youtube.com already
    n = up.delete_book_uploads(ready[0]["book_id"])
    assert n == len(ready) - 2  # the vanished one is not counted, and it is not an error
    assert "PL1" in fake.deleted and store.book(ready[0]["book_id"])["youtube_playlist_id"] == ""
    assert all(not store.chapter(c["id"])["youtube_video_id"] for c in ready)
    assert store.quota_used_today() >= 1600 * len(ready) + 50 * (len(ready) + 1)
    # deleting never re-uploads or changes privacy of anything
    assert all(u["status"]["privacyStatus"] == "private" for u in fake.updates if "status" in u)
