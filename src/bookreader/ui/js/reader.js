import { api, post, put, del, h, mount, coverEl, statusChip, debounce, fail, toast, modal } from "./core.js";

export async function pickBook(main, title, hrefFor, note) {
  const books = await api("/api/books");
  mount(main, h("div.page", h("div.page-head", h("div", h("h1", title), note ? h("div.sub", note) : null)),
    books.length ? h("div.shelf", books.map((b) => h("a.book", { href: hrefFor(b), style: { color: "inherit", textDecoration: "none" } },
      coverEl(b), h("div", h("div.t", b.title), h("div.a", b.author))))) : h("div.empty", h("h2", "No books yet"), h("p", "Import a book first."))));
}

export async function readerView(main, bookId, chapterId) {
  if (!bookId) return pickBook(main, "Reader", (b) => `#/reader/${b.id}`, "Read the original and the translation side by side.");
  const book = await api(`/api/books/${bookId}`);
  const chapters = book.chapters.filter((c) => c.selected || c.kind === "front");
  if (!chapters.length) { mount(main, h("div.page", h("div.empty", h("h2", "No chapters")))); return; }
  const prog = book.progress;
  const cid = chapterId || (prog && chapters.some((c) => c.id === prog.chapter_id) ? prog.chapter_id : chapters[0].id);
  const ch = await api(`/api/chapters/${cid}`);
  const bookmarks = await api(`/api/books/${bookId}/bookmarks`);
  const prefs = JSON.parse(localStorage.getItem("reader") || '{"mode":"side","size":19}');
  document.documentElement.style.setProperty("--reading-size", prefs.size + "px");
  const savePrefs = () => localStorage.setItem("reader", JSON.stringify(prefs));
  const idx = chapters.findIndex((c) => c.id === cid);
  const marked = new Set(bookmarks.filter((b) => b.chapter_id === cid).map((b) => b.paragraph_idx));

  const toc = h("nav.toc", h("div.small.muted", { style: { padding: "0 10px 10px" } }, h("a", { href: `#/book/${bookId}`, style: { padding: 0, display: "inline" } }, "← " + book.title)),
    chapters.map((c) => h("a", { href: `#/reader/${bookId}/${c.id}`, class: c.id === cid ? "on" : "" },
      c.title, c.title_ru ? h("span.tr", c.title_ru) : h("span.tr", c.translation_status === "done" ? "" : "not translated yet"))));

  const progressLine = h("div.progress-line", h("i"));
  const textEl = h("div.text");
  const scroller = h("div.reader-scroll", textEl);
  const search = h("input", { type: "search", placeholder: "Search this book", style: { width: "200px" } });

  const draw = () => {
    textEl.className = "text" + (prefs.mode === "side" ? " side" : "");
    const translated = ch.paragraphs.some((p) => p.translation);
    const title = prefs.mode === "en" ? ch.title : ch.title_ru || ch.title;
    const paraEl = (p, lang) => {
      const txt = lang === "en" ? p.source : p.translation;
      const el = h("p.p", { class: `${p.kind} ${lang}`, "data-idx": p.idx },
        txt || h("span.pending", lang === "ru" ? "Not translated yet" : ""));
      if (lang !== "en" || prefs.mode === "en") {
        el.prepend(h("button.bm", { class: marked.has(p.idx) ? "on" : "", title: "Bookmark", onclick: (e) => { e.stopPropagation(); toggleBookmark(p.idx); } }, "❦"));
      }
      return el;
    };
    mount(textEl, h("h2.ch", title),
      !translated && prefs.mode !== "en" ? h("div.notice.small", { style: { marginBottom: "24px", fontFamily: "var(--sans)" } },
        "This chapter is not translated yet. ", h("a", { href: `#/studio/${bookId}/${cid}` }, "Translate it in the Translation Studio"), ".") : null,
      ch.paragraphs.map((p) => prefs.mode === "side"
        ? h("div.pair", paraEl(p, "en"), paraEl(p, "ru"))
        : paraEl(p, prefs.mode)),
      h("div.row", { style: { marginTop: "40px", fontFamily: "var(--sans)", fontSize: "14px" } },
        idx > 0 ? h("a.btn", { href: `#/reader/${bookId}/${chapters[idx - 1].id}` }, "← " + chapters[idx - 1].title) : null, h("div.spacer"),
        idx < chapters.length - 1 ? h("a.btn", { href: `#/reader/${bookId}/${chapters[idx + 1].id}` }, chapters[idx + 1].title + " →") : null));
  };

  async function toggleBookmark(pidx) {
    try {
      const all = await api(`/api/books/${bookId}/bookmarks`);
      const ex = all.find((b) => b.chapter_id === cid && b.paragraph_idx === pidx);
      if (ex) { await del(`/api/bookmarks/${ex.id}`); marked.delete(pidx); }
      else { await post(`/api/books/${bookId}/bookmarks`, { chapter_id: cid, paragraph_idx: pidx }); marked.add(pidx); toast("Bookmarked"); }
      draw();
    } catch (e) { fail(e); }
  }

  const seg = (opts, key) => h("div.seg", opts.map(([v, l]) => h("button", { class: prefs[key] === v ? "on" : "", onclick: (e) => {
    prefs[key] = v; savePrefs(); [...e.target.parentNode.children].forEach((b) => b.classList.toggle("on", b === e.target)); draw(); } }, l)));
  const bar = h("div.reader-bar",
    seg([["en", "English"], ["side", "Side by side"], ["ru", "Русский"]], "mode"),
    h("div.row", { style: { gap: "2px" } },
      h("button.btn.ghost.small", { title: "Smaller text", onclick: () => size(-1) }, "A−"),
      h("button.btn.ghost.small", { title: "Larger text", onclick: () => size(1) }, "A+")),
    h("button.btn.ghost.small", { onclick: () => { const t = document.documentElement.dataset.theme === "dark" ? "light" : "dark"; document.documentElement.dataset.theme = t; localStorage.setItem("theme", t); } }, "Dark / light"),
    h("div.spacer"),
    statusChip(ch.translation_status), ch.audio_status === "done" ? statusChip("done", { done: "Audio ready" }) : null,
    h("button.btn.ghost.small", { onclick: () => showBookmarks(bookId) }, "Bookmarks"),
    search);
  function size(d) { prefs.size = Math.max(14, Math.min(28, prefs.size + d)); savePrefs(); document.documentElement.style.setProperty("--reading-size", prefs.size + "px"); }

  search.addEventListener("keydown", async (e) => {
    if (e.key !== "Enter" || !search.value.trim()) return;
    const q = search.value.trim();
    try {
      const rows = await api(`/api/books/${bookId}/search?q=${encodeURIComponent(q)}`);
      const re = new RegExp(q.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "gi");
      const hl = (s) => { const out = []; let last = 0; for (const m of s.matchAll(re)) { out.push(s.slice(last, m.index), h("mark", m[0])); last = m.index + m[0].length; } out.push(s.slice(last)); return out; };
      const m = modal({ title: `“${q}” · ${rows.length} result${rows.length === 1 ? "" : "s"}`, big: true, body: rows.length ? h("div.stack", rows.map((r) =>
        h("a", { href: `#/reader/${bookId}/${r.chapter_id}`, style: { color: "inherit" }, onclick: () => { sessionStorage.setItem("jump", r.idx); m.close(); } },
          h("div.small.muted", r.title), h("div.grid2.serif", h("div", hl(r.source)), h("div", hl(r.translation || "")))))) : h("div.muted", "Nothing found.") });
    } catch (err) { fail(err); }
  });

  mount(main, h("div.reader", toc, h("div.reader-main", bar, progressLine, scroller)));
  draw();

  const jump = sessionStorage.getItem("jump");
  const target = jump !== null ? +jump : prog && prog.chapter_id === cid ? prog.paragraph_idx : 0;
  sessionStorage.removeItem("jump");
  if (target) requestAnimationFrame(() => { const el = textEl.querySelector(`[data-idx="${target}"]`); if (el) { scroller.style.scrollBehavior = "auto"; el.scrollIntoView({ block: "start" }); scroller.style.scrollBehavior = ""; } });

  const saveProgress = debounce((pidx) => put(`/api/books/${bookId}/progress`, { chapter_id: cid, paragraph_idx: pidx }).catch(() => {}), 800);
  scroller.addEventListener("scroll", () => {
    const max = scroller.scrollHeight - scroller.clientHeight;
    progressLine.firstChild.style.width = (max > 0 ? (100 * scroller.scrollTop) / max : 100) + "%";
    const top = scroller.getBoundingClientRect().top + 10;
    const first = [...textEl.querySelectorAll("[data-idx]")].find((el) => el.getBoundingClientRect().bottom > top);
    if (first) saveProgress(+first.dataset.idx);
  });
  if (!prog || prog.chapter_id !== cid) put(`/api/books/${bookId}/progress`, { chapter_id: cid, paragraph_idx: 0 }).catch(() => {});
  return () => document.documentElement.style.removeProperty("--reading-size");
}

async function showBookmarks(bookId) {
  const rows = await api(`/api/books/${bookId}/bookmarks`);
  const m = modal({ title: "Bookmarks", body: rows.length ? h("div.stack", rows.map((b) => h("div.row",
    h("a", { href: `#/reader/${bookId}/${b.chapter_id}`, onclick: () => { sessionStorage.setItem("jump", b.paragraph_idx); m.close(); } }, `${b.title} · paragraph ${b.paragraph_idx + 1}`),
    h("div.spacer"), h("button.btn.ghost.small.danger", { onclick: async () => { await del(`/api/bookmarks/${b.id}`); m.close(); showBookmarks(bookId); } }, "Remove"))))
    : h("div.muted", "No bookmarks yet. Hover a paragraph and click ❦ to add one.") });
}
