"""Bounded, polite, cached HTTP fetching for the website importer."""

from __future__ import annotations

import hashlib
import threading
import time
import urllib.robotparser
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import httpx

from ..storage import Store
from .safety import UnsafeURLError, validate_url

USER_AGENT = "BookReaderImporter/0.1 (+personal offline reading; respects robots.txt)"
TEXT_TYPES = ("text/html", "application/xhtml+xml", "text/plain", "application/xml", "text/xml")
CAPTCHA_MARKERS = ("g-recaptcha", "h-captcha", "hcaptcha.com", "cf-challenge", "challenge-platform",
                   "cf_chl_opt", "Just a moment...", "Attention Required! | Cloudflare", "px-captcha",
                   "captcha-delivery.com", "turnstile")


class FetchError(RuntimeError):
    pass


class AccessRestricted(FetchError):
    """The site requires sign-in, blocks automated access, or shows a CAPTCHA. We never bypass these."""


class BlockedByRobots(AccessRestricted):
    pass


@dataclass
class FetchResult:
    url: str
    final_url: str
    status: int
    content_type: str
    body: bytes
    from_cache: bool = False
    method: str = "http"

    @property
    def text(self) -> str:
        ct = self.content_type.lower()
        enc = "utf-8"
        if "charset=" in ct:
            enc = ct.split("charset=")[-1].split(";")[0].strip() or "utf-8"
        try:
            return self.body.decode(enc, "replace")
        except LookupError:
            return self.body.decode("utf-8", "replace")

    @property
    def content_hash(self) -> str:
        return hashlib.sha256(self.body).hexdigest()


class Fetcher:
    def __init__(self, store: Store, *, timeout: float = 25.0, max_bytes: int = 15_000_000,
                 min_interval: float = 1.0, respect_robots: bool = True, allow_private: bool = False,
                 max_redirects: int = 6, cache_ttl: float = 7 * 86400, contact: str = ""):
        self.store = store
        self.timeout = timeout
        self.max_bytes = max_bytes
        self.min_interval = min_interval
        self.respect_robots = respect_robots
        self.allow_private = allow_private
        self.max_redirects = max_redirects
        self.cache_ttl = cache_ttl
        self._last: dict[str, float] = {}
        self._robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}
        self._lock = threading.Lock()
        self.client = httpx.Client(
            timeout=httpx.Timeout(timeout, connect=min(10.0, timeout)),
            follow_redirects=False,
            headers={"User-Agent": f"{USER_AGENT} {contact.strip()}".strip()[:200], "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5",
                     "Accept-Language": "en;q=1.0"},
            trust_env=False,
        )

    def close(self) -> None:
        self.client.close()

    # ---- politeness ---------------------------------------------------------------
    def _throttle(self, url: str) -> None:
        host = urlsplit(url).hostname or ""
        with self._lock:
            wait = self._last.get(host, 0) + self.min_interval - time.time()
            if wait > 0:
                time.sleep(wait)
            self._last[host] = time.time()

    def allowed_by_robots(self, url: str) -> bool:
        if not self.respect_robots:
            return True
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self._robots:
            rp: urllib.robotparser.RobotFileParser | None = urllib.robotparser.RobotFileParser()
            try:
                res = self._raw_get(origin + "/robots.txt", allow_binary=False, check_robots=False, max_bytes=500_000)
                if res.status >= 400:
                    rp = None  # no robots.txt: everything allowed
                else:
                    rp.parse(res.text.splitlines())
            except (FetchError, UnsafeURLError, httpx.HTTPError):
                rp = None
            self._robots[origin] = rp
        rp = self._robots[origin]
        return True if rp is None else rp.can_fetch("BookReaderImporter", url)

    # ---- fetching -------------------------------------------------------------------
    def get(self, url: str, *, use_cache: bool = True, allow_binary: bool = False) -> FetchResult:
        url = validate_url(url, self.allow_private)
        cached = self.store.q1("SELECT * FROM web_cache WHERE url=?", url) if use_cache else None
        if cached and time.time() - cached["fetched_at"] < self.cache_ttl:
            try:
                body = open(cached["body_path"], "rb").read()
                return FetchResult(url, cached["final_url"], cached["status"], cached["content_type"], body,
                                   from_cache=True, method=cached["method"])
            except OSError:
                pass
        res = self._raw_get(url, allow_binary=allow_binary, check_robots=True)
        if res.status >= 400:
            if res.status in (401, 402, 403, 407, 429, 451):
                hint = ""
                if any(d in url for d in ("wikisource.org", "wikipedia.org", "wikimedia.org")):
                    hint = (" Wikimedia sites require automated clients to identify themselves with contact "
                            "details: add a contact (e.g. your email) under Settings → Website import, then retry.")
                raise AccessRestricted(
                    f"{url} returned HTTP {res.status}. The site restricts access (sign-in, paywall or "
                    "anti-bot protection). BookReader will not bypass this; sign in through the controlled "
                    "browser if the site's terms allow it, or import the text manually." + hint)
            raise FetchError(f"{url} returned HTTP {res.status}")
        self._check_challenge(res)
        self.save_cache(url, res)
        return res

    def save_cache(self, url: str, res: FetchResult) -> None:
        h = res.content_hash
        path = self.store.paths.web_cache / f"{hashlib.sha256(url.encode()).hexdigest()}.bin"
        path.write_bytes(res.body)
        self.store.x(
            "INSERT INTO web_cache(url,final_url,status,content_type,body_path,content_hash,method,fetched_at) "
            "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(url) DO UPDATE SET final_url=excluded.final_url, "
            "status=excluded.status, content_type=excluded.content_type, body_path=excluded.body_path, "
            "content_hash=excluded.content_hash, method=excluded.method, fetched_at=excluded.fetched_at",
            url, res.final_url, res.status, res.content_type, str(path), h, res.method, time.time(),
        )

    @staticmethod
    def _check_challenge(res: FetchResult) -> None:
        if not res.content_type.startswith(("text/html", "application/xhtml")):
            return
        head = res.text[:60000]
        if any(m in head for m in CAPTCHA_MARKERS) and len(head) < 60000:
            raise AccessRestricted(
                f"{res.final_url} shows a CAPTCHA or bot challenge. BookReader does not bypass these. "
                "Open the page in your own browser and use manual import (paste text) instead.")

    def _raw_get(self, url: str, *, allow_binary: bool, check_robots: bool, max_bytes: int | None = None) -> FetchResult:
        limit = max_bytes or self.max_bytes
        current = url
        for _hop in range(self.max_redirects + 1):
            current = validate_url(current, self.allow_private)
            if check_robots and not self.allowed_by_robots(current):
                raise BlockedByRobots(
                    f"The site's robots.txt disallows automated access to {current}. "
                    "Use manual import, or disable robots.txt checking in Settings only if the site permits it.")
            self._throttle(current)
            try:
                with self.client.stream("GET", current) as r:
                    if r.status_code in (301, 302, 303, 307, 308):
                        loc = r.headers.get("location")
                        if not loc:
                            raise FetchError(f"Redirect without Location from {current}")
                        current = urljoin(current, loc)
                        continue
                    ctype = r.headers.get("content-type", "").lower()
                    if r.status_code < 400 and not allow_binary and ctype and not ctype.startswith(TEXT_TYPES):
                        raise FetchError(f"{current} is '{ctype}', not a web page.")
                    declared = int(r.headers.get("content-length") or 0)
                    if declared > limit:
                        raise FetchError(f"{current} is too large ({declared} bytes).")
                    chunks: list[bytes] = []
                    total = 0
                    for chunk in r.iter_bytes():
                        total += len(chunk)
                        if total > limit:
                            raise FetchError(f"{current} exceeded the {limit} byte download limit.")
                        chunks.append(chunk)
                    return FetchResult(url, current, r.status_code, ctype, b"".join(chunks))
            except httpx.TimeoutException as e:
                raise FetchError(f"Timed out fetching {current}") from e
            except httpx.HTTPError as e:
                raise FetchError(f"Network error fetching {current}: {e}") from e
        raise FetchError(f"Too many redirects starting at {url}")
