import { api, post, put, del, h, mount, statusChip, duration, toast, fail } from "./core.js";
import { pickBook } from "./reader.js";

const SAMPLE = "— Ты всё-таки пришёл, — сказала Элинор и улыбнулась. — Я уже думала, что шторм тебя задержит.\n\nНочь была тихой. Где-то внизу, у самых скал, лениво шумело море, и огонь маяка медленно поворачивался над тёмной водой.";

export async function voicePanel(onSaved) {
  const [settings, voices] = await Promise.all([api("/api/settings"), api("/api/voices")]);
  const s = { ...settings };
  const audio = h("audio", { controls: true });
  const text = h("textarea", { rows: 4, value: SAMPLE, style: { fontFamily: "var(--serif)", fontSize: "15px" } });
  const range = (k, min, max, step, fmt) => {
    const out = h("span.num.small", fmt(s[k]));
    const r = h("input", { type: "range", min, max, step, value: s[k], oninput: (e) => { s[k] = +e.target.value; out.textContent = fmt(s[k]); } });
    return h("label.field", h("span.row", k === "tts_speed" ? "Speaking speed" : k === "sentence_pause_ms" ? "Pause between sentences" : k === "paragraph_pause_ms" ? "Pause between paragraphs" : "Volume", h("div.spacer"), out), r);
  };
  const voiceSel = h("select", voices.map((v) => h("option", { value: `${v.engine}:${v.id}` }, `${v.name} · ${v.engine} · ${v.gender === "m" ? "male" : "female"}`)));
  voiceSel.value = `${s.tts_engine}:${s.tts_voice}`;
  const desc = h("div.small.muted");
  const showDesc = () => { const v = voices.find((x) => `${x.engine}:${x.id}` === voiceSel.value); desc.textContent = v ? `${v.description}. Licence: ${v.license}.` : ""; };
  voiceSel.onchange = showDesc; showDesc();
  const preview = h("button.btn", { onclick: async () => {
    preview.disabled = true; preview.textContent = "Generating…";
    const [engine, voice] = voiceSel.value.split(":");
    try {
      await save(true);
      const r = await api("/api/tts/preview", { method: "POST", body: { text: text.value, engine, voice }, raw: true });
      audio.src = URL.createObjectURL(await r.blob()); audio.play();
    } catch (e) { fail(e); } finally { preview.disabled = false; preview.textContent = "Listen"; }
  } }, "Listen");
  async function save(quiet) {
    const [engine, voice] = voiceSel.value.split(":");
    await put("/api/settings", { tts_engine: engine, tts_voice: voice, tts_speed: s.tts_speed, sentence_pause_ms: s.sentence_pause_ms,
      paragraph_pause_ms: s.paragraph_pause_ms, volume_db: s.volume_db });
    if (!quiet) { toast("Voice settings saved. Regenerate chapters to apply them."); onSaved && onSaved(); }
  }
  return h("div.panel.stack", { style: { gap: "14px" } },
    h("div.row", h("h2", "Narrator voice"), h("div.spacer"), h("span.small.muted", "One voice is used for the whole book.")),
    h("div.grid2", h("div.stack", h("label.field", "Voice", voiceSel), desc,
        range("tts_speed", 0.75, 1.3, 0.05, (v) => `${(+v).toFixed(2)}×`), range("sentence_pause_ms", 100, 700, 20, (v) => `${v} ms`),
        range("paragraph_pause_ms", 250, 1500, 50, (v) => `${v} ms`), range("volume_db", -6, 6, 0.5, (v) => `${v > 0 ? "+" : ""}${v} dB`)),
      h("div.stack", h("label.field", "Test text", text), h("div.row", preview, h("button.btn.primary", { onclick: () => save(false).catch(fail) }, "Save voice settings")), audio)));
}

export async function audioView(main, bookId) {
  if (!bookId) {
    await pickBook(main, "Audiobook Studio", (b) => `#/audio/${b.id}`, "Choose a voice, then generate chapter audio and videos.");
    main.querySelector(".page").appendChild(h("div.section", await voicePanel()));
    pronunciationPanel(main.querySelector(".page"), null);
    return;
  }
  let timer;
  const draw = async () => {
    const book = await api(`/api/books/${bookId}`);
    const chs = book.chapters.filter((c) => c.selected);
    const total = chs.reduce((a, c) => a + c.audio_duration, 0);
    const rows = chs.map((c) => h("tr",
      h("td.num.muted", c.number),
      h("td.title", h("div", c.title_ru || c.title), h("div.small.muted", c.title)),
      h("td", statusChip(c.translation_status)),
      h("td", statusChip(c.audio_status), c.audio_duration ? h("span.small.muted.num", " " + duration(c.audio_duration)) : null),
      h("td", { style: { width: "280px" } }, c.audio_status === "done" ? h("audio", { controls: true, preload: "none", src: `/api/chapters/${c.id}/audio?v=${c.audio_signature}` }) : null),
      h("td", statusChip(c.video_status)),
      h("td.row", { style: { gap: "4px" } },
        h("button.btn.small", { disabled: c.translation_status !== "done", onclick: () => post(`/api/chapters/${c.id}/narrate`, { force: c.audio_status === "done" }).then(() => { toast("Narration queued"); draw(); }).catch(fail) }, c.audio_status === "done" ? "Regenerate" : "Generate"),
        h("button.btn.small.ghost", { disabled: c.audio_status !== "done", onclick: () => post(`/api/chapters/${c.id}/video`).then(() => { toast("Video queued"); draw(); }).catch(fail) }, "Video"),
        c.video_status === "done" ? h("a.btn.small.ghost", { href: `/api/chapters/${c.id}/video-file`, target: "_blank" }, "Open MP4") : null)));
    const notTranslated = chs.filter((c) => c.translation_status !== "done").length;
    mount(main, h("div.page.wide", { style: { maxWidth: "1300px" } },
      h("div.page-head", h("div", h("div.small", h("a", { href: `#/book/${bookId}` }, "← " + book.title)), h("h1", "Audiobook Studio"),
        h("div.sub", `${chs.filter((c) => c.audio_status === "done").length} of ${chs.length} chapters narrated · ${duration(total)}`)),
        h("div.row",
          h("button.btn.primary", { onclick: () => post(`/api/books/${bookId}/process`, { stages: ["audio", "video"] }).then((r) => { toast(`${r.jobs.length} job(s) queued`); draw(); }).catch(fail) }, "Generate all audio & videos"),
          h("button.btn", { disabled: !chs.some((c) => c.audio_status === "done"), onclick: () => post(`/api/books/${bookId}/m4b`).then(() => toast("Building the M4B audiobook…")).catch(fail) }, "Build M4B"),
          book.m4b_path ? h("a.btn.ghost", { href: `/api/books/${bookId}/m4b` }, "Download M4B") : null,
          h("button.btn.ghost", { onclick: () => post(`/api/books/${bookId}/reveal`).catch(fail) }, "Show files"))),
      notTranslated ? h("div.notice.warn.small", { style: { marginBottom: "16px" } }, `${notTranslated} chapter(s) are not translated yet. Audio is generated only from translated chapters.`) : null,
      h("table.list", h("thead", h("tr", ["#", "Chapter", "Text", "Audio", "Listen", "Video", ""].map((t) => h("th", t)))), h("tbody", rows)),
      h("div.section", await voicePanel(draw))));
    pronunciationPanel(main.querySelector(".page"), bookId);
    clearTimeout(timer);
    const busy = chs.some((c) => c.audio_status === "running") || (await api("/api/jobs")).jobs.some((j) => j.book_id === bookId && ["running", "queued"].includes(j.status) && ["narrate_chapter", "video_chapter", "m4b_book"].includes(j.kind));
    if (busy) timer = setTimeout(draw, 4000);
  };
  await draw();
  return () => clearTimeout(timer);
}

async function pronunciationPanel(page, bookId) {
  const rules = await api(`/api/pronunciations${bookId ? `?book_id=${bookId}` : ""}`);
  const pat = h("input", { type: "text", placeholder: "Written as (e.g. Уитби)" });
  const rep = h("input", { type: "text", placeholder: "Say as (e.g. У+итби)" });
  const isRe = h("input", { type: "checkbox" });
  const box = h("div.section", h("h3", "Pronunciation dictionary"),
    h("div.panel.stack", h("p.small.muted", "Fix how names and words are spoken. Put + before the stressed vowel (за+мок vs замо+к). These rules affect speech only; the translation text is not changed."),
      h("div.row.wrap", pat, rep, h("label.check.small", isRe, "regular expression"),
        h("button.btn", { onclick: () => pat.value && post("/api/pronunciations", { book_id: bookId, pattern: pat.value, replacement: rep.value, is_regex: isRe.checked })
          .then(() => { box.remove(); pronunciationPanel(page, bookId); }).catch(fail) }, bookId ? "Add for this book" : "Add for all books")),
      rules.length ? h("table.list", h("tbody", rules.map((r) => h("tr", h("td.serif", r.pattern), h("td", "→"), h("td.serif", r.replacement),
        h("td.small.muted", r.book_id ? "this book" : "all books", r.is_regex ? " · regex" : ""),
        h("td", h("button.btn.ghost.small.danger", { onclick: () => del(`/api/pronunciations/${r.id}`).then(() => { box.remove(); pronunciationPanel(page, bookId); }) }, "Remove")))))) : null));
  page.appendChild(box);
}
