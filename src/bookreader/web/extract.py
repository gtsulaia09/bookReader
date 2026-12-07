"""Page-level extraction: metadata, main text, and link inventory.

Main text uses several independent extractors (Trafilatura, Mozilla
Readability's Python port, and a paragraph-density heuristic) and keeps the
best-scoring result, because no single extractor handles every site.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, Tag

from ..ingest.html_blocks import html_to_blocks
from ..ingest.structure import HBlock

NAV_LINE = re.compile(
    r"^\s*(?:[«‹←<]+\s*)?(previous|prev|next|next chapter|previous chapter|next page|previous page|"
    r"table of contents|contents|index|back to (?:top|book|index|contents)|home|share( this)?|tweet|"
    r"report( chapter)?|comments?|leave a comment|advertisement|sponsored|subscribe|sign in|log in|"
    r"read more|bookmark|font size|settings|toggle navigation|menu|support (?:us|the author)|"
    r"chapter list|first|last|up|top|←|→|«|»)(?:\s*[»›→>]+)?\s*[:|]?\s*$",
    re.I,
)
NEXT_TEXT = re.compile(r"^\s*(next(\s+(chapter|page|part|section))?|continue( reading)?|forward|»|›|→|>>|>|next\s*[»›→>]+)\s*$", re.I)
PREV_TEXT = re.compile(r"^\s*(prev(ious)?(\s+(chapter|page|part|section))?|back|«|‹|←|<<|<|[«‹←<]+\s*prev(ious)?)\s*$", re.I)
TOC_TEXT = re.compile(r"^\s*(table of contents|contents|toc|index|chapter list|all chapters|chapters|book index|up)\s*$", re.I)


@dataclass
class PageMeta:
    title: str = ""
    author: str = ""
    description: str = ""
    site_name: str = ""
    image: str = ""
    kind: str = ""  # JSON-LD @type when present
    has_parts: list[tuple[str, str]] = field(default_factory=list)  # (url, name) from JSON-LD hasPart
    rel_next: str = ""
    rel_prev: str = ""
    rel_toc: str = ""


@dataclass
class Link:
    url: str
    text: str
    rel: str
    container: str  # CSS-ish path of the list/container holding the link
    order: int
    in_chrome: bool  # inside header/footer/nav/aside site chrome


def soup_of(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "lxml")


def _jsonld_items(soup: BeautifulSoup) -> list[dict]:
    out: list[dict] = []
    for s in soup.find_all("script", type=lambda t: t and "ld+json" in t):
        try:
            data = json.loads(s.string or "")
        except (json.JSONDecodeError, TypeError):
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            d = stack.pop(0)
            if isinstance(d, dict):
                if "@graph" in d and isinstance(d["@graph"], list):
                    stack.extend(d["@graph"])
                out.append(d)
    return out


def _name(v) -> str:
    if isinstance(v, str):
        return v
    if isinstance(v, dict):
        return str(v.get("name") or "")
    if isinstance(v, list):
        return ", ".join(filter(None, (_name(x) for x in v)))
    return ""


def page_meta(html: str, url: str) -> PageMeta:
    soup = soup_of(html)
    m = PageMeta()
    for d in _jsonld_items(soup):
        t = d.get("@type")
        t = t[0] if isinstance(t, list) and t else t
        if t in ("Book", "Chapter", "CreativeWork", "Article", "BlogPosting", "WebPage", "CreativeWorkSeries", "Novel"):
            if t in ("Book", "Novel", "CreativeWorkSeries") or not m.kind:
                m.kind = str(t)
                m.title = _name(d.get("name") or d.get("headline")) or m.title
                m.author = _name(d.get("author") or d.get("creator")) or m.author
                m.description = str(d.get("description") or m.description)[:2000]
                img = d.get("image")
                m.image = (img.get("url") if isinstance(img, dict) else img[0] if isinstance(img, list) and img else img) or m.image
            parts = d.get("hasPart")
            if isinstance(parts, list):
                for p in parts:
                    if isinstance(p, dict) and p.get("url"):
                        m.has_parts.append((urljoin(url, p["url"]), _name(p.get("name") or p.get("headline"))))

    def meta(*names: str) -> str:
        for n in names:
            tag = soup.find("meta", attrs={"property": n}) or soup.find("meta", attrs={"name": n})
            if tag and tag.get("content"):
                return str(tag["content"]).strip()
        return ""

    m.title = m.title or meta("og:title", "twitter:title", "dc.title", "DC.title") or (soup.title.get_text(strip=True) if soup.title else "")
    m.author = m.author or meta("author", "book:author", "article:author", "dc.creator", "DC.creator")
    m.description = m.description or meta("og:description", "description", "twitter:description")
    m.site_name = meta("og:site_name", "application-name") or (urlsplit(url).hostname or "").removeprefix("www.")
    m.image = m.image or meta("og:image", "twitter:image")
    if m.image:
        m.image = urljoin(url, str(m.image))
    for tag in soup.find_all(["link", "a"], rel=True):
        rels = [r.lower() for r in (tag.get("rel") or [])]
        href = tag.get("href")
        if not href:
            continue
        absu = urljoin(url, href)
        if "next" in rels and not m.rel_next:
            m.rel_next = absu
        if ("prev" in rels or "previous" in rels) and not m.rel_prev:
            m.rel_prev = absu
        if any(r in rels for r in ("contents", "index", "toc", "up", "start")) and not m.rel_toc:
            m.rel_toc = absu
    return m


def _container_path(a: Tag) -> tuple[str, bool]:
    parts: list[str] = []
    chrome = False
    node = a.parent
    depth = 0
    while node is not None and isinstance(node, Tag) and node.name not in ("body", "html", "[document]") and depth < 12:
        name = node.name
        if name in ("header", "footer", "aside") or (name == "nav" and depth > 0):
            chrome = True
        role = str(node.get("role") or "")
        if role in ("navigation", "banner", "contentinfo"):
            chrome = True
        cls = ".".join(sorted(c for c in (node.get("class") or []) if not re.search(r"\d", c)))[:40]
        parts.append(f"{name}{'#' + str(node.get('id')) if node.get('id') and not re.search(r'\d', str(node.get('id'))) else ''}{'.' + cls if cls else ''}")
        node = node.parent
        depth += 1
    # Drop the per-item wrappers so all items of one list share a container key.
    wrappers = ("li", "td", "tr", "dd", "dt", "p", "span", "strong", "em", "b", "i")
    while len(parts) > 2 and parts[0].split(".")[0].split("#")[0] in wrappers:
        parts.pop(0)
    return " < ".join(parts[:6]), chrome


def page_links(html: str, url: str) -> list[Link]:
    soup = soup_of(html)
    out: list[Link] = []
    for i, a in enumerate(soup.find_all("a", href=True)):
        href = str(a["href"]).strip()
        if href.startswith(("javascript:", "mailto:", "tel:", "#")):
            continue
        absu = urljoin(url, href).split("#")[0]
        if urlsplit(absu).scheme not in ("http", "https"):
            continue
        text = " ".join(a.get_text(" ", strip=True).split())
        if not text:
            text = str(a.get("aria-label") or a.get("title") or "")
        container, chrome = _container_path(a)
        rel = " ".join(a.get("rel") or [])
        cls = " ".join(a.get("class") or [])
        if not rel and re.search(r"\bnext\b", cls, re.I):
            rel = "next"
        elif not rel and re.search(r"\bprev", cls, re.I):
            rel = "prev"
        out.append(Link(absu, text, rel, container, i, chrome))
    return out


# ---------------------------------------------------------------------------
# main content

def _trafilatura_blocks(html: str, url: str) -> list[HBlock]:
    import trafilatura

    xml = trafilatura.extract(html, url=url, output_format="xml", include_comments=False, include_tables=False,
                              include_links=False, include_images=False, favor_recall=True, deduplicate=False)
    if not xml:
        return []
    soup = BeautifulSoup(xml, "lxml-xml")
    out: list[HBlock] = []
    main = soup.find("main") or soup
    for el in main.find_all(["p", "head", "quote", "item", "lb"], recursive=True):
        if el.name == "lb":
            continue
        if el.find_parent(["p", "quote", "item"]) is not None and el.name != "quote":
            continue
        text = el.get_text(" ", strip=True)
        if not text:
            continue
        if el.name == "head":
            rend = str(el.get("rend") or "h2")
            out.append(HBlock("h", text, int(rend[1]) if re.fullmatch(r"h[1-6]", rend) else 2))
        elif el.name == "quote":
            out.append(HBlock("quote", text))
        else:
            out.append(HBlock("p", text))
    return out


def _readability_blocks(html: str, url: str) -> list[HBlock]:
    from readability import Document

    try:
        summary = Document(html, url=url).summary(html_partial=True)
    except Exception:  # noqa: BLE001 - readability raises a variety of parser errors
        return []
    return html_to_blocks(summary)


def _density_blocks(html: str) -> list[HBlock]:
    """Pick the element holding the most paragraph text in direct <p> children."""
    soup = soup_of(html)
    for t in soup(["script", "style", "noscript", "header", "footer", "nav", "aside", "form"]):
        t.decompose()
    best, best_score = None, 0
    for el in soup.find_all(["div", "article", "section", "main", "td"]):
        ps = el.find_all("p", recursive=False)
        score = sum(len(p.get_text(" ", strip=True)) for p in ps)
        if score > best_score:
            best, best_score = el, score
    if best is None:
        return []
    return html_to_blocks(str(best))


def _score(blocks: list[HBlock]) -> float:
    words = sum(len(b.text.split()) for b in blocks)
    if not blocks:
        return 0
    nav = sum(1 for b in blocks if NAV_LINE.match(b.text))
    short = sum(1 for b in blocks if len(b.text.split()) <= 3)
    return words - 40 * nav - 5 * max(0, short - len(blocks) * 0.4)


def strip_navigation(blocks: list[HBlock]) -> tuple[list[HBlock], int]:
    """Remove navigation/boilerplate lines that leaked into the content edges."""
    removed = 0
    out = list(blocks)
    while out and (NAV_LINE.match(out[0].text) or re.fullmatch(r"[\W_]{1,5}", out[0].text)):
        out.pop(0)
        removed += 1
    while out and (NAV_LINE.match(out[-1].text) or re.fullmatch(r"[\W_]{1,5}", out[-1].text)):
        out.pop()
        removed += 1
    kept = []
    for b in out:
        if NAV_LINE.match(b.text) and len(b.text) < 30:
            removed += 1
            continue
        kept.append(b)
    return kept, removed


def main_content(html: str, url: str, prefer_structure: bool = False) -> tuple[list[HBlock], str, list[str]]:
    """Return (blocks, method, warnings)."""
    candidates: list[tuple[str, list[HBlock]]] = []
    for name, fn in (("trafilatura", lambda: _trafilatura_blocks(html, url)),
                     ("readability", lambda: _readability_blocks(html, url)),
                     ("density", lambda: _density_blocks(html))):
        try:
            candidates.append((name, fn()))
        except Exception:  # noqa: BLE001 - one extractor failing must not stop the others
            candidates.append((name, []))
    scored = sorted(candidates, key=lambda c: _score(c[1]), reverse=True)
    best_name, best = scored[0]
    if prefer_structure:
        # for single-page books keep heading structure: prefer an extractor with headings if close in size
        for name, blocks in scored:
            if sum(b.kind == "h" for b in blocks) >= 2 and _score(blocks) >= 0.85 * _score(best):
                best_name, best = name, blocks
                break
    warnings: list[str] = []
    best, removed = strip_navigation(best)
    if removed:
        warnings.append(f"Removed {removed} navigation line(s) from the extracted text")
    words = [sum(len(b.text.split()) for b in c[1]) for c in candidates]
    if max(words) > 0 and sum(len(b.text.split()) for b in best) < 0.6 * max(words):
        warnings.append("Extractors disagree about the amount of text on this page; check the preview")
    return best, best_name, warnings


def needs_javascript(html: str, blocks: list[HBlock]) -> bool:
    words = sum(len(b.text.split()) for b in blocks)
    if words >= 150:
        return False
    low = html.lower()
    markers = ('id="root"', 'id="app"', 'id="__next"', "data-reactroot", "ng-app", "nuxt", "enable javascript",
               "requires javascript", "you need to enable javascript", "<noscript")
    script_count = low.count("<script")
    return any(m in low for m in markers) or script_count >= 3
