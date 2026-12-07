"""Headless-browser rendering for JavaScript sites (Playwright + Chromium).

Used only when plain HTTP returns too little text. Bounded in every dimension:
one page per call, a hard timeout, a maximum number of scroll steps. Every
network request the page makes is checked against the SSRF rules, downloads
are refused, and heavy media is not loaded.

Sign-in: ``open_login_window`` opens a visible browser with a per-site profile
so the *user* signs in themselves; we only keep the resulting cookies
(``storage_state``) on disk with 0600 permissions. Passwords never pass through
BookReader, and CAPTCHAs are left for the user to solve in that window.
"""

from __future__ import annotations

import os
import re
import threading
from pathlib import Path
from urllib.parse import urlsplit

from .safety import UnsafeURLError, validate_url

_lock = threading.Lock()  # one browser at a time: memory matters on 16 GB

_COLLECT_JS = r"""
() => {
  const pick = () => {
    let best = null, bestScore = 0;
    for (const el of document.querySelectorAll('article, main, section, div, td')) {
      let s = 0;
      for (const c of el.children) if (c.tagName === 'P') s += c.innerText.length;
      if (s > bestScore) { best = el; bestScore = s; }
    }
    return best || document.body;
  };
  const root = pick();
  const out = [];
  for (const el of root.querySelectorAll('p, h1, h2, h3, h4, blockquote, li')) {
    if (el.closest('nav, header, footer, aside')) continue;
    const t = (el.innerText || '').trim();
    if (t) out.push(el.tagName + '\u0001' + t);
  }
  return out;
}
"""


def profile_dir(base: Path, url: str) -> Path:
    host = (urlsplit(url).hostname or "site").removeprefix("www.")
    d = base / re.sub(r"[^a-z0-9.-]", "_", host.lower())
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    return d


def playwright_available() -> bool:
    try:
        import playwright.sync_api  # noqa: F401
    except ImportError:
        return False
    return True


def render_page(url: str, *, profiles: Path, allow_private: bool = False, timeout_s: float = 30.0,
                max_scrolls: int = 40, wait_selector: str | None = None) -> tuple[str, str, list[str]]:
    """Render ``url``; return (final_url, html, paragraphs collected while scrolling).

    The paragraph snapshots let us recover text from virtualised "infinite"
    readers that unmount earlier content; duplicates across snapshots are merged
    in order.
    """
    from playwright.sync_api import Error as PWError
    from playwright.sync_api import sync_playwright

    validate_url(url, allow_private)
    state = profile_dir(profiles, url) / "storage_state.json"
    with _lock, sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, args=["--disable-dev-shm-usage"])
        try:
            context = browser.new_context(
                accept_downloads=False, java_script_enabled=True, service_workers="block",
                storage_state=str(state) if state.exists() else None,
                user_agent=None, locale="en-US",
            )

            def guard(route):
                req = route.request
                if req.resource_type in ("image", "media", "font"):
                    return route.abort()
                if req.url.startswith(("data:", "blob:")):
                    return route.continue_()
                try:
                    validate_url(req.url, allow_private)
                except UnsafeURLError:
                    return route.abort()
                return route.continue_()

            context.route("**/*", guard)
            page = context.new_page()
            page.set_default_timeout(timeout_s * 1000)
            page.goto(url, wait_until="domcontentloaded", timeout=timeout_s * 1000)
            try:
                page.wait_for_load_state("networkidle", timeout=min(10_000, timeout_s * 1000))
            except PWError:
                pass  # long-polling sites never go idle; continue with what we have
            if wait_selector:
                page.wait_for_selector(wait_selector, timeout=timeout_s * 1000)

            seen: set[str] = set()
            ordered: list[str] = []

            def snapshot() -> int:
                added = 0
                for item in page.evaluate(_COLLECT_JS):
                    if item not in seen:
                        seen.add(item)
                        ordered.append(item)
                        added += 1
                return added

            snapshot()
            last_height = 0
            stable = 0
            for _ in range(max_scrolls):
                height = page.evaluate("() => document.scrollingElement ? document.scrollingElement.scrollHeight : document.body.scrollHeight")
                page.mouse.wheel(0, 2400)
                page.wait_for_timeout(450)
                added = snapshot()
                if height == last_height and added == 0:
                    stable += 1
                    if stable >= 3:
                        break  # fully loaded: height stopped growing and nothing new appeared
                else:
                    stable = 0
                last_height = height
            html = page.content()
            final_url = page.url
            paragraphs = [s.split("\u0001", 1)[1] for s in ordered]
            context.close()
            return final_url, html, paragraphs
        finally:
            browser.close()


def open_login_window(url: str, *, profiles: Path, timeout_s: float = 600) -> Path:
    """Open a visible browser for the user to sign in; save cookies when they close it."""
    from playwright.sync_api import sync_playwright

    validate_url(url)
    pdir = profile_dir(profiles, url)
    state = pdir / "storage_state.json"
    with _lock, sync_playwright() as pw:
        browser = pw.chromium.launch(headless=False)
        context = browser.new_context(storage_state=str(state) if state.exists() else None, accept_downloads=False)
        page = context.new_page()
        page.goto(url)
        try:
            page.wait_for_event("close", timeout=timeout_s * 1000)
        except Exception:  # noqa: BLE001 - timeout or browser closed by the user
            pass
        try:
            context.storage_state(path=str(state))
            os.chmod(state, 0o600)
        finally:
            browser.close()
    return state


def forget_login(url: str, *, profiles: Path) -> None:
    state = profile_dir(profiles, url) / "storage_state.json"
    if state.exists():
        state.unlink()
