import { api, post, put, patch, del, h, mount, statusChip, toast, fail, confirmDialog, modal } from "./core.js";
import { pickBook } from "./reader.js";

const FLAG_HELP = {
  missing: "No translation", untranslated: "Still in English", "english-left": "Contains a lot of Latin text",
  "foreign-script": "Contains non-Russian script", "too-short": "Much shorter than the source: content may be missing",
  "too-long": "Much longer than the source: possible additions", "meta-text": "Contains notes or commentary from the model",
  "number-changed": "A number from the source is not present as digits (may be written in words; check)",
  truncated: "Ends without final punctuation", repetition: "Repeats the same sentence", duplicate: "Same text as another paragraph",
  spelling: "Word not found in the Russian dictionary: possibly invented or misspelled (rare words can be fine)",
};

export async function studioView(main, bookId, chapterId) {
  if (!bookId) return pickBook(main, "Translation Studio", (b) => `#/studio/${b.id}`, "Review and correct the Russian translation.");
  const book = await api(`/api/books/${bookId}`);
  const tab = sessionStorage.getItem("studioTab") || "chapter";
  const chapters = book.chapters.filter((c) => c.selected);
  const cid = chapterId || (chapters.find((c) => c.translation_status !== "done") || chapters[0] || {}).id;
  const wrap = h("div");
  const setTab = (t) => { sessionStorage.setItem("studioTab", t); studioView(main, bookId, cid); };

  const head = h("div.page-head",
    h("div", h("div.small", h("a", { href: `#/book/${bookId}` }, "← " + book.title)), h("h1", "Translation Studio"),
      h("div.sub", `Model: ${book.chapters.find((c) => c.translation_model)?.translation_model || "not used yet"}`)),
    h("div.seg", [["chapter", "Chapters"], ["glossary", "Glossary"], ["excerpts", "Test excerpts"]].map(([k, l]) =>
      h("button", { class: tab === k ? "on" : "", onclick: () => setTab(k) }, l))));
  mount(main, h("div.page.wide", { style: { maxWidth: "1320px" } }, head, wrap));

  if (tab === "glossary") return glossaryTab(wrap, bookId);
  if (tab === "excerpts") return excerptsTab(wrap, bookId);
  if (!cid) { mount(wrap, h("div.empty", h("h2", "No chapters selected"))); return; }

  let timer = null;
  const draw = async () => {
    const ch = await api(`/api/chapters/${cid}`);
    const jobs = (await api("/api/jobs")).jobs.filter((j) => j.chapter_id === cid && j.kind === "translate_chapter" && ["queued", "running"].includes(j.status));
    const running = jobs.length > 0;
    const v = ch.validation || {};
    const flagged = ch.paragraphs.filter((p) => p.flags.length);
    const list = h("div.stack", { style: { gap: "2px", position: "sticky", top: "12px" } },
      chapters.map((c) => h("a", { href: `#/studio/${bookId}/${c.id}`, style: { padding: "6px 10px", borderRadius: "6px", display: "flex", gap: "8px", alignItems: "center", color: "inherit", textDecoration: "none", background: c.id === cid ? "var(--accent-soft)" : "" } },
        h("span.dot", { class: c.translation_status === "done" ? (c.review_status === "approved" ? "good" : c.review_status === "needs-attention" ? "warn" : "info") : c.translation_status === "running" ? "run" : "" }),
        h("span.small", { style: { overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" } }, c.number ? `${c.number}. ` : "", c.title))));

    const titleRu = h("input", { type: "text", value: ch.title_ru, placeholder: "Russian chapter title", style: { width: "320px" },
      onchange: (e) => patch(`/api/chapters/${cid}`, { title_ru: e.target.value }).then(() => toast("Title saved")).catch(fail) });
    const actions = h("div.sticky-bar",
      h("div", h("div", { style: { fontWeight: 600 } }, ch.title), titleRu),
      h("div.spacer"),
      running ? h("span.row.small", h("span.dot.run"), jobs[0].status === "running" ? (jobs[0].message || "Translating…") : "Queued") : null,
      ch.translation_status !== "done" ? h("button.btn.primary", { disabled: running, onclick: () => go({}) }, ch.translation_status === "partial" ? "Continue translation" : "Translate chapter") : null,
      flagged.length ? h("button.btn", { disabled: running, onclick: () => go({ paragraph_ids: flagged.filter((p) => !p.edited).map((p) => p.id) }) }, `Retranslate ${flagged.length} flagged`) : null,
      ch.translation_status === "done" ? h("button.btn", { disabled: running, onclick: async () => {
        if (await confirmDialog("Retranslate chapter", "Translate the whole chapter again? Paragraphs you edited by hand are kept. Previous versions stay in each paragraph's history.", "Retranslate")) go({ retranslate: true }); } }, "Retranslate chapter") : null,
      ch.translation_status === "done" ? h("button.btn", { class: ch.review_status === "approved" ? "" : "accent", onclick: () => patch(`/api/chapters/${cid}`, { review_status: ch.review_status === "approved" ? "pending" : "approved" }).then(draw) },
        ch.review_status === "approved" ? "Approved ✓" : "Approve chapter") : null);

    const summary = v.paragraphs ? h("div.notice.small", { class: v.serious ? "warn" : "" },
      h("b", `${v.translated}/${v.paragraphs} paragraphs translated · length ratio ${v.length_ratio}`),
      Object.keys(v.flag_counts || {}).length ? " · " + Object.entries(v.flag_counts).map(([k, n]) => `${n} ${FLAG_HELP[k] ? k : k}`).join(", ") : " · no automatic warnings",
      h("div.muted", { style: { marginTop: "4px" } }, v.disclaimer || "")) : null;

    const rows = ch.paragraphs.map((p) => {
      const ta = h("textarea", { rows: Math.max(2, Math.ceil(Math.max(p.source.length, p.translation.length) / 70)), value: p.translation,
        placeholder: "Not translated yet", disabled: running });
      ta.addEventListener("change", async () => {
        try { const r = await put(`/api/paragraphs/${p.id}`, { translation: ta.value }); p.flags = r.flags; p.edited = 1; toast("Saved"); draw(); } catch (e) { fail(e); }
      });
      return h("div.studio-row", { class: p.flags.length ? "flagged" : "" },
        h("div", h("div.src", { style: p.kind === "h" ? { fontWeight: 600 } : {} }, p.source), p.kind !== "p" ? h("span.chip", { style: { marginTop: "4px" } }, p.kind) : null),
        h("div", ta, h("div.studio-meta",
          p.flags.map((f) => h("span.chip.warn", { title: FLAG_HELP[f.split(":")[0]] || (f.startsWith("name:") ? `Glossary name “${f.slice(5)}” not found in the translation` : f) }, f.startsWith("name:") ? `name: ${f.slice(5)}` : f.startsWith("spelling:") ? `word? ${f.slice(9)}` : f)),
          p.edited ? h("span.chip.info", "edited by you") : p.translation_model ? h("span.small.faint", p.translation_model) : null,
          h("div.spacer"),
          p.translation ? h("button.btn.ghost.small", { onclick: () => history(p) }, "History") : null,
          h("button.btn.ghost.small", { disabled: running, onclick: () => go({ paragraph_ids: [p.id] }) }, "Retranslate"))));
    });
    mount(wrap, h("div", { style: { display: "grid", gridTemplateColumns: "230px 1fr", gap: "28px" } }, h("div", list),
      h("div", actions, summary ? h("div", { style: { margin: "14px 0" } }, summary) : null,
        h("div.studio-row.small.muted", { style: { borderBottom: "1px solid var(--line-2)" } }, h("div", "English (original)"), h("div", "Русский (editable: changes are saved when you leave the field)")),
        rows)));
    clearTimeout(timer);
    if (running) timer = setTimeout(draw, 3000);
  };
  async function go(body) {
    try { await post(`/api/chapters/${cid}/translate`, body); toast("Translation queued"); setTimeout(draw, 400); } catch (e) { fail(e); }
  }
  async function history(p) {
    const rows = await api(`/api/paragraphs/${p.id}/history`);
    modal({ title: "Earlier versions", body: rows.length ? h("div.stack", rows.map((r) => h("div.panel",
      h("div.small.muted", `${new Date(r.created_at * 1000).toLocaleString()} · ${r.model}${r.edited ? " · edited" : ""}`),
      h("div.serif", { style: { marginTop: "6px" } }, r.translation),
      h("button.btn.small", { style: { marginTop: "8px" }, onclick: () => put(`/api/paragraphs/${p.id}`, { translation: r.translation }).then(() => { toast("Restored"); draw(); }) }, "Restore this version"))))
      : h("div.muted", "No earlier versions.") });
  }
  await draw();
  return () => clearTimeout(timer);
}

async function glossaryTab(wrap, bookId) {
  const rows = await api(`/api/books/${bookId}/glossary`);
  const nt = {};
  const inp = (k, ph, w) => (nt[k] = h("input", { type: "text", placeholder: ph, style: { width: w } }));
  const save = (e) => post(`/api/books/${bookId}/glossary`, e).then(() => { toast("Glossary updated. Retranslate affected chapters to apply it."); glossaryTab(wrap, bookId); }).catch(fail);
  mount(wrap, h("div.stack", { style: { gap: "14px" } },
    h("p.muted", "Names and terms the translator must render consistently. Entries you add or edit are locked and never changed automatically. Gender matters: Russian verbs and adjectives agree with it."),
    h("div.panel.row.wrap", inp("term", "English term", "200px"), inp("translation", "Russian", "200px"),
      nt.category = h("select", ["character", "place", "organisation", "term", "other"].map((c) => h("option", c))),
      nt.gender = h("select", h("option", { value: "" }, "gender —"), h("option", { value: "m" }, "male"), h("option", { value: "f" }, "female")),
      inp("notes", "Note", "220px"),
      h("button.btn.primary", { onclick: () => nt.term.value && nt.translation.value && save(Object.fromEntries(Object.entries(nt).map(([k, el]) => [k, el.value]))) }, "Add")),
    h("table.list", h("thead", h("tr", ["English", "Русский", "Type", "Gender", "Note", ""].map((t) => h("th", t)))),
      h("tbody", rows.map((g) => {
        const tr = h("input", { type: "text", value: g.translation, onchange: (e) => save({ ...g, translation: e.target.value }) });
        return h("tr", h("td", g.term, g.locked ? h("span.chip.info", { style: { marginLeft: "6px" } }, "locked") : null), h("td", tr), h("td.small", g.category),
          h("td.small", { m: "male", f: "female" }[g.gender] || "—"), h("td.small.muted", g.notes),
          h("td", h("button.btn.ghost.small.danger", { onclick: () => del(`/api/glossary/${g.id}`).then(() => glossaryTab(wrap, bookId)) }, "Remove")));
      }))),
    rows.length ? null : h("div.muted", "The glossary is built automatically when the book is analysed (first translation).")));
}

async function excerptsTab(wrap, bookId) {
  const samples = await api(`/api/books/${bookId}/samples`);
  const custom = h("textarea", { rows: 6, placeholder: "Paste any passage from the book (up to ~900 words)…" });
  const out = h("div");
  const run = async (text, btn) => {
    btn.disabled = true; const label = btn.textContent; btn.textContent = "Translating… (about a minute)";
    try {
      const r = await post(`/api/books/${bookId}/excerpt`, { text });
      mount(out, h("div.panel", h("div.row", h("h2", "Result"), h("div.spacer"), h("span.small.muted", `model ${r.model}`)),
        h("div.compare", { style: { marginTop: "12px" } },
          h("div", h("h3", "Original"), h("div.col", { style: { color: "var(--ink-2)" } }, r.source)),
          h("div", h("h3", "First draft"), h("div.col", r.draft)),
          h("div", h("h3", "After editor pass"), h("div.col", r.final)))));
      out.scrollIntoView({ behavior: "smooth" });
    } catch (e) { fail(e); } finally { btn.disabled = false; btn.textContent = label; }
  };
  mount(wrap, h("div.stack", { style: { gap: "16px" } },
    h("p.muted", "Before translating the whole book, try passages from different parts of it. Nothing is saved. If you don't like the result, change the model or add instructions in Settings, or fix names in the Glossary."),
    samples.map((s) => { const b = h("button.btn.small", "Translate this excerpt"); b.onclick = () => run(s.text, b);
      return h("div.panel", h("div.row", h("b.small", s.chapter), h("div.spacer"), b), h("div.serif.small", { style: { whiteSpace: "pre-wrap", marginTop: "8px", color: "var(--ink-2)" } }, s.text)); }),
    h("div.panel", custom, h("div.row", { style: { marginTop: "8px" } }, h("div.spacer"), (() => { const b = h("button.btn.primary", "Translate"); b.onclick = () => custom.value.trim() && run(custom.value, b); return b; })())),
    out));
}
