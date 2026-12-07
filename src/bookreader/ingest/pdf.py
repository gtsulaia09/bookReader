"""PDF import with reading-order reconstruction.

Steps: per-page text blocks with geometry -> drop running headers/footers and
page numbers (lines repeated across pages near the edges) -> column-aware
ordering -> paragraph re-joining across line and page breaks -> headings from
font size and the PDF outline -> chapters. Scanned pages can be OCR'd locally
with Tesseract when ``ocr=True``.
"""

from __future__ import annotations

import os
import re
import shutil
import statistics
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import pymupdf

from ..document import Block, BookDocument, ChapterDoc, SourceInfo, classify_title
from .structure import HBlock, looks_like_heading, split_into_chapters

_TERMINAL = tuple('.!?…:;"\'”’»)]—–')


@dataclass
class _Line:
    page: int
    text: str
    size: float
    bold: bool
    x0: float
    y0: float
    x1: float
    y1: float
    block: int


def _tessdata() -> str | None:
    for cand in (os.environ.get("TESSDATA_PREFIX"), "/opt/homebrew/share/tessdata", "/usr/local/share/tessdata"):
        if cand and Path(cand, "eng.traineddata").exists():
            return cand
    return None


def _page_lines(page: pymupdf.Page, pno: int, ocr: bool) -> list[_Line]:
    tp = None
    if ocr and not page.get_text("text").strip() and page.get_images():
        td = _tessdata()
        if td and shutil.which("tesseract"):
            tp = page.get_textpage_ocr(language="eng", dpi=300, full=True, tessdata=td)
    d = page.get_text("dict", textpage=tp, flags=pymupdf.TEXT_PRESERVE_WHITESPACE | pymupdf.TEXT_DEHYPHENATE)
    lines: list[_Line] = []
    for bi, block in enumerate(d.get("blocks", [])):
        if block.get("type") != 0:
            continue
        for ln in block.get("lines", []):
            spans = [s for s in ln.get("spans", []) if s.get("text", "").strip()]
            if not spans:
                continue
            text = "".join(s["text"] for s in ln["spans"]).strip()
            size = max(s["size"] for s in spans)
            bold = all(("bold" in s.get("font", "").lower()) or (s.get("flags", 0) & 16) for s in spans)
            x0, y0, x1, y1 = ln["bbox"]
            lines.append(_Line(pno, text, round(size, 1), bool(bold), x0, y0, x1, y1, bi))
    return lines


def _norm_running(text: str) -> str:
    return re.sub(r"\d+", "#", text.lower()).strip()


MIN_SECTION_WORDS = 60


def _merge_fragments(chapters: list[ChapterDoc]) -> list[ChapterDoc]:
    """Designed PDFs (reports, magazines) set bylines, captions and part titles in large type, which would
    otherwise become tiny "chapters". Fold any section under MIN_SECTION_WORDS into the one that follows
    (or the previous one at the end), keeping its title as a heading inside."""
    if len(chapters) < 3:
        return chapters
    out: list[ChapterDoc] = []
    carry: list[Block] = []
    carry_title = ""
    for ch in chapters:
        if carry:
            ch.blocks = carry + ch.blocks
            if ch.kind == "front" and classify_title(carry_title) != "front":
                ch.kind = classify_title(carry_title)
            carry = []
        structural = looks_like_heading(ch.title) or ch.kind not in ("chapter", "front")  # "Prologue", "Chapter 3"
        if ch.word_count < MIN_SECTION_WORDS and ch.kind != "front" and not structural:
            carry = [Block("h", ch.title)] + ch.blocks
            carry_title = carry_title or ch.title
            continue
        carry_title = ""
        out.append(ch)
    if carry:
        if out:
            out[-1].blocks += carry
        else:
            return chapters
    return out


def import_pdf(path: Path, ocr: bool = False) -> BookDocument:
    doc = pymupdf.open(str(path))
    if doc.needs_pass or doc.is_encrypted:
        raise PermissionError("This PDF is password-protected or encrypted. BookReader does not remove protection.")
    pages: list[list[_Line]] = []
    heights: list[float] = []
    widths: list[float] = []
    empty_pages = 0
    for pno, page in enumerate(doc):
        lines = _page_lines(page, pno, ocr)
        if not lines:
            empty_pages += 1
        pages.append(lines)
        heights.append(page.rect.height)
        widths.append(page.rect.width)

    warnings: list[str] = []
    if empty_pages > len(pages) * 0.5:
        warnings.append(
            f"{empty_pages} of {len(pages)} pages have no text layer (scanned?). "
            + ("OCR was applied." if ocr else "Re-import with OCR enabled.")
        )

    # --- running headers / footers -------------------------------------------------
    edge_counts: Counter[str] = Counter()
    for pno, lines in enumerate(pages):
        h = heights[pno]
        seen = set()
        for ln in lines:
            if ln.y1 < h * 0.09 or ln.y0 > h * 0.91:
                key = _norm_running(ln.text)
                if key not in seen:
                    edge_counts[key] += 1
                    seen.add(key)
    n_pages = max(1, len(pages))
    running = {k for k, c in edge_counts.items() if c >= max(3, n_pages * 0.25)}

    def is_furniture(ln: _Line) -> bool:
        h = heights[ln.page]
        near_edge = ln.y1 < h * 0.09 or ln.y0 > h * 0.91
        if not near_edge:
            return False
        if re.fullmatch(r"[\divxlcIVXLC\s\-–—.|/]{1,12}", ln.text) or re.fullmatch(r"(page|p\.)\s*\d+(\s*of\s*\d+)?", ln.text, re.I):
            return True
        return _norm_running(ln.text) in running

    body_sizes = [ln.size for lines in pages for ln in lines if len(ln.text) > 40]
    body = statistics.median(body_sizes) if body_sizes else 11.0

    # --- outline (bookmarks) ----------------------------------------------------------
    toc = doc.get_toc(simple=True)  # [level, title, page(1-based)]
    toc_level = 0
    if toc:
        levels = Counter(lvl for lvl, _, _ in toc)
        for lvl in sorted(levels):
            if levels[lvl] >= 3:
                toc_level = lvl
                break
    toc_by_page: dict[int, list[str]] = {}
    for lvl, title, pg in toc:
        if lvl == toc_level and pg >= 1:
            toc_by_page.setdefault(pg - 1, []).append(title.strip())

    # --- ordering + paragraphs -----------------------------------------------------
    blocks: list[HBlock] = []
    cur: list[str] = []
    cur_kind = "p"

    def flush() -> None:
        nonlocal cur, cur_kind
        if cur:
            blocks.append(HBlock(kind=cur_kind, text=" ".join(cur).strip(), ref=f"page {page_no + 1}"))
        cur = []
        cur_kind = "p"

    page_no = 0
    for pno, lines in enumerate(pages):
        page_no = pno
        lines = [ln for ln in lines if not is_furniture(ln)]
        w = widths[pno]
        # Column detection: many lines confined to each half -> read left column first.
        left = [ln for ln in lines if ln.x1 < w * 0.55]
        right = [ln for ln in lines if ln.x0 > w * 0.45]
        two_col = len(left) > 8 and len(right) > 8 and len(left) + len(right) > len(lines) * 0.8
        if two_col:
            lines = sorted(lines, key=lambda l: (0 if l.x1 < w * 0.55 else 1, l.y0, l.x0))
        else:
            lines = sorted(lines, key=lambda l: (round(l.y0 / 3), l.x0))

        pending_titles = list(toc_by_page.get(pno, []))
        prev: _Line | None = None
        for ln in lines:
            if ln.size >= body * 1.25 and len(re.findall(r"[^\W\d_]", ln.text)) < 3:
                continue  # decoration: pull-quote figures ("75%"), arrows, ornaments, lone "?"
            is_head = (ln.size >= body * 1.25 and len(ln.text) < 120) or (
                ln.bold and looks_like_heading(ln.text)) or (len(ln.text) < 60 and looks_like_heading(ln.text) and ln.size >= body)
            if is_head:
                flush()
                if blocks and blocks[-1].kind == "h" and blocks[-1].ref == f"page {pno + 1}" and prev is not None and prev.size == ln.size and ln.y0 - prev.y1 < ln.size * 1.5:
                    blocks[-1].text += " " + ln.text  # multi-line heading
                else:
                    level = 1 if ln.size >= body * 1.6 else 2
                    hb = HBlock(kind="h", text=ln.text, level=level, ref=f"page {pno + 1}")
                    if pending_titles and toc_level:
                        hb.cut = True
                        hb.cut_title = pending_titles.pop(0)
                    blocks.append(hb)
                prev = ln
                continue
            new_para = False
            if prev is None:
                # page break: continue the paragraph only if it clearly runs on
                last = cur[-1] if cur else ""
                new_para = not cur or last.endswith(_TERMINAL) and (ln.text[:1].isupper() or ln.text[:1] in "\"“«—")
            else:
                gap = ln.y0 - prev.y1
                indent = ln.x0 - prev.x0
                line_h = max(1.0, prev.y1 - prev.y0)
                if gap > line_h * 0.7:
                    new_para = True
                elif indent > 8 and (cur and cur[-1].endswith(_TERMINAL)):
                    new_para = True
                elif cur and cur[-1].endswith(_TERMINAL) and prev.x1 < (w * 0.75) and not two_col:
                    new_para = True  # short last line of a paragraph
            if new_para:
                flush()
            if pending_titles and toc_level and not cur:
                # outline points at this page but no visual heading was detected
                blocks.append(HBlock(kind="h", text=pending_titles[0], level=1, cut=True,
                                     cut_title=pending_titles.pop(0), ref=f"page {pno + 1}"))
            if cur and cur[-1].endswith("-") and ln.text[:1].islower():
                cur[-1] = cur[-1][:-1] + ln.text
            else:
                cur.append(ln.text)
            prev = ln
        # paragraphs may continue onto the next page: do not flush here
    flush()

    meta = doc.metadata or {}
    title = (meta.get("title") or "").strip() or path.stem
    author = (meta.get("author") or "").strip()
    chapters = _merge_fragments(split_into_chapters(blocks, default_title=title))

    cover = None
    try:
        pix = doc[0].get_pixmap(dpi=110)
        cover = pix.tobytes("png")
    except Exception:  # pragma: no cover - cover is cosmetic
        pass
    return BookDocument(
        title=title, author=author, chapters=chapters, warnings=warnings,
        source=SourceInfo(kind="pdf", uri=str(path), method="pdf-layout" + ("+ocr" if ocr else "")),
        cover=cover, cover_mime="image/png" if cover else "",
    )
