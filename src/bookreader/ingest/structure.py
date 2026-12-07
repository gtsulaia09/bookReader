"""Format-independent chapter detection.

Importers emit a flat stream of :class:`HBlock` (blocks carrying an optional
heading level); :func:`split_into_chapters` turns that into chapters.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..document import Block, ChapterDoc, classify_title, dedupe_blocks, normalize_text

_ROMAN = r"[IVXLCDM]{1,7}"
_NUMWORD = (r"one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|"
            r"sixteen|seventeen|eighteen|nineteen|twenty(?:[- ](?:one|two|three|four|five|six|seven|eight|nine))?|"
            r"thirty(?:[- ](?:one|two|three|four|five|six|seven|eight|nine))?|forty|fifty")
HEADING_RE = re.compile(
    rf"^\s*(?:"
    rf"(?:chapter|chap\.?|book|part|volume|section)\s+(?:{_ROMAN}|\d{{1,3}}|{_NUMWORD})\b.{{0,80}}"
    rf"|(?:prologue|epilogue|introduction|foreword|preface|afterword|appendix(?:\s+\w+)?|interlude|conclusion)\b.{{0,80}}"
    rf"|{_ROMAN}\.?"
    rf"|\d{{1,3}}\.?"
    rf")\s*$",
    re.I,
)


def looks_like_heading(line: str) -> bool:
    line = line.strip()
    if not line or len(line) > 90:
        return False
    if HEADING_RE.match(line):
        # a bare roman numeral line like "I" is fine; "I." too. Reject sentences.
        return not line.endswith((",", ";"))
    return False


@dataclass
class HBlock:
    kind: str  # p | h | quote | note | verse
    text: str
    level: int = 0  # 1..6 for headings
    cut: bool = False  # hard chapter boundary (from TOC / file boundary)
    cut_title: str = ""
    ref: str = ""


def split_into_chapters(blocks: list[HBlock], default_title: str = "Text") -> list[ChapterDoc]:
    """Split a block stream at hard cuts if any exist, otherwise at the dominant heading level."""
    blocks = [b for b in blocks if normalize_text(b.text)]
    for b in blocks:
        b.text = normalize_text(b.text)
    if any(b.cut for b in blocks):
        return _split_at(blocks, lambda b: b.cut, default_title)

    heading_levels = [b.level for b in blocks if b.kind == "h" and b.level]
    level = 0
    if heading_levels:
        # Choose the highest level that occurs at least twice; a single h1 is usually the book title.
        for lvl in sorted(set(heading_levels)):
            if heading_levels.count(lvl) >= 2:
                level = lvl
                break
        if not level:
            level = min(heading_levels)
    if level:
        return _split_at(blocks, lambda b: b.kind == "h" and b.level == level, default_title)

    # No structural headings: fall back to textual chapter patterns.
    def is_cut(b: HBlock) -> bool:
        return looks_like_heading(b.text) and not re.fullmatch(r"\s*\d{1,3}\.?\s*", b.text or "x")

    if sum(1 for b in blocks if is_cut(b)) >= 2:
        return _split_at(blocks, is_cut, default_title)
    return [_make_chapter(default_title, blocks, "")]


def _split_at(blocks: list[HBlock], is_cut, default_title: str) -> list[ChapterDoc]:
    chapters: list[ChapterDoc] = []
    title = ""
    ref = ""
    current: list[HBlock] = []
    for b in blocks:
        if is_cut(b):
            if current or title:
                chapters.append(_make_chapter(title, current, ref))
            title = b.cut_title or (b.text if b.kind == "h" else "")
            ref = b.ref
            heading_is_title = b.kind == "h" and (not b.cut_title or _same(b.text, b.cut_title))
            current = [] if heading_is_title else [b]
        else:
            current.append(b)
    if current or title:
        chapters.append(_make_chapter(title, current, ref))
    out: list[ChapterDoc] = []
    for i, ch in enumerate(chapters):
        if i == 0 and not ch.title and len(chapters) > 1:
            # material before the first chapter boundary: title page, copyright, contents
            ch.title = "Front matter"
            ch.kind = "front"
        if not ch.title:
            ch.title = default_title if len(chapters) == 1 else (f"Section {i + 1}" if i else "Opening")
        # merge a heading-only "Part One" chapter into the following one's title
        if not ch.blocks and i + 1 < len(chapters):
            nxt = chapters[i + 1]
            nxt.title = f"{ch.title}. {nxt.title}"
            continue
        if ch.blocks:
            out.append(ch)
    return out


def _same(a: str, b: str) -> bool:
    return re.sub(r"\W+", "", a.lower()) == re.sub(r"\W+", "", b.lower())


def _make_chapter(title: str, blocks: list[HBlock], ref: str) -> ChapterDoc:
    out = [Block(kind=b.kind if b.kind in ("p", "h", "quote", "note", "verse") else "p", text=b.text)  # type: ignore[arg-type]
           for b in blocks]
    # A leading heading identical to the chapter title is redundant.
    while out and out[0].kind == "h" and _same(out[0].text, title):
        out.pop(0)
    out, removed = dedupe_blocks(out)
    ch = ChapterDoc(title=title.strip()[:200], blocks=out, kind=classify_title(title), source_ref=ref)
    if removed:
        ch.warnings.append(f"Removed {removed} duplicated paragraph(s)")
    return ch
