// Meet the Music front end. Photos, readings and chats are stored in this browser (IndexedDB);
// the server keeps nothing between requests.
"use strict";

const MAX_UPLOAD_MB = 15;
const $ = (id) => document.getElementById(id);

// ---------- IndexedDB ------------------------------------------------------------------
const DB_NAME = "meet-the-music";
const LEGACY_DB_NAME = "music-talks"; // the app's earlier name

function openDb(name, create) {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(name, 1);
    req.onupgradeneeded = () => {
      if (create) req.result.createObjectStore("sessions", { keyPath: "id" });
      else req.transaction.abort(); // the old database doesn't exist: don't create it
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => (create ? reject(req.error) : resolve(null));
  });
}

// Copy pieces saved under the old name into the new database, once, then delete the old one.
async function migrateLegacy(target) {
  const old = await openDb(LEGACY_DB_NAME, false);
  if (!old) return;
  try {
    if (old.objectStoreNames.contains("sessions")) {
      const rows = await new Promise((resolve, reject) => {
        const req = old.transaction("sessions").objectStore("sessions").getAll();
        req.onsuccess = () => resolve(req.result);
        req.onerror = () => reject(req.error);
      });
      await new Promise((resolve, reject) => {
        const tx = target.transaction("sessions", "readwrite");
        for (const row of rows) tx.objectStore("sessions").put(row);
        tx.oncomplete = resolve;
        tx.onerror = () => reject(tx.error);
      });
    }
    old.close();
    indexedDB.deleteDatabase(LEGACY_DB_NAME);
  } catch (e) {
    old.close(); // leave the old data in place if anything went wrong
  }
}

const db = openDb(DB_NAME, true).then(async (d) => { await migrateLegacy(d); return d; });

async function store(mode, fn) {
  const tx = (await db).transaction("sessions", mode);
  const result = fn(tx.objectStore("sessions"));
  return new Promise((resolve, reject) => {
    tx.oncomplete = () => resolve(result.result);
    tx.onerror = () => reject(tx.error);
  });
}
// Private windows can refuse to store a song (Safari's engine won't keep the picture). The song still opens and the chat goes on; it just
// isn't there next time. Letting the error out would leave the chat box locked.
const saveSession = (s) => store("readwrite", (os) => os.put(s)).then(() => logAction("song_saved", { title: s.title, turns: s.history.length }))
  .catch((e) => { logAction("save_failed", { error: String(e?.name || e) }); console.warn("This song can't be saved in this window.", e); });
const loadSession = (id) => store("readonly", (os) => os.get(id));
const listSessions = () => store("readonly", (os) => os.getAll());
const deleteSession = (id) => store("readwrite", (os) => os.delete(id));

// ---------- State ----------------------------------------------------------------------
let current = null; // { id, created, title, image (Blob), musicxml, analysis, signature, history }
let osmd = null;
let photoUrl = null;

function show(el, visible) { $(el).classList.toggle("hidden", !visible); }

function setStatus(text) {
  $("status").textContent = text || "";
  show("status", !!text);
}

// Errors show only their type, never the detail.
const ERROR_TYPES = {
  INVALID_REQUEST: "Invalid request", INVALID_IMAGE: "Not a usable image", IMAGE_TOO_LARGE: "Image too large",
  IMAGE_TOO_SMALL: "Image too small", RETAKE_PHOTO: "Please retake this photo", NOT_SHEET_MUSIC: "Not sheet music", OMR_FAILED: "Couldn't read the music", CANNOT_READ: "This picture cannot be read",
  OMR_TIMEOUT: "Reading took too long", ANALYSIS_FAILED: "Analysis failed", INVALID_SIGNATURE: "Analysis expired",
  OFF_TOPIC: "Off topic", RATE_LIMITED: "Too many requests", FORBIDDEN: "Not allowed", BUDGET_REACHED: "Monthly budget reached",
  VISITOR_LIMIT: "Daily limit reached", REQUEST_TOO_LARGE: "Request too large", LLM_NOT_CONFIGURED: "Model not set up",
  LLM_AUTH: "Model sign-in problem", MODEL_THROTTLED: "Model busy", MODEL_REFUSAL: "Model declined",
  MODEL_UNAVAILABLE: "Model unavailable", INTERNAL: "Something went wrong", UNREACHABLE: "Couldn't reach the server", BUSY: "Still reading the last photo", ONE_PHOTO: "One photo at a time", NO_MENU_PASTE: "Can't paste from a menu", CLIPBOARD: "Clipboard not allowed",
};
const errorType = (err) => ERROR_TYPES[err?.code] || "Something went wrong";

// A pinwheel over the page while a song is opened or read, so it is clear the app is working.
let busyTimer = 0;
function setBusy(text) {
  clearTimeout(busyTimer);
  show("retake", false);
  if (!text) { show("busy", false); return; }
  $("busy-text").textContent = text;
  busyTimer = setTimeout(() => show("busy", true), 150); // a switch that takes a blink needs no pinwheel
}

function setError(err) {
  if (!err) { show("error", false); return; }
  logAction("error_shown", { code: err.code || null, request_id: err.request_id || null });
  const id = err.request_id ? ` (reference: ${err.request_id})` : "";
  if (err.code === "CANNOT_READ") $("error").textContent = err.message; // the whole message, and nothing else
  else $("error").textContent = ["RETAKE_PHOTO", "OMR_TIMEOUT"].includes(err.code) ? `${errorType(err)}. ${err.message}` : `${errorType(err)}${id}`;
  if (err.retry) { // the photo check can be wrong, so it never has the last word
    const button = document.createElement("button");
    button.type = "button";
    button.className = "ghost";
    button.textContent = "Read it anyway";
    button.addEventListener("click", err.retry);
    $("error").append(" ", button);
  }
  show("error", true);
}

// ---------- Sessions menu ----------------------------------------------------------------
async function refreshSessionMenu() {
  const sessions = (await listSessions()).sort((a, b) => b.created - a.created);
  const menu = $("sessions");
  menu.replaceChildren();
  if (!sessions.length) {
    menu.append(new Option("No saved pieces", ""));
    menu.disabled = true;
    $("delete-session").disabled = true;
    return;
  }
  menu.disabled = false;
  $("delete-session").disabled = !current;
  for (const s of sessions) {
    const when = new Date(s.created).toLocaleDateString();
    menu.append(new Option(`${s.title} · ${when}`, s.id, false, current && s.id === current.id));
  }
}

$("sessions").addEventListener("change", async (e) => {
  if (!e.target.value) return;
  setBusy("Opening the song…");
  try { await openSession(await loadSession(e.target.value)); } finally { setBusy(null); }
});

$("delete-session").addEventListener("click", async () => {
  recheckAbort?.abort();
  if (!current || !confirm(`Delete "${current.title}" from this browser?`)) return;
  await deleteSession(current.id);
  logAction("song_deleted", { title: current.title });
  current = null;
  player.stop();
  show("now-playing", false);
  show("result", false);
  show("empty", true);
  document.body.classList.remove("has-piece");
  setView("music");
  $("messages").replaceChildren();
  enableChat(false);
  await refreshSessionMenu();
});

// ---------- Soggy Notes pop-up (soggynotes.com) ------------------------------------------------------
// The server decides what to play and builds the address; this only shows it in a frame inside a pop-up.
let soggy = null; // { origin, config, started } of the request on screen
let soggyPage = { origin: "", loaded: false, ready: false }; // what the frame holds; it loads out of sight as soon as Soggy Notes is offered
const soggyOpener = () => $("soggy-modal");

// Replies name notes by letter only: "C4, E4" becomes "C, E". A 6, 7 or 9 stays, because Eb7 and Ab6 are chords.
const dropOctaves = (text) => text.replace(/\b([A-G][#b♯♭]?)[1-5]\b/g, "$1");

const soggyOrigin = (event) => { try { return new URL(event.url).origin === event.origin ? event.origin : null; } catch { return null; } };

// Load the page before it is asked for. Safari and DuckDuckGo allow sound only straight after a click, so on the "yes" the page must
// already be there: waiting for it to load would use the click up.
function loadSoggy(event, again = false) {
  const origin = soggyOrigin(event);
  if (!origin || (!again && soggyPage.origin === origin)) return;
  soggyPage = { origin, loaded: false, ready: false };
  $("soggy-frame").src = event.url; // sets the key and pattern; it plays nothing until it is told to
}
$("soggy-frame").addEventListener("load", () => { soggyPage.loaded = true; logAction("soggy_loaded", { origin: soggyPage.origin }); });

// Only ever called from a click or a typed yes.
function openSoggy(event) {
  const origin = soggyOrigin(event);
  if (!origin) return;
  player.stop(); // never play the song over the pop-up
  loadSoggy(event, soggyPage.loaded && !soggyPage.ready); // loaded but silent: it wasn't reachable then, so try again
  soggy = { origin, config: event.config, started: soggyPage.ready };
  $("soggy-title").textContent = `Soggy Notes · ${event.label}`;
  logAction("soggy_opened", { label: event.label, ready: soggyPage.ready });
  show("soggy-modal", true);
  if (soggyPage.ready) playSoggy();
  $("soggy-close").focus();
}

function closeSoggy() {
  show("soggy-modal", false);
  logAction("soggy_closed");
  if (soggy) loadSoggy({ url: `${soggy.origin}/`, origin: soggy.origin }, true); // loading it afresh stops the sound, and has it ready for next time
  soggy = null;
}

// The button under a reply that ends by asking whether to open Soggy Notes.
function addSoggyOffer(bubble, event) {
  if (!event || !soggyOrigin(event)) return;
  const button = Object.assign(document.createElement("button"), { type: "button", className: "soggy-open", textContent: "Open Soggy Notes" });
  button.addEventListener("click", () => openSoggy(event));
  bubble.append(button);
}
const YES = /^\W*(?:yes|yeah|yep|yup|sure|ok|okay|please|go ahead|do it|open (?:it|soggy notes)|play it|let'?s (?:hear|do) it)(?:[\s,.!]+(?:yes|please|thanks|thank you|sure|open (?:it|soggy notes|it up)|play it|do it|go ahead|let me hear it|sounds good))*[\s.!]*$/i;

$("soggy-close").addEventListener("click", closeSoggy);
$("soggy-modal").addEventListener("pointerdown", (e) => { if (e.target === $("soggy-modal")) closeSoggy(); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("soggy-modal").classList.contains("hidden")) closeSoggy(); });
function playSoggy() {
  if (!soggy) return;
  player.stop();
  logAction("soggy_play", { pattern: soggy.config.pattern, key: soggy.config.key || null, playback: soggy.config.playback || null });
  $("soggy-frame").contentWindow?.postMessage({ type: "ear-trainer:configure", ...soggy.config, play: true }, soggy.origin);
}
$("soggy-replay").addEventListener("click", playSoggy);

// Soggy Notes says "ready" when it has loaded. If they already said yes, start the sound then, once. (Starting on load, from the
// address, let two starts overlap in development: the second stopped the first note, so only the upper note was heard.)
window.addEventListener("message", (e) => {
  if (e.origin !== soggyPage.origin || e.source !== $("soggy-frame").contentWindow || e.data?.type !== "ear-trainer:ready") return;
  soggyPage.ready = true;
  logAction("soggy_ready", { waiting: !!soggy });
  if (!soggy || soggy.started) return;
  soggy.started = true;
  playSoggy();
});

// ---------- Phone layout: one pane at a time ------------------------------------------------------
// Below 760px wide the sheet music and the chat each fill the screen. A small picture of the hidden one floats
// above the playback bar; tapping it swaps them. The playback bar stays at the bottom the whole time.
const phone = window.matchMedia("(max-width: 760px)");

function updateSwitch() {
  const chatShowing = document.body.dataset.view === "chat";
  const label = chatShowing ? "Show the sheet music" : "Show the chat";
  $("view-switch").setAttribute("aria-label", label);
  $("view-switch").title = label;
  if (!chatShowing) {
    const last = [...$("messages").querySelectorAll(".msg.assistant, .msg.user")].pop();
    $("switch-snippet").textContent = last ? last.textContent.trim().slice(0, 90) : "Ask about your page";
  }
}

function setView(view) {
  document.body.dataset.view = view;
  $("view-switch").classList.remove("unread");
  updateSwitch();
  if (view === "chat") $("messages").scrollTop = $("messages").scrollHeight;
  else $("music").scrollTop = 0;
}
$("view-switch").addEventListener("click", () => setView(document.body.dataset.view === "chat" ? "music" : "chat"));
document.body.dataset.view = "music";

// Keep the page clear of the playback bar: its height goes into a CSS variable.
const nowPlaying = $("now-playing");
const syncBarHeight = () => document.documentElement.style.setProperty("--np-h", nowPlaying.classList.contains("hidden") ? "0px" : `${nowPlaying.offsetHeight}px`);
new ResizeObserver(syncBarHeight).observe(nowPlaying);
new MutationObserver(syncBarHeight).observe(nowPlaying, { attributes: true, attributeFilter: ["class"] });

// ---------- Upload + analyze -------------------------------------------------------------
const IMAGE_EXT = /\.(jpe?g|png|webp|heic|heif|avif|tiff?|bmp|gif)$/i;
const ONLY_IMAGES = "Only image files can be uploaded (JPEG, PNG, HEIC, WebP, AVIF, TIFF, BMP or GIF).";

function validateFile(file) {
  if (file.type === "image/svg+xml" || /\.svg$/i.test(file.name)) return ONLY_IMAGES + " SVG drawings aren't supported.";
  const declaredImage = file.type.startsWith("image/");
  const unknownType = file.type === "" || file.type === "application/octet-stream";
  if (!declaredImage && !(unknownType && IMAGE_EXT.test(file.name))) return ONLY_IMAGES;
  if (/\.[a-z0-9]+$/i.test(file.name) && !IMAGE_EXT.test(file.name)) return ONLY_IMAGES;
  if (file.size > MAX_UPLOAD_MB * 1024 * 1024) return `That photo is over ${MAX_UPLOAD_MB} MB.`;
  if (file.size === 0) return "That file is empty.";
  return null;
}

for (const id of ["file", "camera"]) {
  $(id).addEventListener("change", (e) => {
    const file = e.target.files[0];
    e.target.value = ""; // allow re-choosing the same file
    if (file) analyzeFile(file);
  });
}

// Drag and drop: drop a photo anywhere on the page. Dropping on the chat box still
// inserts text as usual; only files are intercepted.
let dragDepth = 0;
let analyzing = false;
const hasFiles = (e) => [...(e.dataTransfer?.types || [])].includes("Files");
window.addEventListener("dragenter", (e) => {
  if (!hasFiles(e)) return;
  e.preventDefault();
  if (++dragDepth === 1) document.body.classList.add("dragging");
});
window.addEventListener("dragover", (e) => {
  if (!hasFiles(e)) return;
  e.preventDefault(); // required, or the browser opens the file itself
  e.dataTransfer.dropEffect = analyzing ? "none" : "copy";
});
window.addEventListener("dragleave", (e) => {
  if (!hasFiles(e)) return;
  if (--dragDepth <= 0) { dragDepth = 0; document.body.classList.remove("dragging"); }
});
window.addEventListener("drop", (e) => {
  if (!hasFiles(e)) return;
  e.preventDefault();
  dragDepth = 0;
  document.body.classList.remove("dragging");
  const files = [...e.dataTransfer.files];
  if (!files.length) return;
  if (analyzing) { setError({ code: "BUSY" }); return; }
  if (files.length > 1) setError({ code: "ONE_PHOTO" });
  analyzeFile(files[0], files.length > 1);
});

// Paste: copy a photo (Finder, Photos, a screenshot, "Copy image" in a browser such as Google Images)
// and press ⌘V anywhere, including in the chat box. Nothing is downloaded or saved first.
function imageFromHtml(html) {
  // Some browsers copy an image as a snippet of HTML with the picture inline (a data: address) and no file.
  const m = /<img[^>]+src=["']data:(image\/[a-z0-9.+-]+);base64,([^"']+)["']/i.exec(html || "");
  if (!m) return null;
  try {
    const bytes = Uint8Array.from(atob(m[2]), (c) => c.charCodeAt(0));
    return new File([bytes], `image.${m[1].split("/")[1].replace("jpeg", "jpg")}`, { type: m[1].toLowerCase() });
  } catch { return null; }
}

window.addEventListener("paste", (e) => {
  const data = e.clipboardData;
  const text = (data?.getData("text/plain") || "").trim();
  const html = data?.getData("text/html") || "";
  const file = [...(data?.files || [])].find((f) => f.type.startsWith("image/") || IMAGE_EXT.test(f.name)) || (text ? null : imageFromHtml(html));
  const inTextBox = e.target instanceof HTMLInputElement || e.target instanceof HTMLTextAreaElement;
  if (!file) {
    // Only a link to the picture came across (no image data, no text): say what to do instead of doing nothing.
    if (!text && /<img[^>]+src=["']https?:/i.test(html)) {
      e.preventDefault();
      setError({ message: LINK_ONLY });
    }
    return; // everything else is a normal paste
  }
  // In a text box, text that came along with the image (not just the file's own name) wins: it is a normal text paste.
  if (inTextBox && text && text !== file.name) return;
  e.preventDefault();
  if (analyzing) { setError({ code: "BUSY" }); return; }
  analyzeFile(pastedName(file));
});

// Screenshots and browser copies arrive as "image.png"; give them a friendlier title.
function pastedName(file) {
  if (file.name && !/^image(\.\w+)?$/i.test(file.name)) return file;
  const ext = (file.type.split("/")[1] || "png").replace("jpeg", "jpg");
  return new File([file], `Pasted photo ${new Date().toLocaleTimeString()}.${ext}`, { type: file.type });
}

// ---------- Right-click menu on the upload box ---------------------------------------------------
// Browsers offer no Paste when you right-click something that isn't a text box, so this one is ours.
const LINK_ONLY = "That copied a link to the picture, not the picture itself. In your browser, right-click the image and choose “Copy image” (not “Copy image address”), or drag it onto this page.";
const menu = $("ctx-menu");
const menuItems = () => [...menu.querySelectorAll("button")];

function hideMenu() { menu.hidden = true; }
function showMenu(x, y) {
  menu.hidden = false;
  const box = menu.getBoundingClientRect();
  menu.style.left = `${Math.max(4, Math.min(x, window.innerWidth - box.width - 4))}px`;
  menu.style.top = `${Math.max(4, Math.min(y, window.innerHeight - box.height - 4))}px`;
  menuItems()[0].focus();
}

// Right-click (or ctrl-click) anywhere on the page offers Paste, with a song open or not. Text boxes keep their own menu (copy, paste text).
document.addEventListener("contextmenu", (e) => {
  if (e.target.closest("input, textarea, select, [contenteditable]")) return;
  e.preventDefault();
  showMenu(e.clientX, e.clientY);
});
document.addEventListener("pointerdown", (e) => { if (!menu.hidden && !menu.contains(e.target)) hideMenu(); });
window.addEventListener("blur", hideMenu);
window.addEventListener("resize", hideMenu);
window.addEventListener("scroll", hideMenu, true);
menu.addEventListener("keydown", (e) => {
  const items = menuItems(), at = items.indexOf(document.activeElement);
  if (e.key === "Escape") { hideMenu(); document.querySelector(".dropzone")?.focus(); }
  else if (e.key === "ArrowDown") { e.preventDefault(); items[(at + 1) % items.length].focus(); }
  else if (e.key === "ArrowUp") { e.preventDefault(); items[(at - 1 + items.length) % items.length].focus(); }
});
$("ctx-browse").addEventListener("click", () => { hideMenu(); $("file").click(); });
$("ctx-camera").addEventListener("click", () => { hideMenu(); $("camera").click(); });
$("ctx-paste").addEventListener("click", pasteFromClipboard);
$("paste-button").addEventListener("click", pasteFromClipboard);

// On a phone, "New photo" offers the camera, the photo library and paste. Computers go straight to the file picker.
// (A real button that opens the picker from its own click: some browsers won't open it from a label.)
$("new-photo").addEventListener("click", (e) => {
  if (!plainClick(e)) return;
  if (phone.matches) {
    const r = e.currentTarget.getBoundingClientRect();
    showMenu(r.right - 190, r.bottom + 6);
  } else {
    $("file").click();
  }
});
// Only a plain left click opens a picker: a right click (or ctrl-click on a Mac) is for the Paste menu.
const plainClick = (e) => e.button === 0 && !e.ctrlKey && !e.metaKey && !e.shiftKey && !e.altKey;
document.querySelector('label[for="camera"]')?.addEventListener("click", (e) => { e.preventDefault(); if (plainClick(e)) $("camera").click(); });
// The big drop area opens the picker the same way.
document.querySelector('label.dropzone[for="file"]')?.addEventListener("click", (e) => { e.preventDefault(); if (plainClick(e)) $("file").click(); });

async function pasteFromClipboard() {
  hideMenu();
  if (analyzing) { setError({ code: "BUSY" }); return; }
  if (!navigator.clipboard?.read) { setError({ code: "NO_MENU_PASTE" }); return; }
  let items;
  try { items = await navigator.clipboard.read(); }
  catch { setError({ code: "CLIPBOARD" }); return; }
  let file = null, html = "";
  for (const item of items) {
    const kind = item.types.find((t) => t.startsWith("image/"));
    if (kind) { const blob = await item.getType(kind); file = new File([blob], "image", { type: kind }); break; }
    if (item.types.includes("text/html")) html = await (await item.getType("text/html")).text();
  }
  file = file || imageFromHtml(html);
  if (!file) {
    setError({ message: /<img[^>]+src=["']https?:/i.test(html) ? LINK_ONLY : "There's no picture on the clipboard. Copy an image first, then choose Paste again." });
    return;
  }
  analyzeFile(pastedName(file));
}

// A fingerprint of the file's bytes: the same page photographed once and uploaded twice is the same song.
async function fileHash(file) {
  try {
    const digest = await crypto.subtle.digest("SHA-256", await file.arrayBuffer());
    return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
  } catch { return null; }
}

// Big phone photos are shrunk before they go up (the hosted server accepts about 5 MB). If the browser can't draw the
// file (some HEIC), the original goes up and the server decides.
const SHRINK_ABOVE = 4.5 * 1024 * 1024;
async function shrink(file) {
  if (file.size <= SHRINK_ABOVE) return file;
  try {
    const bitmap = await createImageBitmap(file);
    const scale = Math.min(1, 2400 / Math.max(bitmap.width, bitmap.height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.round(bitmap.width * scale);
    canvas.height = Math.round(bitmap.height * scale);
    canvas.getContext("2d").drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.88));
    return blob && blob.size < file.size ? new File([blob], file.name.replace(/\.[^.]+$/, "") + ".jpg", { type: "image/jpeg" }) : file;
  } catch { return file; }
}

async function analyzeFile(file, keepNotice = false, anyway = false) {
  if (analyzing) return;
  if (!keepNotice) setError(null);
  const problem = validateFile(file);
  logAction("photo_chosen", { type: file.type, size: file.size, refused: problem });
  if (problem) { setError({ code: "INVALID_IMAGE" }); return; }

  analyzing = true;
  setBusy("Opening the song…");
  try {
    // Every song stays saved in this browser. Choosing one again doesn't upload it or use up one of today's songs.
    const hash = await fileHash(file);
    const known = hash ? (await listSessions()).find((s) => s.hash === hash) : null;
    if (known) {
      logAction("opened_saved_copy", { title: known.title });
      await openSession(known);
      setStatus("That page is already saved, so I opened it without uploading it again.");
      setTimeout(() => { if (!analyzing) setStatus(null); }, 6000);
      analyzing = false;
      return;
    }
    await readNewSong(file, hash, anyway);
  } finally {
    analyzing = false;
    setBusy(null);
  }
}

// What the person is told while a page is read. The server says every two seconds whether it will take over a minute ("longer") and whether
// some of the page has to be read again ("reread").
const TELL_LONGER_MS = 30000;
const TELL_REREAD_MS = 45000;
const waitNotice = (ms, state) => state.reread && ms >= TELL_REREAD_MS ? "reread" : state.longer && ms >= TELL_LONGER_MS ? "longer" : null;
const WAIT_TEXT = {
  longer: "This page will take longer than usual. I'm still reading it…",
  reread: "This page is hard to read, so parts of it are being read again.",
};
// "2 more minutes and 15 more seconds": what is left of the three minutes a reading may take.
function timeLeft(seconds) {
  const s = Math.max(0, Math.ceil(seconds)), some = (n, unit) => `${n} more ${unit}${n === 1 ? "" : "s"}`;
  return [Math.floor(s / 60) && some(Math.floor(s / 60), "minute"), (s % 60 || s === 0) && some(s % 60, "second")].filter(Boolean).join(" and ");
}
// The time now where the person is, such as "10:42 AM EST", from their own device.
const clockTime = () => new Date().toLocaleTimeString([], { hour: "numeric", minute: "2-digit", timeZoneName: "short" });
let readingAbort = null;

// The lines of JSON the server sends while it reads a photo: { progress } many times, then { result } or { error }.
async function readLines(res, onProgress) {
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let parts = [];
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return null; // it ended without an answer
    const pieces = decoder.decode(value, { stream: true }).split("\n");
    for (const piece of pieces.slice(0, -1)) {
      const line = JSON.parse(parts.join("") + piece);
      parts = [];
      if (!line.progress) return line;
      onProgress(line.progress);
    }
    parts.push(pieces[pieces.length - 1]);
  }
}

$("retake").addEventListener("click", () => {
  if (!readingAbort) return;
  readingAbort.abort();
  if (phone.matches) $("camera").click(); // on a phone the camera opens at once
});

async function readNewSong(file, hash, anyway = false) {
  show("empty", false);
  setStatus("Reading the music. This takes 10–60 seconds…");
  setBusy("Reading the music. This takes 10–60 seconds…");
  const form = new FormData();
  form.append("image", await shrink(file));
  form.append("stream", "true");
  if (anyway) form.append("anyway", "true");
  const abort = new AbortController();
  readingAbort = abort;
  const started = performance.now();
  let state = {}, told = null, stopped = false;
  const timer = setInterval(() => {
    const notice = waitNotice(performance.now() - started, state);
    if (!notice || notice === told) return;
    told = notice;
    logAction("wait_notice", { notice, seconds: Math.round((performance.now() - started) / 1000) });
    const text = notice === "reread" ? `${clockTime()}: ${WAIT_TEXT.reread} I'll try for up to ${timeLeft(state.left)}.` : WAIT_TEXT[notice];
    setStatus(text);
    setBusy(text);
    show("retake", notice === "reread");
  }, 250);
  try {
    const res = await fetch("/api/analyze", { method: "POST", body: form, signal: abort.signal });
    if (!res.ok) throw (await res.json().catch(() => null))?.error || { message: `Server error (${res.status}).` };
    const answer = await readLines(res, (progress) => { state = progress; });
    logAction("photo_read", { status: res.status, request_id: res.headers.get("x-request-id"), failed: answer?.error?.code || null });
    if (!answer) throw new Error("The connection closed before the reading was done.");
    if (answer.error) throw answer.error;
    const body = answer.result;
    clearInterval(timer);
    readingAbort = null; // it is read: too late to stop
    show("retake", false);
    const session = {
      id: crypto.randomUUID(),
      hash,
      created: Date.now(),
      title: body.analysis.titles[0] || file.name.replace(/\.[^.]+$/, ""),
      // Keep the server's upright JPEG preview, not the original (HEIC doesn't display everywhere).
      image: await (await fetch(`data:image/jpeg;base64,${body.preview_jpeg}`)).blob(),
      musicxml: body.musicxml,
      analysis: body.analysis,
      signature: body.signature,
      music_signature: body.music_signature,
      playback: body.playback,
      history: [],
    };
    await saveSession(session);
    await openSession(session);
  } catch (err) {
    stopped = abort.signal.aborted;
    if (stopped) { logAction("reading_stopped", { seconds: Math.round((performance.now() - started) / 1000) }); if (!current) show("empty", true); return; }
    if (err?.code === "RETAKE_PHOTO") err.retry = () => { logAction("read_anyway"); analyzeFile(file, false, true); };
    setError(err instanceof Error ? { code: "UNREACHABLE" } : err);
    if (!current) show("empty", true);
  } finally {
    clearInterval(timer);
    readingAbort = null;
    setStatus(stopped ? "Stopped. Add a better picture when you're ready." : null);
    if (stopped) setTimeout(() => { if (!analyzing) setStatus(null); }, 6000);
    setBusy(null);
  }
}

// ---------- Stock songs (public domain, no photo needed) ---------------------------------------------
async function openStock() {
  setError(null);
  show("stock-modal", true);
  const list = $("stock-list");
  if (!list.children.length) {
    list.textContent = "Loading…";
    try {
      const res = await fetch("/api/stock");
      const body = await res.json();
      list.textContent = "";
      for (const song of body.songs) {
        const item = document.createElement("li");
        const button = document.createElement("button");
        button.type = "button";
        button.className = "ghost";
        const title = document.createElement("b"); title.textContent = song.title;
        const by = document.createElement("small"); by.textContent = song.by;
        button.append(title, by);
        button.addEventListener("click", () => useStock(song.id));
        item.append(button);
        list.append(item);
      }
    } catch { list.textContent = "Couldn't load the list. Is the server running?"; }
  }
  $("stock-close").focus();
}
const closeStock = () => show("stock-modal", false);

// A stock song is saved in this browser like any other, so choosing it again opens the saved copy.
async function useStock(id) {
  closeStock();
  if (analyzing) return;
  analyzing = true;
  setBusy("Opening the song…");
  try {
    const hash = `stock:${id}`;
    const known = (await listSessions()).find((s) => s.hash === hash);
    if (known) { await openSession(known); return; }
    setStatus("Opening the song…");
    const res = await fetch(`/api/stock/${encodeURIComponent(id)}`);
    const body = await res.json().catch(() => null);
    if (!res.ok) throw body?.error || { message: `Server error (${res.status}).` };
    const picture = body.preview_jpeg ? `data:image/jpeg;base64,${body.preview_jpeg}` : "data:image/gif;base64,R0lGODlhAQABAAAAACH5BAEKAAEALAAAAAABAAEAAAICTAEAOw==";
    const session = {
      id: crypto.randomUUID(), hash, created: Date.now(),
      title: body.analysis.titles[0] || id,
      image: await (await fetch(picture)).blob(),
      musicxml: body.musicxml, analysis: body.analysis, signature: body.signature, playback: body.playback, history: [],
    };
    await saveSession(session);
    await openSession(session);
  } catch (err) {
    setError(err instanceof Error ? { code: "UNREACHABLE" } : err);
  } finally {
    analyzing = false;
    setStatus(null);
    setBusy(null);
  }
}

$("stock-open").addEventListener("click", openStock);
$("stock-open-hero").addEventListener("click", openStock);
$("stock-close").addEventListener("click", closeStock);
$("stock-modal").addEventListener("pointerdown", (e) => { if (e.target === $("stock-modal")) closeStock(); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("stock-modal").classList.contains("hidden")) closeStock(); });

// ---------- Rendering --------------------------------------------------------------------
async function openSession(session) {
  recheckAbort?.abort(); // a double check belongs to the song on screen
  current = session;
  logAction("song_opened", { title: session.title, measures: session.analysis.measures, chords: session.analysis.chords.length, has_playback: !!session.playback,
    chord_events: (session.playback?.events || []).filter((e) => e[3] === 1).length, turns: session.history.length });
  setError(null);
  show("empty", false);
  show("result", true);

  if (photoUrl) URL.revokeObjectURL(photoUrl);
  photoUrl = URL.createObjectURL(session.image);
  $("photo").src = photoUrl;
  $("switch-photo").src = photoUrl;
  document.body.classList.add("has-piece");
  show("view-switch", true);
  setView("music");

  renderFacts(session.analysis);
  renderMessages();
  updateSwitch();
  enableChat(true);
  setupNowPlaying(session);
  await refreshSessionMenu();
  await renderScore(session.musicxml);
}

// Songs saved before flats were written "b" have them as "E- major"; show those the way a musician writes them.
const flats = (s) => s && s.replace(/\b([A-G])(-+)(?=\s|\d)/g, (_, step, signs) => step + "b".repeat(signs.length));

function renderFacts(a) {
  a = { ...a, key_signature: flats(a.key_signature), estimated_key: flats(a.estimated_key), pitch_range: flats(a.pitch_range) };
  const rows = [
    ["Title", a.titles.length ? a.titles.join(", ") : "—"],
    ["Key signature", a.key_signature || "—"],
    ["Estimated key", a.estimated_key ? (a.key_confidence == null ? `${a.estimated_key} (from the key signature)` : `${a.estimated_key} (confidence ${a.key_confidence})`) : "—"],
    ["Time", a.time_signatures.join(", ") || "—"],
    ["Measures", `${a.measures} · ${a.notes} notes · range ${a.pitch_range || "—"}`],
  ];
  const dl = $("facts");
  dl.replaceChildren();
  for (const [k, v] of rows) {
    const dt = document.createElement("dt"); dt.textContent = k;
    const dd = document.createElement("dd"); dd.textContent = v;
    dl.append(dt, dd);
  }
  const dt = document.createElement("dt"); dt.textContent = "Reading quality";
  const dd = document.createElement("dd");
  const badge = document.createElement("span");
  badge.className = `badge ${a.quality}`;
  badge.textContent = a.quality;
  dd.append(badge, ` ${a.wrong_length_measures} of ${a.measures} measures don't fit the meter`);
  dl.append(dt, dd);

  const ul = $("warnings");
  ul.replaceChildren(...a.warnings.map((w) => { const li = document.createElement("li"); li.textContent = w; return li; }));
  // Two or more warnings take one line, with a Details / Hide switch for the list; a single warning shows as it is.
  const many = a.warnings.length > 1;
  $("warnings-bar").hidden = !many;
  $("warnings-count").textContent = `${a.warnings.length} notes about this reading`;
  setWarningsOpen(!many);
}

function setWarningsOpen(open) {
  $("warnings").hidden = !open;
  $("warnings-toggle").textContent = open ? "Hide" : "Details";
  $("warnings-toggle").setAttribute("aria-expanded", String(open));
}
$("warnings-toggle").addEventListener("click", () => setWarningsOpen($("warnings").hidden));

async function renderScore(xml) {
  const el = $("score");
  el.replaceChildren();
  if (!window.opensheetmusicdisplay) {
    logAction("score_viewer_missing");
    el.textContent = "The score viewer couldn't load (it comes from a CDN).";
    return;
  }
  try {
    osmd = new opensheetmusicdisplay.OpenSheetMusicDisplay(el, { autoResize: true, drawTitle: false, drawingParameters: "compacttight" });
    await osmd.load(xml);
    osmd.render();
    logAction("score_drawn", { measures: osmd.Sheet?.SourceMeasures?.length ?? null, staves: osmd.Sheet?.Staves?.length ?? null });
  } catch (e) {
    logAction("score_failed", { error: String(e?.message || e).slice(0, 300) });
    el.textContent = "The reading couldn't be drawn as a score, but the analysis and chat still work.";
  }
}

// ---------- The photographed page, large ---------------------------------------------------
function zoomPhoto(on, at = null) {
  const view = $("photo-view");
  view.classList.toggle("zoomed", on);
  $("photo-zoom").textContent = on ? "Zoom out" : "Zoom in";
  if (on) { // keep the spot that was clicked in view
    view.scrollLeft = (at ? at.x : 0.5) * view.scrollWidth - view.clientWidth / 2;
    view.scrollTop = (at ? at.y : 0) * view.scrollHeight - (at ? view.clientHeight / 2 : 0);
  }
}
function openPhoto() {
  if (!current || !photoUrl) return;
  $("photo-title").textContent = current.title;
  $("photo-large").src = photoUrl;
  show("photo-modal", true);
  zoomPhoto(false);
  $("photo-close").focus();
}
function closePhoto() { show("photo-modal", false); $("photo-open").focus(); }
$("photo-open").addEventListener("click", openPhoto);
$("photo-close").addEventListener("click", closePhoto);
$("photo-zoom").addEventListener("click", () => zoomPhoto(!$("photo-view").classList.contains("zoomed")));
$("photo-large").addEventListener("click", (e) => {
  const img = e.currentTarget, box = img.getBoundingClientRect();
  const scale = Math.min(box.width / img.naturalWidth, box.height / img.naturalHeight); // the page as drawn, without the bars beside it
  const w = img.naturalWidth * scale, h = img.naturalHeight * scale;
  const part = (v) => Math.min(1, Math.max(0, v));
  zoomPhoto(!$("photo-view").classList.contains("zoomed"), {
    x: part((e.clientX - box.left - (box.width - w) / 2) / w), y: part((e.clientY - box.top - (box.height - h) / 2) / h),
  });
});
$("photo-modal").addEventListener("pointerdown", (e) => { if (e.target === $("photo-modal")) closePhoto(); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("photo-modal").classList.contains("hidden")) closePhoto(); });

// ---------- Playback ---------------------------------------------------------------------
const player = new Player();
const np = $("now-playing");

const track = $("track");
let scrubbing = false;   // the person is holding the track bar
let startFraction = 0;   // where the next ▶ begins, set by moving the track bar while stopped
player.onProgress = (n, fraction) => {
  $("np-bar").textContent = `bar ${n}`;
  if (!scrubbing && fraction != null) track.value = Math.round(fraction * 1000);
};
player.onEnd = () => { np.classList.remove("playing"); $("np-bar").textContent = ""; track.value = 0; startFraction = 0; };

// The bars the track bar spans: the ones in the from/to boxes (what ▶ plays).
function trackSpan() {
  const ms = current?.playback?.measures || [];
  const first = parseInt($("from").value, 10), last = parseInt($("to").value, 10);
  const span = ms.filter((m) => m.n >= Math.min(first, last) && m.n <= Math.max(first, last));
  return span.length ? span : ms;
}
function barAtFraction(f) {
  const span = trackSpan();
  if (!span.length) return null;
  const from = Math.min(...span.map((m) => m.start)), to = Math.max(...span.map((m) => m.start + m.dur));
  const q = from + f * (to - from);
  return (span.find((m) => q >= m.start && q < m.start + m.dur) || span[span.length - 1]).n;
}
track.addEventListener("input", () => {
  scrubbing = true;
  const bar = barAtFraction(track.value / 1000);
  if (bar != null) $("np-bar").textContent = `bar ${bar}`;
});
track.addEventListener("change", () => {
  scrubbing = false;
  const f = track.value / 1000;
  if (player.playing) player.seek(f); else startFraction = f; // stopped: the next ▶ starts from here
});

function measureBounds() {
  const ms = current?.playback?.measures || [];
  return ms.length ? { lo: ms[0].n, hi: ms[ms.length - 1].n } : null;
}

function setupNowPlaying(session) {
  player.stop();
  show("now-playing", true);
  $("np-title").textContent = session.title;
  const b = measureBounds();
  const hasAudio = !!b;
  for (const id of ["play-all", "from", "to", "track"]) $(id).disabled = !hasAudio;
  // With no chord symbols read there is nothing for the chords box to play, so it says so instead of doing nothing.
  const hasChords = hasAudio && session.playback.events.some((e) => e[3] === 1);
  $("with-chords").disabled = !hasChords;
  $("with-chords-label").textContent = hasChords ? "chords" : "no chords read";
  track.value = 0; startFraction = 0;
  if (!hasAudio) {
    $("np-range").textContent = "re-analyze this photo to enable playback";
    return;
  }
  $("from").min = $("to").min = b.lo;
  $("from").max = $("to").max = b.hi;
  $("from").value = b.lo;
  $("to").value = b.hi;
  $("tempo").value = $("tempo-out").value = session.playback.tempo_bpm;
  $("np-range").textContent = `bars ${b.lo}–${b.hi}`;
}

// Play [first, last] inclusive; last null = to the end. Returns an error message or null.
function playRange(first, last, fromTrack = false) {
  const b = measureBounds();
  if (!b) return "Playback isn't available for this piece. Re-analyze the photo to enable it.";
  if (last == null) last = b.hi;
  if (first > last) [first, last] = [last, first];
  if (first < b.lo || last > b.hi) return `This reading has bars ${b.lo}–${b.hi}.`;
  if (soggy) closeSoggy();
  const ok = player.play(current.playback, first, last, {
    bpm: +$("tempo").value,
    chords: $("with-chords").checked,
    swing: $("swing").checked ? +$("swing-amount").value / 100 : 0.5,
    startFraction: fromTrack ? startFraction : 0, // a chat command starts at the top of its bars; ▶ starts where the track bar was left
  });
  startFraction = 0;
  if (!ok) return "Nothing to play in that range.";
  np.classList.add("playing");
  $("np-range").textContent = first === last ? `bar ${first}` : `bars ${first}–${last}`;
  $("from").value = first;
  $("to").value = last;
  return null;
}

// The one ▶ button plays the bars in the from/to boxes (the whole piece by default). The boxes
// reset to the whole piece only when a piece is opened; chat commands and typed ranges update them.
function playSelected() {
  const b = measureBounds();
  if (!b) return;
  let first = parseInt($("from").value, 10);
  let last = parseInt($("to").value, 10);
  if (Number.isNaN(first)) first = b.lo;
  if (Number.isNaN(last)) last = b.hi;
  logAction("play_button");
  const msg = playRange(Math.max(b.lo, Math.min(first, b.hi)), Math.max(b.lo, Math.min(last, b.hi)), true);
  if (msg) addMessage("cue", msg, "cue");
}
$("play-all").addEventListener("click", playSelected);
for (const id of ["from", "to"]) {
  $(id).addEventListener("change", () => { if (!player.playing) { startFraction = 0; track.value = 0; } });
  $(id).addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); playSelected(); } });
}
$("stop").addEventListener("click", () => player.stop());
// Tempo, chords and swing can be changed while a song plays: the player picks the change up from the place it has reached.
const liveOptions = () => ({
  bpm: +$("tempo").value,
  chords: $("with-chords").checked,
  swing: $("swing").checked ? +$("swing-amount").value / 100 : 0.5,
});
let liveTimer = 0;
const applyLive = (wait = 60) => { clearTimeout(liveTimer); liveTimer = setTimeout(() => player.setOptions(liveOptions()), wait); }; // a drag sends many events: use the last
$("tempo").addEventListener("input", (e) => { $("tempo-out").value = e.target.value; applyLive(); });
$("with-chords").addEventListener("change", () => applyLive(0));
$("swing").addEventListener("change", (e) => { $("swing-amount-field").hidden = !e.target.checked; applyLive(0); });
$("swing-amount").addEventListener("input", () => applyLive());

function cueText(first, last) {
  return first === last ? `▶ playing bar ${first}` : `▶ playing bars ${first}–${last}`;
}

// ---------- Chat -----------------------------------------------------------------------
let chatAbort = null; // aborts the reply that is streaming in
$("stop-chat").addEventListener("click", () => chatAbort?.abort());

function enableChat(on) {
  $("chat-input").disabled = !on;
  $("send").disabled = !on;
}

// Minimal, safe markdown: escape everything, then allow **bold**, *italic*, `code`, lists.
function renderMarkdown(text) {
  const esc = text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  const inline = (s) => s
    .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
    .replace(/(^|[^*])\*([^*\n]+)\*/g, "$1<em>$2</em>")
    .replace(/`([^`]+)`/g, "<code>$1</code>");
  return esc.split(/\n{2,}/).map((block) => {
    const lines = block.split("\n");
    if (lines.every((l) => /^\s*([-*]|\d+\.)\s+/.test(l))) {
      return "<ul>" + lines.map((l) => `<li>${inline(l.replace(/^\s*([-*]|\d+\.)\s+/, ""))}</li>`).join("") + "</ul>";
    }
    return `<p>${inline(block).replace(/\n/g, "<br>")}</p>`;
  }).join("");
}

function addMessage(role, text, extraClass) {
  const div = document.createElement("div");
  div.className = `msg ${role}${extraClass ? " " + extraClass : ""}`;
  if (role === "assistant") div.innerHTML = renderMarkdown(dropOctaves(text));
  else div.textContent = text;
  $("messages").append(div);
  div.scrollIntoView({ block: "end" });
  return div;
}

// "Read more in Open Music Theory: Modal mixture ↗" under a reply that used the theory library.
const OMT_URL = /^https:\/\/human\.libretexts\.org\/Bookshelves\/Music\/Music_Theory\/Open_Music_Theory_2e_/;
function addSources(bubble, sources) {
  const links = (sources || []).filter((s) => s && typeof s.title === "string" && OMT_URL.test(s.url));
  if (!links.length) return;
  const line = document.createElement("div");
  line.className = "sources";
  line.append("Read more in Open Music Theory: ");
  links.forEach((s, i) => {
    if (i) line.append(" · ");
    const a = document.createElement("a");
    a.href = s.url; a.target = "_blank"; a.rel = "noopener noreferrer"; a.textContent = `${s.title} ↗`;
    line.append(a);
  });
  bubble.append(line);
}

function renderMessages() {
  $("messages").replaceChildren();
  if (!current.history.length) {
    addMessage("assistant", "I've read your page. Ask me anything about it: the key, the chord progression, a tricky passage, or how to practice it.");
  }
  for (const t of current.history) {
    const div = addMessage(t.role, t.content);
    if (t.sources) addSources(div, t.sources);
    addSoggyOffer(div, t.soggy);
  }
  const offered = current.history.at(-1)?.soggy;
  if (offered) loadSoggy(offered);
  const last = current.history.at(-1);
  if (last?.recheck) addRecheckBox($("messages").lastElementChild, last.recheck); // still unanswered
}

// ---------- Double check -----------------------------------------------------------------
// The person says the reading is wrong; the server's reply asks whether to check the page again and sends the boxes to tick.
const canRecheck = (session) => !!session?.image && !session.hash?.startsWith("stock:"); // stock songs have no photo that was read
let recheckAbort = null;

function addRecheckBox(bubble, offer) {
  const session = current;
  const box = document.createElement("form");
  box.className = "recheck";
  const set = document.createElement("fieldset");
  const legend = document.createElement("legend");
  legend.textContent = "What should I double check?";
  const list = document.createElement("div");
  list.className = "recheck-options";
  for (const { id, label } of offer.options) {
    const row = document.createElement("label");
    const tick = Object.assign(document.createElement("input"), { type: "checkbox", name: "check", value: id, checked: offer.ticked.includes(id) });
    row.append(tick, ` ${label}`);
    list.append(row);
  }
  set.append(legend, list);
  const foot = document.createElement("div");
  foot.className = "recheck-foot";
  const start = Object.assign(document.createElement("button"), { type: "submit", textContent: "Double check" });
  const no = Object.assign(document.createElement("button"), { type: "button", className: "ghost", textContent: "No thanks" });
  const note = document.createElement("span");
  note.setAttribute("role", "status");
  foot.append(start, no, note);
  box.append(set, foot);
  const ticked = () => [...box.querySelectorAll("input:checked")].map((i) => i.value);
  const update = () => { start.disabled = !ticked().length; };
  box.addEventListener("change", update);
  update();
  no.addEventListener("click", async () => {
    if (recheckAbort) { recheckAbort.abort(); return; } // the button says Stop while a check runs
    logAction("double_check_declined");
    box.remove();
    delete session.history.at(-1).recheck;
    await saveSession(session);
    $("chat-input").focus();
  });
  box.addEventListener("submit", (e) => {
    e.preventDefault();
    if (!recheckAbort && ticked().length) runRecheck(session, box, ticked(), offer);
  });
  bubble.append(box);
  bubble.scrollIntoView({ block: "end" });
}

async function runRecheck(session, box, checks, offer) {
  const [start, no] = box.querySelectorAll("button");
  const note = box.querySelector("[role=status]");
  const abort = new AbortController();
  recheckAbort = abort;
  logAction("double_check_started", { checks: checks.join(",") });
  box.querySelector("fieldset").disabled = true;
  start.disabled = true;
  no.textContent = "Stop";
  enableChat(false);
  const started = performance.now();
  const tell = () => { note.textContent = `Checking the page… ${Math.round((performance.now() - started) / 1000)} s`; };
  tell();
  const timer = setInterval(tell, 1000);
  let failed = null;
  try {
    const { analysis, signature, musicxml, music_signature = "" } = session;
    const form = new FormData();
    form.append("image", session.image, "page.jpg");
    form.append("song", new Blob([JSON.stringify({ analysis, signature, musicxml, music_signature })], { type: "application/json" }), "song.json");
    form.append("checks", checks.join(","));
    if (offer.clef) form.append("clef", offer.clef);
    const res = await fetch("/api/recheck", { method: "POST", body: form, signal: abort.signal });
    if (!res.ok) throw (await res.json().catch(() => null))?.error || { message: `Server error (${res.status}).` };
    const answer = await readLines(res, () => {});
    if (!answer) throw new Error("The connection closed before the check was done.");
    if (answer.error) throw answer.error;
    const body = answer.result;
    delete session.history.at(-1).recheck;
    // The reading before the check stays in the conversation, so the tutor knows that what it said earlier may no longer hold.
    const labels = offer.options.filter((o) => checks.includes(o.id)).map((o) => o.label.toLowerCase());
    session.history.push({ role: "user", content: `Double check: ${labels.join(", ")}` }, { role: "assistant", content: body.text });
    Object.assign(session, { analysis: body.analysis, signature: body.signature, musicxml: body.musicxml, music_signature: body.music_signature, playback: body.playback });
    logAction("double_check_done", { seconds: Math.round((performance.now() - started) / 1000), changed: body.changes.filter((c) => c.changed).length });
    await saveSession(session);
    if (current?.id === session.id) { // the person may have opened another song meanwhile
      current = session;
      player.stop();
      renderFacts(session.analysis);
      renderMessages();
      setupNowPlaying(session);
      await renderScore(session.musicxml);
      if (document.body.dataset.view === "music" && phone.matches) $("view-switch").classList.add("unread");
      updateSwitch();
    }
  } catch (err) {
    failed = err?.name === "AbortError" ? "Stopped. Nothing was changed." : `${errorType(err instanceof Error ? { code: "UNREACHABLE" } : err)}. Nothing was changed.`;
    logAction("double_check_failed", { code: err?.code || err?.name || null });
  } finally {
    clearInterval(timer);
    recheckAbort = null;
    if (failed) {
      note.textContent = failed;
      box.querySelector("fieldset").disabled = false;
      start.disabled = false;
      no.textContent = "No thanks";
    }
    if (current?.id === session.id) enableChat(true);
  }
}

$("chat-input").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); $("chat-form").requestSubmit(); }
});

$("chat-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const message = $("chat-input").value.trim();
  if (!message || !current) return;
  $("chat-input").value = "";

  const offered = current.history.at(-1)?.soggy;
  logAction("chat_sent", { chars: message.length, offer_waiting: !!offered });
  if (offered && YES.test(message)) { // no trip to the server: the sound has to start from this key press
    openSoggy(offered);
    addMessage("user", message);
    const reply = `Opening Soggy Notes: ${offered.label}.`;
    addSoggyOffer(addMessage("assistant", reply), offered);
    current.history.push({ role: "user", content: message }, { role: "assistant", content: reply, soggy: offered });
    await saveSession(current);
    return;
  }
  const box = $("messages").querySelector(".recheck");
  if (box && YES.test(message)) { // yes to the double check: the boxes already say what
    $("chat-input").value = "";
    if (box.querySelector("input:checked")) box.requestSubmit();
    else box.querySelector("input").focus();
    return;
  }
  const command = parsePlayCommand(message);
  if (command) {
    logAction("typed_play_command", command === "all" ? { all: true } : command);
    addMessage("user", message);
    const b = measureBounds();
    const range = command === "all" ? (b ? { first: b.lo, last: b.hi } : { first: 1, last: 1 }) : command;
    const problem = playRange(range.first, range.last);
    addMessage("cue", problem || cueText(range.first, range.last ?? b?.hi), "cue");
    return;
  }
  enableChat(false);
  $("messages").querySelector(".recheck")?.remove(); // they went on instead of answering the offer of a double check
  addMessage("user", message);
  const bubble = addMessage("assistant", "…");
  const abort = new AbortController();
  chatAbort = abort;
  show("send", false);
  show("stop-chat", true);
  let reply = "";
  let stopped = false;
  let failed = null;
  let guarded = false;
  let sources = [];
  let offer = null; // Soggy Notes, if the reply ends by asking to open it
  let recheck = null; // the boxes of a double check, if the reply asks for one

  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      signal: abort.signal,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        analysis: current.analysis,
        signature: current.signature,
        history: current.history.slice(-40).map(({ role, content }) => ({ role, content })), // last 20 exchanges
        message,
        can_recheck: canRecheck(current),
      }),
    });
    if (!res.ok) {
      const body = await res.json().catch(() => null);
      throw body?.error || { message: `Server error (${res.status}).` };
    }
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let cut;
      while ((cut = buffer.indexOf("\n\n")) >= 0) {
        const line = buffer.slice(0, cut);
        buffer = buffer.slice(cut + 2);
        if (!line.startsWith("data: ")) continue;
        const event = JSON.parse(line.slice(6));
        if (event.type === "text") { reply += event.text; bubble.innerHTML = renderMarkdown(dropOctaves(reply)); }
        else if (event.type === "sources") sources = event.sources || [];
        else if (event.type === "soggy") { offer = { url: event.url, origin: event.origin, config: event.config, label: event.label }; loadSoggy(offer); }
        else if (event.type === "recheck") recheck = { options: event.options, ticked: event.ticked, clef: event.clef };
        else if (event.type === "error") failed = event;
        else if (event.type === "play") {
          const problem = playRange(event.first, event.last);
          logAction("chat_plays", { first: event.first, last: event.last, problem });
          const cue = addMessage("cue", problem || cueText(event.first, event.last), "cue");
          $("messages").insertBefore(cue, bubble); // cue above the reply that is still streaming
        }
        else if (event.type === "done") guarded = !!event.guarded;
      }
    }
  } catch (err) {
    if (err?.name === "AbortError") stopped = true; // the person pressed Stop
    else failed = err instanceof Error ? { code: "UNREACHABLE" } : err;
  }
  chatAbort = null;
  logAction("chat_done", { chars: reply.length, stopped, failed: failed?.code || null, guarded, sources: sources.length, offer: offer?.label || null });
  show("stop-chat", false);
  show("send", true);

  if (stopped) {
    if (!reply) { bubble.remove(); }
    else {
      bubble.classList.add("stopped");
      bubble.append(Object.assign(document.createElement("div"), { className: "stopped-note", textContent: "Stopped." }));
      current.history.push({ role: "user", content: message }, { role: "assistant", content: dropOctaves(reply) });
      await saveSession(current);
    }
  } else if (failed) {
    if (!reply) bubble.remove();
    const id = failed.request_id ? ` (reference: ${failed.request_id})` : "";
    addMessage("error", `${errorType(failed)}${id}`, "error");
  } else if (guarded) {
    bubble.classList.add("guarded"); // off-topic redirect: not added to the conversation
  } else {
    addSources(bubble, sources);
    addSoggyOffer(bubble, offer);
    if (current.history.at(-1)?.recheck) delete current.history.at(-1).recheck;
    current.history.push({ role: "user", content: message }, { role: "assistant", content: dropOctaves(reply), ...(sources.length ? { sources } : {}), ...(offer ? { soggy: offer } : {}), ...(recheck ? { recheck } : {}) });
    if (recheck) addRecheckBox(bubble, recheck);
    await saveSession(current);
  }
  enableChat(true);
  if (document.body.dataset.view === "music" && phone.matches) $("view-switch").classList.add("unread"); // answered while you were looking at the music
  updateSwitch();
  if (!phone.matches) $("chat-input").focus();
});

// Reopen the most recent piece, if any.
(async () => {
  const sessions = (await listSessions()).sort((a, b) => b.created - a.created);
  if (sessions.length) await openSession(sessions[0]);
  else await refreshSessionMenu();
})();
