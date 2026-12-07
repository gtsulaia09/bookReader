"""Cross-chapter checks for extracted web books."""

from __future__ import annotations

import re
import statistics

from ...document import ChapterDoc
from ..extract import NAV_LINE


def _shingles(text: str, n: int = 5) -> set[tuple[str, ...]]:
    words = re.findall(r"\w+", text.lower())
    return {tuple(words[i:i + n]) for i in range(max(0, len(words) - n + 1))}


def _number(title: str) -> int | None:
    m = re.search(r"\b(?:chapter|part|ch\.?)\s*(\d{1,4})\b", title, re.I) or re.match(r"^\s*(\d{1,4})\b", title)
    return int(m.group(1)) if m else None


def validate_chapters(chapters: list[ChapterDoc]) -> list[list[str]]:
    """Return a list of issue strings per chapter. Issue codes start with a tag in brackets."""
    issues: list[list[str]] = [[] for _ in chapters]
    words = [c.word_count for c in chapters]
    med = statistics.median([w for w in words if w > 0]) if any(words) else 0
    shingles = [_shingles(c.text) for c in chapters]
    hashes: dict[str, int] = {}
    for i, c in enumerate(chapters):
        if c.word_count < 30:
            issues[i].append("[empty] Little or no text was extracted")
        elif med and c.word_count < 0.2 * med and c.kind == "chapter":
            issues[i].append(f"[short] Only {c.word_count} words; other chapters have ~{int(med)}. Text may be missing")
        h = c.content_hash
        if h in hashes and c.word_count:
            issues[i].append(f"[duplicate] Identical to chapter {hashes[h] + 1}")
        else:
            hashes[h] = i
            for j in range(i):
                a, b = shingles[i], shingles[j]
                if a and b and len(a & b) / max(1, min(len(a), len(b))) > 0.85:
                    issues[i].append(f"[duplicate] Nearly identical to chapter {j + 1}")
                    break
        nav = [b.text for b in c.blocks if NAV_LINE.match(b.text)]
        if nav:
            issues[i].append(f"[navigation] Contains navigation-like lines: {', '.join(nav[:3])}")
        if c.blocks:
            first = c.blocks[0].text.lstrip("“\"'«(—– ")
            byline = re.match(r"^(by|translated by|edited by)\s+[A-Z]", first) and len(first.split()) <= 12
            if first[:1].islower() and not byline:
                issues[i].append("[boundary] Starts mid-sentence; the chapter boundary may be wrong")
            last = re.sub(r"(?<=[.!?…\"”’»)])[\d¹²³⁴-⁹⁰,\s]+$", "", c.blocks[-1].text.rstrip())  # trailing footnote marks
            if len(last) > 80 and not re.search(r"[.!?…\"”’»)\]*—–:;]$", last):
                issues[i].append("[boundary] Ends mid-sentence; the end of the chapter may be missing")
        for w in c.warnings:
            if "repeated" in w or "Extractors disagree" in w:
                issues[i].append(f"[extraction] {w}")
    nums = [(_number(c.title), i) for i, c in enumerate(chapters)]
    last = None
    for n, i in nums:
        if n is None:
            continue
        if last is not None and n < last:
            issues[i].append(f"[order] Chapter number {n} comes after {last}; check the order")
        last = n
    return issues
