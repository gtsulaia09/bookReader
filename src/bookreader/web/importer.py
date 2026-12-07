"""Website import workflow: analyse -> extract -> preview/correct -> commit.

The preview (chapters, extracted text, issues, user corrections) is stored in
``web_imports.preview_json`` so the user can leave and come back. Committing
produces a normal ``BookDocument``; from there on a web book is handled exactly
like an EPUB.
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict
from typing import Any, Callable

from ..config import Settings
from ..document import Block, BookDocument, ChapterDoc, SourceInfo, classify_title, normalize_text
from ..storage import Store
from .adapters import WebContext, adapter_for
from .discovery import ChapterRef
from .fetch import Fetcher
from .safety import normalize_url, validate_url

BLOCKING = ("[empty]", "[duplicate]")


class ImportBlocked(RuntimeError):
    pass


def make_fetcher(store: Store, s: Settings, allow_private: bool = False) -> Fetcher:
    return Fetcher(store, timeout=s.web_request_timeout_s, max_bytes=s.web_max_bytes, min_interval=s.web_min_interval_s,
                   respect_robots=s.web_respect_robots, allow_private=allow_private, contact=s.web_contact)


class WebImportService:
    def __init__(self, store: Store, *, allow_private: bool = False):
        self.store = store
        self.allow_private = allow_private  # tests only: lets fixtures run on 127.0.0.1

    # ---- records --------------------------------------------------------------
    def create(self, url: str, force_browser: bool = False) -> int:
        url = normalize_url(url)
        validate_url(url, self.allow_private)  # fail fast in the UI for obviously bad URLs
        now = time.time()
        preview = {"url": url, "force_browser": force_browser, "chapters": [], "status": "pending"}
        return int(self.store.x("INSERT INTO web_imports(url,status,preview_json,created_at,updated_at) VALUES(?,?,?,?,?)",
                                url, "pending", json.dumps(preview), now, now))

    def get(self, import_id: int) -> dict[str, Any]:
        r = self.store.q1("SELECT * FROM web_imports WHERE id=?", import_id)
        if not r:
            raise KeyError(import_id)
        r["preview"] = json.loads(r.pop("preview_json") or "{}")
        return r

    def _save(self, import_id: int, preview: dict[str, Any], status: str | None = None, error: str = "") -> None:
        preview["summary"] = summarize(preview)
        if status:
            preview["status"] = status
        self.store.x("UPDATE web_imports SET preview_json=?, status=COALESCE(?, status), error=?, updated_at=? WHERE id=?",
                     json.dumps(preview), status, error, time.time(), import_id)

    def _ctx(self, preview: dict[str, Any], progress: Callable[[float, str], None] | None) -> WebContext:
        s = self.store.settings()
        return WebContext(make_fetcher(self.store, s, self.allow_private), self.store.paths.browser_profiles,
                          allow_private=self.allow_private, render_timeout=s.web_render_timeout_s,
                          max_scrolls=s.web_max_scrolls, max_pages=s.web_max_pages,
                          force_browser=bool(preview.get("force_browser")), progress=progress)

    # ---- analyse + extract ---------------------------------------------------------
    def analyze(self, import_id: int, progress: Callable[[float, str], None] | None = None,
                check: Callable[[], None] | None = None) -> dict[str, Any]:
        rec = self.get(import_id)
        preview = rec["preview"]
        progress = progress or (lambda f, m: None)
        check = check or (lambda: None)
        ctx = self._ctx(preview, progress)
        adapter = adapter_for(preview["url"], preview.get("adapter"))
        try:
            self._save(import_id, preview, "analyzing")
            progress(0.01, "Analysing page")
            plan = adapter.discover_book(preview["url"], ctx)
            preview.update({
                "adapter": adapter.name, "book_url": plan.url, "title": plan.title, "author": plan.author,
                "description": plan.description, "site_name": plan.site_name, "cover_url": plan.cover_url,
                "page_type": plan.page_type, "method": plan.method, "warnings": plan.warnings,
                "analyzed_at": time.time(),
            })
            inline = plan.inline or []
            chapters = []
            for i, ref in enumerate(plan.chapters):
                ch = {"url": ref.url, "title": ref.title, "selected": True, "extra_pages": ref.extra_pages,
                      "status": "pending", "issues": [], "blocks": [], "words": 0, "method": "", "edited": False}
                if i < len(inline):
                    _fill(ch, inline[i])
                    if inline[i].kind == "front":
                        ch["selected"] = False
                if classify_title(ref.title or "") == "front":
                    ch["selected"] = False  # title page, imprint, colophon, licence: not part of the narration
                chapters.append(ch)
            preview["chapters"] = chapters
            if plan.cover_bytes:
                preview["cover_inline"] = True
                cover_path = self.store.paths.cache / f"web-import-{import_id}-cover"
                cover_path.write_bytes(plan.cover_bytes)
            self._save(import_id, preview, "extracting")
            n = len(chapters)
            for i, ch in enumerate(chapters):
                check()
                if ch["status"] != "pending":
                    continue
                progress(0.1 + 0.85 * i / max(1, n), f"Extracting {i + 1}/{n}: {ch['title'][:60]}")
                self._extract_one(adapter, ctx, ch)
                if i % 5 == 4:
                    self._save(import_id, preview)
            for ch in chapters:
                if ch["selected"] and ch["status"] == "ok" and ch["words"] < 30 and len(chapters) > 2:
                    ch["selected"] = False  # e.g. a title page with only the book's name
            self._validate(adapter, preview)
            self._save(import_id, preview, "ready")
            progress(1.0, "Ready for review")
            return preview
        except Exception as e:
            self._save(import_id, preview, "failed", error=f"{type(e).__name__}: {e}")
            raise
        finally:
            ctx.fetcher.close()

    def _extract_one(self, adapter, ctx: WebContext, ch: dict[str, Any], refresh: bool = False) -> None:
        try:
            ref = ChapterRef(ch["url"], ch["title"], ch.get("extra_pages") or [])
            doc = adapter.extract_chapter(ref, ctx, refresh=refresh)
            _fill(ch, doc)
        except Exception as e:  # noqa: BLE001 - recorded per chapter and shown in the preview
            ch.update({"status": "error", "issues": [f"[error] {type(e).__name__}: {e}"], "blocks": [], "words": 0})

    @staticmethod
    def _strip_repeated_boilerplate(preview: dict[str, Any]) -> None:
        """Drop site text repeated at the start/end of most chapters ("Buy this book at…", "Support the author")."""
        chs = [c for c in preview["chapters"] if c["status"] != "error" and not c.get("edited") and c.get("blocks")]
        if len(chs) < 3:
            return
        edge = 3
        counts: dict[str, int] = {}
        for c in chs:
            texts = {b["text"].strip() for b in c["blocks"][:edge] + c["blocks"][-edge:]}
            for t in texts:
                if t and len(t.split()) <= 25:
                    counts[t] = counts.get(t, 0) + 1
        repeated = {t for t, n in counts.items() if n >= max(3, int(0.6 * len(chs)))}
        if not repeated:
            return
        for c in chs:
            blocks = c["blocks"]
            keep = [b for i, b in enumerate(blocks)
                    if not (b["text"].strip() in repeated and (i < edge or i >= len(blocks) - edge))]
            if len(keep) != len(blocks) and keep:
                c["blocks"] = keep
                c["words"] = sum(len(b["text"].split()) for b in keep)
        note = "Removed text repeated on most chapter pages: " + "; ".join(f"“{t[:60]}”" for t in sorted(repeated)[:5])
        if note not in preview.setdefault("warnings", []):
            preview["warnings"].append(note)

    def _validate(self, adapter, preview: dict[str, Any]) -> None:
        self._strip_repeated_boilerplate(preview)
        sel = [c for c in preview["chapters"] if c["selected"] and c["status"] != "error"]
        docs = [_doc(c) for c in sel]
        issues = adapter.validate_extraction(docs)
        for c, iss in zip(sel, issues):
            c["issues"] = [i for i in c.get("issues", []) if i.startswith("[error]")] + iss
            if c["status"] in ("ok", "suspicious"):
                c["status"] = "suspicious" if iss else "ok"

    # ---- user corrections ------------------------------------------------------
    def update(self, import_id: int, changes: dict[str, Any]) -> dict[str, Any]:
        """Apply preview edits: chapters [{index, selected, title, blocks_text}], order [indices], remove [indices]."""
        rec = self.get(import_id)
        preview = rec["preview"]
        chapters = preview["chapters"]
        for k in ("title", "author", "description"):
            if k in changes:
                preview[k] = str(changes[k])
        for edit in changes.get("chapters", []):
            ch = chapters[int(edit["index"])]
            if "selected" in edit:
                ch["selected"] = bool(edit["selected"])
            if "title" in edit:
                ch["title"] = str(edit["title"])[:200]
                ch["edited"] = True
            if "text" in edit:
                paras = [normalize_text(p) for p in str(edit["text"]).split("\n\n")]
                ch["blocks"] = [{"kind": "p", "text": p} for p in paras if p]
                ch["words"] = sum(len(p.split()) for p in paras)
                ch["edited"] = True
                ch["status"] = "ok" if ch["words"] >= 30 else "suspicious"
        if "order" in changes:
            order = [int(i) for i in changes["order"]]
            if sorted(order) != list(range(len(chapters))):
                raise ValueError("order must be a permutation of chapter indices")
            chapters[:] = [chapters[i] for i in order]
        if "remove" in changes:
            rm = {int(i) for i in changes["remove"]}
            chapters[:] = [c for i, c in enumerate(chapters) if i not in rm]
        for url in changes.get("add_urls", []):
            url = validate_url(normalize_url(url), self.allow_private)
            chapters.append({"url": url, "title": "", "selected": True, "extra_pages": [], "status": "pending",
                             "issues": [], "blocks": [], "words": 0, "method": "", "edited": True})
        self._validate(adapter_for(preview["url"], preview.get("adapter")), preview)
        self._save(import_id, preview, "ready" if all(c["status"] != "pending" for c in chapters) else "extracting")
        return self.get(import_id)

    def extract_pending(self, import_id: int, indices: list[int] | None = None, refresh: bool = False,
                        progress: Callable[[float, str], None] | None = None) -> dict[str, Any]:
        """(Re-)extract chapters: newly added URLs, or chosen chapters with refresh=True."""
        preview = self.get(import_id)["preview"]
        ctx = self._ctx(preview, progress)
        adapter = adapter_for(preview["url"], preview.get("adapter"))
        try:
            for i, ch in enumerate(preview["chapters"]):
                if (indices is None and ch["status"] == "pending") or (indices is not None and i in indices):
                    if adapter.name == "gutenberg":
                        continue
                    self._extract_one(adapter, ctx, ch, refresh=refresh)
                    if not ch["title"]:
                        ch["title"] = f"Chapter {i + 1}"
            self._validate(adapter, preview)
            self._save(import_id, preview, "ready")
        finally:
            ctx.fetcher.close()
        return self.get(import_id)

    # ---- commit ----------------------------------------------------------------------
    def to_document(self, import_id: int, accept_warnings: bool = False) -> BookDocument:
        rec = self.get(import_id)
        p = rec["preview"]
        sel = [c for c in p["chapters"] if c["selected"]]
        if not sel:
            raise ImportBlocked("No chapters are selected.")
        blocking = [(i, c) for i, c in enumerate(sel) if c["status"] in ("pending", "error")
                    or any(x.startswith(BLOCKING) for x in c.get("issues", []))]
        if blocking and not accept_warnings:
            names = ", ".join(f"{i + 1}. {c['title'][:40]}" for i, c in blocking[:6])
            raise ImportBlocked(
                f"{len(blocking)} selected chapter(s) are empty, duplicated or failed to extract ({names}). "
                "Fix, deselect, or confirm that you want to import them anyway.")
        chapters = [_doc(c) for c in sel]
        for c, d in zip(sel, chapters):
            if c.get("edited"):
                d.warnings.append("Corrected by user during import")
        doc = BookDocument(
            title=p.get("title") or "Untitled web book", author=p.get("author") or "", chapters=chapters,
            description=p.get("description") or "",
            source=SourceInfo(kind="web", uri=p.get("book_url") or p["url"], site_name=p.get("site_name", ""),
                              method=f"{p.get('adapter')}:{p.get('page_type')}"),
            warnings=list(p.get("warnings", [])),
        )
        cover_file = self.store.paths.cache / f"web-import-{import_id}-cover"
        if cover_file.exists():
            doc.cover = cover_file.read_bytes()
            doc.cover_mime = "image/jpeg" if doc.cover[:3] == b"\xff\xd8\xff" else "image/png"
        elif p.get("cover_url"):
            try:
                s = self.store.settings()
                f = make_fetcher(self.store, s, self.allow_private)
                res = f.get(p["cover_url"], allow_binary=True)
                if res.content_type.startswith("image/") and len(res.body) < 8_000_000:
                    doc.cover, doc.cover_mime = res.body, res.content_type.split(";")[0]
                f.close()
            except Exception:  # noqa: BLE001 - the cover is optional
                pass
        return doc

    def commit(self, import_id: int, accept_warnings: bool = False) -> int:
        doc = self.to_document(import_id, accept_warnings)
        book_id = self.store.create_book(doc, chapter_selection=[True] * len(doc.chapters))
        self.store.x("UPDATE web_imports SET status='imported', book_id=?, updated_at=? WHERE id=?",
                     book_id, time.time(), import_id)
        return book_id


def _fill(ch: dict[str, Any], doc: ChapterDoc) -> None:
    ch["blocks"] = [asdict(b) for b in doc.blocks]
    ch["words"] = doc.word_count
    ch["method"] = doc.extraction_method
    ch["hash"] = doc.content_hash
    ch["extracted_at"] = time.time()
    if not ch.get("title") or ch["title"].startswith("Chapter ") and doc.title and not ch.get("edited"):
        ch["title"] = doc.title or ch.get("title") or ""
    ch["warnings"] = doc.warnings
    ch["status"] = "ok"


def _doc(c: dict[str, Any]) -> ChapterDoc:
    blocks = [Block(kind=b["kind"], text=b["text"]) for b in c.get("blocks", [])]
    d = ChapterDoc(title=c.get("title") or "Untitled", blocks=blocks, kind=classify_title(c.get("title") or ""),
                   source_ref=c.get("url"), extraction_method=c.get("method", ""), warnings=list(c.get("warnings", [])))
    return d


def summarize(preview: dict[str, Any]) -> dict[str, Any]:
    chs = preview.get("chapters", [])
    sel = [c for c in chs if c.get("selected")]
    ok = sum(1 for c in sel if c.get("status") == "ok")
    return {
        "chapters": len(chs), "selected": len(sel), "ok": ok,
        "suspicious": sum(1 for c in sel if c.get("status") == "suspicious"),
        "errors": sum(1 for c in sel if c.get("status") == "error"),
        "pending": sum(1 for c in sel if c.get("status") == "pending"),
        "words": sum(c.get("words", 0) for c in sel),
        "completeness": round(ok / len(sel), 3) if sel else 0.0,
    }
