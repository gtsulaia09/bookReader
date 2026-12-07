import { api, post, patch, del, h, mount, modal, toast, fail, statusChip, fmtInt, bar, esc, confirmDialog } from "./core.js";

const RIGHTS = "I have the right to convert this book: it is in the public domain where I live, it is my own work, or I have the rights holder's permission. I understand that a private upload does not by itself make copying legal, and that BookReader never removes DRM, paywalls or other access controls.";

export function openImport(tab = "file") {
  let current = tab;
  const body = h("div");
  const tabs = h("div.seg");
  const render = () => {
    mount(tabs, h("button", { class: current === "file" ? "on" : "", onclick: () => { current = "file"; render(); } }, "Import local file"),
      h("button", { class: current === "web" ? "on" : "", onclick: () => { current = "web"; render(); } }, "Import from website"));
    mount(body, current === "file" ? fileForm(m) : webForm(m));
  };
  const m = modal({ title: "Import a book", body: h("div.stack", { style: { gap: "18px" } }, tabs, body) });
  render();
}

function fileForm(m) {
  let file = null;
  const name = h("div.small.muted", "EPUB, PDF, DOCX or TXT · the original file is kept untouched");
  const input = h("input", { type: "file", accept: ".epub,.pdf,.txt,.docx,.md", style: { display: "none" }, onchange: (e) => pick(e.target.files[0]) });
  const zone = h("div.dropzone", { onclick: () => input.click(),
    ondragover: (e) => { e.preventDefault(); zone.classList.add("over"); }, ondragleave: () => zone.classList.remove("over"),
    ondrop: (e) => { e.preventDefault(); zone.classList.remove("over"); pick(e.dataTransfer.files[0]); } },
    h("div.serif", { style: { fontSize: "17px", color: "var(--ink)" } }, "Drop a book here, or click to choose"), name, input);
  const ocr = h("input", { type: "checkbox" });
  const rights = h("input", { type: "checkbox", onchange: () => (go.disabled = !(file && rights.checked)) });
  const go = h("button.btn.primary", { disabled: true, onclick: async () => {
    go.disabled = true; go.textContent = "Importing…";
    const fd = new FormData();
    fd.append("file", file); fd.append("ocr", ocr.checked); fd.append("rights_confirmed", rights.checked);
    try { const r = await api("/api/books/import", { method: "POST", form: fd }); m.close(); toast("Imported. Check the detected chapters."); location.hash = `#/book/${r.id}`; }
    catch (e) { fail(e); go.disabled = false; go.textContent = "Import"; }
  } }, "Import");
  function pick(f) { if (!f) return; file = f; name.textContent = `${f.name} · ${(f.size / 1e6).toFixed(1)} MB`; go.disabled = !rights.checked; }
  return h("div.stack", { style: { gap: "14px" } }, zone,
    h("label.check.small", ocr, h("span", "Scanned PDF: run local OCR (Tesseract, English). Slower; only for PDFs without a text layer.")),
    h("label.check.small", rights, h("span", RIGHTS)),
    h("div.row", h("div.spacer"), go));
}

function webForm(m) {
  const url = h("input", { type: "url", placeholder: "https://example.com/book/chapter-1", style: { flex: 1 } });
  const js = h("input", { type: "checkbox" });
  const go = h("button.btn.primary", { onclick: async () => {
    if (!url.value.trim()) return;
    go.disabled = true;
    try { const r = await post("/api/web-imports", { url: url.value.trim(), force_browser: js.checked }); m.close(); location.hash = `#/web-import/${r.id}`; }
    catch (e) { fail(e); go.disabled = false; }
  } }, "Analyse");
  url.addEventListener("keydown", (e) => e.key === "Enter" && go.click());
  setTimeout(() => url.focus(), 50);
  return h("div.stack", { style: { gap: "14px" } },
    h("p.muted", "Paste the address of a book's contents page, any chapter, or a page containing the whole book. BookReader finds the title, author and chapters, then shows a preview before anything is imported."),
    h("div.row", url, go),
    h("label.check.small", js, h("span", "Always render pages in a browser (for sites that need JavaScript). Normally detected automatically.")),
    h("div.notice.small", "Only pages you can open yourself are imported. BookReader follows robots.txt, waits between requests, stays on the book's own pages, and never bypasses sign-in, paywalls or CAPTCHAs."));
}

// ------------------------------------------------------------------ web import preview
export async function webImportView(main, id) {
  let rec = await api(`/api/web-imports/${id}`);
  let openIdx = null;
  let timer = null;

  const render = () => {
    const p = rec.preview;
    const s = p.summary || {};
    const busy = ["pending", "analyzing", "extracting"].includes(rec.status) || (rec.job && ["queued", "running"].includes(rec.job.status));
    const head = h("div.page-head",
      h("div", h("div.small.muted", "Website import"), h("h1", p.title || p.url),
        h("div.sub", p.author ? `${p.author} · ` : "", p.site_name || "", p.page_type ? ` · detected: ${describe(p.page_type)}` : "")),
      h("div.row", h("a.btn.ghost", { href: "#/library" }, "Back to library"),
        rec.book_id ? null : h("button.btn.ghost.danger", { title: "Forget this import and the pages fetched for it", onclick: async () => {
          if (!(await confirmDialog("Discard this import?", "The chapter list and the extracted text are removed. Nothing was added to your library yet.", "Discard", true))) return;
          try { clearTimeout(timer); await del(`/api/web-imports/${id}`); toast("Import discarded"); location.hash = "#/library"; } catch (e) { fail(e); }
        } }, "Discard import")));
    const status = busy
      ? h("div.notice.info", h("div.row", h("span.dot.run"), h("b", rec.job?.message || "Analysing…")), h("div", { style: { marginTop: "8px" } }, bar(Math.round((rec.job?.progress || 0) * 100), 100, "accent")))
      : rec.status === "failed" ? h("div.notice.bad", h("b", "Import failed. "), rec.error, accessHelp(rec.error, p.url))
      : null;
    if (!p.chapters || !p.chapters.length) { mount(main, h("div.page", head, status)); return; }

    const meta = h("div.grid2",
      h("label.field", "Title", h("input", { type: "text", value: p.title || "", onchange: (e) => save({ title: e.target.value }) })),
      h("label.field", "Author", h("input", { type: "text", value: p.author || "", onchange: (e) => save({ author: e.target.value }) })));
    const completeness = Math.round((s.completeness || 0) * 100);
    const summary = h("div.panel.row.wrap", { style: { gap: "28px" } },
      kv("Chapters", `${s.selected} of ${s.chapters} selected`), kv("Words", fmtInt(s.words)),
      kv("Extracted cleanly", `${s.ok}`), kv("Need a look", `${s.suspicious}`), kv("Failed", `${s.errors}`),
      h("div", { style: { flex: 1, minWidth: "180px" } }, h("div.small.muted", `Extraction completeness ${completeness}%`), bar(s.ok, s.selected, "accent")),
      h("div.small.muted", "Source: ", h("a", { href: p.book_url || p.url, target: "_blank", rel: "noopener noreferrer" }, (p.book_url || p.url).slice(0, 60))));

    const rows = p.chapters.map((c, i) => {
      const row = h("div.ch-row", { class: c.selected ? "" : "off" },
        h("input", { type: "checkbox", checked: !!c.selected, onchange: (e) => save({ chapters: [{ index: i, selected: e.target.checked }] }) }),
        h("span.num.muted.small", i + 1),
        h("input", { type: "text", value: c.title, onchange: (e) => save({ chapters: [{ index: i, title: e.target.value }] }) }),
        h("span.num.small.muted", `${fmtInt(c.words)} w`),
        statusChip(c.status),
        h("div.row", { style: { gap: "2px" } },
          h("button.btn.ghost.small", { title: "Move up", disabled: i === 0, onclick: () => move(i, -1) }, "↑"),
          h("button.btn.ghost.small", { title: "Move down", disabled: i === p.chapters.length - 1, onclick: () => move(i, 1) }, "↓"),
          h("button.btn.ghost.small", { onclick: () => { openIdx = openIdx === i ? null : i; render(); } }, openIdx === i ? "Close" : "View"),
          h("button.btn.ghost.small.danger", { title: "Remove", onclick: () => save({ remove: [i] }) }, "✕")),
        c.issues && c.issues.length ? h("div.issues", c.issues.join(" · ")) : null);
      const detail = openIdx === i ? chapterDetail(c, i) : null;
      return [row, detail];
    });
    const addUrl = h("input", { type: "url", placeholder: "Add a missing chapter by URL", style: { flex: 1 } });
    const rights = h("input", { type: "checkbox" });
    const blocking = p.chapters.filter((c) => c.selected && (c.status === "error" || c.status === "pending" || (c.issues || []).some((x) => x.startsWith("[empty]") || x.startsWith("[duplicate]"))));
    const accept = h("input", { type: "checkbox" });
    const commit = h("button.btn.primary", { disabled: busy, onclick: async () => {
      if (!rights.checked) return toast("Please confirm your right to convert this book.", "bad");
      try { const r = await post(`/api/web-imports/${id}/commit`, { accept_warnings: accept.checked, rights_confirmed: true }); toast("Book imported."); location.hash = `#/book/${r.book_id}`; }
      catch (e) { fail(e); }
    } }, "Import selected chapters");

    mount(main, h("div.page.wide", { style: { maxWidth: "1100px" } }, head, status, h("div.stack", { style: { gap: "16px" } }, meta, summary,
      (p.warnings || []).length ? h("div.notice.small", p.warnings.join(" · ")) : null,
      h("div", h("div.ch-row.small.muted", h("span"), h("span", "#"), h("span", "Chapter title (editable)"), h("span", "Words"), h("span", "Status"), h("span")), rows),
      h("div.row", addUrl, h("button.btn", { onclick: () => addUrl.value && save({ add_urls: [addUrl.value] }).then(() => (addUrl.value = "")) }, "Add URL"),
        h("button.btn", { onclick: () => post(`/api/web-imports/${id}/extract`, { indices: p.chapters.map((c, i) => c.selected ? i : -1).filter((i) => i >= 0), refresh: true }).then(poll).catch(fail) }, "Re-extract selected")),
      blocking.length ? h("div.notice.warn", h("b", `${blocking.length} selected chapter(s) look empty, duplicated or failed. `), "Fix or deselect them. Importing incomplete chapters would produce an incomplete audiobook.",
        h("label.check.small", { style: { marginTop: "8px" } }, accept, h("span", "Import anyway; I have checked these chapters."))) : null,
      h("label.check.small", rights, h("span", RIGHTS)),
      h("div.row", h("div.spacer"), commit))));
  };

  function chapterDetail(c, i) {
    const text = (c.blocks || []).map((b) => b.text).join("\n\n");
    const ta = h("textarea", { rows: 14, value: text, style: { fontFamily: "var(--serif)", fontSize: "14.5px" } });
    return h("div.panel", { style: { margin: "6px 0 14px" } },
      h("div.row.small.muted", h("a", { href: c.url, target: "_blank", rel: "noopener noreferrer" }, c.url), h("div.spacer"), `method: ${c.method || "—"}`),
      (c.warnings || []).length ? h("div.small.muted", c.warnings.join(" · ")) : null,
      h("div", { style: { marginTop: "8px" } }, ta),
      h("div.row", { style: { marginTop: "8px" } }, h("span.small.muted", "Paragraphs are separated by a blank line. Remove navigation or junk text here."), h("div.spacer"),
        h("button.btn.small", { onclick: () => post(`/api/web-imports/${id}/extract`, { indices: [i], refresh: true }).then(poll).catch(fail) }, "Re-extract from site"),
        h("button.btn.small.primary", { onclick: () => save({ chapters: [{ index: i, text: ta.value }] }).then(() => toast("Chapter text corrected")) }, "Save text")));
  }

  async function save(changes) {
    try { rec = await patch(`/api/web-imports/${id}`, changes); rec = await api(`/api/web-imports/${id}`); render(); if (changes.add_urls) poll(); }
    catch (e) { fail(e); }
  }
  function move(i, d) {
    const order = rec.preview.chapters.map((_, k) => k);
    [order[i], order[i + d]] = [order[i + d], order[i]];
    if (openIdx === i) openIdx = i + d;
    save({ order });
  }
  function poll() {
    clearTimeout(timer);
    timer = setTimeout(async () => {
      try { rec = await api(`/api/web-imports/${id}`); render(); } catch (e) { fail(e); return; }
      const busy = ["pending", "analyzing", "extracting"].includes(rec.status) || (rec.job && ["queued", "running"].includes(rec.job.status));
      if (busy) poll();
    }, 1200);
  }
  render();
  poll();
  return () => clearTimeout(timer);
}

function kv(k, v) { return h("div", h("div.small.muted", k), h("div", { style: { fontWeight: 600 } }, v)); }

function describe(t) {
  return { toc: "table of contents", chain: "chapters linked by next/previous", book: "whole book on one page", jsonld: "structured chapter list", chapter: "single chapter", adapter: "site adapter" }[t] || t;
}

function accessHelp(err, url) {
  if (!/restrict|sign-in|CAPTCHA|robots|HTTP 40/i.test(err || "")) return null;
  return h("div.stack", { style: { marginTop: "10px" } },
    h("div.small", "If the site requires an account you own and its terms allow personal use, you can sign in yourself in a separate browser window. BookReader keeps only the session cookies, never your password."),
    h("div.row", h("button.btn.small", { onclick: () => post("/api/web/login", { url }).then(() => toast("A browser window opened. Sign in, then close the window and try again.")).catch(fail) }, "Sign in in a browser window"),
      h("span.small.muted", "Or copy the text yourself and import it as a TXT file.")));
}

export { esc };
