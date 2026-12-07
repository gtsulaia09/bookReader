"""Project Gutenberg: prefer the official EPUB download over scraping HTML.

The EPUB carries a real table of contents, so it gives better chapter
boundaries than any HTML heuristic. Gutenberg books are public domain in the
USA; users elsewhere must check their local law (shown in the UI).
"""

from __future__ import annotations

import re
import tempfile
from pathlib import Path

from ...document import ChapterDoc
from ...document import strip_distribution_boilerplate
from ...ingest.epub import import_epub
from ..discovery import ChapterRef
from .base import BookPlan, WebContext, WebsiteAdapter

_ID = re.compile(r"gutenberg\.org/(?:ebooks/|cache/epub/|files/)(\d+)", re.I)


class GutenbergAdapter(WebsiteAdapter):
    name = "gutenberg"

    def detect(self, url: str) -> bool:
        return bool(_ID.search(url))

    def discover_book(self, url: str, ctx: WebContext) -> BookPlan:
        m = _ID.search(url)
        assert m
        book_id = m.group(1)
        epub_url = f"https://www.gutenberg.org/ebooks/{book_id}.epub3.images"
        res = ctx.fetcher.get(epub_url, allow_binary=True)
        if not res.body.startswith(b"PK"):
            raise RuntimeError("Project Gutenberg did not return an EPUB file for this book.")
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / f"pg{book_id}.epub"
            p.write_bytes(res.body)
            doc = strip_distribution_boilerplate(import_epub(p))
        for i, c in enumerate(doc.chapters):
            c.source_ref = f"{epub_url}#{i + 1}"
            c.extraction_method = "gutenberg-epub"
            # Gutenberg licence boilerplate is not part of the book
            if re.search(r"project gutenberg", c.title, re.I) or re.search(r"START OF (THE|THIS) PROJECT GUTENBERG", c.text[:400]):
                c.kind = "front"
        return BookPlan(url=f"https://www.gutenberg.org/ebooks/{book_id}", title=doc.title, author=doc.author,
                        description=doc.description, site_name="Project Gutenberg", cover_url="",
                        page_type="adapter", method="gutenberg-epub",
                        chapters=[ChapterRef(c.source_ref or epub_url, c.title) for c in doc.chapters],
                        inline=doc.chapters, cover_bytes=doc.cover)

    def extract_chapter(self, ref: ChapterRef, ctx: WebContext, refresh: bool = False) -> ChapterDoc:
        raise RuntimeError("Gutenberg chapters come from the EPUB; re-run discovery to refresh them.")
