import { api, post, patch, h, mount, bar, coverEl, statusChip, fmtInt, fmtBytes, plural, duration, toast, fail, modal } from "./core.js";
import { openImport } from "./importer.js";
import { openBookManager, openChapterManager } from "./manage.js";

export async function libraryView(main) {
  const books = await api("/api/books");
  const head = h("div.page-head",
    h("div", h("h1", "Library"), h("div.sub", books.length ? `${books.length} book${books.length > 1 ? "s" : ""}` : "")),
  );
  if (!books.length) {
    mount(main, h("div.page", head, h("div.empty",
      h("h2", "Your shelf is empty"),
      h("p", "Import an EPUB, PDF, DOCX or TXT file, or a book from a website."),
      h("p.small.faint", { style: { marginTop: "6px" } }, "Only import books you have the right to convert: public-domain works, your own writing, or works you have permission for."),
      h("div.row", { style: { justifyContent: "center", marginTop: "18px" } }, h("button.btn.primary", { onclick: () => openImport() }, "Import a book")))));
    return;
  }
  const stage = (label, done, total) => h("div.stage-mini", h("span", `${label} ${done}/${total}`), bar(done, total, label === "Text" ? "accent" : ""));
  mount(main, h("div.page", head, h("div.shelf", books.map((b) =>
    h("div.book", { onclick: () => (location.hash = `#/book/${b.id}`) },
      coverEl(b),
      h("div", h("div.t", b.title), h("div.a", b.author || "Unknown author"),
        b.title_ru ? h("div.small.muted.serif", { style: { fontStyle: "italic" } }, b.title_ru) : null),
      h("div.small.faint", `EN → RU · ${b.n_chapters} chapters · ${fmtInt(b.words)} words`, b.m4b_path ? h("span.chip.good", { style: { marginLeft: "6px" }, title: "The audiobook file is built" }, "M4B") : null),
      h("div.stages", stage("Text", b.n_translated, b.n_chapters), stage("Audio", b.n_audio, b.n_chapters),
        stage("Video", b.n_video, b.n_chapters), stage("YouTube", b.n_uploaded, b.n_chapters)))))));
}

const AB = { ready: "Ready", stale: "Out of date", partial: "Incomplete", building: "Building…", none: "Not built" };

function pipe(k, v, detail, state, href) {
  const cls = state === "done" ? "good" : state === "running" ? "run" : state === "warn" ? "warn" : state === "bad" ? "bad" : "";
  return h(href ? "a.pipe.link" : "div.pipe", { href }, h("div.k", h("span.row", { style: { gap: "6px" } }, h("span.dot", { class: cls }), k)), h("div.v", v), detail ? h("div.small.muted", detail) : null);
}

function frac(o) { return `${o.done} / ${o.total}`; }
function st(o) { return o.total && o.done === o.total ? "done" : o.done ? "running" : ""; }

export async function bookView(main, id) {
  let b = await api(`/api/books/${id}`);
  const p = b.pipeline;
  const sel = b.chapters.filter((c) => c.selected);
  const words = sel.reduce((s, c) => s + c.word_count, 0);

  const continueBtn = h("button.btn.primary", { onclick: async () => {
    try { const r = await post(`/api/books/${id}/process`, { stages: ["translate", "audio", "video"] }); toast(`${r.jobs.length} job(s) queued: translation → narration → video`); bookView(main, id); } catch (e) { fail(e); }
  } }, p.translation.done < p.translation.total ? "Translate & narrate" : p.audio.done < p.audio.total ? "Continue: narration" : "Continue processing");

  const hero = h("div.book-hero", coverEl(b),
    h("div.stack", { style: { gap: "8px" } },
      h("h1", b.title), h("div.muted", b.author || "Unknown author"),
      b.title_ru ? h("div.serif", { style: { fontSize: "18px", fontStyle: "italic" } }, `«${b.title_ru}»`, b.author_ru ? h("span.muted", ` — ${b.author_ru}`) : null) : null,
      h("div.small.muted", `${b.source_kind.toUpperCase()}${b.site_name ? " · " + b.site_name : ""} · ${plural(sel.length, "chapter")} selected · ${fmtInt(words)} words`),
      b.source_kind === "web" ? h("div.small", h("a", { href: b.source_uri, target: "_blank", rel: "noopener noreferrer" }, b.source_uri)) : null,
      b.import_warnings.length ? h("div.notice.warn.small", b.import_warnings.join(" · ")) : null,
      h("div.row.wrap", { style: { marginTop: "8px" } }, continueBtn,
        h("a.btn", { href: `#/reader/${id}` }, "Read"),
        h("a.btn", { href: `#/studio/${id}` }, "Review translation"),
        h("a.btn", { href: `#/audio/${id}` }, "Audio"),
        h("a.btn", { href: `#/youtube/${id}` }, "YouTube"),
        h("div.spacer"),
        h("button.btn.ghost", { onclick: () => editMeta(b, () => bookView(main, id)) }, "Edit details"),
        h("button.btn.ghost", { onclick: () => post(`/api/books/${id}/reveal`).catch(fail) }, "Show files"),
        h("button.btn.ghost.danger", { onclick: () => openBookManager(id, { onChanged: () => bookView(main, id) }) }, "Delete…"))));

  const pipeline = h("div.pipeline",
    pipe("Extraction", "Complete", p.extraction.detail, "done"),
    pipe("Analysis", p.analysis.state === "done" ? "Complete" : "Pending", p.analysis.detail, p.analysis.state === "done" ? "done" : ""),
    pipe("Translation", frac(p.translation), "chapters", st(p.translation)),
    pipe("Review", frac(p.review), p.review.attention ? `${p.review.attention} need attention` : "approved", p.review.attention ? "warn" : st(p.review)),
    pipe("Audio", frac(p.audio), p.audio.duration ? duration(p.audio.duration) : "chapters", st(p.audio)),
    pipe("Audiobook", AB[b.audiobook.state] || "—", b.audiobook.bytes ? `${duration(b.audiobook.duration)} · ${fmtBytes(b.audiobook.bytes)}` : "single M4B file",
      { ready: "done", building: "running", stale: "warn", partial: "warn" }[b.audiobook.state] || "", `#/audio/${id}`),
    pipe("Video", frac(p.video), "MP4 files", st(p.video)),
    pipe("YouTube", frac(p.upload), p.upload.errors ? `${p.upload.errors} error(s)` : "private uploads", p.upload.errors ? "bad" : st(p.upload)));

  const rows = b.chapters.map((c) => h("tr",
    h("td", h("input", { type: "checkbox", checked: !!c.selected, title: "Include in the audiobook", onchange: async (e) => {
      await patch(`/api/chapters/${c.id}`, { selected: e.target.checked }); bookView(main, id); } })),
    h("td.num.muted", c.number ?? "—"),
    h("td.title", h("div", c.title), c.title_ru ? h("div.small.muted.serif", c.title_ru) : null,
      c.kind !== "chapter" ? h("span.chip", { style: { marginTop: "3px" } }, c.kind) : null),
    h("td.num.muted", fmtInt(c.word_count)),
    h("td", statusChip(c.translation_status)),
    h("td", statusChip(c.review_status)),
    h("td", statusChip(c.audio_status), c.audio_duration ? h("span.small.muted", " " + duration(c.audio_duration)) : null),
    h("td", statusChip(c.video_status)),
    h("td", c.youtube_video_id ? h("a", { href: `https://www.youtube.com/watch?v=${c.youtube_video_id}`, target: "_blank", rel: "noopener" }, statusChip(c.upload_status)) : statusChip(c.upload_status)),
    h("td", h("div.row", { style: { gap: "2px", justifyContent: "flex-end" } }, h("a.btn.small.ghost", { href: `#/studio/${id}/${c.id}` }, "Open"),
      h("button.btn.small.ghost", { title: "Delete…", "aria-label": "Delete chapter data", onclick: () => openChapterManager(id, c.id, { onChanged: () => bookView(main, id) }) }, "⋯")))));

  const a = b.analysis || {};
  const analysis = Object.keys(a).length ? h("div.section", h("h3", "Book profile used for translation"),
    h("div.panel.grid2.small", ["genre", "setting", "narration", "tone", "style", "register_notes"].filter((k) => a[k]).map((k) =>
      h("div", h("div.muted", k.replace("_", " ")), h("div", String(a[k])))))) : null;

  mount(main, h("div.page.wide", { style: { maxWidth: "1280px" } }, h("div.small", h("a", { href: "#/library" }, "← Library")), h("div", { style: { height: "14px" } }), hero, pipeline, analysis,
    h("div.section", h("div.row", h("h3", "Chapters"), h("div.spacer"),
      h("span.small.muted", "Unchecked chapters (front matter, notes) are skipped in translation and audio.")),
      h("table.list", h("thead", h("tr", ["", "#", "Title", "Words", "Translation", "Review", "Audio", "Video", "YouTube", ""].map((t) => h("th", t)))),
        h("tbody", rows)))));

  const timer = setInterval(async () => {
    try {
      const nb = await api(`/api/books/${id}`);
      if (JSON.stringify(nb.pipeline) !== JSON.stringify(b.pipeline)) { b = nb; clearInterval(timer); bookView(main, id); }
    } catch {}
  }, 4000);
  return () => clearInterval(timer);
}

function editMeta(b, done) {
  const f = {};
  const field = (k, label) => h("label.field", label, f[k] = h("input", { type: "text", value: b[k] || "" }));
  const coverInput = h("input", { type: "file", accept: "image/*" });
  const m = modal({ title: "Book details", body: h("div.stack", field("title", "Title"), field("author", "Author"),
      field("title_ru", "Russian title (used for audio tags, video cards and the playlist)"), field("author_ru", "Author in Russian"),
      h("label.field", "Replace cover image", coverInput)),
    foot: [h("button.btn", { onclick: () => m.close() }, "Cancel"), h("button.btn.primary", { onclick: async () => {
      try {
        await patch(`/api/books/${b.id}`, Object.fromEntries(Object.entries(f).map(([k, el]) => [k, el.value])));
        if (coverInput.files[0]) { const fd = new FormData(); fd.append("file", coverInput.files[0]); await api(`/api/books/${b.id}/cover`, { method: "POST", form: fd }); }
        m.close(); done();
      } catch (e) { fail(e); } } }, "Save")] });
}
