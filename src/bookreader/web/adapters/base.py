"""Website adapter contract.

Adapters only turn a URL into chapters of text. They know nothing about
translation, speech or uploads; their output is converted to the same
``BookDocument`` that local files produce.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from ...document import ChapterDoc
from ...ingest.structure import HBlock
from ..discovery import ChapterRef
from ..extract import main_content, needs_javascript, page_links, page_meta
from ..fetch import Fetcher
from ..render import playwright_available, render_page


@dataclass
class LoadedPage:
    url: str
    final_url: str
    html: str
    method: str  # http | http-cache | browser
    js_paragraphs: list[str] = field(default_factory=list)


@dataclass
class BookPlan:
    url: str
    title: str
    author: str
    description: str
    site_name: str
    cover_url: str
    page_type: str  # toc | chapter | chain | book | jsonld | adapter
    method: str
    chapters: list[ChapterRef]
    inline: list[ChapterDoc] | None = None  # chapters already extracted (single-page books, EPUB downloads)
    warnings: list[str] = field(default_factory=list)
    cover_bytes: bytes | None = None


class WebContext:
    """Everything an adapter may use. Bounded by settings; cancellable."""

    def __init__(self, fetcher: Fetcher, profiles: Path, *, allow_private: bool = False, render_timeout: float = 30,
                 max_scrolls: int = 40, max_pages: int = 400, force_browser: bool = False,
                 progress: Callable[[float, str], None] | None = None):
        self.fetcher = fetcher
        self.profiles = profiles
        self.allow_private = allow_private
        self.render_timeout = render_timeout
        self.max_scrolls = max_scrolls
        self.max_pages = max_pages
        self.force_browser = force_browser
        self.progress = progress or (lambda f, m: None)
        self.pages_loaded = 0

    def load(self, url: str, *, refresh: bool = False, browser: bool | None = None) -> LoadedPage:
        self.pages_loaded += 1
        if self.pages_loaded > self.max_pages * 3:
            raise RuntimeError(f"Page budget exhausted ({self.max_pages * 3} requests). Raise the limit in Settings.")
        use_browser = self.force_browser if browser is None else browser
        if not use_browser:
            res = self.fetcher.get(url, use_cache=not refresh)
            html = res.text
            if res.method == "browser" and res.from_cache:
                return LoadedPage(url, res.final_url, html, "browser-cache")
            blocks, _, _ = main_content(html, res.final_url)
            if not needs_javascript(html, blocks):
                return LoadedPage(url, res.final_url, html, "http-cache" if res.from_cache else "http")
            if not playwright_available():
                return LoadedPage(url, res.final_url, html, "http")
        final_url, html, paras = render_page(url, profiles=self.profiles, allow_private=self.allow_private,
                                             timeout_s=self.render_timeout, max_scrolls=self.max_scrolls)
        from ..fetch import FetchResult

        self.fetcher.save_cache(url, FetchResult(url, final_url, 200, "text/html", html.encode(), method="browser"))
        return LoadedPage(url, final_url, html, "browser", paras)


def clean_title(title: str, site_name: str = "") -> str:
    t = " ".join((title or "").split())
    for sep in (" | ", " - ", " — ", " :: ", " · "):
        if sep in t:
            parts = [p.strip() for p in t.split(sep)]
            parts = [p for p in parts if p and p.lower() != site_name.lower() and not p.lower().endswith((".com", ".org", ".net"))]
            generic = re.compile(r"^((table of )?contents|index|home|chapters?|read online)$", re.I)
            if len(parts) > 1 and generic.match(parts[0]):
                parts = parts[1:]  # "Table of Contents · Crafting Interpreters" -> the book's name
            if parts:
                t = parts[0] if len(parts[0]) > 3 else sep.join(parts)
    return t.strip()


def blocks_from_page(page: LoadedPage, prefer_structure: bool = False) -> tuple[list[HBlock], str, list[str]]:
    blocks, method, warnings = main_content(page.html, page.final_url, prefer_structure=prefer_structure)
    if page.js_paragraphs:
        words_dom = sum(len(b.text.split()) for b in blocks)
        words_js = sum(len(p.split()) for p in page.js_paragraphs)
        if words_js > words_dom * 1.15:
            # virtualised reader: the scroll snapshots saw more text than the final DOM holds
            blocks = [HBlock("p", p) for p in page.js_paragraphs]
            method = "browser-scroll-snapshots"
            warnings = warnings + ["Content collected while scrolling a dynamic reader; check the preview"]
    return blocks, f"{page.method}+{method}", warnings


class WebsiteAdapter(ABC):
    name = "base"

    @abstractmethod
    def detect(self, url: str) -> bool: ...

    def validate(self, url: str) -> None:
        """Raise ValueError if this adapter cannot handle the URL."""

    def authenticate(self, url: str, ctx: WebContext) -> None:
        from ..render import open_login_window

        open_login_window(url, profiles=ctx.profiles)

    @abstractmethod
    def discover_book(self, url: str, ctx: WebContext) -> BookPlan: ...

    def discover_chapters(self, plan: BookPlan, ctx: WebContext) -> list[ChapterRef]:
        return plan.chapters

    @abstractmethod
    def extract_chapter(self, ref: ChapterRef, ctx: WebContext, refresh: bool = False) -> ChapterDoc: ...

    def normalize_content(self, chapter: ChapterDoc) -> ChapterDoc:
        from ...document import dedupe_blocks

        blocks, removed = dedupe_blocks(chapter.blocks)
        if removed:
            chapter.warnings.append(f"Removed {removed} repeated paragraph(s) (pagination overlap?)")
        # drop a leading heading that repeats the chapter title
        while blocks and blocks[0].kind == "h" and _same(blocks[0].text, chapter.title):
            blocks.pop(0)
        chapter.blocks = blocks
        return chapter

    def validate_extraction(self, chapters: list[ChapterDoc]) -> list[list[str]]:
        from .validation import validate_chapters

        return validate_chapters(chapters)


def _same(a: str, b: str) -> bool:
    return re.sub(r"\W+", "", a.lower()) == re.sub(r"\W+", "", b.lower())


__all__ = ["BookPlan", "LoadedPage", "WebContext", "WebsiteAdapter", "blocks_from_page", "clean_title",
           "page_links", "page_meta"]
