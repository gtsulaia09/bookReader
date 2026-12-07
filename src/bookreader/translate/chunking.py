"""Paragraph-preserving chunking.

A chunk is a run of whole paragraphs close to the target size. Rules:
- never split a sentence; never split a paragraph unless it alone is far over
  the limit (then split at sentence boundaries and re-join after translation);
- keep dialogue exchanges together (a chunk may overflow to finish one);
- headings stick to the paragraph that follows them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_SENT = re.compile(r"(?<=[.!?…])[\"”’»)]*\s+(?=[\"“‘«(]?[A-Z0-9])")
_ABBR = re.compile(r"\b(Mr|Mrs|Ms|Dr|St|Prof|Sr|Jr|Capt|Col|Gen|Lt|Sgt|Rev|Mt|No|vs|etc|e\.g|i\.e|cf)\.$", re.I)
_DIALOGUE = re.compile(r"^\s*[\"“‘'«—–]")


def split_sentences(text: str) -> list[str]:
    parts = _SENT.split(text)
    out: list[str] = []
    for p in parts:
        m = _ABBR.search(out[-1]) if out else None
        if m and (m.group(1).lower() != "no" or p[:1].isdigit()):  # "No. 7" vs. the answer "No."
            out[-1] = f"{out[-1]} {p}"
        else:
            out.append(p)
    return [p.strip() for p in out if p.strip()]


def is_dialogue(text: str) -> bool:
    return bool(_DIALOGUE.match(text))


@dataclass
class Unit:
    """A translatable unit: a whole paragraph or one piece of a very long one."""

    paragraph_id: int
    text: str
    kind: str = "p"
    part: int = 0
    parts: int = 1


@dataclass
class Chunk:
    units: list[Unit] = field(default_factory=list)

    @property
    def words(self) -> int:
        return sum(len(u.text.split()) for u in self.units)


def make_units(paragraphs: list[dict], max_unit_words: int) -> list[Unit]:
    units: list[Unit] = []
    for p in paragraphs:
        text = p["source"]
        words = len(text.split())
        if words <= max_unit_words:
            units.append(Unit(p["id"], text, p.get("kind", "p")))
            continue
        sents = split_sentences(text)
        groups: list[list[str]] = [[]]
        for s in sents:
            if groups[-1] and sum(len(x.split()) for x in groups[-1]) + len(s.split()) > max_unit_words:
                groups.append([])
            groups[-1].append(s)
        for i, g in enumerate(groups):
            units.append(Unit(p["id"], " ".join(g), p.get("kind", "p"), i, len(groups)))
    return units


def make_chunks(units: list[Unit], target_words: int) -> list[Chunk]:
    chunks: list[Chunk] = []
    cur = Chunk()
    hard_max = int(target_words * 1.6)
    for u in units:
        w = len(u.text.split())
        if cur.units:
            over = cur.words + w > target_words
            prev = cur.units[-1]
            in_dialogue = is_dialogue(prev.text) and is_dialogue(u.text)
            heading_glue = prev.kind == "h"
            if over and not ((in_dialogue or heading_glue) and cur.words + w <= hard_max):
                chunks.append(cur)
                cur = Chunk()
        cur.units.append(u)
    if cur.units:
        chunks.append(cur)
    return chunks
