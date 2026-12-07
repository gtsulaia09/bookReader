import { api, h, mount, icon, fail, state } from "./core.js";
import { libraryView, bookView } from "./library.js";
import { readerView } from "./reader.js";
import { studioView } from "./studio.js";
import { audioView } from "./audio.js";
import { youtubeView } from "./youtube.js";
import { settingsView } from "./settings.js";
import { openImport, webImportView } from "./importer.js";
import { renderActivity } from "./jobs.js";

const NAV = [
  ["library", "Library", "#/library"],
  ["reader", "Reader", "#/reader"],
  ["translate", "Translation Studio", "#/studio"],
  ["audio", "Audiobook Studio", "#/audio"],
  ["youtube", "YouTube Uploads", "#/youtube"],
  ["settings", "Settings", "#/settings"],
];

const theme = localStorage.getItem("theme") || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
document.documentElement.dataset.theme = theme;

function renderNav(active) {
  mount(document.getElementById("nav"), NAV.map(([ic, label, href]) =>
    h("a", { href, class: href.startsWith("#/" + active) ? "active" : "" }, icon(ic), label)));
}

let cleanup = null;
async function route() {
  if (cleanup) { try { cleanup(); } catch {} cleanup = null; }
  const [, section = "library", a, b] = location.hash.split("/");
  const main = document.getElementById("main");
  renderNav(section === "book" ? "library" : section === "web-import" ? "library" : section);
  try {
    const views = {
      library: () => libraryView(main),
      book: () => bookView(main, +a),
      reader: () => readerView(main, a ? +a : null, b ? +b : null),
      studio: () => studioView(main, a ? +a : null, b ? +b : null),
      audio: () => audioView(main, a ? +a : null),
      youtube: () => youtubeView(main, a ? +a : null),
      settings: () => settingsView(main),
      "web-import": () => webImportView(main, +a),
    };
    cleanup = await (views[section] || views.library)();
    main.scrollTop = 0;
  } catch (e) { fail(e); }
}

document.getElementById("import-btn").addEventListener("click", () => openImport());
window.addEventListener("hashchange", route);

(async () => {
  try { state.system = await api("/api/system"); } catch (e) { fail(e); }
  route();
  renderActivity();
})();
