import { api, post, del, h, mount, modal, bar, statusChip, fail } from "./core.js";

const KIND = {
  web_analyze: "Analysing website", web_extract: "Extracting chapters", analyze_book: "Analysing book",
  translate_chapter: "Translating", narrate_chapter: "Narrating", video_chapter: "Making video",
  m4b_book: "Building M4B", upload_chapter: "Uploading to YouTube",
};

let last = { jobs: [], paused: false };

export async function renderActivity() {
  const el = document.getElementById("activity");
  try { last = await api("/api/jobs"); } catch { /* server restarting */ }
  const active = last.jobs.filter((j) => ["running", "queued", "waiting", "paused"].includes(j.status));
  const running = last.jobs.find((j) => j.status === "running");
  const failed = last.jobs.filter((j) => j.status === "failed").length;
  mount(el,
    h("div.row", h("span.dot", { class: running ? "run" : failed ? "bad" : "good" }),
      h("b", running ? "Working" : last.paused ? "Queue paused" : active.length ? "Waiting" : "Idle"),
      h("div.spacer"), h("button.btn.ghost.small", { onclick: openJobs }, "Jobs")),
    running ? h("div.stack", { style: { gap: "4px", marginTop: "8px" } },
      h("div.small", KIND[running.kind] || running.kind, running.chapter_title ? ` · ${running.chapter_title}` : ""),
      bar(Math.round(running.progress * 100), 100, "accent"),
      h("div.small.muted", { style: { overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" } }, running.message)) : null,
    active.length > 1 ? h("div.small.muted", { style: { marginTop: "6px" } }, `${active.length - (running ? 1 : 0)} more in queue`) : null,
    failed ? h("div.small", { style: { color: "var(--bad)", marginTop: "6px", cursor: "pointer" }, onclick: openJobs }, `${failed} failed job(s)`) : null);
  setTimeout(renderActivity, running ? 1500 : 4000);
}

function openJobs() {
  const body = h("div");
  const draw = async () => {
    try { last = await api("/api/jobs"); } catch (e) { return fail(e); }
    mount(body,
      h("div.row", { style: { marginBottom: "10px" } },
        h("button.btn.small", { onclick: () => post(`/api/queue/${last.paused ? "resume" : "pause"}`).then(draw) }, last.paused ? "Resume queue" : "Pause queue"),
        h("button.btn.small.ghost", { disabled: !last.jobs.some((j) => ["done", "cancelled"].includes(j.status)), onclick: () => post("/api/queue/clear").then(draw).catch(fail) }, "Clear finished"),
        h("button.btn.small.ghost.danger", { disabled: !last.jobs.some((j) => j.status === "failed"), onclick: () => post("/api/storage/clear", { items: ["failed_jobs"] }).then(draw).catch(fail) }, "Clear failed"),
        h("div.spacer"), h("span.small.muted", "Heavy jobs run one at a time to keep memory free.")),
      last.jobs.length ? last.jobs.map((j) => h("div.job",
        h("div.line1", statusChip(j.status), h("b", KIND[j.kind] || j.kind), h("span.muted.small", [j.book_title, j.chapter_title].filter(Boolean).join(" · ")),
          h("div.spacer"),
          ["running", "queued", "waiting"].includes(j.status) ? h("button.btn.small.ghost", { onclick: () => post(`/api/jobs/${j.id}/pause`).then(draw) }, "Pause") : null,
          ["paused", "failed", "cancelled"].includes(j.status) ? h("button.btn.small.ghost", { onclick: () => post(`/api/jobs/${j.id}/resume`).then(draw) }, j.status === "failed" ? "Retry" : "Resume") : null,
          ["running", "queued", "waiting", "paused"].includes(j.status) ? h("button.btn.small.ghost.danger", { onclick: () => post(`/api/jobs/${j.id}/cancel`).then(draw) }, "Cancel") : null,
          ["done", "failed", "cancelled"].includes(j.status) ? h("button.btn.small.ghost", { title: "Remove from the list", "aria-label": "Remove job", onclick: () => del(`/api/jobs/${j.id}`).then(draw).catch(fail) }, "✕") : null),
        j.status === "running" ? bar(Math.round(j.progress * 100), 100, "accent") : null,
        j.message ? h("div.msg", j.message) : null,
        j.status === "failed" && j.error ? h("details.small", h("summary.muted", "Error details"), h("pre.mono", { style: { whiteSpace: "pre-wrap" } }, j.error)) : null))
        : h("div.muted", "No jobs yet."));
  };
  const m = modal({ title: "Jobs", body, big: false });
  draw();
  const t = setInterval(() => (document.body.contains(m.el) ? draw() : clearInterval(t)), 2000);
}
