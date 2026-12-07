"""Context-aware book translation.

Per book (once): analysis of genre/voice/register, Russian title, and a
glossary of names and recurring terms with gender.
Per chapter: new-term glossary update, then chunk-by-chunk translation where
each request carries the book profile, the relevant glossary entries, short
summaries of the preceding chapters, the immediately preceding paragraphs
(source and the Russian already produced) and a look-ahead paragraph.
Optional second pass: a literary editor prompt polishes the draft against the
source. Results are saved paragraph by paragraph, so translation resumes
exactly where it stopped.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from typing import Any, Callable

from ..storage import Store
from . import prompts as P
from .chunking import Chunk, Unit, make_chunks, make_units
from .llm import OllamaBackend
from .validate import check_chapter, check_paragraph, unknown_russian_words

SERIOUS = {"missing", "untranslated", "meta-text", "too-short", "repetition", "foreign-script", "truncated", "english-left"}
_MARK = re.compile(r"<<\s*(\d+)\s*>>")
_STOP = set("""I A An The And But Or If When While Then This That These Those It He She We They You His Her Their Our My
Your Its Yes No Not Oh Ah Well So Now Here There What Who Why How Where Which Mr Mrs Ms Dr Sir Madam Miss Lord Lady
Monday Tuesday Wednesday Thursday Friday Saturday Sunday January February March April May June July August September
October November December Chapter Part Book Prologue Epilogue Contents One Two Three Four Five Six Seven Eight Nine Ten
After Before As At By For From In Into Of On To With Without Once Every Each All Some Any Nobody Somebody Everybody
Nothing Something Everything Whatever Whoever Perhaps Still Yet Even Just Only Then Than Also Too Very Quite Do Did Does
Is Was Were Are Be Been Has Had Have Will Would Could Should Might Must Can Let Go Come Keep Break Thank Please God""".split())
_HONORIFIC = r"(?:Mr|Mrs|Ms|Dr|Miss|Captain|Capt|Sir|Lady|Lord|Professor|Prof|Father|Mother|Aunt|Uncle|Colonel|General|King|Queen|Prince|Princess|Saint|St)\.?"
_NAME = re.compile(rf"\b((?:{_HONORIFIC}\s+)?[A-Z][a-z’'\-]+(?:\s+(?:of\s+|de\s+|van\s+)?[A-Z][a-z’'\-]+){{0,3}})")


def _ru_count_ok(n_markers: int, parsed: dict[int, str]) -> bool:
    return len(parsed) == n_markers and all(parsed.get(i + 1, "").strip() for i in range(n_markers))


def parse_marked(text: str) -> dict[int, str]:
    parts = _MARK.split(text)
    out: dict[int, str] = {}
    for i in range(1, len(parts) - 1, 2):
        n = int(parts[i])
        body = parts[i + 1].strip()
        if n in out:
            return {}  # duplicated marker: unreliable output
        out[n] = body
    return out


def name_candidates(text: str) -> Counter[str]:
    counts: Counter[str] = Counter()
    mid_sentence: Counter[str] = Counter()
    for m in _NAME.finditer(text):
        name = re.sub(r"[’']s$", "", m.group(1)).strip("’'-")
        first = name.split()[0].rstrip(".")
        if name in _STOP or (len(name.split()) == 1 and first in _STOP):
            continue
        if len(name) < 3:
            continue
        counts[name] += 1
        before = text[max(0, m.start() - 3): m.start()]
        if not re.search(r"[.!?…\"“”«]\s*$|^\s*$", before) and not before.endswith("\n"):
            mid_sentence[name] += 1
    # keep names seen at least once mid-sentence (real proper nouns), or seen often
    return Counter({n: c for n, c in counts.items() if mid_sentence[n] or c >= 4})


def _example(text: str, term: str, width: int = 160) -> str:
    i = text.find(term)
    if i < 0:
        return ""
    s = max(0, i - width // 2)
    return " ".join(text[s: i + len(term) + width // 2].split())


class TranslationEngine:
    def __init__(self, store: Store, backend: OllamaBackend | None = None):
        self.store = store
        s = store.settings()
        self.backend = backend or OllamaBackend(s.ollama_url)

    # ------------------------------------------------------------------ helpers
    @property
    def s(self):
        return self.store.settings()

    def _chat(self, system: str, user: str, *, model: str | None = None, temperature: float | None = None,
              max_tokens: int = 4096) -> str:
        s = self.s
        return self.backend.chat(model or s.translation_model, system, user,
                                 temperature=s.llm_temperature if temperature is None else temperature,
                                 num_ctx=s.llm_context_tokens, max_tokens=max_tokens)

    def _chat_json(self, system: str, user: str, max_tokens: int = 3000) -> Any:
        s = self.s
        return self.backend.chat_json(s.effective_analysis_model, system, user, temperature=0.2,
                                      num_ctx=s.llm_context_tokens, max_tokens=max_tokens)

    def _book_text(self, book_id: int) -> list[tuple[dict, str]]:
        out = []
        for ch in self.store.chapters(book_id, selected_only=True):
            paras = self.store.paragraphs(ch["id"])
            out.append((ch, "\n\n".join(p["source"] for p in paras)))
        return out

    # ------------------------------------------------------------------ analysis
    def analyze_book(self, book_id: int, progress: Callable[[float, str], None] = lambda f, m: None) -> dict:
        book = self.store.book(book_id)
        assert book
        chapters = self._book_text(book_id)
        full = "\n\n".join(t for _, t in chapters)
        words = full.split()
        n = len(words)
        picks = [0, max(0, n // 2 - 450), max(0, n - 900)] if n > 2700 else [0]
        excerpts = "\n\n[...]\n\n".join(" ".join(words[i:i + 900]) for i in picks)
        progress(0.1, "Analysing genre, voice and style")
        analysis = self._chat_json(P.ANALYSIS_SYSTEM, P.ANALYSIS_USER.format(
            title=book["title"], author=book["author"] or "unknown", excerpts=excerpts))
        if not isinstance(analysis, dict):
            analysis = {}
        self.store.update_book(book_id, analysis_json=json.dumps(analysis, ensure_ascii=False),
                               title_ru=str(analysis.get("title_ru") or "")[:300],
                               author_ru=str(analysis.get("author_ru") or "")[:200])
        progress(0.4, "Building the glossary of names and terms")
        cands = name_candidates(full)
        top = [n for n, _ in cands.most_common(80)]
        self._glossary_for(book_id, top, full, analysis.get("genre", ""), progress, 0.4, 0.95)
        self.store.update_book(book_id, analysis_status="done")
        progress(1.0, "Analysis complete")
        return analysis

    def _glossary_for(self, book_id: int, terms: list[str], text: str, genre: str,
                      progress: Callable[[float, str], None], p0: float, p1: float) -> int:
        known = {g["term"] for g in self.store.glossary(book_id)}
        todo = [t for t in terms if t not in known]
        added = 0
        book = self.store.book(book_id) or {}
        for bi in range(0, len(todo), 30):
            batch = todo[bi: bi + 30]
            items = "\n".join(f"- {t}: \"{_example(text, t)}\"" for t in batch)
            progress(p0 + (p1 - p0) * bi / max(1, len(todo)), f"Glossary: {bi + len(batch)}/{len(todo)} terms")
            try:
                data = self._chat_json(P.GLOSSARY_SYSTEM, P.GLOSSARY_USER.format(
                    title=book.get("title", ""), genre=genre or "fiction", items=items))
            except (json.JSONDecodeError, ValueError):
                continue
            entries = data.get("items", []) if isinstance(data, dict) else data if isinstance(data, list) else []
            for e in entries:
                if not isinstance(e, dict):
                    continue
                term = str(e.get("term", "")).strip()
                tr = str(e.get("translation", "")).strip()
                if term in batch and tr and tr.lower() != term.lower():
                    self.store.upsert_glossary(book_id, term, tr, str(e.get("category") or "term")[:20],
                                               str(e.get("gender") or "")[:1], str(e.get("notes") or "")[:200])
                    added += 1
        return added

    def ensure_chapter_terms(self, chapter: dict) -> int:
        text = "\n\n".join(p["source"] for p in self.store.paragraphs(chapter["id"]))
        cands = name_candidates(text)
        book = self.store.book(chapter["book_id"]) or {}
        analysis = json.loads(book.get("analysis_json") or "{}")
        return self._glossary_for(chapter["book_id"], [n for n, _ in cands.most_common(40)], text,
                                  analysis.get("genre", ""), lambda f, m: None, 0, 0)

    def summarize_chapter(self, chapter: dict, force: bool = False) -> str:
        if chapter.get("summary_en") and not force:
            return chapter["summary_en"]
        words = "\n\n".join(p["source"] for p in self.store.paragraphs(chapter["id"])).split()
        text = " ".join(words) if len(words) <= 3500 else " ".join(words[:2500]) + "\n[...]\n" + " ".join(words[-900:])
        summary = self._chat(P.SUMMARY_SYSTEM, P.SUMMARY_USER.format(words=120, title=chapter["title"], text=text),
                             model=self.s.effective_analysis_model, temperature=0.2, max_tokens=400).strip()
        self.store.update_chapter(chapter["id"], summary_en=summary)
        return summary

    # ------------------------------------------------------------------ context
    def _profile(self, book: dict) -> str:
        a = json.loads(book.get("analysis_json") or "{}")
        lines = [f'BOOK: "{book["title"]}" by {book["author"] or "unknown author"}'
                 + (f' (Russian title: «{book["title_ru"]}»)' if book.get("title_ru") else "")]
        for k, label in (("genre", "Genre"), ("setting", "Setting"), ("narration", "Narration"), ("tone", "Tone"),
                         ("style", "Style"), ("register_notes", "Forms of address")):
            if a.get(k):
                lines.append(f"{label}: {a[k]}")
        notes = self.s.translation_notes.strip()
        if notes:
            lines.append(f"Translator's instructions from the publisher: {notes}")
        return "\n".join(lines)

    def _glossary_block(self, glossary: list[dict], text: str) -> str:
        relevant = []
        low = text.lower()
        for g in glossary:
            if g["term"].lower() in low:
                relevant.append(g)
        cast = [g for g in glossary if g["category"] == "character"][:8]
        for g in cast:
            if g not in relevant:
                relevant.append(g)
        if not relevant:
            return ""
        out = ["GLOSSARY (use these renderings; inflect as Russian grammar requires):"]
        for g in relevant[:40]:
            extra = ", ".join(x for x in (g["category"], {"m": "male", "f": "female"}.get(g["gender"], ""), g["notes"]) if x)
            out.append(f"- {g['term']} → {g['translation']}" + (f" ({extra})" if extra else ""))
        return "\n".join(out)

    def _story_so_far(self, chapter: dict) -> str:
        prev = self.store.q("SELECT * FROM chapters WHERE book_id=? AND selected=1 AND idx<? ORDER BY idx DESC LIMIT 3",
                            chapter["book_id"], chapter["idx"])
        parts = [f'- {c["title"]}: {c["summary_en"]}' for c in reversed(prev) if c["summary_en"]]
        return ("STORY SO FAR (previous chapters):\n" + "\n".join(parts)) if parts else ""

    # ------------------------------------------------------------------ translation
    def translate_chapter(self, chapter_id: int, progress: Callable[[float, str], None] = lambda f, m: None,
                          retranslate: bool = False, paragraph_ids: list[int] | None = None) -> dict:
        chapter = self.store.chapter(chapter_id)
        assert chapter
        book = self.store.book(chapter["book_id"]) or {}
        s = self.s
        if book.get("analysis_status") != "done":
            self.analyze_book(book["id"], lambda f, m: progress(0.02 * f, m))
            book = self.store.book(book["id"]) or book
        progress(0.03, "Updating glossary for this chapter")
        self.ensure_chapter_terms(chapter)
        prev = self.store.q("SELECT * FROM chapters WHERE book_id=? AND selected=1 AND idx<? ORDER BY idx DESC LIMIT 3",
                            chapter["book_id"], chapter["idx"])
        for c in prev:
            if not c["summary_en"]:
                progress(0.05, f"Summarising earlier chapter: {c['title'][:40]}")
                self.summarize_chapter(c)
        self.store.update_chapter(chapter_id, translation_status="running", translation_model=s.translation_model)

        paragraphs = self.store.paragraphs(chapter_id)
        if paragraph_ids is not None:
            wanted = set(paragraph_ids)
            todo_ids = {p["id"] for p in paragraphs if p["id"] in wanted}
        elif retranslate:
            todo_ids = {p["id"] for p in paragraphs if not p["edited"]}
        else:
            todo_ids = {p["id"] for p in paragraphs if not p["translation"].strip()}
        units = make_units(paragraphs, max_unit_words=max(200, int(s.chunk_words * 1.5)))
        chunks = make_chunks(units, s.chunk_words)
        by_id = {p["id"]: p for p in paragraphs}
        order = {p["id"]: i for i, p in enumerate(paragraphs)}
        glossary = self.store.glossary(chapter["book_id"])
        profile = self._profile(book)
        story = self._story_so_far(chapter)
        pieces: dict[int, dict[int, str]] = defaultdict(dict)
        done_translations: dict[int, str] = {p["id"]: p["translation"] for p in paragraphs if p["id"] not in todo_ids}

        todo_chunks = [c for c in chunks if any(u.paragraph_id in todo_ids for u in c.units)]
        for ci, chunk in enumerate(todo_chunks):
            progress(0.08 + 0.85 * ci / max(1, len(todo_chunks)),
                     f"Translating passage {ci + 1}/{len(todo_chunks)}")
            first = order[chunk.units[0].paragraph_id]
            last = order[chunk.units[-1].paragraph_id]
            before = [p for p in paragraphs[max(0, first - s.context_paragraphs): first]]
            after = paragraphs[last + 1] if last + 1 < len(paragraphs) else None
            ctx = self._context_text(profile, story, chapter, glossary, chunk, before, after, done_translations)
            results = self.translate_chunk(chunk.units, ctx, glossary)
            for u, text in zip(chunk.units, results):
                if u.paragraph_id not in todo_ids:
                    continue
                pieces[u.paragraph_id][u.part] = text
                if len(pieces[u.paragraph_id]) == u.parts:
                    joined = " ".join(pieces[u.paragraph_id][k] for k in range(u.parts))
                    src = by_id[u.paragraph_id]
                    flags = check_paragraph(src["source"], joined, kind=src["kind"], glossary=glossary)
                    self.store.set_translation(u.paragraph_id, joined, s.translation_model, flags=flags)
                    done_translations[u.paragraph_id] = joined

        progress(0.95, "Translating chapter title and checking the result")
        title_ru = self._chat("You translate book chapter titles into Russian. Output only the title.",
                              P.TITLE_USER.format(title=chapter["title"],
                                                  glossary=self._glossary_block(glossary, chapter["title"]) or "-"),
                              temperature=0.2, max_tokens=60).strip().strip('"«»').splitlines()[0] if chapter["title"] else ""
        report = self.validate_chapter(chapter_id)
        complete = report["translated"] == report["paragraphs"]
        self.store.update_chapter(chapter_id, title_ru=title_ru[:200] or chapter["title_ru"],
                                  translation_status="done" if complete else "partial",
                                  review_status="pending" if report["serious"] == 0 else "needs-attention")
        self.summarize_chapter(self.store.chapter(chapter_id) or chapter)
        progress(1.0, "Chapter translated")
        return report

    def validate_chapter(self, chapter_id: int) -> dict:
        chapter = self.store.chapter(chapter_id)
        assert chapter
        glossary = self.store.glossary(chapter["book_id"])
        paragraphs = self.store.paragraphs(chapter_id)
        report = check_chapter(paragraphs, glossary)
        for p in paragraphs:
            flags = report["per_paragraph"].get(str(p["id"]), [])
            if json.loads(p["flags"] or "[]") != flags:
                self.store.set_flags(p["id"], flags)
        self.store.update_chapter(chapter_id, validation_json=json.dumps(report, ensure_ascii=False))
        return report

    def _context_text(self, profile: str, story: str, chapter: dict, glossary: list[dict], chunk: Chunk,
                      before: list[dict], after: dict | None, done: dict[int, str]) -> str:
        text_for_terms = " ".join(u.text for u in chunk.units) + " " + " ".join(p["source"] for p in before)
        parts = [profile, self._glossary_block(glossary, text_for_terms), story,
                 f'CURRENT CHAPTER: "{chapter["title"]}"']
        prev_pairs = [(p["source"], done.get(p["id"], "")) for p in before]
        if prev_pairs:
            lines = ["CONTEXT: the passage immediately before (already translated; continue in the same voice):"]
            for src, tr in prev_pairs:
                lines.append(f"EN: {src}")
                if tr:
                    lines.append(f"RU: {tr}")
            parts.append("\n".join(lines))
        if after:
            parts.append(f"CONTEXT: the passage that follows (do not translate it): {after['source'][:600]}")
        return "\n\n".join(p for p in parts if p)

    def translate_units(self, units: list[Unit], context: str, glossary: list[dict], depth: int = 0) -> list[str]:
        """Translate units with markers; on malformed output split and retry, ending with single units."""
        s = self.s
        source = "\n\n".join(f"<<{i + 1}>>\n{u.text}" for i, u in enumerate(units))
        user = f"{context}\n\n{P.FORMAT_RULES}\n\nSOURCE TO TRANSLATE:\n{source}"
        max_tokens = min(6000, 400 + int(sum(len(u.text) for u in units) * 1.1))
        parsed: dict[int, str] = {}
        for attempt in range(2):
            raw = self._chat(P.TRANSLATE_SYSTEM, user, temperature=s.llm_temperature + 0.15 * attempt, max_tokens=max_tokens)
            parsed = parse_marked(raw)
            if len(units) == 1 and not parsed and raw.strip() and "<<" not in raw:
                parsed = {1: raw.strip()}
            if _ru_count_ok(len(units), parsed):
                bad = [i for i, u in enumerate(units)
                       if set(check_paragraph(u.text, parsed[i + 1], kind=u.kind)) & SERIOUS - {"truncated"}]
                if not bad:
                    break
                if attempt == 0:
                    continue
                if len(units) > 1:
                    # keep the good ones, redo the bad ones individually
                    for i in bad:
                        parsed[i + 1] = self.translate_units([units[i]], context, glossary, depth + 1)[0]
                break
        if not _ru_count_ok(len(units), parsed):
            if len(units) == 1:
                return [parsed.get(1, "")]
            mid = len(units) // 2
            return (self.translate_units(units[:mid], context, glossary, depth + 1)
                    + self.translate_units(units[mid:], context, glossary, depth + 1))
        return [parsed[i + 1] for i in range(len(units))]

    def translate_chunk(self, units: list[Unit], context: str, glossary: list[dict]) -> list[str]:
        drafts = self.translate_units(units, context, glossary)
        if self.s.translation_refine and all(d.strip() for d in drafts):
            drafts = self.refine(units, drafts, context)
        return self.proofread(units, drafts, glossary)

    def proofread(self, units: list[Unit], texts: list[str], glossary: list[dict]) -> list[str]:
        """Fix words that do not exist in Russian (model typos such as "окрыпляла", "лодкака").
        Only the flagged words may change; the fix is dropped if anything else looks worse."""
        allowed = {g["translation"] for g in glossary if g.get("translation")}
        out = []
        for u, t in zip(units, texts):
            bad = unknown_russian_words(t, allowed)
            if not bad or not t.strip():
                out.append(t)
                continue
            fixed = self._chat(P.PROOFREAD_SYSTEM, P.PROOFREAD_USER.format(source=u.text, text=t, words=", ".join(bad)),
                               temperature=0.1, max_tokens=int(len(t) * 1.3) + 100).strip()
            still = unknown_russian_words(fixed, allowed)
            ok = (fixed and 0.9 * len(t) <= len(fixed) <= 1.1 * len(t) and len(still) < len(bad)
                  and not set(check_paragraph(u.text, fixed, kind=u.kind)) & SERIOUS)
            out.append(fixed if ok else t)
        return out

    def refine(self, units: list[Unit], drafts: list[str], context: str) -> list[str]:
        src = "\n\n".join(f"<<{i + 1}>>\n{u.text}" for i, u in enumerate(units))
        dr = "\n\n".join(f"<<{i + 1}>>\n{d}" for i, d in enumerate(drafts))
        user = (f"{context}\n\nENGLISH SOURCE:\n{src}\n\nRUSSIAN DRAFT:\n{dr}\n\n"
                "Return the improved Russian text for every segment, with the same <<n>> markers.")
        raw = self._chat(P.REFINE_SYSTEM, user, temperature=0.2,
                         max_tokens=min(6000, 400 + int(sum(len(d) for d in drafts) * 1.25)))
        parsed = parse_marked(raw)
        if not _ru_count_ok(len(units), parsed):
            return drafts
        out = []
        for i, (u, d) in enumerate(zip(units, drafts)):
            r = parsed[i + 1]
            if len(r) < 0.8 * len(d) or set(check_paragraph(u.text, r, kind=u.kind)) & SERIOUS:
                out.append(d)  # the editor dropped content or broke something: keep the draft
            else:
                out.append(r)
        return out

    def translate_excerpt(self, book_id: int, text: str) -> dict[str, str]:
        """Sample translation for the 'test excerpts' screen; stores nothing."""
        book = self.store.book(book_id) or {}
        glossary = self.store.glossary(book_id)
        paras = [p.strip() for p in text.split("\n\n") if p.strip()]
        units = [Unit(-(i + 1), p) for i, p in enumerate(paras)]
        context = "\n\n".join(x for x in (self._profile(book), self._glossary_block(glossary, text)) if x)
        s = self.s
        draft = self.translate_units(units, context, glossary)
        final = self.refine(units, draft, context) if s.translation_refine else draft
        return {"source": "\n\n".join(paras), "draft": "\n\n".join(draft), "final": "\n\n".join(final),
                "model": s.translation_model}
