// SeatSaver website — plain JavaScript, no build step. Served by the backend at "/".
"use strict";

const STATE_LABEL = { free: "Free", occupied: "Occupied", away: "Away", abandoned: "Abandoned", reserved: "Reserved" };
const ITEMS = { drink: "Drink · NT$90", pastry: "Pastry · NT$80", snack: "Snack · NT$60" };
const $view = document.getElementById("view");
let tables = [];
let tablesOk = false;  // false = couldn't reach the server
let camera = null;
let me = null;
let lastNoteId = Number(localGet("lastNoteId") || 0);
let timer = null;

// ------------------------------------------------------------------ utilities
function localGet(k) { try { return localStorage.getItem(k); } catch { return null; } }
function localSet(k, v) { try { v == null ? localStorage.removeItem(k) : localStorage.setItem(k, v); } catch {} }
function esc(s) { return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])); }
function hhmm(iso) { return iso ? new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : ""; }
function dayTime(iso) { return new Date(iso).toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" }); }
function minsUntil(iso) { return Math.round((new Date(iso) - Date.now()) / 60000); }
function token() { return localGet("token"); }
function params() { const q = location.hash.split("?")[1] || ""; return Object.fromEntries(new URLSearchParams(q)); }

async function api(path, opts = {}) {
  const headers = { "Content-Type": "application/json" };
  if (token()) headers.Authorization = "Bearer " + token();
  if (localGet("staffToken")) headers["X-Staff-Token"] = localGet("staffToken");
  const res = await fetch(path, { ...opts, headers: { ...headers, ...(opts.headers || {}) } });
  const body = await res.json().catch(() => ({}));
  if (res.status === 401 && token() && path !== "/api/auth/verify") { localSet("token", null); me = null; }
  if (!res.ok) throw new Error(body.detail || `Request failed (${res.status})`);
  return body;
}

function toast(title, body = "") {
  const el = document.createElement("div");
  el.className = "toast";
  el.innerHTML = `<b>${esc(title)}</b>${esc(body)}`;
  el.onclick = () => el.remove();
  document.getElementById("toasts").appendChild(el);
  setTimeout(() => el.remove(), 6000);
}

// ------------------------------------------------------------------ notifications
async function registerSW() {
  if ("serviceWorker" in navigator) { try { await navigator.serviceWorker.register("sw.js"); } catch {} }
}
async function showSystemNotification(title, body) {
  if (!("Notification" in window) || Notification.permission !== "granted") return;
  try {
    const reg = await navigator.serviceWorker.getRegistration();
    if (reg) reg.showNotification(title, { body, icon: "icon.svg", tag: "seatsaver" });
    else new Notification(title, { body });
  } catch {}
}
let polling = false;
async function pollNotifications() {
  if (!token() || polling) return;   // one check at a time, or the same reminder pops up twice
  polling = true;
  try {
    const { notifications } = await api(`/api/me/notifications?after=${lastNoteId}`);
    for (const n of notifications) {
      if (n.id <= lastNoteId) continue;
      lastNoteId = Math.max(lastNoteId, n.id);
      toast(n.title, n.body);
      showSystemNotification(n.title, n.body);
    }
    localSet("lastNoteId", String(lastNoteId));
    if (notifications.length) { await loadMe(); route(); }
  } catch {} finally { polling = false; }
}
function urlB64ToBytes(b64) {
  const pad = "=".repeat((4 - (b64.length % 4)) % 4);
  const raw = atob((b64 + pad).replace(/-/g, "+").replace(/_/g, "/"));
  return Uint8Array.from([...raw].map((c) => c.charCodeAt(0)));
}
// Background reminders (site closed): needs HTTPS, notification permission and a logged-in customer.
async function enablePush() {
  if (!token() || !window.isSecureContext || !("PushManager" in window) || !("serviceWorker" in navigator)) return false;
  if (!("Notification" in window) || Notification.permission !== "granted") return false;
  try {
    const reg = await navigator.serviceWorker.ready;
    let sub = await reg.pushManager.getSubscription();
    if (!sub) {
      const { public_key } = await api("/api/push/key");
      sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: urlB64ToBytes(public_key) });
    }
    await api("/api/push/subscribe", { method: "POST", body: JSON.stringify(sub.toJSON()) });
    return true;
  } catch (e) { console.warn("push subscribe failed", e); return false; }
}
function isIOS() { return /iphone|ipad|ipod/i.test(navigator.userAgent); }
function isStandalone() { return window.matchMedia("(display-mode: standalone)").matches || navigator.standalone; }
function notifyHelpHtml() {
  if (isIOS() && !isStandalone()) {
    return `<div class="card"><b>Get reminders on iPhone</b><p class="muted">Tap the Share button, then
      <b>Add to Home Screen</b>. Open SeatSaver from the home screen and allow notifications.</p></div>`;
  }
  if ("Notification" in window && Notification.permission === "default") {
    return `<div class="card row spread"><span>Turn on reminders so you know when your time is almost up.</span>
      <button class="btn secondary" id="allowNotes">Allow</button></div>`;
  }
  return "";
}
function bindNotifyHelp() {
  const b = document.getElementById("allowNotes");
  if (b) b.onclick = async () => { await Notification.requestPermission(); await enablePush(); route(); };
}

// ------------------------------------------------------------------ live data
async function loadTables() {
  try { const r = await api("/api/tables"); tables = r.tables; camera = r.camera; tablesOk = true; tablesLoadedAt = Date.now(); } catch { tables = []; tablesOk = false; }
}
async function loadMe() {
  if (!token()) { me = null; return; }
  try { me = await api("/api/me"); } catch { me = null; }
}
let tablesLoadedAt = 0;
// Phones drop the live connection when the screen locks or Wi-Fi blips; anything sent meanwhile is missed,
// so reload the data whenever the connection comes back, the page becomes visible again, or it's stale.
async function catchUp() {
  await loadTables();
  if (token()) { await loadMe(); pollNotifications(); }
  const r = currentRoute();
  if (["map", "session", "staff", "book", "me", "checkin", "waiter"].includes(r)) route(); else if (r === "test") updateTestLive();
}
function connectStream() {
  const live = document.getElementById("live");
  const es = new EventSource("/api/stream");
  let dropped = false;
  es.onopen = () => { live.classList.remove("off"); if (dropped) { dropped = false; catchUp(); } };
  es.onerror = () => { live.classList.add("off"); dropped = true; };
  document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") catchUp(); });
  es.onmessage = async (e) => {
    const msg = JSON.parse(e.data);
    if (msg.type === "room_proposal" && currentRoute() === "staff") route();
    if (msg.type === "tips" && currentRoute() === "waiter" && waiterToken()) viewWaiter();
    if (msg.type === "tables") {
      await loadTables();
      if (token()) { await loadMe(); pollNotifications(); }
      const r = currentRoute();
      if (r === "map" || r === "session" || r === "staff") route();
      if (r === "waiter" && waiterToken() && !(waiterPick.duties || []).length && ["checkin", "leave", "checkout", "staff_end", "staff_clear", "tick"].includes((msg.data || {}).reason)) viewWaiter();
      if (r === "test") updateTestLive();
    }
  };
}

// ------------------------------------------------------------------ views
function currentRoute() { return (location.hash.replace(/^#\/?/, "").split("?")[0] || "map"); }

function mapHtml(list) {
  return `<div class="map" role="img" aria-label="Seat map">
    <div class="window"></div><div class="door"></div>
    ${list.map((t) => {
      const m = t.map || { x: 5, y: 5, w: 30, h: 30 };
      const mine = (t.session && t.session.mine) || t.reserved_mine;
      let sub = `${t.seats} seats`;
      if (t.state !== "free" && t.predicted_free_at) sub = `Free ~${hhmm(t.predicted_free_at)}`;
      if (t.state === "reserved" && t.reserved_until) sub = `Held until ${hhmm(t.reserved_until)}`;
      if (t.state === "abandoned") sub = t.objects ? "Staff: clear items" : "Freeing now";
      const label = t.state === "abandoned" && t.objects ? "Items left" : (STATE_LABEL[t.state] || t.state) + (t.objects && t.state === "away" ? " · items" : "");
      return `<a class="tbl s-${t.state}${mine ? " mine" : ""}" href="#/checkin?table=${esc(t.id)}"
        style="left:${m.x}%;top:${m.y}%;width:${m.w}%;height:${m.h}%">
        <span class="name">${esc(t.name)}</span>
        <span><span class="st">${label}</span><br>
        <span class="sub">${sub}</span></span></a>`;
    }).join("")}
  </div>
  <div class="legend">
    ${Object.entries(STATE_LABEL).map(([k, v]) => `<span style="--c:var(--${k})">${v}</span>`).join("")}
  </div>`;
}

function cameraBanner(cam) {
  if (!cam || !cam.known) return `<div class="card muted">No camera has reported yet — seat states may not be live.</div>`;
  if (!cam.online) return `<div class="card err">Camera offline since ${hhmm(cam.last_seen)} — seat states may be out of date.</div>`;
  return cam.fake ? `<p class="muted">Demo mode: seat changes come from the fake camera.</p>` : "";
}

function viewMap() {
  const free = tables.filter((t) => t.state === "free").length;
  $view.innerHTML = `<h1>Seats right now</h1>
    <p class="muted">${tables.length === 1 ? (free ? "The table is free" : "The table is in use") : `${free} of ${tables.length} tables free`} · updates live from the café camera</p>
    ${cameraBanner(camera)}
    ${tables.length ? mapHtml(tables) : `<div class="card">${tablesOk ? "The café's tables haven't been set up yet. Staff: open the staff view to let the camera find them." : "Can't reach the server."}</div>`}
    <div class="row" style="margin-top:12px">
      <a class="btn" href="#/book">Find or book a table</a>
      <a class="btn secondary" href="#/staff">Staff view</a>
    </div>`;
}

// Customer accounts: email + a password the customer chooses. (Waiters log in with name + PIN on #/waiter.)
let loginMode = "login";
function loginHtml(next) {
  const signup = loginMode === "signup";
  return `<div class="card" id="loginCard"><h2 style="margin-top:0">${signup ? "Create an account" : "Log in"}</h2>
    ${signup ? `<label for="cname">Your name</label><input id="cname" autocomplete="name" maxlength="30" placeholder="e.g. Amy">` : ""}
    <label for="contact">Email</label><input id="contact" type="email" autocomplete="email" autocapitalize="off" placeholder="you@example.com">
    <label for="password">Password</label>
    <input id="password" type="password" autocomplete="${signup ? "new-password" : "current-password"}" placeholder="${signup ? "At least 6 characters" : ""}">
    <label class="showpw"><input type="checkbox" id="showPw"> Show password</label>
    <p id="loginMsg" class="muted"></p>
    <button class="btn block" id="loginBtn">${signup ? "Create account" : "Log in"}</button>
    <p class="muted small" style="text-align:center;margin-bottom:0">${signup
      ? `Have an account? <a href="#" id="modeLink">Log in</a>`
      : `New here? <a href="#" id="modeLink">Create an account</a>`}</p></div>`;
}
function bindLogin(next) {
  const card = document.getElementById("loginCard");
  const btn = document.getElementById("loginBtn");
  const msg = document.getElementById("loginMsg");
  const pw = document.getElementById("password");
  document.getElementById("showPw").onchange = (e) => { pw.type = e.target.checked ? "text" : "password"; };
  document.getElementById("modeLink").onclick = (e) => {
    e.preventDefault();
    const email = document.getElementById("contact").value;
    loginMode = loginMode === "signup" ? "login" : "signup";
    card.outerHTML = loginHtml(next);
    document.getElementById("contact").value = email;
    bindLogin(next);
  };
  const submit = async () => {
    const email = document.getElementById("contact").value.trim();
    const password = pw.value;
    msg.className = "muted"; msg.textContent = "";
    if (!email || !password) { msg.textContent = "Enter your email and password."; msg.className = "err"; return; }
    btn.disabled = true;
    try {
      const signup = loginMode === "signup";
      const body = signup ? { email, password, name: document.getElementById("cname").value } : { email, password };
      const r = await api(signup ? "/api/auth/signup" : "/api/auth/login", { method: "POST", body: JSON.stringify(body) });
      localSet("token", r.token);
      loginMode = "login";
      enablePush();
      await loadMe(); await loadTables();
      toast(signup ? `Account created. Welcome, ${r.customer.name}` : `Welcome back, ${r.customer.name}`);
      if (next && location.hash !== next) location.hash = next; else route();
    } catch (e) {
      msg.textContent = e.message; msg.className = "err";
      if (/already an account/.test(e.message)) { msg.innerHTML += ` <a href="#" id="toLogin">Log in</a>`; document.getElementById("toLogin").onclick = (ev) => { ev.preventDefault(); document.getElementById("modeLink").click(); }; }
    } finally { btn.disabled = false; }
  };
  btn.onclick = submit;
  card.querySelectorAll("input").forEach((i) => i.addEventListener("keydown", (e) => { if (e.key === "Enter") submit(); }));
}

function viewLogin() {
  $view.innerHTML = `<h1>Your account</h1>${loginHtml()}`;
  bindLogin(params().next || "#/");
}

function viewCheckin() {
  const id = params().table;
  // A waiter scanning the table's QR card (logged in as a waiter, not as a customer): open the duty pad there.
  if (waiterToken() && !token() && id) { location.replace(`#/waiter?table=${encodeURIComponent(id)}`); return; }
  const t = tables.find((x) => x.id === id);
  if (!t) { $view.innerHTML = `<h1>Check in</h1><div class="card">Unknown table. Scan the QR code on your table.</div>`; return; }
  if (me && me.active_session) {
    if (me.active_session.table_id === id) { location.hash = "#/session"; return; }
  }
  const busy = t.session && !t.session.mine;
  const reservedOther = t.state === "reserved" && !t.reserved_mine;
  $view.innerHTML = `<h1>${esc(t.name)}</h1>
    ${waiterToken() ? `<div class="card row spread"><span>Working as a waiter?</span><a class="btn secondary" href="#/waiter?table=${esc(id)}">Log duties at ${esc(id)}</a></div>` : ""}
    <div class="card"><div class="row spread"><span>${t.seats} seats · ${t.features.map(esc).join(", ") || "standard"}</span>
      <span class="pill">${STATE_LABEL[t.state]}</span></div></div>
    ${!token() ? loginHtml() : busy ? `<div class="card err">Someone is already checked in at this table.</div>`
      : reservedOther ? `<div class="card err">This table is reserved until ${hhmm(t.reserved_until)}.</div>`
      : me && me.active_session ? `<div class="card err">You're checked in at ${esc(me.active_session.table_id)}. Leave that table first.</div>`
      : `<div class="card">
          <label for="party">How many people?</label>
          <select id="party">${Array.from({ length: t.seats }, (_, i) => `<option>${i + 1}</option>`).join("")}</select>
          <p class="muted">Your table is yours for 2 hours. Extend with a purchase, or leave on time to earn seat points.</p>
          <button class="btn block" id="startBtn">Start my session</button><p id="ciMsg"></p></div>`}`;
  if (!token()) { bindLogin(`#/checkin?table=${id}`); return; }
  const b = document.getElementById("startBtn");
  if (b) b.onclick = async () => {
    try {
      await api("/api/checkin", { method: "POST", body: JSON.stringify({ table_id: id, party_size: Number(document.getElementById("party").value) }) });
      if ("Notification" in window && Notification.permission === "default") { try { await Notification.requestPermission(); } catch {} }
      enablePush();
      await loadMe(); location.hash = "#/session";
    } catch (e) { const m = document.getElementById("ciMsg"); m.textContent = e.message; m.className = "err"; }
  };
}

function viewSession() {
  if (!token()) { $view.innerHTML = `<h1>My table</h1>${loginHtml()}`; bindLogin("#/session"); return; }
  const s = me && me.active_session;
  if (!s) {
    $view.innerHTML = `<h1>My table</h1><div class="card"><p>You're not checked in.</p>
      <p class="muted">Scan the QR code on a table to start, or book one ahead.</p>
      <a class="btn" href="#/book">Find a table</a></div>${notifyHelpHtml()}`;
    bindNotifyHelp(); return;
  }
  const t = tables.find((x) => x.id === s.table_id) || { name: s.table_id, state: "occupied" };
  const left = minsUntil(s.ends_at);
  $view.innerHTML = `<h1>${esc(t.name)}</h1>
    <div class="card">
      <p class="muted">Time left</p>
      <div class="big" id="countdown">${left >= 0 ? left + " min" : "Time's up"}</div>
      <p class="muted">Until ${hhmm(s.ends_at)} · checked in ${hhmm(s.started_at)}${s.extended_count ? ` · extended ×${s.extended_count}` : ""}</p>
      <p>Camera sees your table as <span class="pill">${STATE_LABEL[t.state] || t.state}</span></p>
    </div>
    <div class="card"><h2 style="margin-top:0">Stay longer</h2>
      <p class="muted">Add 60 minutes with a purchase.</p>
      <select id="item">${Object.entries(ITEMS).map(([k, v]) => `<option value="${k}">${v}</option>`).join("")}</select>
      <button class="btn block secondary" id="extendBtn" style="margin-top:8px">Buy and extend +60 min</button></div>
    <div class="card"><h2 style="margin-top:0">Leaving?</h2>
      <p class="muted">Release the table for the next guest and earn seat points (+10 on time, +5 more if you leave after a reminder).</p>
      <a class="btn block" href="#/checkout?session=${s.id}">Check out: tip and review</a>
      <button class="btn block secondary" id="leaveBtn" style="margin-top:8px">Just leave and release table</button></div>
    ${notifyHelpHtml()}`;
  bindNotifyHelp();
  document.getElementById("extendBtn").onclick = async () => {
    try { await api(`/api/sessions/${s.id}/extend`, { method: "POST", body: JSON.stringify({ item: document.getElementById("item").value }) });
      toast("Extended", "60 more minutes added."); await loadMe(); route(); } catch (e) { toast("Couldn't extend", e.message); }
  };
  document.getElementById("leaveBtn").onclick = async () => {
    try { const r = await api(`/api/sessions/${s.id}/leave`, { method: "POST" });
      toast(`Thanks! +${r.total} seat points`, r.earned.map((x) => x.reason).join(" · "));
      await loadMe(); await loadTables(); location.hash = "#/me"; } catch (e) { toast("Couldn't leave", e.message); }
  };
  clearInterval(timer);
  timer = setInterval(() => {
    const el = document.getElementById("countdown");
    if (!el) return clearInterval(timer);
    const m = minsUntil(s.ends_at); el.textContent = m >= 0 ? m + " min" : "Time's up";
  }, 15000);
}

function defaultTime() {
  const d = new Date(Date.now() + 15 * 60000);
  d.setMinutes(Math.ceil(d.getMinutes() / 15) * 15, 0, 0);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function viewBook() {
  const p = params();
  $view.innerHTML = `<h1>Find a table</h1>
    <div class="card"><div class="grid2">
      <div><label for="when">When</label>
        <select id="whenMode"><option value="now">Now</option><option value="later">Later</option></select></div>
      <div><label for="party">People</label><select id="party">${[1, 2, 3, 4, 5, 6].map((n) => `<option ${String(n) === (p.party || "2") ? "selected" : ""}>${n}</option>`).join("")}</select></div>
    </div>
    <div id="laterBox" hidden><label for="when">Date and time</label><input type="datetime-local" id="when" value="${defaultTime()}"></div>
    <button class="btn block" id="searchBtn" style="margin-top:12px">Show tables</button></div>
    <div id="results"></div>`;
  const mode = document.getElementById("whenMode");
  mode.onchange = () => { document.getElementById("laterBox").hidden = mode.value !== "later"; };
  document.getElementById("searchBtn").onclick = search;
  search();
}

async function search() {
  const out = document.getElementById("results");
  const party = document.getElementById("party").value;
  const later = document.getElementById("whenMode").value === "later";
  const when = later ? new Date(document.getElementById("when").value).toISOString() : null;
  try {
    const q = new URLSearchParams({ party }); if (when) q.set("at", when);
    const av = await api(`/api/availability?${q}`);
    const recs = av.recommended.slice(0, 3);
    out.innerHTML = `
      ${recs.length ? `<h2>Recommended for you</h2>${recs.map((r) => `
        <div class="card rec row spread"><div><b>${esc(r.name)}</b><br><span class="muted">${esc(r.reason)}</span></div>
        <button class="btn" data-book="${esc(r.id)}">${later ? "Book" : "Hold it"}</button></div>`).join("")}`
        : `<div class="card">${tables.length === 1 ? "The table isn't" : "No tables"} free ${later ? "at that time" : "now or in the next 30 min"}. Try another time.</div>`}
      <h2>All tables</h2><div class="card"><ul class="list">${av.tables.map((t) => `
        <li><span><b>${esc(t.name)}</b> <span class="muted">· ${t.seats} seats</span></span>
        <span class="pill ${t.available ? "good" : t.reason_code === "booked" ? "bad" : "warn"}">${esc(t.label)}</span></li>`).join("")}
      </ul></div>
      ${!token() ? `<p class="muted">Log in to book and get recommendations from your past visits.</p>` : ""}`;
    out.querySelectorAll("[data-book]").forEach((b) => (b.onclick = () => book(b.dataset.book, when, Number(party))));
  } catch (e) { out.innerHTML = `<div class="card err">${esc(e.message)}</div>`; }
}

async function book(tableId, when, party) {
  if (!token()) { location.hash = `#/login?next=${encodeURIComponent("#/book")}`; return; }
  const t = tables.find((x) => x.id === tableId);
  let start = when;
  if (!start) {
    // "Now": hold a free table now, or from when a "free soon" table is predicted to be free.
    start = t && t.state !== "free" && t.predicted_free_at ? t.predicted_free_at : new Date().toISOString();
  }
  try {
    const { booking } = await api("/api/bookings", { method: "POST", body: JSON.stringify({ table_id: tableId, start_at: start, party_size: party }) });
    toast("Booked", `${t ? t.name : tableId} · check in by ${hhmm(booking.hold_until)}`);
    await loadMe(); await loadTables(); location.hash = "#/me";
  } catch (e) { toast("Couldn't book", e.message); }
}

function viewMe() {
  if (!token()) { $view.innerHTML = `<h1>Seat points</h1>${loginHtml()}`; bindLogin("#/me"); return; }
  if (!me) { $view.innerHTML = `<h1>Seat points</h1><div class="card">Loading…</div>`; return; }
  const nxt = me.next_reward;
  const pct = nxt ? Math.min(100, Math.round((me.points / nxt.points) * 100)) : 100;
  const fs = me.fair_share;
  $view.innerHTML = `<h1>${/^[+\d\s-]{6,}$/.test(me.customer.name || "") ? "Your seat points" : `Hi, ${esc(me.customer.name)}`}</h1>
    ${me.tip_pending ? `<div class="card row spread rec"><span>How was your visit at <b>${esc(me.tip_pending.table_id)}</b>? Leave a tip and a review.</span>
      <a class="btn" href="#/checkout?session=${me.tip_pending.id}">Tip and review</a></div>` : ""}
    <div class="card"><p class="muted">Seat points</p><div class="big">${me.points}</div>
      ${nxt ? `<div class="bar"><span style="width:${pct}%"></span></div><p class="muted">${nxt.points - me.points} more for ${/^[A-Z]{2}/.test(nxt.name) ? "" : "a "}${esc(/^[A-Z]{2}/.test(nxt.name) ? nxt.name : nxt.name.charAt(0).toLowerCase() + nxt.name.slice(1))}</p>` : `<p>You can redeem any reward at the counter.</p>`}</div>
    <div class="card"><h2 style="margin-top:0">Fair-share</h2>
      <ul class="list">
        <li><span>Streak of on-time releases</span><b>${fs.streak}</b></li>
        <li><span>Book ahead up to</span><b>${fs.booking_days_ahead} days${fs.streak >= 5 ? " (unlocked)" : " · 5-streak unlocks 7"}</b></li>
        <li><span>Table hold when booking</span><b>${fs.hold_minutes} min${fs.trusted ? " (trusted)" : ""}</b></li>
      </ul>
      <p class="muted">No fines — ignoring reminders just means no points.</p></div>
    <div class="card"><h2 style="margin-top:0">Your bookings</h2>
      ${me.bookings.length ? `<ul class="list">${me.bookings.map((b) => `<li><span><b>${esc(b.table_name)}</b><br>
        <span class="muted">${dayTime(b.start_at)} · ${b.party_size} people · check in by ${hhmm(b.hold_until)}</span></span>
        <button class="btn secondary" data-cancel="${b.id}">Cancel</button></li>`).join("")}</ul>` : `<p class="muted">None.</p>`}</div>
    <div class="card"><h2 style="margin-top:0">Recent points</h2>
      ${me.recent_points.length ? `<ul class="list">${me.recent_points.map((x) => `<li><span>${esc(x.reason)}</span><b>+${x.delta}</b></li>`).join("")}</ul>` : `<p class="muted">Leave a table on time to earn your first points.</p>`}</div>
    <button class="btn secondary" id="logoutBtn">Log out</button>`;
  $view.querySelectorAll("[data-cancel]").forEach((b) => (b.onclick = async () => {
    try { await api(`/api/bookings/${b.dataset.cancel}`, { method: "DELETE" }); await loadMe(); await loadTables(); route(); } catch (e) { toast("Couldn't cancel", e.message); }
  }));
  document.getElementById("logoutBtn").onclick = () => { localSet("token", null); me = null; route(); };
}

// ---- staff view: login, live camera, tables that need action
let camTimer = null;

function stopVideo() {
  const img = document.getElementById("camImg");
  if (img) { img.onerror = null; img.removeAttribute("src"); }
  if (camTimer) { clearInterval(camTimer); camTimer = null; }
  if (recTimer) { clearInterval(recTimer); recTimer = null; }
}

// ---- Record the camera video (staff view, café network only; files stay on this computer)
let recTimer = null;
const recUrl = (name, dl) => `/api/staff/recordings/${encodeURIComponent(name)}?token=${encodeURIComponent(localGet("staffToken") || "")}${dl ? "&download=1" : ""}`;

async function loadRecordings() {
  const box = document.getElementById("recBox");
  if (!box) return;
  let r;
  try { r = await api("/api/staff/recordings"); } catch (e) { box.innerHTML = `<p class="err small">${esc(e.message)}</p>`; return; }
  if (!r.allowed) { box.innerHTML = ""; return; }
  if (!r.available) { box.innerHTML = `<p class="muted small">Recording needs OpenCV on this computer (start_all installs it).</p>`; return; }
  box.innerHTML = `
    <div class="row recbar">
      ${r.recording
        ? `<button class="btn danger" id="recStop">■ Stop recording</button>
           <span class="rec-on"><span class="dot"></span>REC <b id="recClock">${mmss(r.seconds)}</b></span>
           <span class="muted small">${esc(r.message)} · stops by itself after ${r.max_minutes} min</span>`
        : `<button class="btn" id="recStart">● Record</button>
           ${r.message ? `<span class="muted small">${esc(r.message)}</span>` : ""}`}
    </div>
    ${r.format === "avi" ? `<p class="muted small">Saving as .avi (plays in VLC / PowerPoint, not in the browser). For .mp4: <code>pip install imageio-ffmpeg</code> (start_all does this).</p>` : ""}
    ${r.files.length ? `<details class="recs" ${r.recording ? "" : "open"}><summary>Recordings (${r.files.length})</summary>
      <ul class="list">${r.files.map((f) => `
        <li><span><b>${esc(f.name)}</b> <span class="muted small">· ${f.mb} MB · ${esc(f.created.replace("T", " "))}</span></span>
          <span class="row">
            ${f.plays_in_browser ? `<button class="btn secondary" data-play="${esc(f.name)}">Play</button>` : ""}
            <a class="btn secondary" href="${recUrl(f.name, true)}" download>Download</a>
            <button class="btn secondary" data-del="${esc(f.name)}">Delete</button></span>
          <div class="player" data-for="${esc(f.name)}"></div></li>`).join("")}</ul></details>` : ""}`;
  const start = document.getElementById("recStart"), stop = document.getElementById("recStop");
  if (start) start.onclick = async () => {
    start.disabled = true;
    try { await api("/api/staff/recordings/start", { method: "POST" }); } catch (e) { toast("Couldn't record", e.message); }
    loadRecordings();
  };
  if (stop) stop.onclick = async () => {
    stop.disabled = true; stop.textContent = "Saving…";
    try { const st = await api("/api/staff/recordings/stop", { method: "POST" }); toast("Recording saved", st.message || ""); }
    catch (e) { toast("Couldn't stop", e.message); }
    loadRecordings();
  };
  box.querySelectorAll("[data-play]").forEach((b) => (b.onclick = () => {
    const pl = box.querySelector(`.player[data-for="${CSS.escape(b.dataset.play)}"]`);
    pl.innerHTML = pl.innerHTML ? "" : `<video controls autoplay playsinline src="${recUrl(b.dataset.play)}"></video>`;
  }));
  box.querySelectorAll("[data-del]").forEach((b) => (b.onclick = async () => {
    if (!confirm(`Delete ${b.dataset.del}? This can't be undone.`)) return;
    try { await api(`/api/staff/recordings/${encodeURIComponent(b.dataset.del)}`, { method: "DELETE" }); }
    catch (e) { toast("Couldn't delete", e.message); }
    loadRecordings();
  }));
  if (recTimer) { clearInterval(recTimer); recTimer = null; }
  if (r.recording) {
    let secs = r.seconds, ticks = 0;
    recTimer = setInterval(() => {
      if (!document.getElementById("recBox")) { clearInterval(recTimer); recTimer = null; return; }
      secs += 1; ticks += 1;
      const c = document.getElementById("recClock"); if (c) c.textContent = mmss(secs);
      if (ticks % 10 === 0) loadRecordings();       // pick up a stop from another screen or the time limit
    }, 1000);
  }
}

async function startVideo() {
  const img = document.getElementById("camImg"), msg = document.getElementById("camMsg");
  if (!img) return;
  const check = async () => {
    if (!document.getElementById("camImg")) return stopVideo();
    let st;
    try { st = await api("/api/staff/video/status"); } catch (e) { msg.textContent = e.message; return; }
    if (!st.allowed) { msg.textContent = "Live video is only shown on the café's own Wi-Fi, not through the public link."; stopVideo(); return; }
    if (!st.available) { msg.textContent = st.status; stopVideo(); return; }
    if (!img.getAttribute("src")) img.src = "/api/staff/video.mjpg?token=" + encodeURIComponent(localGet("staffToken") || "");
    msg.textContent = st.streaming ? `Live · ${st.source || ""}` : st.status;
    img.closest(".video").classList.toggle("waiting", !st.streaming);
  };
  img.onerror = () => { img.removeAttribute("src"); };  // the next check reconnects
  await check();
  camTimer = setInterval(check, 4000);
}

function viewStaffLogin(message = "") {
  stopVideo();
  $view.innerHTML = `<h1>Staff view</h1><form class="card" id="staffLogin">
      <label for="su">Username</label><input id="su" autocomplete="username" autocapitalize="off" required>
      <label for="sp">Password</label><input id="sp" type="password" autocomplete="current-password" required>
      <p id="loginMsg" class="${message ? "err" : ""}">${esc(message)}</p>
      <button class="btn block" type="submit">Log in</button></form>`;
  document.getElementById("staffLogin").onsubmit = async (ev) => {
    ev.preventDefault();
    try {
      const r = await api("/api/staff/login", { method: "POST", body: JSON.stringify({
        username: document.getElementById("su").value, password: document.getElementById("sp").value }) });
      localSet("staffToken", r.token);
      route();
    } catch (e) { const m = document.getElementById("loginMsg"); m.textContent = e.message; m.className = "err"; }
  };
}

async function viewStaff() {
  if (!localGet("staffToken")) return viewStaffLogin();
  let s;
  try { s = await api("/api/admin/summary"); }
  catch (e) { localSet("staffToken", null); return viewStaffLogin("Please log in again."); }
  if (currentRoute() !== "staff") return;
  if (!document.getElementById("staffShell")) {
    $view.innerHTML = `<div id="staffShell"><h1>Staff view</h1>
      <div class="card" id="addrCard"><h2 style="margin-top:0">Phone address</h2><p class="muted">Finding this computer's address…</p></div>
      <div class="card"><h2 style="margin-top:0">Live camera</h2>
        <div class="video waiting"><img id="camImg" alt="Live camera view of the tables"></div>
        <p id="camMsg" class="muted">Starting…</p>
        <div id="recBox"></div>
        <p class="muted small">Shown live. Nothing is saved unless you press Record; recordings stay on this computer. Tell people in the room before recording.</p></div>
      <div id="staffBody"></div></div>`;
    startVideo();
    loadRecordings();
    loadAddressCard();
  }
  const needsAction = s.tables.filter((t) => t.state === "abandoned" || (t.state === "away" && t.objects));
  let setup = "";
  if (!s.tables.length) {
    let prop = null;
    try { prop = await api("/api/staff/room/proposal"); } catch {}
    setup = `<div class="card setup"><h2 style="margin-top:0">Set up the tables</h2>
      ${prop && prop.tables.length
        ? `<p>The camera found <b>${prop.tables.length} table${prop.tables.length === 1 ? "" : "s"}</b> in the room. Check them and save.</p>
           <a class="btn" href="#/room">Review ${prop.tables.length} tables</a>`
        : `<p class="muted">No tables yet. ${prop ? "The last scan found none: empty the room, lights on, and scan again." : "The camera is looking at the room; this takes about a minute once the video works."}</p>
           <a class="btn" href="#/room">Open Room setup</a>`}</div>`;
  }
  const body = document.getElementById("staffBody");
  body.innerHTML = `${setup}${cameraBanner(s.camera)}
    ${mapHtml(s.tables)}
    <div class="card"><h2 style="margin-top:0">Needs attention</h2>
      ${needsAction.length ? `<ul class="list">${needsAction.map((t) => `<li><span><b>${esc(t.name)}</b><br>
        <span class="muted">${STATE_LABEL[t.state]}${t.objects ? " · items left" : ""} since ${hhmm(t.state_since)}</span></span>
        <button class="btn secondary" data-clear="${esc(t.id)}">Mark free</button></li>`).join("")}</ul>`
        : `<p class="muted">Nothing right now. Released tables with items left show up here.</p>`}</div>
    <div class="card"><h2 style="margin-top:0">Active sessions</h2>
      ${s.active_sessions.length ? `<ul class="list">${s.active_sessions.map((x) => `<li><span><b>${esc(x.table_id)}</b><br>
        <span class="muted">since ${hhmm(x.started_at)} · until ${hhmm(x.ends_at)}${x.extended_count ? ` · extended ×${x.extended_count}` : ""}</span></span>
        <button class="btn secondary" data-end="${x.id}">End</button></li>`).join("")}</ul>` : `<p class="muted">None.</p>`}</div>
    <div class="card"><h2 style="margin-top:0">Room setup</h2>
      <p class="muted">Let the camera find the tables in the room, check them, and save. The board picks up the new layout by itself.</p>
      <a class="btn secondary" href="#/room">Set up tables from the camera</a></div>
    <div class="card"><h2 style="margin-top:0">Tips and waiters</h2>
      <p class="muted">Suggested tips per table, waiter scores, flagged logs, reviews and waiter logins.</p>
      <div class="row-btns"><a class="btn secondary" href="#/tips">Open tips</a><a class="btn secondary" href="#/waiter">Waiter log page</a></div></div>
    <div class="card"><h2 style="margin-top:0">Room test</h2>
      <p class="muted">During a test, one person taps what is really at each table; SeatSaver scores the camera against it.</p>
      <a class="btn secondary" href="#/test">Open room test</a></div>
    <div class="card"><h2 style="margin-top:0">Cameras</h2>${s.devices.length ? `<ul class="list">${s.devices.map((d) =>
      `<li><span>${esc(d.id)}${d.firmware ? ` <span class="muted">${esc(d.firmware)}</span>` : ""}${d.ip ? ` <span class="muted">· ${esc(d.ip)}</span>` : ""}</span><span class="muted">last seen ${hhmm(d.last_seen)}</span></li>`).join("")}</ul>` : `<p class="muted">No camera has reported yet.</p>`}</div>
    <div class="card"><h2 style="margin-top:0">Recent camera events</h2>
      <table class="ev"><tr><th>Time</th><th>Table</th><th>Change</th><th>People</th><th>Items</th></tr>
      ${s.recent_events.map((e) => `<tr><td>${hhmm(e.device_ts || e.received_at)}</td><td>${esc(e.table_id)}</td>
        <td>${esc(e.prev_state || "—")} → <b>${esc(e.state)}</b>${e.source === "staff" ? " (staff)" : ""}</td><td>${e.people}</td><td>${e.objects ? "yes" : ""}</td></tr>`).join("")}</table></div>
    <p class="muted">${s.active_sessions.length} active sessions · ${s.held_bookings.length} held bookings ·
      <a href="#/staff" id="staffOut">Log out</a></p>`;
  body.querySelectorAll("[data-clear]").forEach((b) => (b.onclick = async () => {
    try { await api(`/api/staff/tables/${b.dataset.clear}/clear`, { method: "POST" }); toast("Table marked free"); await loadTables(); route(); }
    catch (e) { toast("Couldn't clear", e.message); }
  }));
  body.querySelectorAll("[data-end]").forEach((b) => (b.onclick = async () => {
    if (!confirm("End this session? The customer keeps their points and streak.")) return;
    try { await api(`/api/staff/sessions/${b.dataset.end}/end`, { method: "POST" }); toast("Session ended"); await loadTables(); route(); }
    catch (e) { toast("Couldn't end", e.message); }
  }));
  document.getElementById("staffOut").onclick = (ev) => { ev.preventDefault(); localSet("staffToken", null); viewStaffLogin(); };
}

// ---- room setup: scan with the camera, review on the picture, save
let room = null;  // { img, tables: [{id,name,seats,box:[x0,y0,x1,y1],table_box}], notes, scanned }
const ZONE_COLORS = ["#e4572e", "#2e86ab", "#76b041", "#f2a541", "#8e5ad6", "#d6336c", "#17a398", "#a0522d"];

function polyBox(z) {
  const xs = z.map((p) => p[0]), ys = z.map((p) => p[1]);
  return [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)];
}
function staffImg(url) { return url + (url.includes("?") ? "&" : "?") + "token=" + encodeURIComponent(localGet("staffToken") || "") + "&t=" + Date.now(); }

async function viewRoom() {
  if (!localGet("staffToken")) return viewStaffLogin();
  if (!room) {
    try {
      const cur = await api("/api/staff/room");
      let prop = null;
      if (!cur.tables.length) { try { prop = await api("/api/staff/room/proposal"); } catch {} }
      room = prop
        ? { img: staffImg(prop.image), scanned: true, notes: prop.notes || [],
            tables: prop.tables.map((t) => ({ id: null, name: t.name, seats: t.seats, box: polyBox(t.zone), table_box: t.table_box })) }
        : { img: staffImg("/api/staff/room/snapshot.jpg"), scanned: false, notes: [],
            tables: cur.tables.map((t) => ({ id: t.id, name: t.name, seats: t.seats, box: polyBox(t.zone) })) };
    } catch (e) { localSet("staffToken", null); return viewStaffLogin("Please log in again."); }
  }
  $view.innerHTML = `<h1>Room setup</h1>
    <div class="card">
      <p class="muted" style="margin-top:0">1. Clear the tables and chairs of people, lights on. 2. <b>Scan room</b>.
        3. Check every table has a box: drag to move, drag the corner to resize, <b>Add table</b> for one it missed. 4. <b>Save</b>.</p>
      <div class="row-btns"><button class="btn" id="scanBtn">Scan room</button>
        <button class="btn secondary" id="addBtn">Add table</button></div>
      <p id="roomMsg" class="muted">${room.scanned ? `The camera found ${room.tables.length} table${room.tables.length === 1 ? "" : "s"}. Check them below.` : room.tables.length ? "Showing the saved layout on the current camera picture." : "No tables yet. Press Scan room."}</p>
      ${room.notes.map((n) => `<p class="err">${esc(n)}</p>`).join("")}
      <div class="roomedit" id="roomEdit"><img id="roomImg" alt="Camera picture of the room" src="${esc(room.img)}">
        ${room.tables.map((t, i) => zoneBoxHtml(t, i)).join("")}</div>
      <p class="muted small">Each box is where people sit at that table (table and chairs). Boxes shouldn't overlap.</p>
    </div>
    <div class="card"><h2 style="margin-top:0">Tables (${room.tables.length})</h2>
      ${room.tables.length ? `<ul class="list">${room.tables.map((t, i) => `<li>
        <span class="swatch" style="background:${ZONE_COLORS[i % ZONE_COLORS.length]}"></span>
        <input aria-label="Table name" data-name="${i}" value="${esc(t.name)}" maxlength="30" style="flex:1">
        <label class="inline">Seats <input type="number" min="1" max="20" data-seats="${i}" value="${t.seats}" style="width:4.5em"></label>
        <button class="btn secondary" data-del="${i}" aria-label="Remove ${esc(t.name)}">Remove</button></li>`).join("")}</ul>`
        : `<p class="muted">No tables yet. Scan the room or add tables by hand.</p>`}
    </div>
    <button class="btn block" id="saveRoom" ${room.tables.length ? "" : "disabled"}>Save layout</button>
    <p><a href="#/staff" id="roomBack">Back to staff view</a></p>`;
  const img = document.getElementById("roomImg");
  img.onerror = () => { document.getElementById("roomMsg").textContent = "No camera picture yet: check the live camera in the staff view. You can still edit and save."; img.style.minHeight = "200px"; };
  document.getElementById("scanBtn").onclick = scanRoom;
  document.getElementById("addBtn").onclick = () => {
    room.tables.push({ id: null, name: `Table ${room.tables.length + 1}`, seats: 2, box: [0.4, 0.4, 0.6, 0.6] });
    viewRoom();
  };
  $view.querySelectorAll("[data-name]").forEach((el) => (el.oninput = () => { room.tables[+el.dataset.name].name = el.value; const lab = document.querySelector(`.zonebox[data-i="${el.dataset.name}"] .zlabel`); if (lab) lab.textContent = el.value; }));
  $view.querySelectorAll("[data-seats]").forEach((el) => (el.oninput = () => { room.tables[+el.dataset.seats].seats = +el.value; }));
  $view.querySelectorAll("[data-del]").forEach((b) => (b.onclick = () => { room.tables.splice(+b.dataset.del, 1); viewRoom(); }));
  document.getElementById("roomBack").onclick = () => { room = null; };
  document.getElementById("saveRoom").onclick = saveRoom;
  bindZoneDrag();
}

function zoneBoxHtml(t, i) {
  const [x0, y0, x1, y1] = t.box, c = ZONE_COLORS[i % ZONE_COLORS.length];
  return `<div class="zonebox" data-i="${i}" style="left:${x0 * 100}%;top:${y0 * 100}%;width:${(x1 - x0) * 100}%;height:${(y1 - y0) * 100}%;border-color:${c};background:${c}22">
    <span class="zlabel" style="background:${c}">${esc(t.name)}</span><span class="zhandle" style="background:${c}" aria-hidden="true"></span></div>`;
}

function bindZoneDrag() {
  const edit = document.getElementById("roomEdit");
  edit.querySelectorAll(".zonebox").forEach((el) => {
    el.onpointerdown = (ev) => {
      ev.preventDefault();
      const i = +el.dataset.i, t = room.tables[i], r = edit.getBoundingClientRect();
      const resize = ev.target.classList.contains("zhandle");
      const start = [ev.clientX, ev.clientY], b0 = t.box.slice();
      el.setPointerCapture(ev.pointerId);
      el.onpointermove = (m) => {
        const dx = (m.clientX - start[0]) / r.width, dy = (m.clientY - start[1]) / r.height;
        let [x0, y0, x1, y1] = b0;
        if (resize) { x1 = Math.min(1, Math.max(x0 + 0.03, x1 + dx)); y1 = Math.min(1, Math.max(y0 + 0.03, y1 + dy)); }
        else {
          const w = x1 - x0, h = y1 - y0;
          x0 = Math.min(1 - w, Math.max(0, x0 + dx)); y0 = Math.min(1 - h, Math.max(0, y0 + dy)); x1 = x0 + w; y1 = y0 + h;
        }
        t.box = [x0, y0, x1, y1];
        Object.assign(el.style, { left: `${x0 * 100}%`, top: `${y0 * 100}%`, width: `${(x1 - x0) * 100}%`, height: `${(y1 - y0) * 100}%` });
      };
      el.onpointerup = () => { el.onpointermove = null; };
    };
  });
}

async function scanRoom() {
  const btn = document.getElementById("scanBtn"), msg = document.getElementById("roomMsg");
  btn.disabled = true; btn.textContent = "Scanning…";
  msg.textContent = "Looking at the room for about 10 seconds. Keep people out of view. (The first scan also downloads the detector, 11 MB.)";
  try {
    const r = await api("/api/staff/room/scan", { method: "POST" });
    room = { img: staffImg(r.image), scanned: true, notes: r.notes || [],
             tables: r.tables.map((t) => ({ id: null, name: t.name, seats: t.seats, box: polyBox(t.zone), table_box: t.table_box })) };
    viewRoom();
  } catch (e) {
    msg.textContent = e.message; msg.className = "err"; btn.disabled = false; btn.textContent = "Scan room";
  }
}

async function saveRoom() {
  const btn = document.getElementById("saveRoom");
  btn.disabled = true;
  const tables = room.tables.map((t) => {
    const [x0, y0, x1, y1] = t.box.map((v) => Math.round(v * 10000) / 10000);
    return { id: t.id, name: t.name.trim() || "Table", seats: t.seats || 2, zone: [[x0, y0], [x1, y0], [x1, y1], [x0, y1]],
             table_box: t.table_box || null };
  });
  try {
    const r = await api("/api/staff/room", { method: "POST", body: JSON.stringify({ tables, source: room.scanned ? "room-scan" : "manual" }) });
    room = null;
    toast("Layout saved", `${r.tables.length} table${r.tables.length === 1 ? "" : "s"} · the camera updates within a minute`);
    await loadTables();
    location.hash = "#/staff";
  } catch (e) { toast("Couldn't save", e.message); btn.disabled = false; }
}

// ---- room test: an observer taps what is really at each table; the server scores the camera against it
const TRUTH_LABEL = { empty: "Empty", person: "Person", bag: "Bag only" };
const TRUTH_AS_STATE = { empty: "free", person: "occupied", bag: "away" };  // same colours as the camera states
let testData = null, testTimer = null, testFlushing = false, serverOffset = 0;

function mmss(s) { s = Math.max(0, Math.round(s)); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; }
function secs(v) { return v == null ? "—" : v >= 90 ? mmss(v) : `${v} s`; }
function testQueue() { try { return JSON.parse(localGet("testQueue") || "[]"); } catch { return []; } }
function setTestQueue(q) { localSet("testQueue", JSON.stringify(q)); }
function serverNow() { return Date.now() + serverOffset; }
function stopTestTimer() { if (testTimer) { clearInterval(testTimer); testTimer = null; } }
function csvLink(path) { return path + (path.includes("?") ? "&" : "?") + "token=" + encodeURIComponent(localGet("staffToken") || ""); }

async function syncClock() {
  try {
    const t0 = Date.now(); const r = await api("/api/time"); const t1 = Date.now();
    serverOffset = new Date(r.utc).getTime() + 500 - (t0 + t1) / 2;   // the server rounds to whole seconds
  } catch {}
}

// Taps are queued on the phone and sent in order, so a tap during a Wi-Fi drop is not lost.
async function flushTestQueue() {
  if (testFlushing) return;
  testFlushing = true;
  try {
    let q = testQueue();
    while (q.length) {
      const m = q[0];
      try {
        const saved = await api(`/api/staff/test/runs/${m.run}/marks`, { method: "POST", body: JSON.stringify(m) });
        if (testData && testData.active && testData.active.run.id === m.run && !saved.duplicate) testData.active.marks.push(saved);
      } catch (e) {
        if (/Failed to fetch|NetworkError|Load failed|\(5\d\d\)/i.test(e.message)) break;  // offline: try again later
        toast("Tap not saved", e.message);   // a real error (e.g. run discarded): drop it
      }
      q = testQueue(); q.shift(); setTestQueue(q);
    }
  } finally { testFlushing = false; updateTestLive(); }
}

function currentTruth(run) {
  const truth = {};
  for (const m of run.marks) truth[m.table_id] = { truth: m.truth, at: m.at };
  for (const m of testQueue().filter((x) => x.run === run.run.id)) truth[m.table_id] = { truth: m.truth, at: m.at };
  return truth;
}

// Live hint only (the real scoring happens on the server): does the camera agree with what's there?
function agreement(truth, camState, sinceMs) {
  const ok = { person: ["occupied"], bag: ["away", "abandoned"], empty: ["free", "away", "abandoned"] }[truth];
  if (ok.includes(camState)) return { cls: "good", text: "Camera agrees" };
  const wait = { person: 15, bag: 45, empty: 45 }[truth] * 1000;   // the camera's own timers + a little lag
  if (serverNow() - sinceMs < wait) return { cls: "", text: "Waiting for the camera…" };
  return { cls: "bad", text: "Camera disagrees" };
}

async function viewTest() {
  stopTestTimer();
  if (!localGet("staffToken")) return viewStaffLogin();
  try { testData = await api("/api/staff/test"); }
  catch (e) { localSet("staffToken", null); return viewStaffLogin("Please log in again."); }
  if (currentRoute() !== "test") return;
  await syncClock();
  const p = params();
  if (p.run) return viewTestResult(Number(p.run));
  if (testData.active) return viewTestLive();
  viewTestStart();
}

function viewTestStart() {
  const live = tables.filter((t) => t.id);
  const runs = testData.runs;
  $view.innerHTML = `<h1>Room test</h1>
    <p class="muted">One person watches the room and taps what is <b>really</b> at each table. SeatSaver compares it with the camera
      and works out state accuracy, wrong releases and time to detect.</p>
    <form class="card" id="testStart">
      <label for="scen">Scenario</label>
      <select id="scen">${testData.scenarios.map((s) => `<option value="${s.id}">${esc(s.name)}</option>`).join("")}</select>
      <p class="muted small" id="scenHow"></p>
      <label>Right now, at each table</label>
      ${live.length ? live.map((t) => `<div class="row spread tstart"><span><b>${esc(t.id)}</b> <span class="muted">${esc(t.name)}</span></span>
        <span class="seg">${Object.keys(TRUTH_LABEL).map((k) => `<label class="inline"><input type="radio" name="init-${esc(t.id)}" value="${k}" ${k === "empty" ? "checked" : ""}> ${TRUTH_LABEL[k]}</label>`).join("")}</span></div>`).join("")
        : `<p class="err">No tables are set up yet. Do <a href="#/room">Room setup</a> first.</p>`}
      <label for="notes">Notes (who, lights, anything unusual)</label><input id="notes" maxlength="500" placeholder="e.g. Ann + Ben, lights on">
      <button class="btn block" type="submit" ${live.length ? "" : "disabled"} style="margin-top:12px">Start run</button>
    </form>
    <div class="card"><div class="row spread"><h2 style="margin:0">Results</h2>
      ${runs.length ? `<a class="btn secondary" href="${csvLink("/api/staff/test/summary.csv")}">Download all (CSV)</a>` : ""}</div>
      ${runs.length ? `<table class="ev runs"><tr><th>Run</th><th>Scenario</th><th>Length</th><th>Accuracy</th><th>Wrong releases</th></tr>
        ${runs.map((r) => `<tr><td><a href="#/test?run=${r.id}">#${r.id}</a><br><span class="muted small">${dayTime(r.started_at)}</span></td>
          <td>${esc(r.scenario_name)}</td><td>${mmss(r.seconds)}</td><td><b>${r.summary.accuracy ?? "—"}%</b></td>
          <td>${r.summary.wrong_releases ? `<span class="pill bad">${r.summary.wrong_releases}</span>` : `<span class="pill good">0</span>`}</td></tr>`).join("")}</table>`
        : `<p class="muted">No runs yet.</p>`}</div>
    <p class="muted small">Camera timers from config.h: occupied after ${testData.timers.occupy_confirm} s, away after ${testData.timers.away_after} s,
      released ${testData.timers.leave_no_items / 60} min after leaving with everything or ${testData.timers.abandon_after / 60} min with items left.
      The camera may lag up to ${testData.tolerance_s} s. <a href="#/staff">Staff view</a></p>`;
  const scen = document.getElementById("scen"), how = document.getElementById("scenHow");
  const showHow = () => { const s = testData.scenarios.find((x) => x.id === scen.value); how.textContent = `${s.how}${s.expect ? " Expected: " + s.expect + "." : ""}`; };
  scen.onchange = showHow; showHow();
  document.getElementById("testStart").onsubmit = async (ev) => {
    ev.preventDefault();
    const initial = {};
    live.forEach((t) => { initial[t.id] = (document.querySelector(`input[name="init-${CSS.escape(t.id)}"]:checked`) || {}).value || "empty"; });
    try {
      await api("/api/staff/test/runs", { method: "POST", body: JSON.stringify({ scenario: scen.value, notes: document.getElementById("notes").value, initial }) });
      route();
    } catch (e) { toast("Couldn't start", e.message); }
  };
}

function viewTestLive() {
  const run = testData.active;
  $view.innerHTML = `<div id="testLive"><div class="card testhead"><div class="row spread">
      <div><b>${esc(run.run.scenario_name)}</b><br><span class="muted small">Run #${run.run.id}${run.run.notes ? " · " + esc(run.run.notes) : ""}</span></div>
      <div class="clock" id="tClock">0:00</div></div>
      <p id="tQueue" class="small"></p></div>
    <p class="muted small">Tap the moment something changes: someone sits down, stands up and goes, or leaves a bag.</p>
    <div id="tTables"></div>
    <div class="row-btns" style="margin:14px 0"><button class="btn secondary" id="tUndo">Undo last tap</button>
      <button class="btn" id="tStop">Stop run &amp; score</button></div>
    <p class="muted small"><a href="#" id="tDiscard">Discard this run</a> (nothing is kept)</p></div>`;
  const ids = Object.keys(run.tables);
  document.getElementById("tTables").innerHTML = ids.map((id) => `<div class="card ttable" data-t="${esc(id)}">
      <div class="row spread"><b>${esc(id)} <span class="muted">${esc(run.tables[id].name)}</span></b><span class="camchip"></span></div>
      <div class="truthbtns">${Object.keys(TRUTH_LABEL).map((k) => `<button type="button" class="tb s-${TRUTH_AS_STATE[k]}-soft" data-truth="${k}">${TRUTH_LABEL[k]}</button>`).join("")}</div>
      <p class="agree small"></p></div>`).join("");
  document.querySelectorAll(".ttable .tb").forEach((b) => (b.onclick = () => {
    const tid = b.closest(".ttable").dataset.t;
    const cur = currentTruth(run)[tid];
    if (cur && cur.truth === b.dataset.truth) return;
    if (navigator.vibrate) navigator.vibrate(30);
    const at = new Date(serverNow()).toISOString();
    setTestQueue([...testQueue(), { run: run.run.id, table_id: tid, truth: b.dataset.truth, at,
      client_id: `${run.run.id}-${tid}-${Date.now()}-${Math.random().toString(36).slice(2, 7)}` }]);
    updateTestLive(); flushTestQueue();
  }));
  document.getElementById("tUndo").onclick = async () => {
    if (testQueue().length) { toast("Still sending taps", "Try again in a moment."); flushTestQueue(); return; }
    try { const m = await api(`/api/staff/test/runs/${run.run.id}/undo`, { method: "POST" }); toast("Undone", `${m.table_id}: ${TRUTH_LABEL[m.truth]}`); await refreshTestRun(); }
    catch (e) { toast("Couldn't undo", e.message); }
  };
  document.getElementById("tStop").onclick = async () => {
    if (!confirm("Stop this run and score it?")) return;
    await flushTestQueue();
    if (testQueue().some((m) => m.run === run.run.id)) { toast("Taps still waiting", "Check the Wi-Fi, then stop again."); return; }
    try { await api(`/api/staff/test/runs/${run.run.id}/stop`, { method: "POST" }); location.hash = `#/test?run=${run.run.id}`; }
    catch (e) { toast("Couldn't stop", e.message); }
  };
  document.getElementById("tDiscard").onclick = async (ev) => {
    ev.preventDefault();
    if (!confirm("Discard this run? Its taps are deleted from the results.")) return;
    try { await api(`/api/staff/test/runs/${run.run.id}/discard`, { method: "POST" }); setTestQueue(testQueue().filter((m) => m.run !== run.run.id)); route(); }
    catch (e) { toast("Couldn't discard", e.message); }
  };
  updateTestLive();
  flushTestQueue();
  testTimer = setInterval(() => { if (currentRoute() !== "test") return stopTestTimer(); updateTestLive(); if (testQueue().length) flushTestQueue(); }, 1000);
}

async function refreshTestRun() {
  try { const d = await api("/api/staff/test"); if (d.active) { testData = d; updateTestLive(); } } catch {}
}

function updateTestLive() {
  if (currentRoute() !== "test" || !testData || !testData.active || !document.getElementById("testLive")) return;
  const run = testData.active;
  const clockEl = document.getElementById("tClock");
  if (clockEl) clockEl.textContent = mmss((serverNow() - new Date(run.run.started_at)) / 1000);
  const q = testQueue().filter((m) => m.run === run.run.id);
  const qEl = document.getElementById("tQueue");
  qEl.textContent = q.length ? `${q.length} tap${q.length === 1 ? "" : "s"} waiting to send (no connection?)` : "";
  qEl.className = q.length ? "small err" : "small";
  const truth = currentTruth(run);
  document.querySelectorAll(".ttable").forEach((card) => {
    const id = card.dataset.t, t = tables.find((x) => x.id === id), cur = truth[id];
    const st = t ? (t.camera_state || t.state) : "free";
    const chip = card.querySelector(".camchip");
    chip.className = `camchip s-${st}`;
    chip.textContent = `Camera: ${STATE_LABEL[st] || st}`;
    card.querySelectorAll(".tb").forEach((b) => b.setAttribute("aria-pressed", String(!!cur && b.dataset.truth === cur.truth)));
    const a = cur ? agreement(cur.truth, st, new Date(cur.at).getTime()) : { cls: "", text: "" };
    const el = card.querySelector(".agree");
    el.className = `agree small ${a.cls}`;
    el.textContent = a.text;
  });
}

const LANE_COLORS = { free: "var(--free)", occupied: "var(--occupied)", away: "var(--away)", abandoned: "var(--abandoned)" };
function timelineSvg(t, total) {
  const x = (v) => (v / total) * 1000;
  const strip = (name, segs) => `<div class="tl-row"><span class="tl-name">${name}</span><svg viewBox="0 0 1000 20" preserveAspectRatio="none" role="img" aria-label="${name}">${
    segs.map(([a, b, v]) => `<rect x="${x(a).toFixed(1)}" y="0" width="${Math.max(1.5, x(b) - x(a) - 1.5).toFixed(1)}" height="20" fill="${LANE_COLORS[v]}"><title>${name}: ${STATE_LABEL[v] || v} ${mmss(a)}–${mmss(b)}</title></rect>`).join("")}${
    name === "Camera" ? t.wrong_releases.map((w) => `<rect x="${(x(w.t) - 3).toFixed(1)}" y="0" width="6" height="20" fill="#111"><title>Wrong release at ${mmss(w.t)}</title></rect>`).join("") : ""}</svg></div>`;
  const wrong = t.wrong_spans.length ? `<div class="tl-row thin"><span class="tl-name err">Camera wrong</span><svg viewBox="0 0 1000 6" preserveAspectRatio="none">${
    t.wrong_spans.map(([a, b]) => `<rect x="${x(a).toFixed(1)}" y="0" width="${Math.max(3, x(b) - x(a)).toFixed(1)}" height="6" fill="#c62828"><title>Camera wrong ${mmss(a)}–${mmss(b)}</title></rect>`).join("")}</svg></div>` : "";
  const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => `<span style="left:${f * 100}%">${mmss(f * total)}</span>`).join("");
  return `<div class="tl">${strip("Really there", t.segments.truth.map(([a, b, v]) => [a, b, TRUTH_AS_STATE[v]]))}${strip("Perfect camera", t.segments.ideal)}${strip("Camera", t.segments.camera)}${wrong}
    <div class="tl-row thin"><span></span><div class="tl-ticks">${ticks}</div></div></div>`;
}

async function viewTestResult(id) {
  let r;
  try { r = await api(`/api/staff/test/runs/${id}`); } catch (e) { $view.innerHTML = `<h1>Room test</h1><p class="err">${esc(e.message)}</p><a href="#/test">Back</a>`; return; }
  if (currentRoute() !== "test") return;
  const s = r.summary, run = r.run;
  const tile = (big, label, sub = "") => `<div class="tile"><div class="tval">${big}</div><div class="tlab">${label}</div>${sub ? `<div class="muted small">${sub}</div>` : ""}</div>`;
  const det = (k, label) => s[k].n ? tile(secs(s[k].mean_s), label, `expected ${secs(s[k].expected_s)} · ${s[k].ok}/${s[k].n} on time`) : "";
  const ids = Object.keys(r.tables);
  $view.innerHTML = `<h1>Run #${run.id} · ${esc(run.scenario_name)}</h1>
    <p class="muted">${dayTime(run.started_at)} · ${mmss(run.seconds)} long${run.active ? " · <b>still running</b>" : ""}${run.notes ? " · " + esc(run.notes) : ""}</p>
    <div class="tiles">
      ${tile(`${s.accuracy ?? "—"}%`, "State accuracy", `${ids.length} table${ids.length === 1 ? "" : "s"}, ±${r.tolerance_s} s`)}
      ${tile(String(s.wrong_releases), "Wrong releases", s.wrong_releases ? "seat released while someone had it" : "none")}
      ${det("sit", "Sit → occupied")}${det("leave_away", "Leave → away")}${det("leave_release", "Leave → released")}
      ${s.missed_releases ? tile(String(s.missed_releases), "Missed releases", "seat not given back in time") : ""}
    </div>
    <div class="legend">${["free", "occupied", "away", "abandoned"].map((k) => `<span style="--c:${LANE_COLORS[k]}">${STATE_LABEL[k]}</span>`).join("")}
      <span class="muted" style="--c:transparent">Really there: Empty = free, Person = occupied, Bag only = away</span></div>
    ${ids.map((id) => { const t = r.tables[id]; return `<div class="card"><div class="row spread"><b>${esc(id)} <span class="muted">${esc(t.name)}</span></b>
        <span class="pill ${t.accuracy >= 95 ? "good" : t.accuracy >= 85 ? "warn" : "bad"}">${t.accuracy}% right</span></div>
        ${timelineSvg(t, run.seconds)}
        ${t.detections.length ? `<table class="ev"><tr><th>At</th><th>Change</th><th>Camera</th><th>Expected</th><th></th></tr>
          ${t.detections.map((d) => `<tr><td>${mmss(d.t)}</td><td>${esc(d.label)}</td><td>${d.actual_s == null ? "not seen" : secs(d.actual_s)}</td>
            <td>${d.expected_s == null ? "none" : secs(d.expected_s)}</td><td>${d.ok ? '<span class="pill good">ok</span>' : '<span class="pill bad">off</span>'}</td></tr>`).join("")}</table>` : `<p class="muted small">No changes tapped at this table.</p>`}
        ${t.wrong_releases.map((w) => `<p class="err small">Wrong release at ${mmss(w.t)}: camera said ${esc(w.camera)} while really ${esc(TRUTH_LABEL[w.truth])}.</p>`).join("")}
      </div>`; }).join("")}
    <div class="row-btns" style="margin:12px 0">
      <a class="btn secondary" href="${csvLink(`/api/staff/test/runs/${run.id}.csv`)}">This run, second by second (CSV)</a>
      <a class="btn secondary" href="${csvLink("/api/staff/test/summary.csv")}">All runs (CSV)</a>
      <a class="btn" href="#/test">${run.active ? "Back to the run" : "New run"}</a></div>
    <p class="muted small">"Perfect camera" = what the board would show with no detection mistakes, using its own timers.
      The camera counts as right while it matches the perfect camera, allowing ${r.tolerance_s} s of lag.</p>`;
}

// ---- staff: the address phones use + the static table QR cards
let phoneAddr = null;
async function loadAddressCard(data) {
  const card = document.getElementById("addrCard");
  if (!card) return;
  let a = data;
  if (!a) { try { a = await api("/api/staff/address"); } catch (e) { card.innerHTML = `<h2 style="margin-top:0">Phone address</h2><p class="err">${esc(e.message)}</p>`; return; } }
  phoneAddr = a;
  const q = a.qr, tok = encodeURIComponent(localGet("staffToken") || "");
  const qrState = !a.qr_target ? `<p class="err"><b>This laptop has no Wi-Fi address yet.</b> Phones and QR cards need it: connect the laptop to the Wi-Fi (then restart start_all).</p>`
    : !q.base ? `<p class="err">No table QR cards yet.</p>`
    : q.matches ? `<p class="small"><span class="pill good">Match</span> The table QR cards (${q.tables.map(esc).join(", ")}) point to this address.</p>`
    : `<p class="err small"><b>The table QR cards point to ${esc(q.base)}</b>, but phones should now use ${esc(a.qr_target || "?")}. Phones scanning them won't connect.
       ${a.public_fixed ? "Make new cards for the public address and print them." : "Join the same Wi-Fi as before (or fix this computer's IP), or make new cards and print them."}</p>`;
  card.innerHTML = `<h2 style="margin-top:0">Phone address</h2>
    <p class="muted small" style="margin-bottom:4px">${a.public_fixed ? "Phones on <b>any network</b> (mobile data, other Wi-Fi) open:" : a.https ? "Phones open (temporary public address):" : "Phones on the same Wi-Fi open:"}</p>
    <div class="addr" id="addrMain">${esc(a.phones)}</div>
    ${a.public_fixed ? `<p class="muted small">Public address from Tailscale: the same every start. The camera board and this computer stay on the same Wi-Fi (${esc(a.lan || "?")}).</p>`
      : a.https && a.lan ? `<p class="muted small">Same Wi-Fi also works: <b>${esc(a.lan)}</b> (the https address changes every start)</p>` : ""}
    <ul class="list small">
      <li><span>Customers</span><span>scan a table card, or open the address</span></li>
      <li><span>Waiters</span><b class="mono">${esc(a.waiter)}</b></li>
      <li><span>Staff on a phone</span><b class="mono">${esc(a.staff)}</b></li>
    </ul>
    <div class="row-btns"><button class="btn secondary" id="copyAddr">Copy address</button><button class="btn secondary" id="copyWaiter">Copy waiter link</button></div>
    <h2>Table QR cards</h2>
    ${qrState}
    ${q.missing.length ? `<p class="err small">No card yet for: ${q.missing.map(esc).join(", ")}.</p>` : ""}
    ${(q.extra || []).length ? `<p class="muted small">Cards for tables no longer in the room: ${q.extra.map(esc).join(", ")}. New cards are made only for the room's tables.</p>` : ""}
    ${q.tables.length ? `<div class="qrgrid">${q.tables.map((t) => `<figure><img src="/api/staff/qr/${encodeURIComponent(t)}.png?token=${tok}&v=${encodeURIComponent(q.made_at || "")}" alt="QR code for table ${esc(t)}" width="120" height="120"><figcaption>${esc(t)}</figcaption></figure>`).join("")}</div>` : ""}
    <div class="row-btns">
      ${q.pdf ? `<a class="btn secondary" href="/api/staff/qr/table-cards.pdf?token=${tok}&v=${encodeURIComponent(q.made_at || "")}" target="_blank" rel="noopener">Open cards to print (PDF)</a>` : ""}
      ${!a.qr_target || (q.matches && !q.missing.length && !(q.extra || []).length) ? "" : `<button class="btn" id="remakeQr">Make new QR cards for ${esc(a.qr_target)}</button>`}
    </div>
    <p class="muted small">The cards are static: starting SeatSaver never changes them${q.made_at ? ` (made ${new Date(q.made_at).toLocaleDateString()})` : ""}.</p>`;
  const copy = (text) => navigator.clipboard.writeText(text).then(() => toast("Copied", text), () => toast("Copy this", text));
  document.getElementById("copyAddr").onclick = () => copy(a.phones);
  document.getElementById("copyWaiter").onclick = () => copy(a.waiter);
  const rb = document.getElementById("remakeQr");
  if (rb) rb.onclick = async () => {
    if (q.base && !q.matches && !window.confirm(`Make new cards for ${a.qr_target}? The printed cards (pointing to ${q.base}) will need replacing.`)) return;
    rb.disabled = true; rb.textContent = "Making the cards…";
    try { const r = await api("/api/staff/qr/remake", { method: "POST", body: "{}" }); toast("New QR cards made", "Print them: Open cards to print"); loadAddressCard(r); }
    catch (e) { toast("Couldn't make the cards", e.message); rb.disabled = false; }
  };
}

// ---- tip system (step 15): waiter phone page, customer checkout + review, admin tips view
const DUTY_SHORT = { 1: "Water", 2: "Order", 3: "Food / drinks", 4: "Refill", 5: "Clear plates", 6: "Clean table", 7: "Bill", 8: "Special request", 9: "Fix a problem" };
// Drawn icons (SVG) for the star rating and the thank-you tick.
const STAR_SVG = '<svg viewBox="0 0 24 24" width="32" height="32" aria-hidden="true"><path fill="currentColor" d="M12 2.5l2.9 6.2 6.8.7-5.1 4.6 1.4 6.7L12 17.3l-6 3.4 1.4-6.7-5.1-4.6 6.8-.7z"/></svg>';
const TICK_SVG = '<svg viewBox="0 0 24 24" width="30" height="30" aria-hidden="true"><path fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" d="M5 12.5l4.5 4.5L19 7.5"/></svg>';
const LOG_STATUS = { pending: ["Checking…", ""], confirmed: ["Camera confirmed", "good"], flagged: ["No camera visit", "bad"], counted: ["Counted by admin", "good"], dismissed: ["Dismissed", "bad"] };
let waiterData = null, waiterPick = { table: null, duties: [] }, dutyFlushing = false, waiterOffline = false;

function waiterToken() { return localGet("waiterToken"); }
async function waiterApi(path, opts = {}) { return api(path, { ...opts, headers: { "X-Waiter-Token": waiterToken() || "" } }); }
function dutyQueue() { try { return JSON.parse(localGet("dutyQueue") || "[]"); } catch { return []; } }
function setDutyQueue(q) { localSet("dutyQueue", JSON.stringify(q)); }

// Taps are queued on the phone and sent in order, so a log made during a Wi-Fi drop is not lost.
async function flushDutyQueue() {
  if (dutyFlushing || !waiterToken()) return;
  dutyFlushing = true;
  try {
    let q = dutyQueue();
    while (q.length) {
      try { await waiterApi("/api/waiter/logs", { method: "POST", body: JSON.stringify(q[0]) }); }
      catch (e) {
        if (/Failed to fetch|NetworkError|Load failed|\(5\d\d\)/i.test(e.message)) break;
        if (/Waiter login/.test(e.message)) { localSet("waiterToken", null); break; }
        toast("Log not saved", e.message);
      }
      q = dutyQueue(); q.shift(); setDutyQueue(q);
    }
  } finally { dutyFlushing = false; }
}

async function viewWaiter() {
  const qt = params().table;   // from a scanned table QR card
  if (qt) { waiterPick = { table: qt, duties: [] }; history.replaceState(null, "", "#/waiter"); }
  if (!waiterToken()) return viewWaiterLogin();
  await flushDutyQueue();
  try { waiterData = await waiterApi("/api/waiter/me"); waiterOffline = false; }
  catch (e) {
    if (/Waiter login/i.test(e.message)) { localSet("waiterToken", null); return viewWaiterLogin("Please log in again."); }
    waiterOffline = true;   // no connection: keep working from the last data; taps wait in the queue
    if (!waiterData) { $view.innerHTML = `<h1>Waiter log</h1><div class="card err">Can't reach the server. Check the Wi-Fi.</div>`; return; }
  }
  if (currentRoute() !== "waiter") return;
  drawWaiter();
}

function viewWaiterLogin(message = "") {
  $view.innerHTML = `<h1>Waiter log</h1><form class="card" id="wLogin">
      <p class="muted" style="margin-top:0">Log what you do at each table with a few taps. The admin gives you your name and PIN.</p>
      <label for="wn">Name</label><input id="wn" autocomplete="username" autocapitalize="words" required>
      <label for="wp">PIN</label><input id="wp" type="password" inputmode="numeric" maxlength="6" autocomplete="current-password" required>
      <p id="wMsg" class="${message ? "err" : ""}">${esc(message)}</p>
      <button class="btn block" type="submit">Log in</button></form>
    <p class="muted small">Wear your orange shirt: the camera uses it to confirm your table visits.</p>`;
  document.getElementById("wLogin").onsubmit = async (ev) => {
    ev.preventDefault();
    try {
      const r = await api("/api/waiter/login", { method: "POST", body: JSON.stringify({ name: document.getElementById("wn").value, pin: document.getElementById("wp").value }) });
      localSet("waiterToken", r.token); toast(`Hi, ${r.waiter.name}`); route();
    } catch (e) { const m = document.getElementById("wMsg"); m.textContent = e.message; m.className = "err"; }
  };
}

function drawWaiter() {
  const d = waiterData, p = waiterPick;
  if (p.table && !d.tables.some((t) => t.id === p.table)) p.table = null;
  const queued = dutyQueue();
  const c = d.card;
  $view.innerHTML = `<div class="row spread"><h1 style="margin-bottom:4px">Waiter log</h1><span class="muted">Signed in as <b class="orange">${esc(d.waiter.name)}</b></span></div>
    ${waiterOffline ? `<p class="err small">No connection: your taps are kept on this phone and sent when the Wi-Fi is back.</p>` : ""}
    ${d.camera.active ? "" : `<p class="muted small">The camera check isn't running right now; your logs are confirmed when it is.</p>`}
    ${(d.to_log || []).length ? `<div class="card remind"><h2 style="margin-top:0">Nothing logged yet</h2>
      <p class="small" style="margin-top:0">These tables checked in and nobody has logged a duty. Log what you've done so the customer sees it at checkout.</p>
      <div class="chips">${d.to_log.map((x) => `<button type="button" class="chip" data-remind="${esc(x.table_id)}">${esc(x.table_id)}<small>${x.minutes} min</small></button>`).join("")}</div></div>` : ""}
    <div class="card">
      <label style="margin-top:0">Table <span class="small">(tap it, or scan the table's QR card)</span></label>
      <div class="chips" id="wTables">${d.tables.map((t) => `<button type="button" class="chip${p.table === t.id ? " on" : ""}" data-t="${esc(t.id)}" aria-pressed="${p.table === t.id}">${esc(t.id)}<small>${esc(t.name)}</small></button>`).join("") || `<span class="muted">No tables set up yet.</span>`}</div>
      <label>Duty</label>
      <div class="keypad" id="wKeys">${Object.keys(d.duties).map((n) => `<button type="button" class="key${p.duties.includes(Number(n)) ? " on" : ""}" data-n="${n}" aria-pressed="${p.duties.includes(Number(n))}"><b>${n}</b><small>${esc(DUTY_SHORT[n])}</small></button>`).join("")}</div>
      <p id="wSel" class="wsel">${p.table ? `<b>${esc(p.table)}</b> · ` : "Pick a table, "}${p.duties.length ? p.duties.map((n) => `${n} ${esc(d.duties[n])}`).join(", ") : "then one or more duties"}</p>
      <button class="btn block" id="wSave" ${p.table && p.duties.length ? "" : "disabled"}>Save</button>
      ${queued.length ? `<p class="err small">${queued.length} log${queued.length === 1 ? "" : "s"} waiting to send (no connection?)</p>` : ""}
    </div>
    <div class="card"><h2 style="margin-top:0">Your log today</h2>
      ${d.logs.length ? `<ul class="list">${d.logs.map((l) => { const [txt, cls] = LOG_STATUS[l.status] || [l.status, ""];
        return `<li><span><b>${hhmm(l.logged_at)}</b> · ${esc(l.table_id)} · ${l.duties.join(" ")}<br><span class="muted small">${l.duty_names.map(esc).join(", ")}</span></span><span class="pill ${cls}">${txt}</span></li>`; }).join("")}</ul>`
        : `<p class="muted">Nothing yet.</p>`}</div>
    <div class="card"><h2 style="margin-top:0">Your card today</h2>
      <ul class="list"><li><span>Tables served</span><b>${c.tables}</b></li><li><span>Camera-confirmed visits</span><b>${c.confirmed_visits}</b></li>
        <li><span>First visit, average</span><b>${c.first_visit_avg_min == null ? "—" : c.first_visit_avg_min + " min"}</b></li>
        <li><span>Tips</span><b>NT$${c.tips_twd}${c.left_avg_pct != null ? ` · avg ${c.left_avg_pct}%` : ""}</b></li>
        <li><span>Reviews</span><b>${c.reviews ? `${c.stars_avg} / 5 (${c.reviews})` : "—"}</b></li>
        <li><span>Flagged logs</span><b>${c.flagged}</b></li></ul>
      ${c.comments.length ? `<p class="muted small">${c.comments.map((x) => `${x.stars ? x.stars + "/5" : ""} ${esc([...(x.tags || []), x.comment || ""].filter(Boolean).join(" · "))}`).join("<br>")}</p>` : ""}
    </div>
    <p class="muted small">Duty numbers: ${Object.entries(d.duties).map(([n, v]) => `${n} ${esc(v)}`).join(" · ")}. <a href="#/waiter" id="wOut">Log out</a></p>`;
  document.querySelectorAll("#wTables .chip").forEach((b) => (b.onclick = () => { p.table = p.table === b.dataset.t ? null : b.dataset.t; drawWaiter(); }));
  document.querySelectorAll("[data-remind]").forEach((b) => (b.onclick = () => { p.table = b.dataset.remind; drawWaiter(); document.getElementById("wKeys").scrollIntoView({ behavior: "smooth", block: "center" }); }));
  document.querySelectorAll("#wKeys .key").forEach((b) => (b.onclick = () => {
    const n = Number(b.dataset.n); p.duties = p.duties.includes(n) ? p.duties.filter((x) => x !== n) : [...p.duties, n].sort((a, b) => a - b);
    if (navigator.vibrate) navigator.vibrate(20); drawWaiter();
  }));
  document.getElementById("wSave").onclick = async () => {
    const entry = { table_id: p.table, duties: p.duties, at: new Date().toISOString(), client_id: `${d.waiter.id}-${Date.now()}-${Math.random().toString(36).slice(2, 7)}` };
    setDutyQueue([...dutyQueue(), entry]);
    toast("Saved", `${p.table} · ${p.duties.join(" ")}`);
    waiterPick = { table: p.table, duties: [] };
    await flushDutyQueue();
    viewWaiter();
  };
  document.getElementById("wOut").onclick = (ev) => { ev.preventDefault(); localSet("waiterToken", null); waiterData = null; viewWaiterLogin(); };
}

// ---- customer checkout: who served, what was done, suggested tip, review
let checkoutState = null;

async function viewCheckout() {
  if (!token()) { $view.innerHTML = `<h1>Check out</h1>${loginHtml()}`; bindLogin(location.hash); return; }
  const id = Number(params().session);
  let t;
  try { t = await api(`/api/sessions/${id}/tip`); } catch (e) { $view.innerHTML = `<h1>Check out</h1><div class="card err">${esc(e.message)}</div>`; return; }
  if (currentRoute() !== "checkout") return;
  if (t.checked_out) { $view.innerHTML = `<h1>Check out</h1><div class="card">You've already checked out this visit. Thank you!</div><a class="btn" href="#/me">Seat points</a>`; return; }
  checkoutState = { t, pct: t.suggested_pct, custom: null, stars: 0, tags: [], bill: t.bill_hint_twd || "" };
  drawCheckout();
}

function tipAmount(pct, bill) { return bill ? Math.round((bill * pct) / 100) : null; }

function drawCheckout() {
  const st = checkoutState, t = st.t;
  const table = tables.find((x) => x.id === t.table_id);
  const names = t.served_by.map((x) => x.name);
  const bill = Number(st.bill) || 0;
  const opts = t.options || [];
  const team = !t.served;                 // nothing logged: the tip goes to the team
  $view.innerHTML = `<h1>Check out · ${esc(table ? table.name : t.table_id)}</h1>
    <div class="card">
      ${t.served ? `<p style="margin-top:0">Served by <b class="orange">${names.map(esc).join(" & ")}</b></p>
        <ul class="duties">${t.duties.map((d) => `<li>${esc(d.words)}${d.count > 1 ? ` <span class="muted">×${d.count}</span>` : ""}</li>`).join("")}</ul>`
        : `<p style="margin-top:0">No duties were logged for your table, so the suggestion is the standard tip. It goes to the team.</p>`}
      ${t.session.ended_at ? "" : `<p class="muted small">Checking out also releases your table and gives you your seat points.</p>`}
    </div>
    ${t.suggested_pct != null ? `<div class="card">
      <label for="bill" style="margin-top:0">Bill (NT$)</label>
      <input id="bill" type="number" inputmode="numeric" min="1" max="100000" placeholder="Amount on your receipt" value="${esc(st.bill)}">
      <h2>Suggested tip: ${t.suggested_pct}%</h2>
      ${(team ? t.reasons.slice(1) : t.reasons).length ? `<p class="muted small">${(team ? t.reasons.slice(1) : t.reasons).map(esc).join(" · ")}</p>` : `<p class="muted small">${team ? "Standard tip for the team." : "Standard service."}</p>`}
      <div class="tipopts" id="tipOpts">
        ${opts.map((p) => `<button type="button" class="topt${st.custom == null && st.pct === p ? " on" : ""}${p === t.suggested_pct ? " sug" : ""}" data-p="${p}">
          <b>${p}%</b><small>${bill ? "NT$" + tipAmount(p, bill) : p === t.suggested_pct ? "suggested" : "&nbsp;"}</small></button>`).join("")}
        <button type="button" class="topt${st.custom != null ? " on" : ""}" data-p="custom"><b>Other</b><small>NT$</small></button>
        <button type="button" class="topt${st.custom == null && st.pct === 0 ? " on" : ""}" data-p="0"><b>No tip</b><small>&nbsp;</small></button>
      </div>
      <div id="customBox" ${st.custom != null ? "" : "hidden"}><label for="custom">Tip amount (NT$)</label>
        <input id="custom" type="number" inputmode="numeric" min="0" max="10000" value="${st.custom ?? ""}"></div>
      <p class="muted small">Tipping is always optional. All of it goes to ${team ? "the team" : names.length > 1 ? "your servers" : esc(names[0])}.</p>
    </div>` : ""}
    <div class="card"><h2 style="margin-top:0">How was the service?</h2>
      <div class="stars" id="stars" role="radiogroup" aria-label="Stars">${[1, 2, 3, 4, 5].map((n) => `<button type="button" role="radio" aria-checked="${st.stars === n}" aria-label="${n} star${n > 1 ? "s" : ""}" class="${n <= st.stars ? "on" : ""}" data-s="${n}">${STAR_SVG}</button>`).join("")}</div>
      <div class="chips" id="tags">${t.tags.map((g) => `<button type="button" class="chip small${st.tags.includes(g) ? " on" : ""}" data-g="${esc(g)}" aria-pressed="${st.tags.includes(g)}">${esc(g)}</button>`).join("")}</div>
      <label for="comment">Comment (optional)</label><input id="comment" maxlength="200" placeholder="Anything you'd like to tell ${names.length ? esc(names[0]) : "the staff"}" value="${esc(st.comment || "")}">
      <p class="muted small">Your review helps the café suggest fairer tips.</p>
    </div>
    <p id="coMsg"></p>
    <button class="btn block" id="coSend">Send tip and review</button>`;
  const billEl = document.getElementById("bill");
  if (billEl) billEl.oninput = () => { st.bill = billEl.value; document.querySelectorAll("#tipOpts .topt").forEach((b) => {
    const p = Number(b.dataset.p); const sm = b.querySelector("small");
    if (!isNaN(p) && p > 0) sm.innerHTML = Number(st.bill) ? "NT$" + tipAmount(p, Number(st.bill)) : (p === t.suggested_pct ? "suggested" : "&nbsp;"); }); };
  document.querySelectorAll("#tipOpts .topt").forEach((b) => (b.onclick = () => {
    if (b.dataset.p === "custom") { st.custom = st.custom ?? ""; } else { st.custom = null; st.pct = Number(b.dataset.p); }
    keepCheckoutInputs(); drawCheckout();
  }));
  const customEl = document.getElementById("custom");
  if (customEl) customEl.oninput = () => { st.custom = customEl.value; };
  document.querySelectorAll("#stars button").forEach((b) => (b.onclick = () => { st.stars = Number(b.dataset.s); keepCheckoutInputs(); drawCheckout(); }));
  document.querySelectorAll("#tags .chip").forEach((b) => (b.onclick = () => {
    const g = b.dataset.g; st.tags = st.tags.includes(g) ? st.tags.filter((x) => x !== g) : [...st.tags, g]; keepCheckoutInputs(); drawCheckout();
  }));
  document.getElementById("coSend").onclick = sendCheckout;
}

function keepCheckoutInputs() {
  const st = checkoutState;
  const c = document.getElementById("comment"); if (c) st.comment = c.value;
  const b = document.getElementById("bill"); if (b) st.bill = b.value;
}

async function sendCheckout() {
  keepCheckoutInputs();
  const st = checkoutState, t = st.t, msg = document.getElementById("coMsg");
  const body = { stars: st.stars || null, tags: st.tags, comment: st.comment || "" };
  const bill = Number(st.bill) || null;
  if (bill) body.bill_twd = bill;
  if (t.suggested_pct != null) {
    if (st.custom != null) { if (st.custom === "" || isNaN(Number(st.custom))) { msg.textContent = "Enter the tip amount, or pick an option."; msg.className = "err"; return; } body.tip_twd = Math.round(Number(st.custom)); }
    else if (st.pct > 0) { if (!bill) { msg.textContent = "Enter the bill so we can work out the tip, or tip an amount with Other."; msg.className = "err"; return; } body.tip_pct = st.pct; }
    else body.tip_twd = 0;
  }
  const btn = document.getElementById("coSend"); btn.disabled = true;
  try {
    const r = await api(`/api/sessions/${t.session.id}/checkout`, { method: "POST", body: JSON.stringify(body) });
    const c = r.checkout, names = t.served_by.map((x) => x.name);
    await loadMe(); await loadTables();
    $view.innerHTML = `<div class="card thanks"><div class="tick" aria-hidden="true">${TICK_SVG}</div><h1>Thank you!</h1>
      ${c.tip_twd ? `<p>${names.length ? esc(names.join(" & ")) + (names.length > 1 ? " get" : " gets") : "The team gets"} your tip of <b>NT$${c.tip_twd}</b>${c.tip_pct != null ? ` (${c.tip_pct}%)` : ""}.</p>` : `<p>Your review was sent.</p>`}
      ${r.left ? `<p class="muted">Table released · +${r.left.total} seat points</p>` : ""}
      <p class="muted small">Your review helps the next suggestions.</p>
      <a class="btn" href="#/me">Seat points</a></div>`;
  } catch (e) { msg.textContent = e.message; msg.className = "err"; btn.disabled = false; }
}

// ---- admin: tips per table, waiter cards, flagged logs, detector, model, waiters
async function viewTips() {
  if (!localGet("staffToken")) return viewStaffLogin();
  let d, live;
  try { [d, live, phoneAddr] = await Promise.all([api("/api/staff/tips"), api("/api/staff/waiters/live"), api("/api/staff/address").catch(() => phoneAddr)]); }
  catch (e) { localSet("staffToken", null); return viewStaffLogin("Please log in again."); }
  if (currentRoute() !== "tips") return;
  const m = d.model, r = d.rules;
  const tname = (id) => (tables.find((t) => t.id === id) || {}).name || id;
  $view.innerHTML = `<h1>Tips</h1>
    <div class="card"><div class="row spread"><h2 style="margin:0">Waiter camera check</h2><span class="pill ${live.active ? "good" : "warn"}">${live.active ? "Running" : "Not running"}</span></div>
      <p class="muted small">${esc(live.message)}${live.active ? ` · ${live.fps} checks/s` : ""} · orange shirt = ${Math.round(live.threshold * 100)}%+ orange shoulders</p>
      ${live.people.length ? `<ul class="list">${live.people.map((p) => `<li><span>Person ${p.id}${p.table ? ` · at ${esc(p.table)}` : ""}</span>
        <span><span class="muted small">${Math.round(p.share * 100)}% orange</span> <span class="pill ${p.waiter ? "orangepill" : ""}">${p.waiter ? "Waiter" : "Customer"}</span></span></li>`).join("")}</ul>` : ""}
      ${live.holds.length ? `<p class="small">Waiter-only, seat state kept: ${live.holds.map((h) => esc(h.table_id)).join(", ")}</p>` : ""}
    </div>
    <h2>Tables now</h2>
    ${d.tables.length ? d.tables.map((t) => `<div class="card"><div class="row spread"><b>${esc(tname(t.table_id))}</b>
        <span class="pill ${t.served ? "good" : "warn"}">${t.served ? `Suggested ${t.suggested_pct}%` : `Nothing logged · team ${t.suggested_pct}%`}</span></div>
        <p class="muted small">Checked in ${hhmm(t.started_at)}${t.served_by.length ? ` · ${t.served_by.map((x) => esc(x.name)).join(", ")}` : ""} · ${t.confirmed_visits} confirmed visit${t.confirmed_visits === 1 ? "" : "s"}${t.first_visit_min != null ? ` · first after ${t.first_visit_min} min` : ""}</p>
        ${t.duties.length ? `<p class="small">Duties: ${t.duties.map((x) => `${x.n} ${esc(x.name)}${x.count > 1 ? " ×" + x.count : ""}`).join(" · ")}</p>` : ""}
        ${t.reasons.length ? `<p class="small muted">${t.reasons.map(esc).join(" · ")}</p>` : ""}
        ${t.pending_logs ? `<p class="small muted">${t.pending_logs} log(s) waiting for the camera</p>` : ""}</div>`).join("")
      : `<div class="card muted">No one is checked in.</div>`}
    ${d.team_tips.length ? `<div class="card"><h2 style="margin-top:0">Tips for the team</h2>
      <p class="muted small" style="margin-top:0">Left when no waiter's duties were logged for the table. Give each one to the waiter who served (it then counts on their card; it isn't used for learning).</p>
      <ul class="list">${d.team_tips.map((c) => `<li><span><b>${hhmm(c.created_at)}</b> · ${esc(c.table_id)} · NT$${c.tip_twd}${c.tip_pct != null ? ` (${c.tip_pct}%)` : ""}${c.stars ? " · " + c.stars + "/5 stars" : ""}</span>
        <span class="row-btns"><select data-assignsel="${c.id}" aria-label="Waiter">${d.all_waiters.filter((w) => w.active).map((w) => `<option value="${w.id}">${esc(w.name)}</option>`).join("")}</select>
        <button class="btn secondary" data-assign="${c.id}" ${d.all_waiters.some((w) => w.active) ? "" : "disabled"}>Give</button></span></li>`).join("")}</ul></div>` : ""}
    <h2>Waiters today</h2>
    ${d.waiters.length ? `<div class="tiles">${d.waiters.map((w) => `<div class="tile"><div class="tlab orange">${esc(w.name)}</div>
      <div class="small">${w.tables} table${w.tables === 1 ? "" : "s"} · ${w.confirmed_visits} confirmed visits · first visit avg ${w.first_visit_avg_min ?? "—"} min</div>
      <div class="small">Tips: suggested ${w.suggested_avg_pct ?? "—"}% · left ${w.left_avg_pct ?? "—"}% · NT$${w.tips_twd}</div>
      <div class="small">${w.reviews ? `${w.stars_avg} / 5 (${w.reviews})` : "No reviews"} · ${w.flagged} flagged</div></div>`).join("")}</div>`
      : `<div class="card muted">Add waiters below. Each one logs in on their own phone at <b>${esc(waiterLink())}</b>.</div>`}
    <div class="card"><h2 style="margin-top:0">Flagged logs</h2>
      ${d.flagged.length ? `<ul class="list">${d.flagged.map((f) => `<li><span><b>${hhmm(f.logged_at)}</b> · ${esc(f.waiter_name)} · ${esc(f.table_id)} · ${f.duties.map((n, i) => `${n} ${esc(f.duty_names[i])}`).join(", ")}<br>
        <span class="muted small">${f.reason === "camera_off" ? "Camera check wasn't running" : `No camera visit within ±${r.match_minutes} min`}</span></span>
        <span class="row-btns"><button class="btn secondary" data-count="${f.id}">Count it</button><button class="btn secondary" data-dismiss="${f.id}">Dismiss</button></span></li>`).join("")}</ul>`
        : `<p class="muted">None. Logs with no matching camera visit show up here.</p>`}</div>
    <div class="card"><h2 style="margin-top:0">How tips are suggested</h2>
      <p class="small">Base ${r.base}% · +${r.per_extra}% per confirmed refill, special request or fixed problem (max +${r.max_extra}%) ·
        +${r.quick}% if the first visit is within ${r.quick_min} min of check-in, ${r.slow}% if over ${r.slow_min} min · kept ${r.min}–${r.max}%.</p>
      <p class="small">${m.model ? `<b>Learning is on</b>: ${m.model.rows} checkouts. Learned weights: base ${m.model.weights.base}%, extra ${m.model.weights.extra}%, quick ${m.model.weights.quick}%, slow ${m.model.weights.slow}%.
        Average gap between suggestion and tip left: formula ${m.model.formula_gap} → learned ${m.model.learned_gap} points.`
        : `${m.rows} of ${m.min_rows} checkouts collected; the model starts learning at ${m.min_rows}.${m.formula_gap != null ? ` Formula gap so far: ${m.formula_gap} points.` : ""}`}</p>
      <a class="btn secondary" href="${csvLink("/api/staff/tips/training.csv")}">Training data (CSV)</a></div>
    <div class="card"><h2 style="margin-top:0">Recent checkouts</h2>
      ${d.recent_checkouts.length ? `<table class="ev"><tr><th>Time</th><th>Table</th><th>Served by</th><th>Suggested</th><th>Tip</th><th>Review</th></tr>
        ${d.recent_checkouts.map((c) => `<tr><td>${hhmm(c.created_at)}</td><td>${esc(c.table_id)}</td><td>${esc(c.served_by)}</td><td>${c.suggested_pct != null ? c.suggested_pct + "%" : "—"}</td>
          <td>${c.tip_twd ? `NT$${c.tip_twd}${c.tip_pct != null ? ` (${c.tip_pct}%)` : ""}` : "—"}</td><td>${c.stars ? c.stars + "/5" : ""} ${esc([...c.tags, c.comment || ""].filter(Boolean).join(" · "))}</td></tr>`).join("")}</table>`
        : `<p class="muted">None yet.</p>`}</div>
    <div class="card"><h2 style="margin-top:0">Waiters</h2>
      ${d.all_waiters.length ? `<ul class="list">${d.all_waiters.map((w) => `<li><span>${esc(w.name)}${w.active ? "" : ` <span class="muted">(off)</span>`}</span>
        <button class="btn secondary" data-active="${w.id}" data-to="${w.active ? 0 : 1}">${w.active ? "Turn off" : "Turn on"}</button></li>`).join("")}</ul>` : ""}
      <form id="addWaiter" class="grid2" style="margin-top:8px"><div><label for="nwn">Name</label><input id="nwn" maxlength="30" required></div>
        <div><label for="nwp">PIN (4-6 digits)</label><input id="nwp" inputmode="numeric" pattern="[0-9]{4,6}" maxlength="6" required></div>
        <button class="btn" type="submit" style="grid-column:1/-1">Add waiter (or change their PIN)</button></form>
      <p class="muted small">Waiters log in at <b>${esc(waiterLink())}</b> (same Wi-Fi) and see their own card there.</p></div>
    <p class="muted"><a href="#/staff">Staff view</a></p>`;
  const act = async (path, okMsg) => { try { await api(path, { method: "POST" }); toast(okMsg); viewTips(); } catch (e) { toast("Couldn't do that", e.message); } };
  $view.querySelectorAll("[data-count]").forEach((b) => (b.onclick = () => act(`/api/staff/tips/logs/${b.dataset.count}/count`, "Counted")));
  $view.querySelectorAll("[data-dismiss]").forEach((b) => (b.onclick = () => act(`/api/staff/tips/logs/${b.dataset.dismiss}/dismiss`, "Dismissed")));
  $view.querySelectorAll("[data-assign]").forEach((b) => (b.onclick = async () => {
    const sel = $view.querySelector(`[data-assignsel="${b.dataset.assign}"]`);
    try { const c = await api(`/api/staff/tips/checkouts/${b.dataset.assign}/assign`, { method: "POST", body: JSON.stringify({ waiter_id: Number(sel.value) }) });
      toast("Tip given", `NT$${c.tip_twd} to ${c.shares[0].name}`); viewTips(); } catch (e) { toast("Couldn't give it", e.message); }
  }));
  $view.querySelectorAll("[data-active]").forEach((b) => (b.onclick = async () => {
    try { await api(`/api/staff/waiters/${b.dataset.active}/active`, { method: "POST", body: JSON.stringify({ active: b.dataset.to === "1" }) }); viewTips(); } catch (e) { toast("Couldn't change", e.message); }
  }));
  document.getElementById("addWaiter").onsubmit = async (ev) => {
    ev.preventDefault();
    try { const w = await api("/api/staff/waiters", { method: "POST", body: JSON.stringify({ name: document.getElementById("nwn").value, pin: document.getElementById("nwp").value }) });
      toast("Waiter saved", w.name); viewTips(); } catch (e) { toast("Couldn't add", e.message); }
  };
  clearTimeout(tipsTimer);
  tipsTimer = setTimeout(() => { if (currentRoute() === "tips" && !document.activeElement.matches("input, select")) viewTips(); }, 5000);
}
let tipsTimer = null;
function waiterLink() { return phoneAddr ? phoneAddr.waiter : `${location.origin}/#/waiter`; }

const ROUTES = { room: viewRoom, map: viewMap, login: viewLogin, checkin: viewCheckin, session: viewSession, book: viewBook, me: viewMe, staff: viewStaff, test: viewTest,
  waiter: viewWaiter, checkout: viewCheckout, tips: viewTips };

function route() {
  const r = currentRoute();
  if (r !== "staff") stopVideo();
  if (r !== "test") stopTestTimer();
  if (r !== "tips") clearTimeout(tipsTimer);
  document.querySelectorAll(".tabs a").forEach((a) => a.classList.toggle("on", a.dataset.tab === r));
  (ROUTES[r] || viewMap)();
  // Data older than 10 s (e.g. a missed live update): show it at once, then refresh and redraw.
  if (["map", "checkin", "session"].includes(r) && Date.now() - tablesLoadedAt > 10000) {
    loadTables().then(() => { if (currentRoute() === r && r !== "book") (ROUTES[r] || viewMap)(); });
  }
}

window.addEventListener("hashchange", route);
(async function start() {
  registerSW();
  await Promise.all([loadTables(), loadMe()]);
  route();
  connectStream();
  pollNotifications();
  enablePush();
  setInterval(pollNotifications, 20000);
  setInterval(() => { if (dutyQueue().length && waiterToken()) flushDutyQueue().then(() => { if (currentRoute() === "waiter") viewWaiter(); }); }, 10000);
  setInterval(async () => { await loadTables(); if (currentRoute() === "map") route(); }, 60000);
})();
