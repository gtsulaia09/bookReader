"""Plain-text and DOCX import."""

from __future__ import annotations

import re
from pathlib import Path

from ..document import BookDocument, SourceInfo
from .structure import HBlock, looks_like_heading, split_into_chapters

_GUT_START = re.compile(r"^\*\*\*\s*START OF (THE|THIS) PROJECT GUTENBERG.*$", re.I | re.M)
_GUT_END = re.compile(r"^\*\*\*\s*END OF (THE|THIS) PROJECT GUTENBERG.*$", re.I | re.M)


def _decode(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-16", "cp1252", "latin-1"):
        try:
            text = raw.decode(enc)
            if enc == "utf-16" and not raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
                continue
            return text
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def text_to_blocks(text: str) -> list[HBlock]:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    paras = re.split(r"\n\s*\n", text)
    # Hard-wrapped text (most lines < 80 chars inside paragraphs) gets its lines joined.
    blocks: list[HBlock] = []
    for para in paras:
        lines = [ln.strip() for ln in para.split("\n") if ln.strip()]
        if not lines:
            continue
        if len(lines) == 1 and looks_like_heading(lines[0]):
            blocks.append(HBlock(kind="h", text=lines[0], level=0))
            continue
        # heading line glued to the following title line ("CHAPTER I\nThe Beginning")
        if len(lines) <= 3 and looks_like_heading(lines[0]) and all(len(l) < 70 for l in lines):
            blocks.append(HBlock(kind="h", text=". ".join(lines), level=0))
            continue
        joined = lines[0]
        for ln in lines[1:]:
            if joined.endswith("-") and ln[:1].islower():
                joined = joined[:-1] + ln
            else:
                joined += " " + ln
        is_verse = len(lines) >= 3 and all(len(l) < 45 for l in lines)
        blocks.append(HBlock(kind="verse" if is_verse else "p", text="\n".join(lines) if is_verse else joined))
    return blocks


def _split_text_chapters(blocks: list[HBlock], title: str):
    # In plain text, headings have no level; treat detected heading lines as cuts.
    for b in blocks:
        if b.kind == "h":
            b.cut = True
            b.cut_title = b.text
    if sum(1 for b in blocks if b.cut) >= 2:
        return split_into_chapters(blocks, default_title=title)
    for b in blocks:
        b.cut = False
        b.cut_title = ""
        if b.kind == "h":
            b.kind = "p"
    return split_into_chapters(blocks, default_title=title)


def import_txt(path: Path) -> BookDocument:
    text = _decode(path.read_bytes())
    title, author = path.stem.replace("_", " "), ""
    m1, m2 = _GUT_START.search(text), _GUT_END.search(text)
    if m1:
        header = text[: m1.start()]
        t = re.search(r"^Title:\s*(.+)$", header, re.M)
        a = re.search(r"^Author:\s*(.+)$", header, re.M)
        title = t.group(1).strip() if t else title
        author = a.group(1).strip() if a else author
        text = text[m1.end(): m2.start() if m2 else None]
    blocks = text_to_blocks(text)
    chapters = _split_text_chapters(blocks, title)
    return BookDocument(title=title, author=author, chapters=chapters,
                        source=SourceInfo(kind="txt", uri=str(path), method="txt-paragraphs"))


def import_docx(path: Path) -> BookDocument:
    import docx  # python-docx

    d = docx.Document(str(path))
    blocks: list[HBlock] = []
    for p in d.paragraphs:
        text = p.text.strip()
        if not text:
            continue
        style = (p.style.name or "").lower() if p.style is not None else ""
        m = re.match(r"heading\s*(\d)", style)
        if style == "title":
            blocks.append(HBlock(kind="h", text=text, level=1))
        elif m:
            blocks.append(HBlock(kind="h", text=text, level=int(m.group(1)) + 1))
        elif "quote" in style:
            blocks.append(HBlock(kind="quote", text=text))
        elif looks_like_heading(text):
            blocks.append(HBlock(kind="h", text=text, level=9))
        else:
            blocks.append(HBlock(kind="p", text=text))
    props = d.core_properties
    title = (props.title or "").strip() or path.stem
    author = (props.author or "").strip()
    if blocks and blocks[0].kind == "h" and blocks[0].level == 1 and sum(b.level == 1 for b in blocks) == 1:
        title = props.title or blocks[0].text
        blocks = blocks[1:]
    chapters = split_into_chapters(blocks, default_title=title)
    return BookDocument(title=title, author=author, chapters=chapters,
                        source=SourceInfo(kind="docx", uri=str(path), method="docx-styles"))
