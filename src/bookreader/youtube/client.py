"""YouTube Data API v3: OAuth (installed-app flow), private uploads, private playlists.

Safety rules enforced here, not in the UI:
- Every upload is sent with ``privacyStatus="private"``. There is no code path that
  sends anything else, and no fallback to another privacy setting on failure.
- After upload the video is re-read from the API; if YouTube reports any status
  other than private, the app tries to set it private and, either way, records a
  loud error for the user.
- OAuth tokens live in the macOS Keychain (``keyring``); the client secret JSON
  stays in the user's data folder and is never logged or uploaded.
"""

from __future__ import annotations

import json
import random
import time
from pathlib import Path
from typing import Any, Callable

import keyring

from ..storage import Store

SCOPES = ["https://www.googleapis.com/auth/youtube"]
KEYRING_SERVICE = "BookReader YouTube"
KEYRING_USER = "oauth-credentials"
PRIVACY = "private"
QUOTA = {"insert": None, "list": 1, "playlist_insert": 50, "playlist_item_insert": 50, "update": 50, "delete": 50}
RETRIABLE_STATUS = {500, 502, 503, 504}


class YouTubeError(RuntimeError):
    pass


class NotConnected(YouTubeError):
    pass


class QuotaExhausted(YouTubeError):
    pass


class PrivacyViolation(YouTubeError):
    pass


# ---------------------------------------------------------------------- auth
def remove_client_secret(store: Store) -> None:
    store.paths.youtube_client_secret.unlink(missing_ok=True)


def has_client_secret(store: Store) -> bool:
    return store.paths.youtube_client_secret.exists()


def save_client_secret(store: Store, raw: bytes) -> None:
    data = json.loads(raw)
    if "installed" not in data:
        raise YouTubeError("This is not a Desktop-app OAuth client. In Google Cloud Console create an OAuth client "
                           "ID of type 'Desktop app' and download its JSON.")
    p = store.paths.youtube_client_secret
    p.write_bytes(raw)
    p.chmod(0o600)


def _load_creds():
    from google.oauth2.credentials import Credentials

    raw = keyring.get_password(KEYRING_SERVICE, KEYRING_USER)
    if not raw:
        return None
    return Credentials.from_authorized_user_info(json.loads(raw), SCOPES)


def _save_creds(creds) -> None:
    keyring.set_password(KEYRING_SERVICE, KEYRING_USER, creds.to_json())


def connect(store: Store, open_browser: bool = True) -> dict[str, Any]:
    """Run Google's consent flow in the user's browser (loopback redirect). We never see the password."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    if not has_client_secret(store):
        raise NotConnected("Add your OAuth client JSON first (Settings → YouTube).")
    flow = InstalledAppFlow.from_client_secrets_file(str(store.paths.youtube_client_secret), SCOPES)
    creds = flow.run_local_server(host="127.0.0.1", port=0, open_browser=open_browser, access_type="offline",
                                  prompt="consent", authorization_prompt_message="",
                                  success_message="BookReader is connected to YouTube. You can close this tab.")
    _save_creds(creds)
    return channel_info(service(store))


def disconnect() -> None:
    creds = _load_creds()
    if creds is not None:
        try:
            import httpx

            httpx.post("https://oauth2.googleapis.com/revoke", params={"token": creds.refresh_token or creds.token},
                       timeout=10)
        except Exception:  # noqa: BLE001 - revoking is best effort; the local token is removed regardless
            pass
    try:
        keyring.delete_password(KEYRING_SERVICE, KEYRING_USER)
    except keyring.errors.PasswordDeleteError:
        pass


def service(store: Store):
    from google.auth.transport.requests import Request
    from googleapiclient.discovery import build

    creds = _load_creds()
    if creds is None:
        raise NotConnected("YouTube is not connected.")
    if not creds.valid:
        if creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
            except Exception as e:  # noqa: BLE001
                raise NotConnected(
                    f"The YouTube authorisation expired or was revoked ({e}). Reconnect in Settings. If your "
                    "Google Cloud app is in 'Testing' mode, Google expires its tokens after 7 days.") from e
            _save_creds(creds)
        else:
            raise NotConnected("YouTube authorisation is invalid. Reconnect in Settings.")
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def channel_info(yt) -> dict[str, Any]:
    r = yt.channels().list(part="snippet,contentDetails", mine=True).execute()
    items = r.get("items", [])
    if not items:
        raise YouTubeError("This Google account has no YouTube channel. Create one at youtube.com first.")
    it = items[0]
    return {"id": it["id"], "title": it["snippet"]["title"],
            "uploads_playlist": it.get("contentDetails", {}).get("relatedPlaylists", {}).get("uploads", "")}


def status(store: Store) -> dict[str, Any]:
    out: dict[str, Any] = {"client_secret": has_client_secret(store), "connected": False,
                           "quota_used_today": store.quota_used_today(),
                           "quota_limit": store.settings().youtube_daily_quota}
    if _load_creds() is None:
        return out
    try:
        out.update({"connected": True, "channel": channel_info(service(store))})
        store.add_quota(1)
    except YouTubeError as e:
        out["error"] = str(e)
    return out


# ---------------------------------------------------------------------- uploads
def _execute(req, retries: int = 6):
    from googleapiclient.errors import HttpError

    for attempt in range(retries):
        try:
            return req.execute()
        except HttpError as e:
            if e.resp.status in RETRIABLE_STATUS and attempt < retries - 1:
                time.sleep(min(60, 2 ** attempt + random.random()))
                continue
            _raise_api(e)
        except (ConnectionError, TimeoutError, OSError):
            if attempt < retries - 1:
                time.sleep(min(60, 2 ** attempt + random.random()))
                continue
            raise
    raise YouTubeError("YouTube request failed after retries")


def _raise_api(e) -> None:
    try:
        reason = json.loads(e.content)["error"]["errors"][0]["reason"]
    except Exception:  # noqa: BLE001
        reason = ""
    if reason in ("quotaExceeded", "dailyLimitExceeded", "rateLimitExceeded"):
        raise QuotaExhausted("YouTube API daily quota is used up. Uploads continue automatically after midnight "
                             "Pacific time.") from e
    if reason == "uploadLimitExceeded":
        raise QuotaExhausted("Your channel has hit YouTube's upload limit for now. Try again in 24 hours.") from e
    if reason in ("youtubeSignupRequired",):
        raise YouTubeError("This Google account has no YouTube channel yet.") from e
    raise YouTubeError(f"YouTube API error {e.resp.status} {reason}: {e}") from e


def upload_marker(book_id: int, chapter_id: int, content_sig: str) -> str:
    return f"[bookreader:{book_id}:{chapter_id}:{content_sig[:8]}]"


class Uploader:
    def __init__(self, store: Store, yt=None):
        self.store = store
        self._yt = yt

    @property
    def yt(self):
        if self._yt is None:
            self._yt = service(self.store)
        return self._yt

    def _charge(self, units: int) -> None:
        s = self.store.settings()
        if self.store.quota_used_today() + units > s.youtube_daily_quota:
            raise QuotaExhausted(f"Uploading needs {units} quota units; {self.store.quota_used_today()} of "
                                 f"{s.youtube_daily_quota} are already used today. The job resumes after midnight "
                                 "Pacific time.")
        self.store.add_quota(units)

    def verify_private(self, video_id: str) -> dict[str, Any]:
        self._charge(QUOTA["list"])
        r = _execute(self.yt.videos().list(part="status,snippet", id=video_id))
        items = r.get("items", [])
        if not items:
            raise YouTubeError(f"Uploaded video {video_id} could not be found on the channel.")
        st = items[0]["status"]
        if st.get("privacyStatus") != PRIVACY:
            # never leave a non-private video: try to fix, then fail loudly regardless
            try:
                self._charge(QUOTA["update"])
                _execute(self.yt.videos().update(part="status", body={"id": video_id, "status": {
                    "privacyStatus": PRIVACY, "selfDeclaredMadeForKids": False}}))
            except Exception:  # noqa: BLE001 - the violation below is raised either way
                pass
            raise PrivacyViolation(
                    f"YouTube reported video {video_id} as '{st.get('privacyStatus')}', not private. BookReader "
                    "tried to switch it to private; check it in YouTube Studio immediately.")
        return items[0]

    def _find_existing(self, marker: str) -> str | None:
        """Avoid duplicate uploads after a crash between upload and saving the id (1 quota unit per page)."""
        try:
            ch = channel_info(self.yt)
            self.store.add_quota(1)
        except YouTubeError:
            return None
        pl = ch.get("uploads_playlist")
        if not pl:
            return None
        self._charge(QUOTA["list"])
        r = _execute(self.yt.playlistItems().list(part="snippet", playlistId=pl, maxResults=50))
        for it in r.get("items", []):
            if marker in it["snippet"].get("description", ""):
                return it["snippet"]["resourceId"]["videoId"]
        return None

    def upload_chapter(self, chapter_id: int, progress: Callable[[float, str], None] = lambda f, m: None) -> str:
        from googleapiclient.http import MediaFileUpload

        s = self.store.settings()
        if s.youtube_privacy != PRIVACY:
            raise PrivacyViolation("Only private uploads are supported.")
        ch = self.store.chapter(chapter_id)
        assert ch
        book = self.store.book(ch["book_id"])
        assert book
        if ch["video_status"] != "done" or not Path(ch["video_path"]).exists():
            raise YouTubeError("Create the chapter video first.")
        num = self.store.chapter_number(ch)
        marker = upload_marker(book["id"], chapter_id, ch["audio_signature"] or "x")

        if ch["youtube_video_id"]:
            progress(0.5, "Already uploaded; verifying privacy")
            self.verify_private(ch["youtube_video_id"])
            self.store.update_chapter(chapter_id, upload_status="done", upload_error="")
            self.add_to_playlist(chapter_id)
            return ch["youtube_video_id"]

        existing = self._find_existing(marker)
        if existing:
            video_id = existing
        else:
            self._charge(s.youtube_upload_cost)
            book_title = book["title_ru"] or book["title"]
            author = book["author_ru"] or book["author"]
            title = f"{num:02d} — {ch['title_ru'] or ch['title']}"
            if len(title) > 100:
                title = title[:97] + "…"
            description = (f"{book_title}\n{author}\n\nАудиокнига на русском языке. Часть {num}: "
                           f"{ch['title_ru'] or ch['title']}.\n\nОригинал: {book['title']} — {book['author']}.\n"
                           f"Личная копия для прослушивания.\n\n{marker}")
            body = {
                "snippet": {"title": _clean(title), "description": _clean(description)[:4900], "categoryId": "27",
                            "defaultLanguage": "ru", "defaultAudioLanguage": "ru",
                            "tags": ["аудиокнига", "audiobook"]},
                "status": {"privacyStatus": PRIVACY, "selfDeclaredMadeForKids": False, "embeddable": False},
            }
            assert body["status"]["privacyStatus"] == "private"
            media = MediaFileUpload(ch["video_path"], mimetype="video/mp4", chunksize=8 * 1024 * 1024, resumable=True)
            req = self.yt.videos().insert(part="snippet,status", body=body, media_body=media)
            self.store.update_chapter(chapter_id, upload_status="running", upload_error="")
            response = None
            failures = 0
            from googleapiclient.errors import HttpError

            while response is None:
                try:
                    st, response = req.next_chunk()
                    failures = 0
                    if st:
                        progress(0.05 + 0.85 * st.progress(), f"Uploading {int(st.progress() * 100)}%")
                except HttpError as e:
                    if e.resp.status in RETRIABLE_STATUS and failures < 8:
                        failures += 1
                        time.sleep(min(64, 2 ** failures + random.random()))
                        continue
                    _raise_api(e)
                except (ConnectionError, TimeoutError, OSError):
                    if failures < 8:
                        failures += 1
                        time.sleep(min(64, 2 ** failures + random.random()))
                        continue  # resumable upload continues from the last acknowledged byte
                    raise
            video_id = response["id"]
            # Persist immediately so a crash during verification never causes a re-upload.
            self.store.update_chapter(chapter_id, youtube_video_id=video_id)
        self.store.update_chapter(chapter_id, youtube_video_id=video_id)
        progress(0.93, "Verifying that the video is private")
        try:
            self.verify_private(video_id)
        except PrivacyViolation as e:
            self.store.update_chapter(chapter_id, upload_status="privacy-error", upload_error=str(e))
            raise
        self.store.update_chapter(chapter_id, upload_status="done", upload_error="")
        progress(0.96, "Adding to the private playlist")
        try:
            self.add_to_playlist(chapter_id)
        except YouTubeError as e:
            self.store.update_chapter(chapter_id, upload_error=f"Uploaded privately, but playlist update failed: {e}")
        progress(1.0, "Uploaded (private)")
        return video_id

    # ---------------------------------------------------------------- playlists
    def ensure_playlist(self, book_id: int) -> str:
        book = self.store.book(book_id)
        assert book
        pid = book["youtube_playlist_id"]
        if pid:
            self._charge(QUOTA["list"])
            r = _execute(self.yt.playlists().list(part="status", id=pid))
            items = r.get("items", [])
            if items:
                if items[0]["status"]["privacyStatus"] != PRIVACY:
                    self._charge(QUOTA["update"])
                    _execute(self.yt.playlists().update(part="status,snippet", body={
                        "id": pid, "status": {"privacyStatus": PRIVACY},
                        "snippet": {"title": self._playlist_title(book)}}))
                return pid
        self._charge(QUOTA["playlist_insert"])
        r = _execute(self.yt.playlists().insert(part="snippet,status", body={
            "snippet": {"title": self._playlist_title(book), "defaultLanguage": "ru",
                        "description": f"{book['title']} — {book['author']}. Русская аудиокнига (личная копия)."},
            "status": {"privacyStatus": PRIVACY}}))
        if r.get("status", {}).get("privacyStatus", PRIVACY) != PRIVACY:
            raise PrivacyViolation("YouTube created the playlist with a non-private status.")
        pid = r["id"]
        self.store.update_book(book_id, youtube_playlist_id=pid)
        return pid

    @staticmethod
    def _playlist_title(book: dict) -> str:
        return _clean(f"{book['title_ru'] or book['title']} — аудиокнига")[:150]

    def add_to_playlist(self, chapter_id: int) -> None:
        ch = self.store.chapter(chapter_id)
        assert ch
        if ch["playlist_item_id"] or not ch["youtube_video_id"]:
            return
        pid = self.ensure_playlist(ch["book_id"])
        position = self.store.q1(
            "SELECT COUNT(*) AS n FROM chapters WHERE book_id=? AND selected=1 AND idx<? AND playlist_item_id!=''",
            ch["book_id"], ch["idx"])["n"]
        self._charge(QUOTA["playlist_item_insert"])
        r = _execute(self.yt.playlistItems().insert(part="snippet", body={"snippet": {
            "playlistId": pid, "position": int(position),
            "resourceId": {"kind": "youtube#video", "videoId": ch["youtube_video_id"]}}}))
        self.store.update_chapter(chapter_id, playlist_item_id=r["id"])

    # ---------------------------------------------------------------- removal (only on explicit request)
    def _delete(self, req) -> bool:
        """Execute a delete; a resource that is already gone counts as deleted."""
        from googleapiclient.errors import HttpError

        try:
            _execute(req)
        except YouTubeError as e:
            cause = e.__cause__
            if isinstance(cause, HttpError) and cause.resp.status == 404:
                return False
            raise
        return True

    def delete_video(self, chapter_id: int) -> bool:
        ch = self.store.chapter(chapter_id)
        assert ch
        if not ch["youtube_video_id"]:
            return False
        self._charge(QUOTA["delete"])
        existed = self._delete(self.yt.videos().delete(id=ch["youtube_video_id"]))
        self.store.update_chapter(chapter_id, youtube_video_id="", playlist_item_id="", upload_status="pending",
                                  upload_error="")
        return existed

    def delete_playlist(self, book_id: int) -> bool:
        book = self.store.book(book_id)
        assert book
        if not book["youtube_playlist_id"]:
            return False
        self._charge(QUOTA["delete"])
        existed = self._delete(self.yt.playlists().delete(id=book["youtube_playlist_id"]))
        self.store.update_book(book_id, youtube_playlist_id="")
        self.store.x("UPDATE chapters SET playlist_item_id='' WHERE book_id=?", book_id)
        return existed

    def delete_book_uploads(self, book_id: int, chapter_ids: list[int] | None = None) -> int:
        chs = [c for c in self.store.chapters(book_id) if c["youtube_video_id"]
               and (chapter_ids is None or c["id"] in chapter_ids)]
        n = sum(1 for c in chs if self.delete_video(c["id"]))
        if chapter_ids is None:
            self.delete_playlist(book_id)
        return n

    def sync_processing(self, book_id: int) -> list[dict[str, Any]]:
        """Read YouTube's processing state (e.g. rejected for length on unverified accounts)."""
        chs = [c for c in self.store.chapters(book_id, selected_only=True) if c["youtube_video_id"]]
        out = []
        for i in range(0, len(chs), 50):
            batch = chs[i:i + 50]
            self._charge(QUOTA["list"])
            r = _execute(self.yt.videos().list(part="status,processingDetails",
                                               id=",".join(c["youtube_video_id"] for c in batch)))
            found = {it["id"]: it for it in r.get("items", [])}
            for c in batch:
                it = found.get(c["youtube_video_id"])
                st = it["status"] if it else {}
                info = {"chapter_id": c["id"], "video_id": c["youtube_video_id"], "exists": bool(it),
                        "privacy": st.get("privacyStatus"), "upload_status": st.get("uploadStatus"),
                        "rejection": st.get("rejectionReason") or st.get("failureReason") or ""}
                if it and st.get("privacyStatus") != PRIVACY:
                    self.store.update_chapter(c["id"], upload_status="privacy-error",
                                              upload_error=f"Video is {st.get('privacyStatus')}! Make it private in YouTube Studio.")
                elif info["rejection"]:
                    msg = info["rejection"]
                    if msg == "length":
                        msg = ("YouTube rejected the video as too long. Verify your account (phone verification at "
                               "youtube.com/verify) to upload videos longer than 15 minutes, then re-upload.")
                    self.store.update_chapter(c["id"], upload_status="rejected", upload_error=msg)
                elif not it:
                    self.store.update_chapter(c["id"], upload_status="missing", youtube_video_id="", playlist_item_id="",
                                              upload_error="The video no longer exists on YouTube.")
                out.append(info)
        return out


def _clean(s: str) -> str:
    return s.replace("<", "‹").replace(">", "›")  # YouTube rejects angle brackets in titles/descriptions
