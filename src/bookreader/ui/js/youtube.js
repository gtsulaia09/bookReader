import { api, post, del, h, mount, statusChip, toast, fail, duration } from "./core.js";

export async function youtubeView(main, bookId) {
  let timer;
  const draw = async () => {
    const [st, books] = await Promise.all([api("/api/youtube/status"), api("/api/books")]);
    const setup = setupPanel(st, draw);
    let bookPanel = null;
    if (bookId) {
      const book = await api(`/api/books/${bookId}`);
      const chs = book.chapters.filter((c) => c.selected);
      const ready = chs.filter((c) => c.video_status === "done" && c.upload_status !== "done").length;
      const left = Math.max(0, st.quota_limit - st.quota_used_today);
      bookPanel = h("div.section",
        h("div.row", h("h2", book.title_ru || book.title), h("div.spacer"),
          book.youtube_playlist_id ? h("a.btn.ghost", { href: `https://www.youtube.com/playlist?list=${book.youtube_playlist_id}`, target: "_blank", rel: "noopener" }, "Open private playlist ↗") : null,
          h("button.btn", { disabled: !st.connected, onclick: () => post(`/api/books/${bookId}/youtube-sync`).then(() => { toast("Status refreshed from YouTube"); draw(); }).catch(fail) }, "Check status on YouTube"),
          h("button.btn.primary", { disabled: !st.connected || !ready, onclick: () => post(`/api/books/${bookId}/upload`).then((r) => { toast(`${r.jobs.length} upload(s) queued, all private`); draw(); }).catch(fail) }, `Upload ${ready} chapter(s) privately`)),
        h("div.small.muted", { style: { margin: "6px 0 12px" } }, `Each upload uses about 1,600 of your project's ${st.quota_limit.toLocaleString()} daily API units (${left.toLocaleString()} left today). When the quota is used up, uploads wait and resume automatically after midnight Pacific time.`),
        h("table.list", h("thead", h("tr", ["#", "Chapter", "Length", "Video", "YouTube", "Link / message"].map((t) => h("th", t)))),
          h("tbody", chs.map((c) => h("tr", h("td.num.muted", c.number), h("td.title", c.title_ru || c.title), h("td.num.small", c.audio_duration ? duration(c.audio_duration) : "—"),
            h("td", statusChip(c.video_status)), h("td", statusChip(c.upload_status, { done: "Private ✓" })),
            h("td.small", c.youtube_video_id ? h("a", { href: `https://www.youtube.com/watch?v=${c.youtube_video_id}`, target: "_blank", rel: "noopener" }, `youtu.be/${c.youtube_video_id}`) : null,
              c.upload_error ? h("div", { style: { color: c.upload_status === "done" ? "var(--muted)" : "var(--bad)" } }, c.upload_error) : null))))),
        chs.some((c) => c.audio_duration > 900) ? h("div.notice.info.small", { style: { marginTop: "12px" } }, "Some chapters are longer than 15 minutes. YouTube accepts long uploads only from verified accounts: verify your phone number once at youtube.com/verify.") : null);
    } else {
      bookPanel = h("div.section", h("h3", "Books"), h("table.list", h("tbody", books.map((b) => h("tr",
        h("td.title", h("a", { href: `#/youtube/${b.id}` }, b.title)), h("td.small.muted", `${b.n_video} videos ready`), h("td.small", `${b.n_uploaded} / ${b.n_chapters} uploaded`))))));
    }
    mount(main, h("div.page", h("div.page-head", h("div", h("h1", "YouTube Uploads"), h("div.sub", "Every video and playlist is uploaded as private. Nothing is ever made public or unlisted."))), setup, bookPanel));
    clearTimeout(timer);
    if (st.connecting) timer = setTimeout(draw, 2000);
  };
  await draw();
  return () => clearTimeout(timer);
}

function setupPanel(st, redraw) {
  if (st.connected) {
    return h("div.panel.row", h("span.dot.good"), h("div", h("b", st.channel?.title || "Connected"), h("div.small.muted", `Channel ${st.channel?.id || ""} · quota used today: ${st.quota_used_today.toLocaleString()} units (local estimate)`)),
      h("div.spacer"), h("button.btn.ghost.danger", { onclick: () => post("/api/youtube/disconnect").then(redraw).catch(fail) }, "Disconnect"));
  }
  const file = h("input", { type: "file", accept: ".json,application/json", style: { display: "none" }, onchange: async () => {
    const fd = new FormData(); fd.append("file", file.files[0]);
    try { await api("/api/youtube/client-secret", { method: "POST", form: fd }); toast("OAuth client saved"); redraw(); } catch (e) { fail(e); }
  } });
  return h("div.panel.stack", { style: { gap: "14px" } },
    h("h2", "Connect your YouTube channel"),
    st.error ? h("div.notice.bad.small", st.error) : null,
    st.connect_error ? h("div.notice.bad.small", st.connect_error) : null,
    h("ol.small", { style: { margin: 0, paddingLeft: "18px", lineHeight: 1.8 } },
      h("li", "Open ", h("a", { href: "https://console.cloud.google.com/projectcreate", target: "_blank", rel: "noopener" }, "Google Cloud Console"), " and create a project (free; no billing account needed)."),
      h("li", "APIs & Services → Library → enable ", h("b", "YouTube Data API v3"), "."),
      h("li", "OAuth consent screen → External → add yourself as a test user (or publish the app for your own use; see the README for the 7-day token note)."),
      h("li", "Credentials → Create credentials → OAuth client ID → Application type ", h("b", "Desktop app"), " → download the JSON."),
      h("li", "Load that JSON here, then click Connect. Google's own sign-in page opens in your browser; BookReader never sees your password.")),
    h("div.row", h("label.btn", { class: st.client_secret ? "" : "primary" }, st.client_secret ? "Replace OAuth client JSON" : "Load OAuth client JSON", file),
      st.client_secret ? h("span.chip.good", "client JSON loaded") : null,
      st.client_secret ? h("button.btn.small.ghost.danger", { title: "Delete the stored OAuth client JSON from this Mac", onclick: () => del("/api/youtube/client-secret").then(() => { toast("OAuth client removed"); redraw(); }).catch(fail) }, "Remove") : null,
      h("div.spacer"),
      h("button.btn.primary", { disabled: !st.client_secret || st.connecting, onclick: () => post("/api/youtube/connect").then(() => { toast("Finish signing in in your browser"); setTimeout(redraw, 800); }).catch(fail) },
        st.connecting ? "Waiting for Google sign-in…" : "Connect")));
}
