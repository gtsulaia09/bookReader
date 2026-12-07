import { api, post, put, del, h, mount, toast, fail, fmtBytes, plural, confirmDialog } from "./core.js";
import { openBookManager } from "./manage.js";

export async function settingsView(main) {
  const [s, sys] = await Promise.all([api("/api/settings"), api("/api/system")]);
  const f = {};
  const text = (k, label, hint, attrs = {}) => h("label.field", label, f[k] = h("input", { type: "text", value: s[k] ?? "", ...attrs }), hint ? h("span.faint", hint) : null);
  const num = (k, label, hint, attrs = {}) => h("label.field", label, f[k] = h("input", { type: "number", value: s[k], ...attrs }), hint ? h("span.faint", hint) : null);
  const sel = (k, label, opts, hint) => h("label.field", label, f[k] = h("select", { value: s[k] }, opts.map(([v, l]) => h("option", { value: v }, l))), hint ? h("span.faint", hint) : null);
  const chk = (k, label) => h("label.check", f[k] = h("input", { type: "checkbox", checked: !!s[k] }), h("span", label));
  const models = sys.models.map((m) => [m.name, `${m.name} · ${(m.size / 1e9).toFixed(1)} GB`]);
  if (!models.some(([n]) => n === s.translation_model)) models.unshift([s.translation_model, `${s.translation_model} (not installed)`]);

  const health = h("div.panel.stack", { style: { gap: "6px" } },
    h("h2", "System"),
    line(sys.ollama.ok, sys.ollama.ok ? `Ollama ${sys.ollama.version} is running` : sys.ollama.error, "Start it with: ollama serve"),
    line(sys.model_installed, sys.model_installed ? `Translation model ${sys.translation_model} is installed` : `Model ${sys.translation_model} is not installed`, `Run: ollama pull ${sys.translation_model}`),
    line(sys.ffmpeg, sys.ffmpeg ? "FFmpeg found" : "FFmpeg missing", "Install: brew install ffmpeg"),
    line(sys.playwright, sys.playwright ? "Browser rendering available for JavaScript sites" : "Playwright not installed: JavaScript-only sites cannot be imported", "Run: uv run playwright install chromium"),
    h("div.small.muted", `Data folder: ${sys.data_dir}`));

  const storage = h("div.section", h("h3", "Storage on this Mac"), h("div.panel.small.muted", "Measuring…"));
  storagePanel(storage);

  mount(main, h("div.page", h("div.page-head", h("div", h("h1", "Settings"), h("div.sub", "Changing a model or voice never deletes existing translations or audio."))),
    health,
    storage,
    group("Translation",
      sel("translation_model", "Translation model (Ollama)", models, "Recommended on 16 GB: gemma4:12b. Bigger models need more memory."),
      sel("analysis_model", "Model for analysis, glossary and summaries", [["", "Same as translation model"], ...models]),
      chk("translation_refine", "Editor pass: a second LLM pass re-edits the Russian against the source. About 2× slower; with gemma4:12b it sometimes improves phrasing and sometimes introduces errors, so it is off by default. Misspelled words are always corrected automatically."),
      h("label.field", "Instructions for the translator (added to every request)", f.translation_notes = h("textarea", { rows: 3, value: s.translation_notes, placeholder: "e.g. The siblings address each other with «ты». Keep British currency." })),
      h("div.grid2", num("chunk_words", "Passage size (words per request)", "Smaller = more requests, larger = more context. 250–450 works well.", { min: 80, max: 900 }),
        num("context_paragraphs", "Preceding paragraphs shown for continuity", "", { min: 0, max: 6 })),
      h("div.grid2", num("llm_context_tokens", "Model context window (tokens)", "", { min: 2048, max: 32768, step: 1024 }), num("llm_temperature", "Creativity (temperature)", "0.2–0.4 recommended", { min: 0, max: 1, step: 0.05 })),
      text("ollama_url", "Ollama address", "Local only by default")),
    group("Speech & audio",
      h("p.small.muted", "Voice, speed and pauses are set in the ", h("a", { href: "#/audio" }, "Audiobook Studio"), " with a live preview."),
      h("div.grid2", sel("audio_format", "Chapter file format", [["mp3", "MP3"], ["m4a", "M4A (AAC)"]]),
        sel("audio_bitrate", "Bitrate (mono)", [["64k", "64 kbps"], ["96k", "96 kbps"], ["128k", "128 kbps"], ["160k", "160 kbps"], ["192k", "192 kbps"]])),
      h("div.grid2", num("target_lufs", "Loudness target (LUFS)", "-18 suits headphones and car audio", { min: -24, max: -14, step: 0.5 }), num("chapter_lead_in_ms", "Silence before each chapter (ms)", "", { min: 0, max: 3000, step: 100 })),
      chk("make_m4b", "Also build a single M4B audiobook with chapter markers"),
      text("output_dir", "Output folder", "Empty = inside the data folder")),
    group("Resources",
      h("div.grid2", num("memory_limit_gb", "Memory limit for the translation model (GB)", "Jobs refuse to load a model above this size", { min: 4, max: 64, step: 0.5 }),
        sel("torch_device", "Speech synthesis device", [["auto", "Automatic (CPU)"], ["cpu", "CPU"], ["mps", "Apple GPU (MPS)"]], "Silero is fastest on CPU"))),
    group("YouTube",
      h("label.field", "Upload privacy", h("input", { type: "text", value: "Private (always enforced)", disabled: true })),
      h("div.grid2", num("youtube_daily_quota", "Daily API quota of your Google project", "", { min: 0, step: 100 }), num("youtube_upload_cost", "Quota units per upload", "Google's documented cost is 1600", { min: 1, step: 1 })),
      h("p.small", h("a", { href: "#/youtube" }, "Manage the YouTube connection →"))),
    group("Automation",
      chk("auto_process", "After importing a book, translate, narrate and make videos automatically"),
      chk("auto_upload", "Upload finished chapter videos to YouTube automatically (private)")),
    group("Website import",
      h("div.grid2", num("web_max_pages", "Maximum pages per book", "Hard limit on how far navigation is followed", { min: 1, max: 5000 }),
        num("web_min_interval_s", "Seconds between requests to a site", "", { min: 0.2, max: 30, step: 0.1 })),
      h("div.grid2", num("web_request_timeout_s", "Request timeout (s)", "", { min: 5, max: 120 }), num("web_render_timeout_s", "Browser rendering timeout (s)", "", { min: 5, max: 180 })),
      h("div.grid2", num("web_max_scrolls", "Max scroll steps on infinite-scroll pages", "", { min: 0, max: 400 }), num("web_max_bytes", "Max page size (bytes)", "", { min: 100000, step: 100000 })),
      text("web_contact", "Contact for website operators (optional)", "Added to the importer's User-Agent. Some sites, such as Wikisource, refuse automated requests without one. Stored only on this Mac."),
      chk("web_respect_robots", "Respect robots.txt (recommended)")),
    group("Legal & licences",
      h("p.small", "BookReader is for books you have the right to convert: public-domain works, your own writing, or books whose rights holder agreed. A private YouTube upload is still a copy; privacy does not make copying legal."),
      h("p.small", "BookReader never removes DRM, never bypasses paywalls, sign-in walls, CAPTCHAs or anti-bot protection, and does not download books from unauthorised sources. Protected EPUBs are refused at import; sites that block automated access are reported, not worked around."),
      h("p.small", "Everything runs on this Mac. Book text is sent nowhere except to YouTube, and only as the audio/video you choose to upload."),
      h("div.small.muted", "Model and tool licences: Gemma 4 (Gemma Terms of Use) · Silero TTS voices (CC BY-NC 4.0: personal, non-commercial use only) · Piper (GPL-3.0; voices have their own cards) · PyMuPDF (AGPL-3.0) · FFmpeg (LGPL/GPL build) · Ollama (MIT). Audiobooks made with Silero voices must not be used commercially.")),
    h("div.row", { style: { position: "sticky", bottom: "0", padding: "14px 0", background: "var(--paper)", borderTop: "1px solid var(--line)", marginTop: "24px" } },
      h("div.spacer"), h("button.btn.primary", { onclick: save }, "Save settings"))));

  async function save() {
    const out = {};
    for (const [k, el] of Object.entries(f)) out[k] = el.type === "checkbox" ? el.checked : el.type === "number" ? +el.value : el.value;
    try { await put("/api/settings", out); toast("Settings saved"); settingsView(main); } catch (e) { fail(e); }
  }
}

function group(title, ...children) { return h("div.section", h("h3", title), h("div.panel.stack", { style: { gap: "14px" } }, children)); }
function line(ok, text, fix) { return h("div.row.small", h("span.dot", { class: ok ? "good" : "bad" }), h("span", text), !ok && fix ? h("span.mono.muted", fix) : null); }

// Everything BookReader keeps on disk, with a way to remove each part.
async function storagePanel(box) {
  let st;
  try { st = await api("/api/storage"); } catch (e) { mount(box, h("h3", "Storage on this Mac"), h("div.notice.bad.small", e.message)); return; }
  const redraw = () => storagePanel(box);
  const clear = (items, title, text, label = "Remove") => async () => {
    if (text && !(await confirmDialog(title, text, label, true))) return;
    try { const r = await post("/api/storage/clear", { items }); toast(`Done${r.freed_bytes ? ` · ${fmtBytes(r.freed_bytes)} freed` : ""}`); redraw(); } catch (e) { fail(e); }
  };
  const row = (label, detail, bytes, action) => h("tr",
    h("td", h("div", label), detail ? h("div.small.muted", detail) : null),
    h("td.size", { style: { textAlign: "right", width: "90px" } }, bytes === null ? "" : fmtBytes(bytes)),
    h("td", { style: { textAlign: "right", width: "150px" } }, action));
  const btn = (text, onclick, disabled) => h("button.btn.small.ghost.danger", { onclick, disabled }, text);
  const booksBytes = st.books.reduce((a, b) => a + b.bytes, 0);
  const modelsBytes = st.models.reduce((a, m) => a + m.bytes, 0);

  const books = st.books.length ? h("table.list", h("tbody", st.books.map((b) => row(
    h("a", { href: `#/book/${b.id}` }, b.title), null, b.bytes,
    h("button.btn.small.ghost", { onclick: () => openBookManager(b.id, { onChanged: redraw, onDeleted: redraw }) }, "Delete…"))))) : h("div.small.muted", "No books.");

  const other = h("table.list", h("tbody",
    st.leftovers.folders.length ? row("Folders of deleted books", `${plural(st.leftovers.folders.length, "folder")} no book refers to any more`, st.leftovers.bytes,
      btn("Remove", clear(["leftovers"], "Remove leftover folders?", h("div.stack", h("div", "These folders belong to no book in the library:"), h("div.mono.small", { style: { whiteSpace: "pre-wrap" } }, st.leftovers.folders.join("\n")))))) : null,
    row("Website page cache", `${plural(st.web_cache.entries, "page")} kept so re-imports do not hit the site again`, st.web_cache.bytes,
      btn("Clear", clear(["web_cache"]), !st.web_cache.entries && !st.web_cache.bytes)),
    row("Voice previews", plural(st.previews.files, "sample"), st.previews.bytes, btn("Clear", clear(["previews"]), !st.previews.files)),
    row("Website sign-ins", st.browser_sessions.sites.length ? `Saved browser sessions for ${st.browser_sessions.sites.join(", ")}` : "None saved", st.browser_sessions.bytes,
      btn("Sign out of all", clear(["browser_sessions"], "Forget website sign-ins?", "You will have to sign in again before importing from those sites.", "Forget"), !st.browser_sessions.sites.length && !st.browser_sessions.bytes)),
    row("Downloaded voices", `${plural(st.voices.files, "file")} (Piper voice models)`, st.voices.bytes,
      btn("Remove", clear(["voices"], "Remove downloaded voices?", "A Piper voice is downloaded again the next time it is used, which needs the internet. Existing audio is not affected."), !st.voices.files)),
    row("Job history", `${plural(st.jobs.finished, "finished job")} · ${plural(st.jobs.failed, "failed job")}`, null,
      h("div.row", { style: { gap: "2px", justifyContent: "flex-end" } }, btn("Finished", clear(["finished_jobs"]), !st.jobs.finished), btn("Failed", clear(["failed_jobs"]), !st.jobs.failed))),
    row("Unfinished website imports", plural(st.web_imports.drafts, "draft"), null, btn("Discard", clear(["web_imports"], "Discard unfinished imports?", "Website imports that were never added to the library are forgotten."), !st.web_imports.drafts)),
    row("Library database", "Book text, translations, settings", st.database_bytes, null)));

  const models = st.models.length ? h("table.list", h("tbody", st.models.map((m) => row(
    h("span.mono", m.name), m.in_use ? h("span.chip.accent", "in use") : null, m.bytes,
    btn("Delete", async () => {
      const text = h("div.stack", h("div", `The model file (${fmtBytes(m.bytes)}) is deleted from Ollama. You can download it again with “ollama pull ${m.name}”.`),
        m.in_use ? h("div.notice.warn.small", "It is selected for translation in these settings: translation stops working until you choose another model.") : null);
      if (!(await confirmDialog(`Delete ${m.name}?`, text, "Delete model", true))) return;
      try { await del(`/api/models?name=${encodeURIComponent(m.name)}`); toast(`${m.name} deleted`); redraw(); } catch (e) { fail(e); }
    }))))) : h("div.small.muted", "Ollama is not running, so its models cannot be listed.");

  mount(box, h("h3", "Storage on this Mac"),
    h("div.panel.stack", { style: { gap: "16px" } },
      h("div.row.small", h("span.muted", "BookReader data: "), h("b", fmtBytes(st.total_bytes)), h("span.muted", ` · books ${fmtBytes(booksBytes)}`),
        modelsBytes ? h("span.muted", ` · Ollama models ${fmtBytes(modelsBytes)} (stored by Ollama)`) : null, h("div.spacer"), h("span.mono.faint", st.data_dir)),
      h("div", h("div.small.muted", { style: { marginBottom: "4px" } }, "Books"), books),
      h("div", h("div.small.muted", { style: { marginBottom: "4px" } }, "Caches and history"), other),
      h("div", h("div.small.muted", { style: { marginBottom: "4px" } }, "Translation models"), models)));
}
