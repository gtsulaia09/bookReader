"""EPUB import using the book's own spine and table of contents.

DRM-protected EPUBs are detected and refused; no circumvention is attempted.
"""

from __future__ import annotations

import posixpath
import re
import zipfile
from pathlib import Path
from urllib.parse import unquote

import ebooklib
from ebooklib import epub

from ..document import BookDocument, SourceInfo
from .html_blocks import html_to_blocks
from .structure import HBlock, split_into_chapters


class DRMProtectedError(RuntimeError):
    pass


def _check_drm(path: Path) -> None:
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        if "META-INF/encryption.xml" in names:
            enc = z.read("META-INF/encryption.xml").decode("utf-8", "ignore")
            algos = re.findall(r'EncryptionMethod[^>]*Algorithm="([^"]+)"', enc)
            font_obfuscation = {"http://www.idpf.org/2008/embedding", "http://ns.adobe.com/pdf/enc#RC"}
            if any(a not in font_obfuscation for a in algos):
                raise DRMProtectedError("This EPUB is DRM-protected. BookReader does not remove DRM.")
        if "META-INF/rights.xml" in names:
            raise DRMProtectedError("This EPUB carries a DRM rights file. BookReader does not remove DRM.")


def _flatten_toc(toc, out: list[tuple[str, str]], depth: int = 0, max_depth: int = 1) -> None:
    for entry in toc:
        if isinstance(entry, tuple) and len(entry) == 2:
            section, children = entry
            href = getattr(section, "href", "") or ""
            title = getattr(section, "title", "") or ""
            if href:
                out.append((href, title))
            if depth + 1 <= max_depth:
                _flatten_toc(children, out, depth + 1, max_depth)
        else:
            href = getattr(entry, "href", "") or ""
            title = getattr(entry, "title", "") or ""
            if href:
                out.append((href, title))


def import_epub(path: Path) -> BookDocument:
    _check_drm(path)
    book = epub.read_epub(str(path), options={"ignore_ncx": False})

    def meta(field: str) -> str:
        vals = book.get_metadata("DC", field)
        return str(vals[0][0]).strip() if vals else ""

    title = meta("title") or path.stem
    authors = [str(v[0]).strip() for v in book.get_metadata("DC", "creator")]
    description = meta("description")
    language = meta("language") or "en"

    # TOC -> {doc_href: [(fragment|None, title)]}. Use the top level, but if it
    # has fewer than 3 entries (e.g. "Part I", "Part II"), descend one level.
    flat: list[tuple[str, str]] = []
    _flatten_toc(book.toc, flat, max_depth=0)
    if len(flat) < 3:
        flat = []
        _flatten_toc(book.toc, flat, max_depth=1)
    cuts: dict[str, list[tuple[str | None, str]]] = {}
    for href, t in flat:
        href = unquote(href)
        doc, _, frag = href.partition("#")
        cuts.setdefault(posixpath.normpath(doc), []).append((frag or None, t.strip()))

    blocks: list[HBlock] = []
    for idref, _linear in book.spine:
        item = book.get_item_with_id(idref)
        if item is None or item.get_type() != ebooklib.ITEM_DOCUMENT or isinstance(item, epub.EpubNav):
            continue
        name = posixpath.normpath(unquote(item.get_name()))
        entries = cuts.get(name, [])
        anchors = {frag: t for frag, t in entries if frag}
        doc_blocks = html_to_blocks(item.get_content(), ref=name, anchors=anchors)
        file_title = next((t for frag, t in entries if frag is None), None)
        if file_title is not None and doc_blocks:
            if not doc_blocks[0].cut:
                doc_blocks[0].cut = True
                doc_blocks[0].cut_title = file_title
        blocks.extend(doc_blocks)

    chapters = split_into_chapters(blocks, default_title=title)

    cover, cover_mime = _find_cover(book)
    doc = BookDocument(
        title=title, author=", ".join(a for a in authors if a), chapters=chapters,
        source=SourceInfo(kind="epub", uri=str(path), method="epub-spine+toc" if cuts else "epub-spine+headings"),
        language=language[:2].lower(), description=_strip_html(description), cover=cover, cover_mime=cover_mime,
    )
    return doc


def _find_cover(book: epub.EpubBook) -> tuple[bytes | None, str]:
    for item in book.get_items():
        if item.get_type() == ebooklib.ITEM_COVER:
            return item.get_content(), item.media_type
    cover_id = None
    for meta_val, attrs in book.get_metadata("OPF", "cover"):
        cover_id = attrs.get("content") if isinstance(attrs, dict) else None
    if cover_id:
        item = book.get_item_with_id(cover_id)
        if item is not None:
            return item.get_content(), item.media_type
    for item in book.get_items_of_type(ebooklib.ITEM_IMAGE):
        if "cover" in item.get_name().lower():
            return item.get_content(), item.media_type
    return None, ""


def _strip_html(s: str) -> str:
    if "<" not in s:
        return s
    from bs4 import BeautifulSoup

    return BeautifulSoup(s, "lxml").get_text(" ", strip=True)
