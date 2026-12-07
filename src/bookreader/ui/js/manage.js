// "Delete…" dialogs: remove any part of a book or a chapter, or the whole thing, with sizes shown up front.
import { api, post, del, h, modal, toast, fail, fmtBytes, plural, duration, confirmDialog } from "./core.js";

// One selectable row: checkbox, what it is, how much it holds, its size.
function option(def, checked, onchange) {
  const box = h("input", { type: "checkbox", checked: checked && !def.empty, disabled: !!def.empty, onchange });
  const el = h("label.opt", { class: def.empty ? "off" : "" }, box,
    h("div",
      h("div.opt-title", def.label, def.badge ? h("span.chip.warn", { style: { marginLeft: "8px" } }, def.badge) : null),
      h("div.small.muted", def.empty ? "Nothing stored" : def.detail),
      !def.empty && def.note ? h("div.small.faint", def.note) : null),
    h("div.size", def.empty ? "" : def.bytes ? fmtBytes(def.bytes) : ""));
  return { def, box, el };
}

// A modal listing what can be removed; `remove(keys)` does the work and returns the server's answer.
function removalDialog({ title, intro, defs, preselect = [], presets = [], remove, dangerZone, onChanged }) {
  let rows;
  const total = h("span.small.muted");
  const go = h("button.btn.danger", { onclick: submit }, "Remove selected");
  const update = () => {
    const sel = rows.filter((r) => r.box.checked);
    const bytes = sel.reduce((s, r) => s + (r.def.bytes || 0), 0);
    total.textContent = sel.length ? `${plural(sel.length, "item")} selected${bytes ? ` · frees ${fmtBytes(bytes)}` : ""}` : "Nothing selected";
    go.disabled = !sel.length;
  };
  rows = defs.map((d) => option(d, preselect.includes(d.key), update));
  const presetBar = presets.length ? h("div.row.wrap.small", { style: { gap: "6px", marginBottom: "6px" } }, h("span.muted", "Quick choice:"),
    presets.map(([label, keys]) => h("button.btn.small", { onclick: () => { rows.forEach((r) => { r.box.checked = !r.def.empty && keys.includes(r.def.key); }); update(); } }, label))) : null;
  const m = modal({
    title,
    body: h("div.stack", { style: { gap: "12px" } }, intro, presetBar, h("div.opts", rows.map((r) => r.el)), dangerZone ? dangerZone(() => m.close()) : null),
    foot: [total, h("div.spacer"), h("button.btn", { onclick: () => m.close() }, "Close"), go],
  });
  update();

  async function submit() {
    const sel = rows.filter((r) => r.box.checked);
    const bytes = sel.reduce((s, r) => s + (r.def.bytes || 0), 0);
    const warn = sel.map((r) => r.def.warn).filter(Boolean);
    const ok = await confirmDialog("Remove for good?",
      h("div.stack", h("div", "This removes: ", h("b", sel.map((r) => r.def.label[0].toLowerCase() + r.def.label.slice(1)).join(", ")), bytes ? ` (${fmtBytes(bytes)})` : "", "."),
        warn.map((w) => h("div.notice.warn.small", w)), h("div.small.muted", "It cannot be undone; nothing goes to the Trash.")),
      "Remove", true);
    if (!ok) return;
    go.disabled = true; go.textContent = "Removing…";
    try {
      const r = await remove(sel.map((x) => x.def.key));
      m.close();
      toast(`Removed${r.freed_bytes ? ` · ${fmtBytes(r.freed_bytes)} freed` : ""}${r.youtube_deleted ? ` · ${plural(r.youtube_deleted, "YouTube video")} deleted` : ""}`);
      onChanged && onChanged();
    } catch (e) { fail(e); go.disabled = false; go.textContent = "Remove selected"; }
  }
  return m;
}

function youtubeCheck(n, playlist) {
  if (!n && !playlist) return null;
  const box = h("input", { type: "checkbox" });
  return { box, el: h("label.check.small", box, h("span", `Also delete ${n ? plural(n, "uploaded video") : ""}${n && playlist ? " and " : ""}${playlist ? "the private playlist" : ""} from YouTube`)) };
}

// ---------------------------------------------------------------------------- whole book
export async function openBookManager(bookId, { preselect = [], onChanged, onDeleted } = {}) {
  let inv, book;
  try { [inv, book] = await Promise.all([api(`/api/books/${bookId}/files`), api(`/api/books/${bookId}`)]); } catch (e) { return fail(e); }
  const ab = book.audiobook || {};
  const t = inv.translation;
  const defs = [
    { key: "m4b", label: "Audiobook file (M4B)", bytes: ab.bytes, empty: !ab.bytes,
      detail: `${ab.file_name}${ab.duration ? " · " + duration(ab.duration) : ""}`, note: "Can be rebuilt from the chapter audio at any time." },
    { key: "audio", label: "Chapter audio", bytes: inv.audio.bytes, empty: !inv.audio.files,
      detail: `${plural(inv.audio.files, "file")} · ${duration(inv.audio.duration)}`,
      note: ab.bytes ? "The M4B is a separate file and keeps playing after this." : "Chapters go back to “not narrated”." },
    { key: "video", label: "Chapter videos (MP4)", bytes: inv.video.bytes, empty: !inv.video.files,
      detail: plural(inv.video.files, "file"), note: "Videos already uploaded stay on YouTube unless you also choose YouTube below." },
    { key: "work", label: "Narration cache", bytes: inv.work.bytes, empty: !inv.work.bytes,
      detail: "Per-sentence audio kept so that re-narrating after small edits is faster", note: "Safe to remove at any time." },
    { key: "translation", label: "Russian translation", empty: !t.paragraphs && !t.chapters,
      detail: `${plural(t.paragraphs, "paragraph")} in ${plural(t.chapters, "chapter")}${t.edited ? ` · ${t.edited} edited by you` : ""}`,
      badge: t.edited ? `${t.edited} manual edits` : "", warn: t.edited ? `${plural(t.edited, "paragraph")} you edited by hand will be lost.` : "",
      note: "The English original stays, so the book can be translated again. Audio already made is kept." },
    { key: "history", label: "Translation history", empty: !t.history, detail: plural(t.history, "earlier version"),
      note: "Older wordings kept for “Compare versions” in the Translation Studio." },
    { key: "analysis", label: "Book profile & glossary", empty: !inv.analysis.done && !inv.analysis.glossary,
      detail: inv.analysis.glossary ? `Genre and style profile · ${plural(inv.analysis.glossary, "glossary term")}` : "Genre and style profile",
      note: "Made again on the next “Translate & narrate”. Names may then be rendered differently in new chapters." },
    { key: "reading", label: "Reading position & bookmarks", empty: !inv.reading.bookmarks && !inv.reading.progress,
      detail: [inv.reading.bookmarks ? plural(inv.reading.bookmarks, "bookmark") : "", inv.reading.progress ? "saved position" : ""].filter(Boolean).join(" · ") },
  ];
  if (inv.youtube.videos || inv.youtube.playlist) {
    defs.push({ key: "youtube", label: "Uploads on YouTube", detail: [inv.youtube.videos ? plural(inv.youtube.videos, "private video") : "", inv.youtube.playlist ? "the private playlist" : ""].filter(Boolean).join(" and "),
      note: "Deleted from your channel. Needs the YouTube connection; each deletion uses 50 quota units." });
  }

  const ytAll = youtubeCheck(inv.youtube.videos, inv.youtube.playlist);
  const intro = h("div.row.small", h("span.muted", `On this Mac: `), h("b", fmtBytes(inv.total_bytes)),
    inv.source.bytes ? h("span.muted", ` · original file ${fmtBytes(inv.source.bytes)}`) : null, h("div.spacer"),
    h("button.btn.small.ghost", { onclick: () => post(`/api/books/${bookId}/reveal`).catch(fail) }, "Show in Finder"));

  const dangerZone = (close) => h("div.danger-zone.stack", { style: { gap: "10px" } },
    h("div.row", h("div", h("b", "Delete the whole book"),
      h("div.small.muted", "Original text, translation, audio, videos, the M4B and reading data are removed from this Mac.")),
      h("div.spacer"),
      h("button.btn.danger", { onclick: async () => {
        const yt = ytAll && ytAll.box.checked;
        const ok = await confirmDialog(`Delete “${book.title}”?`,
          h("div.stack", h("div", `${fmtBytes(inv.total_bytes)} will be freed. This cannot be undone.`),
            yt ? h("div.notice.warn.small", "Its videos and playlist are also deleted from YouTube.") :
              inv.youtube.videos ? h("div.small.muted", `${plural(inv.youtube.videos, "video")} on YouTube stay there.`) : null),
          "Delete book", true);
        if (!ok) return;
        try {
          const r = await del(`/api/books/${bookId}${yt ? "?youtube=true" : ""}`);
          close();
          toast(`Book deleted · ${fmtBytes(r.freed_bytes)} freed${r.youtube_deleted ? ` · ${plural(r.youtube_deleted, "YouTube video")} deleted` : ""}`);
          onDeleted ? onDeleted() : (location.hash = "#/library");
        } catch (e) { fail(e); }
      } }, "Delete book…")),
    ytAll ? ytAll.el : null);

  return removalDialog({
    title: `Delete from “${book.title}”`, intro, defs, preselect, onChanged, dangerZone,
    presets: [
      ab.state === "ready" ? ["Keep only the audiobook", ["audio", "video", "work"]] : null,
      ["Free space, keep the text", ["audio", "video", "m4b", "work"]],
      ["Translate again from scratch", ["translation", "history", "analysis"]],
    ].filter(Boolean),
    remove: (keys) => post(`/api/books/${bookId}/cleanup`, { items: keys.filter((k) => k !== "youtube"), youtube: keys.includes("youtube") }),
  });
}

// ---------------------------------------------------------------------------- one chapter
export async function openChapterManager(bookId, chapterId, { onChanged } = {}) {
  let inv, ch;
  try { [inv, ch] = await Promise.all([api(`/api/books/${bookId}/files`), api(`/api/chapters/${chapterId}`)]); } catch (e) { return fail(e); }
  const c = inv.chapters.find((x) => x.id === chapterId);
  if (!c) return fail(new Error("Chapter not found"));
  const defs = [
    { key: "translation", label: "Translation", empty: !c.paragraphs_translated, detail: `${plural(c.paragraphs_translated, "paragraph")}${c.paragraphs_edited ? ` · ${c.paragraphs_edited} edited by you` : ""}`,
      badge: c.paragraphs_edited ? `${c.paragraphs_edited} manual edits` : "", warn: c.paragraphs_edited ? `${plural(c.paragraphs_edited, "paragraph")} you edited by hand will be lost.` : "",
      note: "The chapter can be translated again; the English text stays." },
    { key: "history", label: "Translation history", empty: !c.history, detail: plural(c.history, "earlier version") },
    { key: "audio", label: "Audio", bytes: c.audio_bytes, empty: !c.audio_bytes, detail: duration(c.audio_duration) },
    { key: "video", label: "Video (MP4)", bytes: c.video_bytes, empty: !c.video_bytes, detail: "Video file and title card" },
  ];
  if (c.youtube_video_id) defs.push({ key: "youtube", label: "Video on YouTube", detail: `youtu.be/${c.youtube_video_id} (private)`, note: "Deleted from your channel and the playlist." });

  const yt = youtubeCheck(c.youtube_video_id ? 1 : 0, "");
  const title = ch.title_ru || ch.title;
  return removalDialog({
    title: `Chapter ${ch.number ?? ""} · ${title}`.replace(/^Chapter\s+·\s+/, ""),
    intro: h("div.small.muted", "Remove parts of this chapter. The rest of the book is not touched."),
    defs, onChanged,
    remove: async (keys) => {
      const items = keys.filter((k) => k !== "youtube");
      if (!items.length) return post(`/api/books/${bookId}/cleanup`, { items: [], chapter_ids: [chapterId], youtube: true });
      return post(`/api/books/${bookId}/cleanup`, { items, chapter_ids: [chapterId], youtube: keys.includes("youtube") });
    },
    dangerZone: (close) => h("div.danger-zone.stack", { style: { gap: "10px" } },
      h("div.row", h("div", h("b", "Delete this chapter from the book"),
        h("div.small.muted", "For pages that are not part of the story: notes, adverts, duplicates. Its text, translation, audio and video are removed.")),
        h("div.spacer"),
        h("button.btn.danger", { onclick: async () => {
          const ok = await confirmDialog("Delete chapter?", `“${title}” is removed from the book. To only skip it in the audiobook, untick it in the chapter list instead.`, "Delete chapter", true);
          if (!ok) return;
          try {
            const r = await del(`/api/chapters/${chapterId}${yt && yt.box.checked ? "?youtube=true" : ""}`);
            close(); toast(`Chapter deleted${r.freed_bytes ? ` · ${fmtBytes(r.freed_bytes)} freed` : ""}`); onChanged && onChanged();
          } catch (e) { fail(e); }
        } }, "Delete chapter…")),
      yt ? yt.el : null),
  });
}
