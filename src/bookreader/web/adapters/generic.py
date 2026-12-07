"""Generic adapter: works on unknown sites using structure discovery heuristics."""

from __future__ import annotations

import re

from bs4 import BeautifulSoup

from ...document import Block, ChapterDoc, classify_title
from ...ingest.structure import split_into_chapters
from ..discovery import (ChapterRef, best_toc, find_next, find_prev, find_toc_link, is_pagination,
                         related_to_book)
from ..extract import page_links, page_meta
from .base import BookPlan, LoadedPage, WebContext, WebsiteAdapter, blocks_from_page, clean_title

CHAPTER_HEADING = re.compile(r"^\s*(chapter|part|book|prologue|epilogue|introduction|preface|foreword|appendix|"
                             r"afterword|letter|stave|[ivxlc]+\.?\s*$|\d+\.?\s*$)", re.I)


BYLINE = re.compile(r"^\s*(?i:by)\s+([A-Z][\w.’'\- ]{2,80}?)\.?\s*$")


class GenericAdapter(WebsiteAdapter):
    name = "generic"

    def detect(self, url: str) -> bool:
        return True

    # ---------------------------------------------------------------- discovery
    def discover_book(self, url: str, ctx: WebContext) -> BookPlan:
        page = ctx.load(url)
        meta = page_meta(page.html, page.final_url)
        links = page_links(page.html, page.final_url)
        blocks, method, warns = blocks_from_page(page)
        words = sum(len(b.text.split()) for b in blocks)
        title = clean_title(meta.title, meta.site_name)
        if re.fullmatch(r"\s*(table of )?contents\s*", title or "", re.I):  # a contents page names itself, not the book
            title = meta.site_name or title
        plan = BookPlan(url=page.final_url, title=title, author=meta.author, description=meta.description,
                        site_name=meta.site_name, cover_url=meta.image, page_type="", method=page.method,
                        chapters=[], warnings=list(warns))

        # 1) JSON-LD chapter list
        parts = [(u, n) for u, n in meta.has_parts if related_to_book(u, [page.final_url])]
        if len(parts) >= 2:
            plan.page_type, plan.chapters = "jsonld", [ChapterRef(u, n or f"Part {i + 1}") for i, (u, n) in enumerate(parts)]
            return plan

        # 2) a table of contents on this page
        toc = [r for r in best_toc(links, page.final_url) if related_to_book(r.url, [page.final_url])]
        if len(toc) >= 3 and words < 2500:
            plan.page_type, plan.chapters = "toc", toc
            return plan

        if not plan.author:  # "By Robert Louis Stevenson." near the top of the page
            for b in blocks[:6]:
                m = BYLINE.match(b.text)
                if m:
                    plan.author = m.group(1).strip()
                    break

        # 3) the whole book on one page (e.g. a single HTML file with chapter headings)
        if words > 1500:
            sblocks, smethod, _ = blocks_from_page(page, prefer_structure=True)
            heads = [b for b in sblocks if b.kind == "h" and CHAPTER_HEADING.match(b.text)]
            chapters = split_into_chapters(sblocks, default_title=title)
            sizes = sorted(c.word_count for c in chapters if c.kind != "front")
            # titled chapters ("Story of the Door"): many long sections and no reader navigation to other pages
            titled_book = (words > 6000 and len(sizes) >= 4 and sizes[len(sizes) // 2] >= 400
                           and not find_next(links, meta, page.final_url) and not find_prev(links, meta, page.final_url))
            if len(heads) >= 3 or titled_book:
                for i, c in enumerate(chapters):
                    c.source_ref = f"{page.final_url}#section-{i + 1}"
                    c.extraction_method = smethod
                plan.page_type, plan.inline = "book", chapters
                plan.chapters = [ChapterRef(c.source_ref or page.final_url, c.title) for c in chapters]
                return plan

        # 4) a chapter page: look for its book's contents page
        toc_url = find_toc_link(links, meta, page.final_url)
        if toc_url and related_to_book(toc_url, [page.final_url]):
            try:
                tpage = ctx.load(toc_url)
                tlinks = page_links(tpage.html, tpage.final_url)
                ttoc = [r for r in best_toc(tlinks, tpage.final_url) if related_to_book(r.url, [tpage.final_url, page.final_url])]
                if len(ttoc) >= 2 and any(_same_url(r.url, page.final_url) for r in ttoc):
                    tmeta = page_meta(tpage.html, tpage.final_url)
                    plan.title = clean_title(tmeta.title, tmeta.site_name) or plan.title
                    plan.author = tmeta.author or plan.author
                    plan.description = tmeta.description or plan.description
                    plan.cover_url = tmeta.image or plan.cover_url
                    plan.page_type, plan.chapters = "toc", ttoc
                    plan.url = tpage.final_url
                    plan.warnings.append(f"Started from a chapter; found the table of contents at {tpage.final_url}")
                    return plan
            except Exception as e:  # noqa: BLE001 - fall back to navigation chain
                plan.warnings.append(f"Contents page could not be used: {e}")

        # 5) follow previous/next navigation, bounded
        chain = self._walk_chain(page, ctx)
        if len(chain) > 1:
            plan.page_type, plan.chapters = "chain", chain
            return plan

        # 6) single chapter / article
        heading = next((b.text for b in blocks if b.kind == "h"), "")
        plan.page_type = "chapter"
        plan.chapters = [ChapterRef(page.final_url, heading or title or "Chapter 1")]
        return plan

    def _walk_chain(self, start: LoadedPage, ctx: WebContext) -> list[ChapterRef]:
        anchors = [start.final_url]
        visited = {_key(start.final_url)}

        def step(page: LoadedPage, direction: str) -> tuple[str, LoadedPage | None]:
            meta = page_meta(page.html, page.final_url)
            links = page_links(page.html, page.final_url)
            nxt = find_next(links, meta, page.final_url) if direction == "next" else find_prev(links, meta, page.final_url)
            if not nxt or _key(nxt) in visited or not related_to_book(nxt, anchors):
                return "", None
            return nxt, None

        # walk backwards to the first chapter
        back: list[ChapterRef] = []
        cur = start
        budget = ctx.max_pages
        while budget > 0:
            prev_url, _ = step(cur, "prev")
            if not prev_url or is_pagination(prev_url, cur.final_url):
                break
            visited.add(_key(prev_url))
            cur = ctx.load(prev_url)
            back.append(ChapterRef(cur.final_url, _page_heading(cur)))
            budget -= 1
            ctx.progress(0.02, f"Discovering chapters (back): {len(back)}")
        back.reverse()

        chain = back + [ChapterRef(start.final_url, _page_heading(start))]
        cur = start
        while budget > 0:
            next_url, _ = step(cur, "next")
            if not next_url:
                break
            visited.add(_key(next_url))
            nxt = ctx.load(next_url)
            if is_pagination(cur.final_url, next_url):
                chain[-1].extra_pages.append(nxt.final_url)
            else:
                chain.append(ChapterRef(nxt.final_url, _page_heading(nxt)))
            cur = nxt
            budget -= 1
            ctx.progress(0.05, f"Discovering chapters: {len(chain)}")
        if budget <= 0:
            chain[-1].title += "  (page limit reached; raise 'max pages' in Settings to continue)"
        return chain

    # ---------------------------------------------------------------- extraction
    def extract_chapter(self, ref: ChapterRef, ctx: WebContext, refresh: bool = False) -> ChapterDoc:
        page = ctx.load(ref.url, refresh=refresh)
        blocks, method, warnings = blocks_from_page(page)
        # pagination inside a chapter: follow next links that are page 2..n of this chapter
        pages = list(ref.extra_pages)
        seen = {_key(page.final_url)} | {_key(u) for u in pages}
        cur = page
        for _ in range(50):
            if pages:
                break  # already known from discovery
            meta = page_meta(cur.html, cur.final_url)
            nxt = find_next(page_links(cur.html, cur.final_url), meta, cur.final_url)
            if not nxt or _key(nxt) in seen or not is_pagination(cur.final_url, nxt):
                break
            seen.add(_key(nxt))
            cur = ctx.load(nxt, refresh=refresh)
            more, _, w2 = blocks_from_page(cur)
            blocks += more
            warnings += w2
        for u in pages:
            p2 = ctx.load(u, refresh=refresh)
            more, _, w2 = blocks_from_page(p2)
            blocks += more
            warnings += w2
        title = ref.title or _page_heading(page)
        doc_blocks = [Block(kind=b.kind if b.kind in ("p", "h", "quote", "note", "verse") else "p", text=b.text)  # type: ignore[arg-type]
                      for b in blocks if b.text.strip()]
        ch = ChapterDoc(title=title, blocks=doc_blocks, kind=classify_title(title), source_ref=ref.url,
                        extraction_method=method, warnings=list(dict.fromkeys(warnings)))
        return self.normalize_content(ch)


def _page_heading(page: LoadedPage) -> str:
    soup = BeautifulSoup(page.html, "lxml")
    for tag in soup.find_all(["h1", "h2"]):
        if tag.find_parent(["header", "nav", "footer", "aside"]) is None:
            text = " ".join(tag.get_text(" ", strip=True).split())
            if 2 <= len(text) <= 150:
                return text
    blocks, _, _ = blocks_from_page(page)
    h = next((b.text for b in blocks if b.kind == "h"), "")
    if h:
        return h[:150]
    meta = page_meta(page.html, page.final_url)
    return clean_title(meta.title, meta.site_name)[:150]


def _key(url: str) -> str:
    return url.split("#")[0].rstrip("/").lower()


def _same_url(a: str, b: str) -> bool:
    return _key(a) == _key(b)

