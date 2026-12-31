// What the page did (playback, saving, drawing the score, Soggy Notes), for debugging. The server's own log can't see any of this.
// The last 300 lines are always in `actionLog` (type it in the browser's console). They are sent to the server's log only when it says
// it wants them, which it does in development and never in production. What a person types is not logged here.
"use strict";

const actionLog = [];
const logPage = Math.random().toString(36).slice(2, 10).padEnd(8, "0");
let logWaiting = [];
let logWanted = null; // null until the server has answered

function logAction(event, fields = {}) {
  const line = { event, at_ms: Math.round(performance.now()), fields };
  actionLog.push(line);
  if (actionLog.length > 300) actionLog.shift();
  if (logWanted !== false && logWaiting.length < 300) logWaiting.push(line);
}

function sendLog() {
  if (!logWanted || !logWaiting.length) return;
  const events = logWaiting.splice(0, 60);
  fetch("/api/client-log", {
    method: "POST", keepalive: true, headers: { "Content-Type": "application/json" }, body: JSON.stringify({ page: logPage, events }),
  }).catch(() => { /* a log that can't be sent is dropped */ });
}

const siteHealth = fetch("/api/health").then((r) => r.json()); // app.js reads it too
siteHealth.then((h) => { logWanted = !!h.client_log; if (!logWanted) logWaiting = []; }).catch(() => { logWanted = false; logWaiting = []; });
setInterval(sendLog, 2000);
window.addEventListener("pagehide", sendLog);
window.addEventListener("error", (e) => logAction("page_error", { message: String(e.message).slice(0, 300), at: `${(e.filename || "").split("/").pop()}:${e.lineno}` }));
window.addEventListener("unhandledrejection", (e) => logAction("page_error", { message: String(e.reason?.message || e.reason).slice(0, 300), at: "promise" }));
