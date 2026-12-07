"""Book-structure discovery on arbitrary websites.

Strategies, tried in order of reliability:
1. JSON-LD ``hasPart`` chapter lists.
2. A table of contents on the page: the largest coherent group of same-site
   links that look like chapters (chapter-like anchor text, shared URL
   pattern, numeric sequence, not in header/footer chrome).
3. A link to a contents page (rel=contents/index/up, "Table of contents").
4. next/previous navigation chains, bounded by a page limit.
In-chapter pagination (``?page=2``, ``/2``) is detected and merged into one chapter.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .extract import NEXT_TEXT, PREV_TEXT, TOC_TEXT, Link, PageMeta, page_links
from .safety import same_site

CHAPTER_WORDS = re.compile(
    r"\b(chapter|ch\.|part|book|section|prologue|epilogue|introduction|foreword|preface|afterword|appendix|"
    r"interlude|volume|episode|letter|canto|act|scene|stave)\b|^\s*([ivxlc]+|\d+)[.:)\s]", re.I)
SITE_CHROME_TEXT = re.compile(r"^(home|about|contact|login|log in|sign in|sign up|register|search|privacy|terms|"
                              r"faq|help|donate|blog|forum|shop|cart|rss|feed|settings|profile)$", re.I)


@dataclass
class ChapterRef:
    url: str
    title: str
    extra_pages: list[str] = field(default_factory=list)


def _pattern(url: str) -> str:
    p = urlsplit(url)
    path = re.sub(r"\d+", "#", p.path.rstrip("/"))
    q = "&".join(sorted(k for k, _ in parse_qsl(p.query)))
    return f"{p.netloc}{path}?{q}"


def _coarse_pattern(url: str) -> str:
    """Same folder and file type: chapter pages like /book/01_intro.html and /book/02_values.html match."""
    p = urlsplit(url)
    head, _, tail = p.path.rpartition("/")
    ext = tail.rsplit(".", 1)[1] if "." in tail else ""
    return f"{p.netloc}{re.sub(r'[0-9]+', '#', head)}/*.{ext}"


NON_PAGE_EXT = re.compile(r"\.(pdf|epub|mobi|azw3?|zip|gz|rar|7z|jpe?g|png|gif|webp|svg|mp3|m4a|m4b|mp4|webm|"
                          r"docx?|odt|rtf|txt|xml|json|css|js)$", re.I)
TOC_CONTAINER = re.compile(r"(^|[\s.#<])(ol|[\w.-]*\b(toc|contents|chapters?|chapter-list|index)\b)", re.I)


def _strip_page_token(url: str) -> str:
    p = urlsplit(url)
    q = [(k, v) for k, v in parse_qsl(p.query) if k.lower() not in ("page", "p", "pg", "part", "start", "offset")]
    path = re.sub(r"(/page/\d+|/\d{1,3}|[-_]p(?:age)?\d+|[-_]\d{1,2})(/?)$", r"\2", p.path.rstrip("/"))
    return urlunsplit((p.scheme, p.netloc, path.rstrip("/"), urlencode(q), ""))


def is_pagination(current: str, nxt: str) -> bool:
    """True when ``nxt`` is page 2+ of the same chapter rather than the next chapter."""
    if current.rstrip("/") == nxt.rstrip("/"):
        return False
    pc, pn = urlsplit(current), urlsplit(nxt)
    qn = dict(parse_qsl(pn.query))
    qc = dict(parse_qsl(pc.query))
    for k in ("page", "p", "pg"):
        if k in qn and qn.get(k) != qc.get(k) and pc.path == pn.path:
            return True
    if re.search(r"/page/\d+/?$", pn.path) and _strip_page_token(nxt) == _strip_page_token(current):
        return True
    return False


def toc_candidates(links: list[Link], base_url: str) -> list[list[Link]]:
    groups: dict[str, list[Link]] = defaultdict(list)
    for ln in links:
        if not same_site(ln.url, base_url):
            continue
        if ln.url.rstrip("/") == base_url.rstrip("/"):
            continue
        if NEXT_TEXT.match(ln.text) or PREV_TEXT.match(ln.text) or TOC_TEXT.match(ln.text):
            continue  # reader navigation, not contents entries
        if NON_PAGE_EXT.search(urlsplit(ln.url).path):
            continue  # downloads (PDF/EPUB/images) are not chapters
        groups[ln.container].append(ln)
    scored: list[tuple[float, list[Link]]] = []
    for _key, items in groups.items():
        # dedupe by URL keeping first occurrence
        seen: set[str] = set()
        uniq = []
        for it in items:
            if it.url not in seen and it.text:
                seen.add(it.url)
                uniq.append(it)
        if len(uniq) < 3:
            continue
        n = len(uniq)
        chapterish = sum(1 for it in uniq if CHAPTER_WORDS.search(it.text)) / n
        chrome_words = sum(1 for it in uniq if SITE_CHROME_TEXT.match(it.text)) / n
        nav = sum(1 for it in uniq if NEXT_TEXT.match(it.text) or PREV_TEXT.match(it.text)) / n
        patterns: dict[str, int] = defaultdict(int)
        coarse: dict[str, int] = defaultdict(int)
        for it in uniq:
            patterns[_pattern(it.url)] += 1
            coarse[_coarse_pattern(it.url)] += 1
        pattern_share = max(max(patterns.values()) / n, 0.85 * max(coarse.values()) / n)
        toc_hint = 1.0 if TOC_CONTAINER.search(_key.split(" < ")[0]) else 0.0
        base_dir = urlsplit(base_url).path.rsplit("/", 1)[0]
        under_base = sum(1 for it in uniq if urlsplit(it.url).path.startswith(base_dir)) / n if base_dir else 0
        in_chrome = sum(1 for it in uniq if it.in_chrome) / n
        score = (n * (0.5 + chapterish + 0.6 * pattern_share + 0.4 * under_base + 0.5 * toc_hint)
                 * (1 - chrome_words) * (1 - nav) * (1 - 0.7 * in_chrome))
        if chapterish < 0.2 and pattern_share < 0.6 and not (toc_hint and pattern_share >= 0.4):
            continue
        scored.append((score, uniq))
    scored.sort(key=lambda t: t[0], reverse=True)
    return [g for _, g in scored]


def best_toc(links: list[Link], base_url: str, min_links: int = 3) -> list[ChapterRef]:
    cands = toc_candidates(links, base_url)
    if not cands or len(cands[0]) < min_links:
        return []
    group = cands[0]
    # Some TOCs split across several containers with identical URL patterns (e.g. per-part lists): merge them.
    # (mdBook-style sidebars keep top-level chapters and their sections in different nested lists.)
    main_pattern = max({_coarse_pattern(l.url) for l in group}, key=lambda p: sum(_coarse_pattern(l.url) == p for l in group))
    chrome_root = group[0].container.split(" < ")[-3:]
    merged = list(group)
    for other in cands[1:]:
        same_area = other[0].container.split(" < ")[-3:] == chrome_root
        if same_area and sum(_coarse_pattern(l.url) == main_pattern for l in other) >= 0.8 * len(other):
            merged.extend(other)
    merged.sort(key=lambda l: l.order)
    seen: set[str] = set()
    out = []
    for l in merged:
        if l.url in seen:
            continue
        seen.add(l.url)
        out.append(ChapterRef(l.url, l.text))
    return out


def find_next(links: list[Link], meta: PageMeta, url: str) -> str:
    if meta.rel_next and same_site(meta.rel_next, url):
        return meta.rel_next
    cands = [l for l in links if same_site(l.url, url) and l.url.rstrip("/") != url.rstrip("/")
             and ("next" in l.rel.split() or NEXT_TEXT.match(l.text))]
    return cands[0].url if cands else ""


def find_prev(links: list[Link], meta: PageMeta, url: str) -> str:
    if meta.rel_prev and same_site(meta.rel_prev, url):
        return meta.rel_prev
    cands = [l for l in links if same_site(l.url, url) and l.url.rstrip("/") != url.rstrip("/")
             and ("prev" in l.rel.split() or PREV_TEXT.match(l.text))]
    return cands[0].url if cands else ""


def find_toc_link(links: list[Link], meta: PageMeta, url: str) -> str:
    if meta.rel_toc and same_site(meta.rel_toc, url) and meta.rel_toc.rstrip("/") != url.rstrip("/"):
        return meta.rel_toc
    for l in links:
        if same_site(l.url, url) and TOC_TEXT.match(l.text) and l.url.rstrip("/") != url.rstrip("/"):
            return l.url
    return ""


def related_to_book(candidate: str, anchors: list[str]) -> bool:
    """Only follow links that plausibly belong to the same book: same site and sharing a path prefix."""
    if not any(same_site(candidate, a) for a in anchors):
        return False
    cpath = [s for s in urlsplit(candidate).path.split("/") if s]
    for a in anchors:
        apath = [s for s in urlsplit(a).path.split("/") if s]
        if not apath or not cpath:
            return True
        common = 0
        for x, y in zip(cpath, apath):
            if x != y:
                break
            common += 1
        if common >= min(1, len(apath) - 1) or (len(apath) <= 1):
            return True
    return False


__all__ = ["ChapterRef", "best_toc", "find_next", "find_prev", "find_toc_link", "is_pagination", "page_links",
           "related_to_book", "toc_candidates"]
