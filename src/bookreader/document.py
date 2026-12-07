"""The single internal representation every importer produces.

Local files (EPUB/PDF/TXT/DOCX) and websites both converge on
:class:`BookDocument`; nothing downstream knows where a book came from.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Literal

BlockKind = Literal["p", "h", "quote", "note", "verse"]
ChapterKind = Literal[
    "chapter", "prologue", "epilogue", "introduction", "foreword", "preface",
    "appendix", "afterword", "part", "front", "back", "other",
]


@dataclass
class Block:
    kind: BlockKind
    text: str


@dataclass
class ChapterDoc:
    title: str
    blocks: list[Block]
    kind: ChapterKind = "chapter"
    source_ref: str | None = None  # EPUB href, PDF page range, or URL
    extraction_method: str = ""
    warnings: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n\n".join(b.text for b in self.blocks)

    @property
    def word_count(self) -> int:
        return sum(len(b.text.split()) for b in self.blocks)

    @property
    def content_hash(self) -> str:
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()


@dataclass
class SourceInfo:
    kind: Literal["epub", "pdf", "txt", "docx", "web"]
    uri: str  # file path or URL
    site_name: str = ""
    method: str = ""
    extra: dict = field(default_factory=dict)


@dataclass
class BookDocument:
    title: str
    author: str
    chapters: list[ChapterDoc]
    source: SourceInfo
    language: str = "en"
    description: str = ""
    cover: bytes | None = None
    cover_mime: str = ""
    warnings: list[str] = field(default_factory=list)

    @property
    def word_count(self) -> int:
        return sum(c.word_count for c in self.chapters)


_KIND_PATTERNS: list[tuple[ChapterKind, re.Pattern[str]]] = [
    ("prologue", re.compile(r"^\s*prologue\b", re.I)),
    ("epilogue", re.compile(r"^\s*epilogue\b", re.I)),
    ("introduction", re.compile(r"^\s*introduction\b", re.I)),
    ("foreword", re.compile(r"^\s*fore-?word\b", re.I)),
    ("preface", re.compile(r"^\s*preface\b", re.I)),
    ("afterword", re.compile(r"^\s*afterword\b", re.I)),
    ("appendix", re.compile(r"^\s*appendix\b", re.I)),
    ("part", re.compile(r"^\s*(part|book|volume)\s+([ivxlc]+|\d+|one|two|three|four|five|six|seven|eight|nine|ten)\b", re.I)),
    ("chapter", re.compile(r"^\s*(chapter|chap\.|ch\.)\s*", re.I)),
]
_FRONT = re.compile(
    r"^\s*(contents|table of contents|copyright|title ?page|half ?title|dedication|acknowledg(e)?ments?|"
    r"about the author|also by|imprint|colophon|uncopyright|index|bibliography|notes|"
    r"(the full )?project gutenberg|start of (the|this) project gutenberg|end of (the|this) project gutenberg)\b",
    re.I,
)


def classify_title(title: str) -> ChapterKind:
    for kind, pat in _KIND_PATTERNS:
        if pat.search(title):
            return kind
    if _FRONT.search(title):
        return "front"
    return "chapter"


_WS = re.compile(r"[ \t  -​　]+")


def normalize_text(text: str) -> str:
    """Whitespace/typography normalisation that never changes wording."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("­", "")  # soft hyphen
    text = _WS.sub(" ", text)
    text = re.sub(r" *\n *", "\n", text)
    return text.strip()


def dedupe_blocks(blocks: list[Block]) -> tuple[list[Block], int]:
    """Drop exact consecutive duplicates and repeated long paragraphs.

    Short repeated lines ("* * *", "—") are legitimate and kept.
    Returns the cleaned list and the number of blocks removed.
    """
    out: list[Block] = []
    seen_long: set[str] = set()
    removed = 0
    for b in blocks:
        key = re.sub(r"\W+", "", b.text.lower())
        if out and re.sub(r"\W+", "", out[-1].text.lower()) == key and key:
            removed += 1
            continue
        if len(key) > 120:
            if key in seen_long:
                removed += 1
                continue
            seen_long.add(key)
        out.append(b)
    return out, removed


_PG_START = re.compile(r"^\W*\*{3}\s*START OF (THE|THIS) PROJECT GUTENBERG", re.I)
_PG_END = re.compile(r"^\W*\*{3}\s*END OF (THE|THIS) PROJECT GUTENBERG", re.I)


def strip_distribution_boilerplate(doc: "BookDocument") -> "BookDocument":
    """Honour Project Gutenberg's start/end markers: text before START and from END onwards is the
    distributor's header and licence, not the book. Chapters after the END marker become front matter."""
    ended = False
    for ch in doc.chapters:
        if ended:
            ch.kind = "front"
            continue
        for i, b in enumerate(ch.blocks):
            if _PG_START.match(b.text):
                ch.blocks = ch.blocks[i + 1:]
                break
        for i, b in enumerate(ch.blocks):
            if _PG_END.match(b.text):
                ch.blocks = ch.blocks[:i]
                ended = True
                break
        if ended and not ch.blocks:
            ch.kind = "front"
    doc.chapters = [c for c in doc.chapters if c.blocks or c.kind != "front"]
    return doc
