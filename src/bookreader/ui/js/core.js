// Small helpers shared by all views: API calls, DOM building, modals, toasts, formatting.

export async function api(path, { method = "GET", body, form, raw } = {}) {
  const opts = { method, headers: {} };
  if (method !== "GET") opts.headers["X-BookReader"] = "1";
  if (form) opts.body = form;
  else if (body !== undefined) { opts.body = JSON.stringify(body); opts.headers["Content-Type"] = "application/json"; }
  const r = await fetch(path, opts);
  if (raw) { if (!r.ok) throw new Error(await errText(r)); return r; }
  if (!r.ok) throw new Error(await errText(r));
  const ct = r.headers.get("content-type") || "";
  return ct.includes("json") ? r.json() : r.text();
}

async function errText(r) {
  try { const j = await r.json(); return j.detail || JSON.stringify(j); } catch { return `${r.status} ${r.statusText}`; }
}

export const post = (p, body) => api(p, { method: "POST", body: body ?? {} });
export const put = (p, body) => api(p, { method: "PUT", body });
export const patch = (p, body) => api(p, { method: "PATCH", body });
export const del = (p) => api(p, { method: "DELETE" });

// h("div.cls#id", {attrs/on*}, ...children)
export function h(tag, attrs, ...children) {
  if (attrs == null || typeof attrs !== "object" || attrs instanceof Node || Array.isArray(attrs)) {
    if (attrs !== undefined && attrs !== null) children.unshift(attrs);
    attrs = {};
  }
  const m = tag.match(/^([a-z0-9]+)?((?:[.#][\w-]+)*)$/i);
  const el = document.createElement(m[1] || "div");
  for (const part of (m[2] || "").match(/[.#][\w-]+/g) || []) {
    if (part[0] === ".") el.classList.add(part.slice(1)); else el.id = part.slice(1);
  }
  let value;
  for (const [k, v] of Object.entries(attrs)) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "value") { value = v; continue; }
    if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2).toLowerCase(), v);
    else if (k === "class") el.className += " " + v;
    else if (k === "style" && typeof v === "object") Object.assign(el.style, v);
    else if (k === "html") el.innerHTML = v; // only used with trusted, escaped strings
    else if (k in el && typeof v !== "string") el[k] = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  append(el, children);
  if (value !== undefined) el.value = value;
  return el;
}

function append(el, children) {
  for (const c of children.flat(Infinity)) {
    if (c === null || c === undefined || c === false) continue;
    el.appendChild(c instanceof Node ? c : document.createTextNode(String(c)));
  }
}

export function mount(target, ...children) { target.replaceChildren(); append(target, children); }

export function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

export function toast(msg, kind = "") {
  const t = h("div.toast", { class: kind }, msg);
  document.getElementById("toast-root").appendChild(t);
  setTimeout(() => t.remove(), kind === "bad" ? 9000 : 4000);
}

export function fail(e) { console.error(e); toast(e.message || String(e), "bad"); }

export function modal({ title, body, foot, big = false, onClose }) {
  const root = document.getElementById("modal-root");
  const close = () => { back.remove(); onClose && onClose(); document.removeEventListener("keydown", onKey); };
  const onKey = (e) => { if (e.key === "Escape") close(); };
  const back = h("div.modal-back", { onmousedown: (e) => { if (e.target === back) close(); } },
    h("div.modal", { class: big ? "big" : "" },
      h("div.modal-head", h("h2", title), h("button.btn.ghost.small", { onclick: close, "aria-label": "Close" }, "✕")),
      h("div.modal-body", body),
      foot ? h("div.modal-foot", foot) : null));
  root.appendChild(back);
  document.addEventListener("keydown", onKey);
  return { close, el: back };
}

export function confirmDialog(title, text, okLabel = "Continue", danger = false) {
  return new Promise((resolve) => {
    let done = false;
    const m = modal({
      title, body: h("div", text),
      foot: [h("button.btn", { onclick: () => { done = true; m.close(); resolve(false); } }, "Cancel"),
             h("button.btn", { class: danger ? "danger" : "primary", onclick: () => { done = true; m.close(); resolve(true); } }, okLabel)],
      onClose: () => { if (!done) resolve(false); },
    });
  });
}

export function duration(sec) {
  sec = Math.round(sec || 0);
  const hh = Math.floor(sec / 3600), mm = Math.floor((sec % 3600) / 60), ss = sec % 60;
  return hh ? `${hh} h ${String(mm).padStart(2, "0")} min` : `${mm}:${String(ss).padStart(2, "0")}`;
}

export const fmtInt = (n) => (n || 0).toLocaleString("en-US");

export function statusChip(status, labels = {}) {
  const map = {
    done: ["good", "Done"], approved: ["good", "Approved"], running: ["accent", "Working"], queued: ["info", "Queued"],
    partial: ["warn", "Partial"], pending: ["", "Not started"], failed: ["bad", "Failed"], error: ["bad", "Error"],
    "needs-attention": ["warn", "Needs review"], "privacy-error": ["bad", "Privacy error"], rejected: ["bad", "Rejected"],
    waiting: ["info", "Waiting for quota"], missing: ["bad", "Missing"], ok: ["good", "OK"], suspicious: ["warn", "Check"],
    cancelled: ["", "Cancelled"], paused: ["", "Paused"],
  };
  const [cls, label] = map[status] || ["", status || "—"];
  return h("span.chip", { class: cls }, labels[status] || label);
}

export function bar(done, total, cls = "") {
  const pct = total ? Math.round((100 * done) / total) : 0;
  return h("div.bar", { class: cls, title: `${done} / ${total}` }, h("i", { style: { width: pct + "%" } }));
}

export function coverEl(book, cls = "") {
  if (book.cover_path) {
    return h("div.cover", { class: cls }, h("img", { src: `/api/books/${book.id}/cover?v=${encodeURIComponent(book.cover_path)}`, alt: "", loading: "lazy" }));
  }
  return h("div.cover.placeholder", { class: cls }, book.title);
}

export function icon(name) {
  const paths = {
    library: '<path d="M4 4h4v16H4zM10 4h4v16h-4zM16.5 4.5l3.8 1 -3.9 15 -3.8-1z"/>',
    reader: '<path d="M3 5c3-1 6-1 9 1 3-2 6-2 9-1v14c-3-1-6-1-9 1-3-2-6-2-9-1z"/><path d="M12 6v14"/>',
    translate: '<path d="M4 6h9M8.5 4v2M6 6c1 4 3.5 7 7 8M11 6c-1 4-3.5 7-7 8"/><path d="M13 20l4-9 4 9M14.5 17h5"/>',
    audio: '<path d="M4 10v4M8 7v10M12 4v16M16 8v8M20 11v2"/>',
    youtube: '<rect x="3" y="6" width="18" height="12" rx="3"/><path d="M10.5 9.5l4 2.5-4 2.5z"/>',
    settings: '<circle cx="12" cy="12" r="3"/><path d="M12 3v2M12 19v2M3 12h2M19 12h2M5.6 5.6l1.4 1.4M17 17l1.4 1.4M5.6 18.4L7 17M17 7l1.4-1.4"/>',
    web: '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c3 3 3 15 0 18M12 3c-3 3-3 15 0 18"/>',
  };
  const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  s.setAttribute("viewBox", "0 0 24 24");
  s.innerHTML = paths[name] || "";
  return s;
}

export function debounce(fn, ms = 400) {
  let t;
  return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
}

export const state = { books: [], system: null, settings: null };

// Sizes as Finder shows them (decimal units).
export function fmtBytes(n) {
  n = n || 0;
  if (n < 1000) return `${n} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let i = -1;
  do { n /= 1000; i++; } while (n >= 1000 && i < units.length - 1);
  return `${n < 10 ? n.toFixed(1) : Math.round(n)} ${units[i]}`;
}

export const plural = (n, word, many = word + "s") => `${fmtInt(n)} ${n === 1 ? word : many}`;
