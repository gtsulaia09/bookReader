"""A local web server that imitates different online-book architectures."""

from __future__ import annotations

import html
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from .make_books import CHAPTERS

CHROME_TOP = """<header><nav><a href="/">Home</a> <a href="/about">About</a> <a href="/login">Sign in</a>
<a href="/forum">Forum</a></nav></header>"""
CHROME_BOTTOM = """<footer><a href="/privacy">Privacy</a> <a href="/terms">Terms</a> <a href="/contact">Contact</a>
<p>© Example Reading Site</p></footer>"""
AD = '<div class="ad-banner"><p>Advertisement</p><p>Buy shoes now! Great deals on shoes.</p></div>'
COMMENTS = """<section class="comments"><h3>Comments</h3><div class="comment"><p>Great chapter!!!</p></div>
<div class="comment"><p>Can't wait for the next one.</p></div></section>"""


def _paras(i: int) -> str:
    return "".join(f"<p>{html.escape(p)}</p>" for p in CHAPTERS[i][1])


def page(title: str, body: str, head: str = "") -> str:
    return f"""<!doctype html><html><head><meta charset="utf-8"><title>{html.escape(title)} | Example Reads</title>
<meta property="og:site_name" content="Example Reads">{head}</head><body>{CHROME_TOP}<main>{body}</main>{CHROME_BOTTOM}</body></html>"""


def toc_site(path: str, query: dict) -> str | None:
    if path in ("/toc/", "/toc/index.html"):
        items = "".join(f'<li><a href="/toc/chapter-{i + 1}.html">{html.escape(t)}</a></li>' for i, (t, _) in enumerate(CHAPTERS))
        return page("The Lighthouse Keeper's Daughter",
                    f"<h1>The Lighthouse Keeper's Daughter</h1><p class='by'>by Test Author</p>"
                    f"<p>A short novel about a lighthouse.</p><h2>Table of Contents</h2><ol class='toc'>{items}</ol>",
                    head='<meta name="author" content="Test Author">')
    for i, (t, _) in enumerate(CHAPTERS):
        if path == f"/toc/chapter-{i + 1}.html":
            nav = ('<div class="chapter-nav">' + (f'<a href="/toc/chapter-{i}.html">« Previous</a>' if i else "")
                   + '<a href="/toc/">Table of Contents</a>'
                   + (f'<a href="/toc/chapter-{i + 2}.html">Next »</a>' if i + 1 < len(CHAPTERS) else "") + "</div>")
            return page(t, f"{nav}<article><h1>{html.escape(t)}</h1>{_paras(i)}</article>{AD}{nav}{COMMENTS}")
    return None


def chain_site(path: str, query: dict) -> str | None:
    for i, (t, _) in enumerate(CHAPTERS):
        if path == f"/chain/read/{1000 + i}":
            prev = f'<a href="/chain/read/{999 + i}">Previous Chapter</a>' if i else ""
            nxt = f'<a href="/chain/read/{1001 + i}">Next Chapter</a>' if i + 1 < len(CHAPTERS) else ""
            return page(t, f"<div class='reader'><h2>{html.escape(t)}</h2><div class='text'>{_paras(i)}</div>"
                           f"<div class='nav'>{prev} {nxt}</div></div>{COMMENTS}")
    return None


def paged_site(path: str, query: dict) -> str | None:
    """Each chapter split over two pages (?page=2), then a link to the next chapter."""
    for i, (t, paras) in enumerate(CHAPTERS):
        if path == f"/paged/story/ch{i + 1}":
            pg = int(query.get("page", ["1"])[0])
            half = max(1, len(paras) // 2)
            chunk = paras[:half] if pg == 1 else paras[half:]
            body = "".join(f"<p>{html.escape(p)}</p>" for p in chunk)
            if pg == 1:
                nxt = f'<a rel="next" href="/paged/story/ch{i + 1}?page=2">Next page</a>'
            elif i + 1 < len(CHAPTERS):
                nxt = f'<a rel="next" href="/paged/story/ch{i + 2}">Next chapter</a>'
            else:
                nxt = ""
            prev = f'<a rel="prev" href="/paged/story/ch{i}">Previous</a>' if i and pg == 1 else ""
            return page(t, f"<h1>{html.escape(t)}</h1><div class='content'>{body}</div><p class='pager'>{prev} {nxt}</p>")
    return None


def single_site(path: str, query: dict) -> str | None:
    if path != "/single/book.html":
        return None
    # repeat the chapters' paragraphs to exceed the "whole book on one page" threshold
    parts = []
    for i, (t, paras) in enumerate(CHAPTERS):
        parts.append(f"<h2>{html.escape(t)}</h2>")
        for k in range(4):
            parts.extend(f"<p>{html.escape(p)} [{k}]</p>" for p in paras)
    return page("The Lighthouse Keeper's Daughter", "<h1>The Lighthouse Keeper's Daughter</h1>" + "".join(parts))


def jsonld_site(path: str, query: dict) -> str | None:
    if path == "/ld/book":
        parts = [{"@type": "Chapter", "name": t, "url": f"/ld/part/{i + 1}"} for i, (t, _) in enumerate(CHAPTERS)]
        ld = {"@context": "https://schema.org", "@type": "Book", "name": "The Lighthouse Keeper's Daughter",
              "author": {"@type": "Person", "name": "Test Author"}, "hasPart": parts}
        return page("Book", "<h1>Book landing page</h1><p>Start reading below.</p>",
                    head=f'<script type="application/ld+json">{json.dumps(ld)}</script>')
    for i, (t, _) in enumerate(CHAPTERS):
        if path == f"/ld/part/{i + 1}":
            return page(t, f"<article><h1>{html.escape(t)}</h1>{_paras(i)}</article>")
    return None


def spa_site(path: str, query: dict) -> str | None:
    """Content exists only after JavaScript runs (fetches JSON after a delay)."""
    if path == "/spa/api/chapter":
        n = int(query.get("n", ["1"])[0]) - 1
        return json.dumps({"title": CHAPTERS[n][0], "paragraphs": CHAPTERS[n][1], "has_next": n + 1 < len(CHAPTERS)})
    if path == "/spa/read":
        return """<!doctype html><html><head><title>Reader</title></head><body><div id="root">Loading…</div>
<noscript>You need to enable JavaScript to run this app.</noscript>
<script>
const n = new URLSearchParams(location.search).get('n') || '1';
setTimeout(async () => {
  const r = await fetch('/spa/api/chapter?n=' + n); const d = await r.json();
  const root = document.getElementById('root'); root.innerHTML = '';
  const h = document.createElement('h1'); h.textContent = d.title; root.appendChild(h);
  const art = document.createElement('article');
  for (const p of d.paragraphs) { const e = document.createElement('p'); e.textContent = p; art.appendChild(e); }
  root.appendChild(art);
  const nav = document.createElement('div');
  if (+n > 1) { const a = document.createElement('a'); a.href = '/spa/read?n=' + (+n - 1); a.textContent = 'Previous'; nav.appendChild(a); }
  if (d.has_next) { const a = document.createElement('a'); a.href = '/spa/read?n=' + (+n + 1); a.textContent = 'Next'; nav.appendChild(a); }
  root.appendChild(nav);
}, 400);
</script><script>/* analytics */</script><script>/* more */</script></body></html>"""
    return None


def scroll_site(path: str, query: dict) -> str | None:
    """Infinite scroll: paragraphs of a long chapter are appended as the reader scrolls."""
    if path != "/scroll/reader":
        return None
    paras = [p for _, ps in CHAPTERS for p in ps]
    return f"""<!doctype html><html><head><title>The Lighthouse Keeper's Daughter - Scroll Reader</title></head>
<body><div id="app"></div><script>
const P = {json.dumps(paras)}; let i = 0;
const app = document.getElementById('app');
const h = document.createElement('h1'); h.textContent = "The Lighthouse Keeper's Daughter"; app.appendChild(h);
const box = document.createElement('article'); app.appendChild(box);
function more() {{ for (let k = 0; k < 3 && i < P.length; k++, i++) {{
  const e = document.createElement('p'); e.textContent = P[i]; e.style.minHeight = '700px'; box.appendChild(e); }} }}
more();
window.addEventListener('scroll', () => {{ if (window.innerHeight + window.scrollY >= document.body.scrollHeight - 50) setTimeout(more, 150); }});
</script><script></script><script></script></body></html>"""


TITLED = ["Story of the Door", "Search for the Keeper", "The Night of the Gale", "A Letter from Whitby", "Morning Tide"]


def titled_site(path: str, query: dict) -> str | None:
    """Standard-Ebooks-like single page: chapters with titles but no "Chapter N", plus imprint and colophon."""
    if path != "/titled/single-page":
        return None
    paras = [p for _, ps in CHAPTERS for p in ps]
    parts = ["<section><h2>Imprint</h2><p>This ebook is a test fixture produced for BookReader.</p></section>"]
    for i, t in enumerate(TITLED):
        body = "".join(f"<p>{html.escape(paras[(i * 3 + k) % len(paras)])} ({i}.{k})</p>" for k in range(60))
        parts.append(f"<section><h2>{html.escape(t)}</h2>{body}</section>")
    parts.append("<section><h2>Colophon</h2><p>The fixture was set in a fictional typeface.</p></section>")
    return page("The Lighthouse Keeper's Daughter", "<h1>The Lighthouse Keeper's Daughter</h1>"
                "<p>By Test Author.</p>" + "".join(parts))


def _sidebar() -> str:
    items = []
    for i, (t, _) in enumerate(CHAPTERS):
        sub = "".join(f'<li class="chapter-item"><a href="/mdbook/ch{i:02d}-{k:02d}.html">{i}.{k}. Section {k}</a></li>'
                      for k in (1, 2))
        items.append(f'<li class="chapter-item"><a href="/mdbook/ch{i:02d}-00.html">{i}. {html.escape(t)}</a></li>'
                     f'<li><ol class="section">{sub}</ol></li>')
    return f'<nav class="sidebar"><div class="scrollbox"><ol class="chapter">{"".join(items)}</ol></div></nav>'


def mdbook_site(path: str, query: dict) -> str | None:
    """Documentation-book layout: chapters and their sections in nested sidebar lists, on every page."""
    if path == "/mdbook/index.html":
        return page("Lighthouse Book", _sidebar() + "<h1>Lighthouse Book</h1><p>Welcome. Use the sidebar.</p>")
    for i, (t, paras) in enumerate(CHAPTERS):
        if path == f"/mdbook/ch{i:02d}-00.html":
            return page(t, _sidebar() + f"<article><h1>{html.escape(t)}</h1>{_paras(i)}</article>")
        for k in (1, 2):
            if path == f"/mdbook/ch{i:02d}-{k:02d}.html":
                body = "".join(f"<p>{html.escape(p)} (section {k})</p>" for p in paras)
                return page(f"Section {k}", _sidebar() + f"<article><h1>{i}.{k}. Section {k}</h1>{body}</article>")
    return None


SLUGS = ["intro", "letter", "storm", "morning"]


def named_site(path: str, query: dict) -> str | None:
    """Contents list of plain titles (no numbers or "Chapter"), download links, and a repeated sales line."""
    if path == "/named/":
        toc = "".join(f'<li><a href="/named/{i:02d}_{SLUGS[i]}.html">{html.escape(t.split(": ")[-1])}</a></li>'
                      for i, (t, _) in enumerate(CHAPTERS))
        dl = ('<ul class="links"><li><a href="/named/book.pdf">This book as a PDF</a></li>'
              '<li><a href="/named/book.epub">This book as an EPUB</a></li><li><a href="/named/errata.html">Errata</a></li></ul>')
        return page("Lighthouse", f"<h1>The Lighthouse Keeper's Daughter</h1><div id='contents'><ol class='toc'>{toc}</ol></div>{dl}")
    for i, (t, _) in enumerate(CHAPTERS):
        if path == f"/named/{i:02d}_{SLUGS[i]}.html":
            return page(t, f"<p>Buy this book at Example.com</p><h1>{html.escape(t)}</h1>{_paras(i)}"
                           "<p>Buy this book at Example.com</p>")
    return None


HANDLERS = [toc_site, chain_site, paged_site, single_site, jsonld_site, spa_site, scroll_site, titled_site, mdbook_site,
            named_site]


class _H(BaseHTTPRequestHandler):
    def log_message(self, *a):  # quiet
        pass

    def do_GET(self):  # noqa: N802
        u = urlsplit(self.path)
        q = parse_qs(u.query)
        for h in HANDLERS:
            body = h(u.path, q)
            if body is not None:
                data = body.encode()
                self.send_response(200)
                ctype = "application/json" if u.path.startswith("/spa/api") else "text/html; charset=utf-8"
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
        self.send_response(404)
        self.end_headers()


def serve() -> tuple[ThreadingHTTPServer, str]:
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"
