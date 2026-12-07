"""Turn (X)HTML into ordered blocks. Shared by the EPUB and website importers."""

from __future__ import annotations

import re
import warnings

from bs4 import BeautifulSoup, NavigableString, Tag, XMLParsedAsHTMLWarning

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

from .structure import HBlock

BLOCK_TAGS = {"p", "div", "li", "blockquote", "pre", "h1", "h2", "h3", "h4", "h5", "h6",
              "section", "article", "aside", "header", "footer", "main", "figure", "figcaption",
              "dd", "dt", "td", "tr", "table", "ul", "ol", "dl", "hr", "br", "body", "html", "nav"}
SKIP_TAGS = {"script", "style", "noscript", "template", "svg", "math", "iframe", "object", "embed",
             "button", "form", "input", "select", "textarea", "head", "img", "video", "audio", "canvas"}
_NOTEREF_RE = re.compile(r"(noteref|footnote-ref|fnref|endnote-ref)", re.I)
_NOTE_RE = re.compile(r"(footnote|endnote|rearnote)", re.I)


def _is_noteref(tag: Tag) -> bool:
    et = tag.get("epub:type") or tag.get("role") or ""
    if _NOTEREF_RE.search(str(et)):
        return True
    cls = " ".join(tag.get("class") or [])
    if _NOTEREF_RE.search(cls):
        return True
    if tag.name == "sup":
        txt = tag.get_text(strip=True)
        if re.fullmatch(r"\[?\(?\d{1,3}\)?\]?|[*†‡§]", txt or ""):
            return True
    if tag.name == "a":
        txt = tag.get_text(strip=True)
        href = tag.get("href") or ""
        if re.fullmatch(r"\[?\d{1,3}\]?", txt or "") and ("#" in href) and re.search(r"(note|fn|ftn)", href, re.I):
            return True
    return False


def _is_note_container(tag: Tag) -> bool:
    et = str(tag.get("epub:type") or "") + " " + str(tag.get("role") or "")
    cls = " ".join(tag.get("class") or [])
    return bool(_NOTE_RE.search(et) or (tag.name in ("aside", "section", "div", "ol") and _NOTE_RE.search(cls)))


def html_to_blocks(html: str | bytes, ref: str = "", anchors: dict[str, str] | None = None) -> list[HBlock]:
    """Extract blocks in document order.

    ``anchors`` maps element ids to chapter titles; when an element with such an
    id (or a descendant) starts, the next block is marked as a hard cut.
    """
    soup = BeautifulSoup(html, "lxml")
    root = soup.body or soup
    out: list[HBlock] = []
    pending_cut: list[str] = []
    anchors = anchors or {}

    def flush(buf: list[str], kind: str, level: int = 0) -> None:
        text = "".join(buf)
        text = re.sub(r"[ \t ]+", " ", text)
        text = re.sub(r" *\n *", "\n", text).strip()
        if not text:
            return
        b = HBlock(kind=kind, text=text, level=level, ref=ref)
        if pending_cut:
            b.cut = True
            b.cut_title = pending_cut[0]
            pending_cut.clear()
        out.append(b)

    def walk(node: Tag, kind: str, level: int) -> None:
        buf: list[str] = []
        for child in node.children:
            if isinstance(child, NavigableString):
                if child.__class__.__name__ in ("Comment", "CData", "ProcessingInstruction", "Doctype"):
                    continue
                buf.append(str(child).replace("\n", " "))
                continue
            if not isinstance(child, Tag):
                continue
            name = child.name.lower() if child.name else ""
            cid = child.get("id")
            if cid and cid in anchors:
                flush(buf, kind, level)
                buf = []
                pending_cut.append(anchors[cid])
            if name in SKIP_TAGS:
                continue
            if child.get("hidden") is not None or "display:none" in str(child.get("style") or "").replace(" ", ""):
                continue
            if _is_noteref(child):
                continue
            if name == "br":
                buf.append("\n")
                continue
            if name in BLOCK_TAGS:
                flush(buf, kind, level)
                buf = []
                if name == "hr":
                    continue
                if _is_note_container(child):
                    walk(child, "note", 0)
                elif re.fullmatch(r"h[1-6]", name):
                    walk(child, "h", int(name[1]))
                elif name == "blockquote":
                    walk(child, "quote" if kind == "p" else kind, level)
                elif name == "pre":
                    walk(child, "verse", level)
                else:
                    walk(child, kind, level)
            else:
                _inline(child, buf)  # inline element: same paragraph
        flush(buf, kind, level)

    def _inline(node: Tag, buf: list[str]) -> None:
        for child in node.children:
            if isinstance(child, NavigableString):
                if child.__class__.__name__ in ("Comment", "CData", "ProcessingInstruction", "Doctype"):
                    continue
                buf.append(str(child).replace("\n", " "))
            elif isinstance(child, Tag):
                n = (child.name or "").lower()
                if n in SKIP_TAGS or _is_noteref(child):
                    continue
                if n == "br":
                    buf.append("\n")
                    continue
                _inline(child, buf)

    walk(root, "p", 0)
    return out
