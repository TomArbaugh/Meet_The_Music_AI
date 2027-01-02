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
  MODEL_UNAVAILABLE: "Model unavailable", INTERNAL: "Something went wrong", FRESH_START: "Please send it again", SLOW_SERVER: "Please send it again", UNREACHABLE: "Couldn't reach the server", BUSY: "Still reading the last photo", ONE_PHOTO: "One photo at a time", NO_MENU_PASTE: "Can't paste from a menu", CLIPBOARD: "Clipboard not allowed",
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

// The button under an error that sends the same photo to other servers. `photo`: { file, hash, tried, session }, or null for no button.
let retry = null;
function offerRetry(photo) { retry = photo; show("try-again", !!photo); }

function setError(err) {
  offerRetry(null);
  if (!err) { show("error", false); return; }
  logAction("error_shown", { code: err.code || null, request_id: err.request_id || null });
  const id = err.request_id ? ` (reference: ${err.request_id})` : "";
  if (err.code === "CANNOT_READ") $("error").textContent = err.message; // the whole message
  else $("error").textContent = ["RETAKE_PHOTO", "OMR_TIMEOUT"].includes(err.code) ? `${errorType(err)}. ${err.message}` : `${errorType(err)}${id}`;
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
    menu.append(new Option(`${s.title} · ${when}${s.not_opened ? " · turned down" : ""}`, s.id, false, current && s.id === current.id));
  }
}

$("sessions").addEventListener("change", async (e) => {
  if (!e.target.value) return;
  setBusy("Opening the song…");
  try { await openSession(await loadSession(e.target.value)); } finally { setBusy(null); }
});

$("delete-session").addEventListener("click", async () => {
  if (!current || !confirm(`Delete "${current.title}" from this browser?`)) return;
  chatAbort?.abort();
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
let soggy = null; // { origin, steps, at, started } of the request on screen: steps play one after the other, `at` is the one playing
let soggyPage = { origin: "", loaded: false, ready: false, canStop: false }; // what the frame holds; it loads out of sight as soon as Soggy Notes is offered
const soggyOpener = () => $("soggy-modal");

// Replies name notes by letter only: "C4, E4" becomes "C, E". A 6, 7 or 9 stays, because Eb7 and Ab6 are chords.
const dropOctaves = (text) => text.replace(/\b([A-G][#b♯♭]?)[1-5]\b/g, "$1");

const soggyOrigin = (event) => { try { return new URL(event.url).origin === event.origin ? event.origin : null; } catch { return null; } };

// Load the page before it is asked for, so it can play at once. Safari and DuckDuckGo may still block the sound: to them a click on this page
// doesn't count inside the frame. Soggy Notes then shows "Tap to hear it", and is allowed to play from that tap until it is loaded again.
function loadSoggy(event, again = false) {
  const origin = soggyOrigin(event);
  if (!origin || (!again && soggyPage.origin === origin)) return;
  soggyPage = { origin, loaded: false, ready: false, canStop: false };
  $("soggy-frame").src = event.url; // sets the key and pattern; it plays nothing until it is told to
}
$("soggy-frame").addEventListener("load", () => { soggyPage.loaded = true; logAction("soggy_loaded", { origin: soggyPage.origin }); });

// Only ever called from a click or a typed yes.
function openSoggy(event) {
  const origin = soggyOrigin(event);
  if (!origin) return;
  player.stop(); // never play the song over the pop-up
  loadSoggy(event, soggyPage.loaded && !soggyPage.ready); // loaded but silent: it wasn't reachable then, so try again
  const steps = Array.isArray(event.steps) && event.steps.length ? event.steps : [{ config: event.config, label: event.label }];
  soggy = { origin, steps, at: 0, started: soggyPage.ready };
  titleSoggy();
  logAction("soggy_opened", { label: event.label, ready: soggyPage.ready });
  show("soggy-modal", true);
  if (soggyPage.ready) playSoggy();
  $("soggy-close").focus();
}

function closeSoggy() {
  show("soggy-modal", false);
  logAction("soggy_closed");
  clearTimeout(soggyNext);
  if (soggy && soggyPage.canStop) $("soggy-frame").contentWindow?.postMessage({ type: "ear-trainer:stop" }, soggy.origin);
  else if (soggy) loadSoggy({ url: `${soggy.origin}/`, origin: soggy.origin }, true); // an older Soggy Notes: loading it afresh stops the sound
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
const SOGGY_GAP_MS = 500; // the silence between two things that play in a row
let soggyNext = 0;
function titleSoggy() {
  const { steps, at } = soggy;
  $("soggy-title").textContent = `Soggy Notes · ${steps[at].label}${steps.length > 1 ? ` (${at + 1} of ${steps.length})` : ""}`;
}
function playSoggy(at = 0) {
  if (!soggy) return;
  clearTimeout(soggyNext);
  player.stop();
  soggy.at = at;
  titleSoggy();
  const { config } = soggy.steps[at];
  logAction("soggy_play", { step: at + 1, of: soggy.steps.length, pattern: config.pattern, key: config.key || null, playback: config.playback || null });
  $("soggy-frame").contentWindow?.postMessage({ type: "ear-trainer:configure", ...config, play: true }, soggy.origin);
}
$("soggy-replay").addEventListener("click", () => playSoggy());

// Soggy Notes says "ready" when it has loaded. If they already said yes, start the sound then, once. (Starting on load, from the
// address, let two starts overlap in development: the second stopped the first note, so only the upper note was heard.)
window.addEventListener("message", (e) => {
  if (e.origin !== soggyPage.origin || e.source !== $("soggy-frame").contentWindow) return;
  if (e.data?.type === "ear-trainer:done" && soggy && soggy.at + 1 < soggy.steps.length) { // that one has played: on to the next
    clearTimeout(soggyNext);
    soggyNext = setTimeout(() => playSoggy(soggy ? soggy.at + 1 : 0), SOGGY_GAP_MS);
  }
  if (e.data?.type !== "ear-trainer:ready") return;
  soggyPage.ready = true;
  soggyPage.canStop = e.data.canStop === true;
  logAction("soggy_ready", { waiting: !!soggy });
  if (!soggy || soggy.started) return;
  soggy.started = true;
  playSoggy();
});

// ---------- Phone layout: one pane at a time ------------------------------------------------------
// Below 760px wide the sheet music and the chat each fill the screen. A small picture of the hidden one floats
// above the playback bar; tapping it swaps them. The chat takes the whole screen: the playback bar waits behind a tab on its bottom edge.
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
  setPlayerOut(false);
  updateSwitch();
  if (view === "chat") $("messages").scrollTop = $("messages").scrollHeight;
  else $("music").scrollTop = 0;
}
$("view-switch").addEventListener("click", () => setView(document.body.dataset.view === "chat" ? "music" : "chat"));
$("chat-to-music").addEventListener("click", () => setView("music"));
document.body.dataset.view = "music";

// On a phone the player shows the song, the bar and ▶ ■, and the rest (bars, tempo, chords, swing and feel) waits behind its Options button.
// A computer has room for all of it.
$("np-more").addEventListener("click", () => {
  const open = nowPlaying.classList.toggle("more");
  $("np-more").setAttribute("aria-expanded", String(open));
  logAction("player_options", { open });
});

// The player, over the bottom of the chat on a phone. There isn't room for it and the keyboard, so each puts the other away.
function setPlayerOut(out) {
  document.body.classList.toggle("player-out", out);
  $("player-tab").setAttribute("aria-expanded", String(out));
  $("player-tab").querySelector("span").textContent = out ? "▾" : "▴";
  syncBarHeight();
}
$("player-tab").addEventListener("click", () => {
  const out = !document.body.classList.contains("player-out");
  if (out) $("chat-input").blur();
  setPlayerOut(out);
});
$("chat-input").addEventListener("focus", () => setPlayerOut(false));

// A phone's keyboard lies over the page without making it shorter, and the page may slide up under it. This is the part that can still be seen.
const seen = window.visualViewport;
function fitChat() {
  if (!seen || seen.scale > 1.01) return; // zoomed in with two fingers: that is not the keyboard
  const root = document.documentElement.style, box = $("messages");
  const atEnd = box.scrollHeight - box.scrollTop - box.clientHeight < 60;
  root.setProperty("--vv-h", `${seen.height}px`);
  root.setProperty("--vv-top", `${seen.offsetTop}px`);
  document.body.classList.toggle("keyboard-up", window.innerHeight - seen.height > 120);
  if (atEnd) box.scrollTop = box.scrollHeight; // the last message stays in sight
}
if (seen) { seen.addEventListener("resize", fitChat); seen.addEventListener("scroll", fitChat); fitChat(); }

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
    return await sha256(await file.arrayBuffer());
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

// The visitor's own Phoenix. Only chats and corrections are sent with its key, from the first message, and with the chat they belong to.
const CHATS = new Set(["/api/chat", "/api/edit"]);
const OWN_KEY = "own-phoenix";
const ownPhoenix = { url: "", key: "" };

// Every message to the server goes out with the SHA-256 of its body: CloudFront signs requests to the function with it, and Lambda refuses one without.
async function post(url, body, signal, extra = {}) {
  const packed = new Response(body); // a form becomes the bytes that are sent, with the boundary in its type
  const bytes = await packed.arrayBuffer();
  const type = body instanceof FormData ? packed.headers.get("Content-Type") : "application/json";
  return fetch(url, { method: "POST", signal, body: bytes, headers: { "Content-Type": type, "x-amz-content-sha256": await sha256(bytes), ...(ownPhoenix.key && CHATS.has(url) ? { "x-phoenix-copy": ownPhoenix.key, "x-phoenix-chat": current?.id || "" } : {}), ...extra } });
}

// A picture the server sent as base64 text. Not fetch("data:…"): the live site's security policy (connect-src) blocks that.
const pictureFrom = (base64, type = "image/jpeg") => new Blob([Uint8Array.from(atob(base64), (c) => c.charCodeAt(0))], { type });

async function sha256(bytes) {
  return [...new Uint8Array(await crypto.subtle.digest("SHA-256", bytes))].map((b) => b.toString(16).padStart(2, "0")).join("");
}

async function analyzeFile(file, keepNotice = false) {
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
    await readNewSong(file, hash);
  } finally {
    analyzing = false;
    setBusy(null);
  }
}

// What the person is told while a page is read. The server says every two seconds whether it will take over a minute ("longer") and whether
// some of the page has to be read again ("reread").
const TELL_LONGER_MS = 30000;
const TELL_REREAD_MS = 45000;
const GIVE_UP_MS = 180000; // from here on the button says "Give up?": the picture may be fine, and it has been a long wait
const waitNotice = (ms, state) => state.reread && ms >= TELL_REREAD_MS ? "reread" : state.longer && ms >= TELL_LONGER_MS ? "longer" : null;
const WAIT_TEXT = {
  longer: "This page will take longer than usual. I'm still reading it…",
  reread: "This page is hard to read, so parts of it are being read again.",
};
// When a reading stops trying, where the person is, such as "10:45 AM EST". Rounded up to the minute, so it never stops before the time it gave.
const stopTime = (seconds) => new Date(Math.ceil((Date.now() + seconds * 1000) / 60000) * 60000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit", timeZoneName: "short" });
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

const BETTER = "Take a better picture", GIVE_UP = "Give up?";
$("retake").addEventListener("click", () => {
  if (!readingAbort) return;
  const better = $("retake").textContent !== GIVE_UP;
  readingAbort.abort();
  if (better && phone.matches) $("camera").click(); // on a phone the camera opens at once
});

// Every photo is read by a fresh copy of the app, which takes a few seconds to start if the last one has read a photo (meetthemusic/serve.py), and not on a
// slow server, or one that has tried this photo, if there is another (meetthemusic/speed.py). Such a server is kept busy until the photo has been taken, or it could be given the photo again. The
// photo may still reach another copy than the one that was asked: that one says what is wrong with it, and the photo is sent again.
const MOST_HELD = 2, MOST_HELD_AGAIN = 5; // after this many servers that won't do, any will. A photo that is tried again has to get past those that tried it
const MOST_SENDS = 6;
async function sendPhoto(form, signal, tried) {
  const held = [], most = tried.length ? MOST_HELD_AGAIN : MOST_HELD, names = tried.slice(-20).join(",");
  form.set("tried", names);
  const getReady = async () => {
    for (;;) {
      const any = held.length >= most, hold = new AbortController();
      signal.addEventListener("abort", () => hold.abort());
      const res = await post("/api/fresh", JSON.stringify({ any_server: any, tried: names }), hold.signal);
      if (!res.ok || !res.headers.get("Content-Type")?.includes("ndjson")) return;
      held.push(hold);
      logAction("server_held", { held: held.length });
    }
  };
  try {
    await getReady();
    for (let sends = 1; ; sends++) {
      form.set("any_server", String(held.length >= most || sends >= MOST_SENDS - 1));
      const res = await post("/api/analyze", form, signal);
      if (res.ok) return res;
      const error = (await res.json().catch(() => null))?.error || { message: `Server error (${res.status}).` };
      if (!["FRESH_START", "SLOW_SERVER"].includes(error.code) || sends === MOST_SENDS) throw error;
      if (error.code === "SLOW_SERVER") await getReady();
    }
  } finally {
    for (const hold of held) hold.abort();
  }
}

// What another server might still get right. Anything else is about the picture, or a limit.
const WORTH_ANOTHER = ["CANNOT_READ", "OMR_TIMEOUT", "OMR_FAILED", "ANALYSIS_FAILED", "INTERNAL", "UNREACHABLE", "FRESH_START", "SLOW_SERVER", undefined];

$("try-again").addEventListener("click", async () => {
  if (analyzing || !retry) return;
  const photo = retry;
  logAction("photo_tried_again", { servers: photo.tried.length });
  setError(null);
  analyzing = true;
  try { await readNewSong(photo.file, photo.hash, photo); }
  finally { analyzing = false; setBusy(null); }
});

// The last part is for a photo that is tried again: the names of the servers that tried it, and the song if it was turned down.
async function readNewSong(file, hash, { tried = [], session: refused = null } = {}) {
  show("empty", false);
  setStatus("Reading the music. This takes 10–60 seconds…");
  setBusy("Reading the music. This takes 10–60 seconds…");
  const form = new FormData();
  form.append("image", await shrink(file));
  form.append("stream", "true");
  const abort = new AbortController();
  readingAbort = abort;
  const started = performance.now();
  let state = {}, told = null, stopped = false;
  $("retake").textContent = BETTER;
  const timer = setInterval(() => {
    if (performance.now() - started >= GIVE_UP_MS && $("retake").textContent !== GIVE_UP) {
      $("retake").textContent = GIVE_UP;
      show("retake", true);
    }
    const notice = waitNotice(performance.now() - started, state);
    if (!notice || notice === told) return;
    told = notice;
    logAction("wait_notice", { notice, seconds: Math.round((performance.now() - started) / 1000) });
    const text = notice === "reread" ? `${WAIT_TEXT.reread} I'll keep trying until ${stopTime(state.left)}.` : WAIT_TEXT[notice];
    setStatus(text);
    setBusy(text);
    show("retake", notice === "reread" || $("retake").textContent === GIVE_UP);
  }, 250);
  try {
    const res = await sendPhoto(form, abort.signal, tried);
    if (res.headers.get("x-server")) tried = [...tried, res.headers.get("x-server")];
    const answer = await readLines(res, (progress) => { state = progress; });
    logAction("photo_read", { status: res.status, request_id: res.headers.get("x-request-id"), failed: answer?.error?.code || null });
    if (!answer) throw new Error("The connection closed before the reading was done.");
    if (answer.error && !answer.reading) throw answer.error;
    const body = answer.result || answer.reading; // a picture that is turned down comes with its reading, which stays closed until they ask for it anyway
    clearInterval(timer);
    readingAbort = null; // it is read: too late to stop
    show("retake", false);
    const session = {
      id: crypto.randomUUID(),
      hash,
      created: Date.now(),
      title: body.analysis.titles[0] || file.name.replace(/\.[^.]+$/, ""),
      // Keep the server's upright JPEG preview, not the original (HEIC doesn't display everywhere).
      image: pictureFrom(body.preview_jpeg),
      musicxml: body.musicxml,
      analysis: body.analysis,
      signature: body.signature,
      music_signature: body.music_signature,
      playback: body.playback,
      history: [],
      ...(refused ? { id: refused.id, created: refused.created, history: refused.history } : {}), // it takes the place of the one that was turned down
      ...(answer.reading ? { not_opened: true, photo: file, tried } : {}), // the photo itself is kept only while it may be tried again
    };
    await saveSession(session);
    await openSession(session);
  } catch (err) {
    stopped = abort.signal.aborted;
    if (stopped) { logAction("reading_stopped", { seconds: Math.round((performance.now() - started) / 1000) }); if (refused) await openSession(refused); else if (!current) show("empty", true); return; }
    const error = err instanceof Error ? { code: "UNREACHABLE" } : err;
    setError(error);
    if (WORTH_ANOTHER.includes(error.code)) offerRetry({ file, hash, tried, session: refused });
    if (!current) show("empty", true);
  } finally {
    clearInterval(timer);
    readingAbort = null;
    setStatus(stopped ? $("retake").textContent === GIVE_UP ? "Stopped." : "Stopped. Add a better picture when you're ready." : null);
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
    const session = {
      id: crypto.randomUUID(), hash, created: Date.now(),
      title: body.analysis.titles[0] || id,
      image: body.preview_jpeg ? pictureFrom(body.preview_jpeg) : pictureFrom("R0lGODlhAQABAAAAACH5BAEKAAEALAAAAAABAAEAAAICTAEAOw==", "image/gif"),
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

// ---------- A picture that was turned down ------------------------------------------------
const CANNOT_READ = "I'm sorry, this picture cannot be read";

// It is opened after all: the photo kept for another try is no longer needed.
function settle(session) { for (const key of ["not_opened", "photo", "tried"]) delete session[key]; }

// They know it will be wrong, and want it all the same. The reading is already here, so nothing is sent or read again.
async function openAnyway(session) {
  if (!session.not_opened) return;
  logAction("opened_anyway", { title: session.title, weak: session.analysis.turned_down.map((w) => w.category).join(",") });
  settle(session);
  await saveSession(session);
  if (current?.id === session.id) await openSession(session);
}

// ---------- Rendering --------------------------------------------------------------------
async function openSession(session) {
  current = session;
  logAction("song_opened", { title: session.title, measures: session.analysis.measures, chords: session.analysis.chords.length, has_playback: !!session.playback,
    chord_events: (session.playback?.events || []).filter((e) => e[3] === 1).length, turns: session.history.length });
  setError(null);
  show("empty", false);
  show("result", !session.not_opened);

  if (photoUrl) URL.revokeObjectURL(photoUrl);
  photoUrl = URL.createObjectURL(session.image);
  $("photo").src = photoUrl;
  $("switch-photo").src = photoUrl;
  document.body.classList.add("has-piece");
  show("view-switch", true);
  setView("music");

  if (session.not_opened) { // turned down: only the apology and the chat
    player.stop();
    show("now-playing", false);
    setError({ code: "CANNOT_READ", message: CANNOT_READ });
    if (session.photo) offerRetry({ file: session.photo, hash: session.hash, tried: session.tried, session });
    renderMessages();
    updateSwitch();
    enableChat(true);
    await refreshSessionMenu();
    return;
  }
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
}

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
  $("own-phoenix-go").disabled = !on; // a message reaches Phoenix once it is answered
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
    addMessage("assistant", current.not_opened ? `${CANNOT_READ}.` : "I've read your page. Ask me anything about it: the key, the chord progression, a tricky passage, or how to practice it.");
  }
  for (const t of current.history) {
    const div = addMessage(t.role, t.content);
    if (t.sources) addSources(div, t.sources);
    addSoggyOffer(div, t.soggy);
  }
  const offered = current.history.at(-1)?.soggy;
  if (offered) loadSoggy(offered);
}

// ---------- Changes the person asks for in the chat ------------------------------------------
// Both start only from what they write: the server's reply says that a message is such a request.
const canRecheck = (session) => !!session?.image && !session.hash?.startsWith("stock:"); // stock songs were checked before they went in
const canEdit = (session) => !!session?.music_signature; // songs saved by the first versions have none

// The reading goes to the server and comes back changed. Resolves to what to say about it, and whether the song on screen is another one now.
async function changeSong(session, url, body, signal, lines) {
  const res = await post(url, body, signal);
  if (!res.ok) throw (await res.json().catch(() => null))?.error || { message: `Server error (${res.status}).` };
  const answer = lines ? await readLines(res, () => {}) : { result: await res.json() };
  if (!answer) throw new Error("The connection closed before the change was done.");
  if (answer.error) throw answer.error;
  const { analysis, signature, musicxml, music_signature, playback, text, changed = true } = answer.result;
  if (changed) {
    Object.assign(session, { analysis, signature, musicxml, music_signature, playback });
    settle(session); // a picture that was turned down opens with the change they asked for
  }
  return { text, changed };
}

const songOf = ({ analysis, signature, musicxml, music_signature = "" }) => ({ analysis, signature, musicxml, music_signature });

function runEdit(session, message, signal) {
  const history = session.history.slice(-6).map(({ role, content }) => ({ role, content }));
  return changeSong(session, "/api/edit", JSON.stringify({ ...songOf(session), message, history }), signal, false);
}

function runRecheck(session, { checks, clef }, signal) {
  const form = new FormData();
  form.append("image", session.image, "page.jpg");
  form.append("song", new Blob([JSON.stringify(songOf(session))], { type: "application/json" }), "song.json");
  form.append("checks", checks.join(","));
  if (clef) form.append("clef", clef);
  return changeSong(session, "/api/recheck", form, signal, true);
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
  const command = current.not_opened ? null : parsePlayCommand(message);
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
  let openNow = false; // a picture that was turned down: they asked for it all the same, and know what will be wrong
  let change = null; // they asked for a change, or to have the page checked again
  let changed = false;
  const session = current;

  try {
    const res = await post("/api/chat", JSON.stringify({
        analysis: current.analysis,
        signature: current.signature,
        history: current.history.slice(-40).map(({ role, content }) => ({ role, content })), // last 20 exchanges
        message,
        not_opened: !!current.not_opened,
        can_recheck: canRecheck(current),
        can_edit: canEdit(current),
      }), abort.signal);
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
        else if (event.type === "soggy") { offer = { url: event.url, origin: event.origin, config: event.config, label: event.label, ...(event.steps ? { steps: event.steps } : {}) }; loadSoggy(offer); }
        else if (event.type === "edit" || event.type === "recheck") change = event;
        else if (event.type === "open_anyway") openNow = true;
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
    if (change) {
      const started = performance.now(), doing = change.type === "edit" ? "Changing the reading…" : "Checking the page…";
      const tell = () => { bubble.textContent = `${doing} ${Math.round((performance.now() - started) / 1000)} s`; };
      tell();
      const timer = setInterval(tell, 1000);
      try {
        const done = change.type === "edit" ? await runEdit(session, message, abort.signal) : await runRecheck(session, change, abort.signal);
        reply = done.text;
        changed = done.changed;
        bubble.innerHTML = renderMarkdown(reply);
      } finally { clearInterval(timer); }
      logAction(change.type === "edit" ? "edit_done" : "double_check_done", { seconds: Math.round((performance.now() - started) / 1000), changed });
    }
  } catch (err) {
    if (err?.name === "AbortError") stopped = true; // the person pressed Stop
    else failed = err instanceof Error ? { code: "UNREACHABLE" } : err;
  }
  chatAbort = null;
  logAction("chat_done", { chars: reply.length, stopped, failed: failed?.code || null, guarded, sources: sources.length, offer: offer?.label || null });
  const deleted = !current;
  show("stop-chat", false);
  show("send", true);

  if (deleted) return; // the song was deleted while the reply came in
  if (stopped) {
    if (!reply) { bubble.remove(); }
    else {
      bubble.classList.add("stopped");
      bubble.append(Object.assign(document.createElement("div"), { className: "stopped-note", textContent: "Stopped." }));
      session.history.push({ role: "user", content: message }, { role: "assistant", content: dropOctaves(reply) });
      await saveSession(session);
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
    session.history.push({ role: "user", content: message }, { role: "assistant", content: dropOctaves(reply), ...(sources.length ? { sources } : {}), ...(offer ? { soggy: offer } : {}) });
    await saveSession(session);
    if (openNow) await openAnyway(session);
    if (changed && current?.id === session.id) { // they may have opened another song meanwhile
      const view = document.body.dataset.view;
      await openSession(session); // draws the new notes, facts and playback
      if (phone.matches && view) setView(view);
    }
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

// Link to the Phoenix demo, when there is one.
siteHealth.then((h) => {
  if (!h.observability) return;
  const link = document.getElementById("observability");
  link.href = h.observability;
  link.hidden = false;
}).catch(() => { /* no answer: nothing to link to */ });

// ---- The visitor's own Phoenix, open on the chat they are in (deploy/phoenix/private/keeper.py). Their messages wait for them there, under a key only this
// browser has, and are deleted after 31 minutes without use.
$("own-phoenix-go").addEventListener("click", () => {
  logAction("own_phoenix_opened", { messages: current?.history.length || 0 });
  // The key goes in the body of a form, so it is in no address and no history.
  const form = Object.assign(document.createElement("form"), { method: "post", action: `${ownPhoenix.url}/open`, target: "_blank" });
  for (const [name, value] of [["key", ownPhoenix.key], ["chat", current?.id || ""]]) form.append(Object.assign(document.createElement("input"), { type: "hidden", name, value }));
  document.body.append(form);
  form.submit();
  form.remove();
});
siteHealth.then((h) => {
  if (!h.private_phoenix) return;
  ownPhoenix.url = h.private_phoenix;
  let key = "";
  try { key = localStorage.getItem(OWN_KEY) || ""; } catch { /* storage is blocked: the key lasts as long as this page */ }
  if (!/^[A-Za-z0-9_-]{43}$/.test(key)) {
    key = btoa(String.fromCharCode(...crypto.getRandomValues(new Uint8Array(32)))).replaceAll("+", "-").replaceAll("/", "_").replace("=", "");
    try { localStorage.setItem(OWN_KEY, key); } catch { /* the same */ }
  }
  ownPhoenix.key = key;
  $("own-phoenix").hidden = false;
}).catch(() => { /* no answer: no button */ });
