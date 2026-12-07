"""Internet Archive (archive.org): download the item's own book file instead of scraping the viewer.

Item pages show books in a JavaScript scan viewer with no readable text, so the
generic adapter cannot work there. Instead this adapter reads the public
metadata API (``/metadata/<identifier>``) and downloads the best file the item
offers for anyone to download, in this order:

1. an EPUB uploaded by the publisher (``source: original``)
2. a PDF uploaded by the publisher
3. Internet Archive's EPUB made from OCR (derivative)
4. Internet Archive's plain OCR text (``_djvu.txt``)

Each candidate is imported with the normal file importers and must contain a
real amount of text; otherwise the next one is tried.

Borrow-only books (Controlled Digital Lending) are protected by DRM and are
refused: BookReader never circumvents lending restrictions.
"""

from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path
from urllib.parse import quote

from ...document import BookDocument, ChapterDoc
from ...ingest import import_file
from ..discovery import ChapterRef
from ..fetch import AccessRestricted
from .base import BookPlan, WebContext, WebsiteAdapter

_ID = re.compile(r"^https?://(?:www\.)?archive\.org/(?:details|download|stream|embed)/([A-Za-z0-9._-]+)", re.I)
MIN_WORDS = 300


def _is(f: dict, fmt: str, source: str | None = None) -> bool:
    return f.get("format") == fmt and (source is None or f.get("source") == source)


def pick_files(files: list[dict]) -> list[tuple[dict, str, str]]:
    """Candidate downloads in order of preference: (file entry, file suffix, description)."""
    public = [f for f in files if str(f.get("private", "")).lower() != "true"]
    order: list[tuple[dict, str, str]] = []
    for f in public:
        if _is(f, "EPUB", "original") or (f["name"].lower().endswith(".epub") and f.get("source") == "original"):
            order.append((f, ".epub", "publisher's EPUB"))
    for f in public:
        if f.get("source") == "original" and f["name"].lower().endswith(".pdf"):
            order.append((f, ".pdf", "publisher's PDF"))
    for f in public:
        if _is(f, "EPUB", "derivative"):
            order.append((f, ".epub", "Internet Archive EPUB (made from OCR)"))
    for f in public:
        if _is(f, "DjVuTXT"):
            order.append((f, ".txt", "Internet Archive OCR text"))
    return order


def _first(v) -> str:
    if isinstance(v, list):
        return ", ".join(str(x) for x in v[:3])
    return str(v or "")


class ArchiveOrgAdapter(WebsiteAdapter):
    name = "archive.org"

    def detect(self, url: str) -> bool:
        return bool(_ID.match(url))

    def discover_book(self, url: str, ctx: WebContext) -> BookPlan:
        m = _ID.match(url)
        assert m
        ident = m.group(1)
        res = ctx.fetcher.get(f"https://archive.org/metadata/{ident}", allow_binary=True)
        data = json.loads(res.body or b"{}")
        meta = data.get("metadata") or {}
        if not meta:
            raise RuntimeError(f"Internet Archive has no item called “{ident}”.")
        if data.get("is_dark"):
            raise AccessRestricted("This Internet Archive item has been taken down or made unavailable.")
        if meta.get("mediatype") not in (None, "texts"):
            raise RuntimeError(f"This Internet Archive item is “{meta.get('mediatype')}”, not a book.")
        restricted = str(meta.get("access-restricted-item", "")).lower() == "true"

        candidates = pick_files(data.get("files") or [])
        if not candidates:
            if restricted:
                raise AccessRestricted(
                    "This book can only be borrowed from Internet Archive (Controlled Digital Lending). Borrowed "
                    "books are DRM-protected, and BookReader does not remove DRM. Use a copy you are allowed to "
                    "download.")
            raise RuntimeError("This Internet Archive item has no downloadable EPUB, PDF or text file.")

        warnings: list[str] = []
        doc: BookDocument | None = None
        used = ""
        file_url = ""
        for f, suffix, label in candidates:
            size = int(f.get("size") or 0)
            if size and size > ctx.fetcher.max_bytes:
                warnings.append(f"Skipped the {label} ({size / 1e6:.0f} MB): above the download size limit in Settings.")
                continue
            file_url = f"https://archive.org/download/{ident}/{quote(f['name'])}"
            try:
                body = ctx.fetcher.get(file_url, allow_binary=True).body
                with tempfile.TemporaryDirectory() as td:
                    p = Path(td) / f"book{suffix}"
                    p.write_bytes(body)
                    cand = import_file(p)
            except AccessRestricted:
                raise
            except Exception as e:  # noqa: BLE001 - try the next format
                warnings.append(f"The {label} could not be read: {e}")
                continue
            words = sum(c.word_count for c in cand.chapters if c.kind != "front")
            if words < MIN_WORDS:
                warnings.append(f"The {label} contains almost no text ({words} words); trying another format.")
                continue
            doc, used = cand, label
            break
        if doc is None:
            raise RuntimeError("None of this item's files contained readable text. " + " ".join(warnings))

        if "OCR" in used:
            warnings.append(f"Imported from the {used}: scanned text can contain recognition errors and "
                            "page headers. Check the chapters in the preview.")
        licence = meta.get("licenseurl") or ""
        if licence:
            warnings.append(f"Licence stated by the uploader: {licence}")
        for i, c in enumerate(doc.chapters):
            c.source_ref = f"{file_url}#{i + 1}"
            c.extraction_method = f"archive.org {used}"
        title = _first(meta.get("title")) or doc.title
        author = _first(meta.get("creator")) or doc.author
        desc = re.sub(r"<[^>]+>", " ", _first(meta.get("description")))
        return BookPlan(url=f"https://archive.org/details/{ident}", title=title, author=author,
                        description=" ".join(desc.split())[:2000] or doc.description, site_name="Internet Archive",
                        cover_url=f"https://archive.org/services/img/{ident}", page_type="adapter",
                        method=f"archive.org {used}",
                        chapters=[ChapterRef(c.source_ref or file_url, c.title) for c in doc.chapters],
                        inline=doc.chapters, warnings=warnings, cover_bytes=doc.cover)

    def extract_chapter(self, ref: ChapterRef, ctx: WebContext, refresh: bool = False) -> ChapterDoc:
        raise RuntimeError("Internet Archive chapters come from the downloaded book file; re-run discovery to refresh them.")
