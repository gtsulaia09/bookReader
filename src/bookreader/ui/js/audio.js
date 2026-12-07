import { api, post, put, del, h, mount, statusChip, duration, toast, fail, bar, coverEl, fmtBytes, plural } from "./core.js";
import { openBookManager, openChapterManager } from "./manage.js";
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

const AB_STATE = {
  ready: ["good", "Ready"], stale: ["warn", "Out of date"], partial: ["warn", "Incomplete"],
  building: ["accent", "Building…"], none: ["", "Not built yet"],
};

export async function audioView(main, bookId) {
  if (!bookId) {
    await pickBook(main, "Audiobook Studio", (b) => `#/audio/${b.id}`, "Choose a voice, then generate chapter audio and videos.");
    main.querySelector(".page").appendChild(h("div.section", await voicePanel()));
    pronunciationPanel(main.querySelector(".page"), null);
    return;
  }
  let timer, alive = true;
  const settings = await api("/api/settings");
  const player = makePlayer(bookId);
  const head = h("div"), card = h("div"), table = h("div");
  const voice = h("div.section");
  const page = h("div.page.wide", { style: { maxWidth: "1300px" } }, head, card, player.el, table, voice);
  mount(main, page);

  // Only the parts that change while jobs run are redrawn, so the player and the voice form keep their state.
  const draw = async () => {
    if (!alive) return;
    const [book, jobs] = await Promise.all([api(`/api/books/${bookId}`), api("/api/jobs")]);
    const chs = book.chapters.filter((c) => c.selected);
    const narrated = chs.filter((c) => c.audio_status === "done");
    const ab = book.audiobook;
    const active = jobs.jobs.filter((j) => j.book_id === bookId && ["running", "queued"].includes(j.status) && ["narrate_chapter", "video_chapter", "m4b_book"].includes(j.kind));
    const running = active.find((j) => j.status === "running");
    player.setChapters(narrated, book);

    mount(head, h("div.page-head",
      h("div", h("div.small", h("a", { href: `#/book/${bookId}` }, "← " + book.title)), h("h1", "Audiobook Studio"),
        h("div.sub", `${narrated.length} of ${chs.length} chapters narrated`, running ? ` · ${running.message || "working…"}` : active.length ? ` · ${plural(active.length, "job")} queued` : "")),
      h("div.row",
        h("button.btn.primary", { disabled: narrated.length === chs.length && chs.every((c) => c.video_status === "done"),
          onclick: () => post(`/api/books/${bookId}/process`, { stages: ["audio", "video"] }).then((r) => { toast(r.jobs.length ? `${plural(r.jobs.length, "job")} queued` : "Everything is already generated"); draw(); }).catch(fail) },
          narrated.length < chs.length ? "Narrate all chapters" : chs.every((c) => c.video_status === "done") ? "All audio & videos made" : "Make all videos"))));

    mount(card, audiobookCard(book, ab, chs, narrated, settings, draw));

    const notTranslated = chs.filter((c) => c.translation_status !== "done").length;
    const rows = chs.map((c) => {
      const playable = c.audio_status === "done";
      const job = active.find((j) => j.chapter_id === c.id);
      return h("tr", { "data-ch": c.id, class: player.current() === c.id ? "playing" : "" },
        h("td", { style: { width: "36px" } }, playable ? h("button.play", { title: "Play in the player", onclick: () => player.toggle(c.id) }, player.current() === c.id && player.playing() ? "❚❚" : "▶") : null),
        h("td.num.muted", c.number),
        h("td.title", h("div", c.title_ru || c.title), c.title_ru ? h("div.small.muted", c.title) : null),
        h("td", statusChip(c.translation_status)),
        h("td", job && job.kind === "narrate_chapter" && job.status === "running" ? h("div", { style: { width: "110px" } }, h("div.small.muted", `${Math.round(job.progress * 100)}%`), bar(Math.round(job.progress * 100), 100, "accent"))
          : statusChip(c.audio_status)),
        h("td.num.small.muted", c.audio_duration ? duration(c.audio_duration) : ""),
        h("td", statusChip(c.video_status)),
        h("td", h("div.row", { style: { gap: "4px", justifyContent: "flex-end" } },
          h("button.btn.small", { disabled: c.translation_status !== "done" || !!job, title: c.translation_status !== "done" ? "Translate the chapter first" : "",
            onclick: () => post(`/api/chapters/${c.id}/narrate`, { force: playable }).then(() => { toast("Narration queued"); draw(); }).catch(fail) }, playable ? "Narrate again" : "Narrate"),
          h("button.btn.small.ghost", { disabled: !playable || !!job, onclick: () => post(`/api/chapters/${c.id}/video`).then(() => { toast("Video queued"); draw(); }).catch(fail) }, c.video_status === "done" ? "Remake video" : "Make video"),
          c.video_status === "done" ? h("a.btn.small.ghost", { href: `/api/chapters/${c.id}/video-file`, target: "_blank" }, "MP4") : null,
          h("button.btn.small.ghost", { title: "Delete…", "aria-label": "Delete chapter files", onclick: () => openChapterManager(bookId, c.id, { onChanged: draw }) }, "⋯"))));
    });
    mount(table, h("div.section",
      h("div.row", { style: { marginBottom: "8px" } }, h("h3", "Chapters"), h("div.spacer"),
        h("span.small.muted", "Excluded chapters are not narrated. Change that on the ", h("a", { href: `#/book/${bookId}` }, "book page"), ".")),
      notTranslated ? h("div.notice.warn.small", { style: { marginBottom: "12px" } }, `${plural(notTranslated, "chapter")} not translated yet. Audio is made only from translated chapters.`) : null,
      h("table.list.chapters", h("thead", h("tr", ["", "#", "Chapter", "Text", "Audio", "Length", "Video", ""].map((t) => h("th", t)))), h("tbody", rows))));

    clearTimeout(timer);
    if (active.length || ab.state === "building") timer = setTimeout(() => draw().catch(() => {}), 3000);
  };
  player.onChange = () => {
    for (const tr of table.querySelectorAll("tr[data-ch]")) {
      const on = +tr.dataset.ch === player.current();
      tr.classList.toggle("playing", on);
      const b = tr.querySelector("button.play");
      if (b) b.textContent = on && player.playing() ? "❚❚" : "▶";
    }
  };
  await draw();
  voice.appendChild(await voicePanel(draw));
  pronunciationPanel(page, bookId);
  return () => { alive = false; clearTimeout(timer); player.destroy(); };
}

function audiobookCard(book, ab, chs, narrated, settings, redraw) {
  const [cls, label] = AB_STATE[ab.state] || AB_STATE.none;
  const id = book.id;
  const build = (text, primary) => h("button.btn", { class: primary ? "primary" : "", disabled: !narrated.length || ab.state === "building",
    onclick: () => post(`/api/books/${id}/m4b`).then(() => { toast("Building the audiobook…"); redraw(); }).catch(fail) }, text);
  const download = (primary) => h("a.btn", { class: primary ? "primary" : "", href: `/api/books/${id}/m4b`, download: ab.file_name }, "Download M4B");
  const facts = ab.bytes
    ? [ab.chapters_in_file ? plural(ab.chapters_in_file, "chapter") : "", ab.duration ? duration(ab.duration) : "", fmtBytes(ab.bytes), ab.built_at ? `built ${when(ab.built_at)}` : ""].filter(Boolean).join(" · ")
    : narrated.length ? `${plural(narrated.length, "narrated chapter")} ready to combine · ${duration(ab.audio_duration)}` : `${plural(chs.length, "chapter")} to narrate`;
  let hint = ab.reason;
  if (ab.state === "ready" && narrated.length < chs.length) hint = "Chapter audio was removed to save space. The audiobook file is complete and plays on its own.";
  if (!ab.bytes && ab.state !== "building") {
    const auto = settings.make_m4b ? "It is built automatically once every chapter is narrated." : "Automatic building is off in Settings.";
    hint = !narrated.length ? auto
      : narrated.length < chs.length ? `${auto} You can also build it now from the ${plural(narrated.length, "chapter")} that are ready.`
      : "Every chapter is narrated: build the audiobook to get one file with chapter marks.";
  }
  const actions = ab.state === "ready" ? [download(true)]
    : ab.state === "building" ? [h("button.btn", { disabled: true }, "Building…")]
    : ab.bytes ? [build("Rebuild", true), download(false)]
    : [build("Build audiobook", true)];
  return h("div.panel.ab-card",
    coverEl(book, "ab-cover"),
    h("div.stack", { style: { gap: "6px", minWidth: 0 } },
      h("div.row", { style: { gap: "10px" } }, h("span.small.muted", "Audiobook · M4B with chapter marks"), h("span.chip", { class: cls }, label)),
      h("div.ab-title", book.title_ru || book.title),
      h("div.small.muted", book.author_ru || book.author || ""),
      h("div.small", facts),
      narrated.length < chs.length && ab.state !== "ready" ? h("div", { style: { maxWidth: "340px", marginTop: "2px" } }, bar(narrated.length, chs.length, "accent"),
        h("div.small.muted", { style: { marginTop: "3px" } }, `${narrated.length} of ${chs.length} chapters narrated`)) : null,
      hint ? h("div.small", { style: { color: ab.state === "stale" || ab.state === "partial" ? "var(--warn)" : "var(--muted)" } }, hint) : null),
    h("div.stack.ab-actions",
      h("div.row", { style: { gap: "8px", justifyContent: "flex-end" } }, actions),
      h("div.row.wrap", { style: { gap: "4px", justifyContent: "flex-end" } },
        narrated.length ? h("a.btn.small.ghost", { href: `/api/books/${id}/download/audio.zip`, title: "Every chapter as a separate MP3/M4A in one ZIP" }, "Chapters as ZIP") : null,
        ab.state === "ready" ? build("Rebuild", false) : null,
        h("button.btn.small.ghost", { onclick: () => post(`/api/books/${id}/reveal`).catch(fail) }, "Show in Finder"),
        h("button.btn.small.ghost.danger", { onclick: () => openBookManager(id, { preselect: ab.bytes ? ["m4b"] : [], onChanged: redraw }) }, "Delete…"))));
}

function when(ts) {
  const d = new Date(ts * 1000), now = new Date();
  const t = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  return d.toDateString() === now.toDateString() ? `today ${t}` : `${d.toLocaleDateString()} ${t}`;
}

// One player for the whole book: plays chapters in order, remembers where you stopped, works with media keys.
function makePlayer(bookId) {
  const key = `listen-${bookId}`;
  const saved = JSON.parse(localStorage.getItem(key) || "null");
  let list = [], idx = -1, book = null, lastSave = 0;
  const audio = h("audio", { controls: true, preload: "none" });
  audio.playbackRate = +(localStorage.getItem("listen-rate") || 1);
  const title = h("div.player-title"), sub = h("div.small.muted.num");
  const prev = h("button.btn.ghost.small", { title: "Previous chapter", onclick: () => go(idx - 1) }, "⏮");
  const next = h("button.btn.ghost.small", { title: "Next chapter", onclick: () => go(idx + 1) }, "⏭");
  const rate = h("select.small", { title: "Speed", onchange: () => { audio.playbackRate = +rate.value; localStorage.setItem("listen-rate", rate.value); } },
    [0.8, 0.9, 1, 1.1, 1.25, 1.5, 1.75, 2].map((r) => h("option", { value: r }, `${r}×`)));
  rate.value = String(audio.playbackRate);
  const el = h("div.player", { hidden: true }, prev, h("div.player-info", title, sub), audio, next, rate);
  const api_ = {
    el, onChange: null,
    current: () => (list[idx] || {}).id,
    playing: () => !audio.paused,
    toggle(id) {
      if (api_.current() === id) { audio.paused ? audio.play() : audio.pause(); return; }
      go(list.findIndex((c) => c.id === id), 0, true);
    },
    setChapters(chs, b) {
      book = b;
      const cur = api_.current();
      list = chs;
      el.hidden = !list.length;
      if (cur !== undefined) {
        idx = list.findIndex((c) => c.id === cur);
        if (idx < 0) { audio.pause(); audio.removeAttribute("src"); audio.load(); }
      } else if (list.length) {
        const i = saved ? list.findIndex((c) => c.id === saved.id) : -1;
        go(i >= 0 ? i : 0, i >= 0 ? saved.t : 0, false);
      }
      label();
    },
    destroy() { audio.pause(); audio.removeAttribute("src"); },
  };
  function go(i, t = 0, play = true) {
    if (i < 0 || i >= list.length) return;
    idx = i;
    const c = list[i];
    audio.src = `/api/chapters/${c.id}/audio?v=${c.audio_signature}`;
    audio.preload = "metadata";
    if (t) audio.addEventListener("loadedmetadata", () => { audio.currentTime = Math.min(t, Math.max(0, audio.duration - 2)); }, { once: true });
    if (play) audio.play().catch(() => {});
    label();
    if ("mediaSession" in navigator) {
      navigator.mediaSession.metadata = new MediaMetadata({ title: c.title_ru || c.title, artist: book?.author_ru || book?.author || "", album: book?.title_ru || book?.title || "",
        artwork: book?.cover_path ? [{ src: `/api/books/${bookId}/cover` }] : [] });
    }
    api_.onChange && api_.onChange();
  }
  function label() {
    const c = list[idx];
    title.textContent = c ? (c.title_ru || c.title) : "";
    const before = list.slice(0, Math.max(idx, 0)).reduce((s, x) => s + x.audio_duration, 0);
    const total = list.reduce((s, x) => s + x.audio_duration, 0);
    sub.textContent = c ? `Chapter ${idx + 1} of ${list.length} · ${duration(before + (audio.currentTime || 0))} of ${duration(total)} in the book` : "";
    prev.disabled = idx <= 0; next.disabled = idx >= list.length - 1;
  }
  audio.addEventListener("timeupdate", () => {
    if (Date.now() - lastSave > 2000 && list[idx]) { lastSave = Date.now(); localStorage.setItem(key, JSON.stringify({ id: list[idx].id, t: audio.currentTime })); label(); }
  });
  audio.addEventListener("ended", () => { if (idx < list.length - 1) go(idx + 1); else localStorage.removeItem(key); });
  for (const ev of ["play", "pause"]) audio.addEventListener(ev, () => api_.onChange && api_.onChange());
  if ("mediaSession" in navigator) {
    navigator.mediaSession.setActionHandler("previoustrack", () => go(idx - 1));
    navigator.mediaSession.setActionHandler("nexttrack", () => go(idx + 1));
  }
  return api_;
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
