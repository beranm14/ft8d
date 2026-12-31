"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const S = {
  loaders: {},
  token: "", status: null, slots: [], txs: {}, events: [], heardBy: [],
  ws: null, wsDelay: 1000, offset: 0, filter: "all", tab: "band",
  waterfall: true, mapMin: 60, map: null, mapLayers: null, logQ: "",
};

/* ---------- token ---------- */
function store(k, v) { try { v == null ? localStorage.removeItem(k) : localStorage.setItem(k, v); } catch (e) { /* private mode */ } }
function load(k) { try { return localStorage.getItem(k); } catch (e) { return null; } }
(function initToken() {
  const m = location.hash.match(/token=([^&]+)/);
  const t = location.hash.match(/tab=(\w+)/);
  S.startTab = t ? t[1] : null;
  if (m) { store("ft8d.token", decodeURIComponent(m[1])); history.replaceState(null, "", location.pathname); }
  S.token = load("ft8d.token") || "";
  S.waterfall = load("ft8d.waterfall") !== "0";
  S.filter = load("ft8d.filter") || "all";
  S.logSort = load("ft8d.logsort") || "time";
})();

async function api(path, opts = {}) {
  const r = await fetch(path, {
    ...opts,
    headers: { "Content-Type": "application/json", ...(S.token ? { Authorization: `Bearer ${S.token}` } : {}), ...(opts.headers || {}) },
  });
  if (r.status === 401) { askToken(); throw new Error("unauthorized"); }
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || r.statusText);
  return j;
}
async function control(body) {
  try {
    const j = await api("/api/control", { method: "POST", body: JSON.stringify(body) });
    if (j.status) onStatus(j.status);
    return true;
  } catch (e) { toast(e.message, true); return false; }
}
function askToken() {
  const d = $("#login-dlg");
  if (d.open) return;
  $("#login-token").value = "";
  d.showModal();
}
$("#login-form").addEventListener("submit", () => {
  S.token = $("#login-token").value.trim();
  store("ft8d.token", S.token);
  connect(true);
});

/* ---------- helpers ---------- */
let toastT;
function toast(msg, err = false) {
  const t = $("#toast");
  t.textContent = msg; t.className = "toast" + (err ? " err" : ""); t.hidden = false;
  clearTimeout(toastT); toastT = setTimeout(() => (t.hidden = true), 3500);
}
const now = () => Date.now() / 1000 + S.offset;
const hms = (t) => new Date(t * 1000).toISOString().slice(11, 19);
const hm = (t) => new Date(t * 1000).toISOString().slice(11, 16);
const ymd = (t) => new Date(t * 1000).toISOString().slice(0, 10);
const parity = (slot) => Math.floor(slot / 15) % 2;
const km = (d) => (d == null ? "" : `${Math.round(d).toLocaleString()} km`);
const snrClass = (s) => (s >= -5 ? "snr-hi" : s >= -15 ? "snr-mid" : "snr-lo");
const fmtSnr = (s) => (s > 0 ? "+" : "") + s;
const mhz = (hz) => (hz / 1e6).toFixed(3);

/* ---------- websocket ---------- */
function connect(reset) {
  if (reset && S.ws) { S.ws.onclose = null; S.ws.close(); S.ws = null; }
  if (S.ws) return;
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${proto}://${location.host}/api/ws${S.token ? "?token=" + encodeURIComponent(S.token) : ""}`);
  ws.binaryType = "arraybuffer";
  S.ws = ws;
  setConn("wait");
  ws.onopen = () => {
    S.wsDelay = 1000; setConn("on");
    ws.send(JSON.stringify({ type: "waterfall", on: S.waterfall && !document.hidden }));
    if (LS.on) ws.send(JSON.stringify({ type: "listen", on: true }));
    wfSync();
  };
  ws.onmessage = (ev) => {
    if (typeof ev.data === "string") return onJson(JSON.parse(ev.data));
    const type = new DataView(ev.data).getUint8(0);
    if (type === 1) onWaterfall(ev.data);
    else if (type === 2) onAudio(ev.data);
  };
  ws.onclose = async () => {
    S.ws = null; setConn("off");
    try { await api("/api/state"); } catch (e) { if (e.message === "unauthorized") return; }
    setTimeout(connect, S.wsDelay); S.wsDelay = Math.min(S.wsDelay * 2, 15000);
  };
}
setInterval(() => S.ws && S.ws.readyState === 1 && S.ws.send('{"type":"ping"}'), 60000);
document.addEventListener("visibilitychange", () => {
  if (S.ws && S.ws.readyState === 1) S.ws.send(JSON.stringify({ type: "waterfall", on: S.waterfall && !document.hidden }));
  if (!document.hidden) wfSync();
});
function setConn(st) { $("#conn").className = "conn" + (st === "on" ? " on" : st === "off" ? " off" : ""); }

function onJson(m) {
  switch (m.type) {
    case "snapshot":
      S.slots = m.slots.slice().reverse();
      S.events = m.events.slice().reverse();
      S.heardBy = m.heard_by || [];
      onStatus(m.status); renderSlots(); renderEvents();
      for (const x of m.slots) wfCalls(x.decodes);
      if (S.tab === "log") loadLog();
      break;
    case "status": onStatus(m); break;
    case "decodes":
      S.slots.unshift({ slot: m.slot, band: m.band, decodes: m.decodes });
      S.slots = S.slots.slice(0, 12);
      renderSlots(); wfCalls(m.decodes);
      break;
    case "decodes_more": {
      const s = S.slots.find((x) => x.slot === m.slot);
      if (s) { s.decodes.push(...m.decodes); renderSlots(); }
      wfCalls(m.decodes);
      break;
    }
    case "tx":
      S.txs[m.slot] = m;
      for (const k of Object.keys(S.txs)) if (+k < m.slot - 300) delete S.txs[k];
      renderSlots();
      break;
    case "event":
      S.events.unshift(m); S.events = S.events.slice(0, 300); renderEvents();
      if (m.level === "error" || (m.level === "warn" && /blocked|HALT|disarmed|paused/.test(m.text))) toast(m.text, m.level === "error");
      break;
    case "qso_logged":
      toast(`QSO logged: ${m.qso.call} ${m.qso.band}`);
      if (S.tab === "log") loadLog();
      if (S.tab === "stats") loadStats();
      break;
    case "heard_by":
      S.heardBy = m.items; if (S.tab === "map") loadMap(); break;
    case "level": onLevel(m); break;
  }
}

/* ---------- status ---------- */
const MODE_HINT = {
  monitor: "Listening. Nothing is transmitted unless you tap a station and call it.",
  hunt: "Answers CQs by itself and completes the QSO.",
  cq: "Calls CQ and works whoever answers, then calls CQ again.",
};
function onStatus(st) {
  S.status = st;
  S.offset = st.time - Date.now() / 1000;
  $("#mycall").textContent = st.callsign;
  $("#band").textContent = st.band;
  $("#dial").textContent = mhz(st.dial);
  document.title = `${st.callsign} ${st.band} · FT8 Station`;
  $$(".seg button").forEach((b) => b.classList.toggle("active", b.dataset.mode === st.mode));
  $$(".seg button").forEach((b) => b.setAttribute("aria-checked", b.dataset.mode === st.mode));
  const hint = { hunt: `Answers CQs by itself (${st.hunt_dupes && st.hunt_filter === "new_band" ? "including repeats" : filterLabel(st.hunt_filter)}, ${st.hunt_order === "farthest" && st.hunt_ignore_snr ? "any SNR" : `SNR ≥ ${st.hunt_min_snr}`}) and completes the QSO.` };
  $("#mode-hint").textContent = (hint[st.mode] || MODE_HINT[st.mode]) + (st.tx_enabled || st.mode === "monitor" ? "" : " Arm TX to start.");
  const arm = $("#arm");
  arm.checked = st.tx_enabled;
  arm.disabled = !st.tx_allowed && !st.tx_enabled;
  $("#arm-label").textContent = st.tx_enabled ? "TX armed" : "TX safe";
  const pill = $("#tx-pill");
  if (st.transmitting) { pill.className = "pill tx"; pill.textContent = "TX " + st.transmitting.text; }
  else if (st.tx_enabled) { pill.className = "pill armed"; pill.textContent = "ARMED"; }
  else { pill.className = "pill rx"; pill.textContent = "RX"; }
  $("#halt").classList.toggle("hot", !!st.transmitting);
  $("#log-count").textContent = st.qso_count || "";
  renderBanner(st); renderQso(st.qso); renderMarks(); renderSysinfo(st); renderRig(st); renderHopLast(st); renderWx(st);
  if (st.level) onLevel(st.level);
  if (!$("#settings").dataset.dirty) fillSettings(st);
}
function filterLabel(f) {
  return { new_band: "not worked on this band", new_call: "never worked", new_grid: "new grids", new_dxcc_band: "new DXCC on band", new_dxcc: "new DXCC" }[f] || f;
}
function renderBanner(st) {
  const msgs = [];
  if (!st.radio.connected) msgs.push(`Radio not connected${st.radio.error ? ": " + st.radio.error : ""}`);
  if (!st.audio.ok) msgs.push(`Audio: ${st.audio.error || "not running"}`);
  if (st.ntp === false) msgs.push("System clock is not NTP-synchronised. FT8 needs ±1 s, so TX is refused.");
  if (!st.tx_allowed && st.mode !== "monitor") msgs.push(`TX is not allowed on ${st.band} (allowed: ${st.tx_bands.join(", ")}).`);
  if (st.cq_paused_until && st.cq_paused_until > now() && st.mode === "cq") msgs.push(`CQ paused until ${hm(st.cq_paused_until)}Z: nobody answered.`);
  if (st.sim) msgs.push("SIMULATION: virtual band, nothing goes on the air.");
  const b = $("#banner");
  b.hidden = !msgs.length;
  b.innerHTML = msgs.map(esc).join("<br>");
}
function renderQso(q) {
  const el = $("#qso");
  el.hidden = !q;
  if (!q) return;
  $("#qso-call").textContent = q.call;
  $("#qso-grid").textContent = q.grid || "";
  $("#qso-meta").textContent = [q.country, km(q.dist_km), q.role === "cq" ? "answered our CQ" : "we called", q.auto ? "auto" : "manual"].filter(Boolean).join(" · ");
  $$("#qso-steps li").forEach((li, i) => { li.className = i + 1 < q.step ? "done" : i + 1 === q.step ? "now" : ""; });
  const parts = [`try ${q.tries}`, `TX ${q.tx_freq} Hz`];
  if (q.their_freq) parts.push(`they ${q.their_freq} Hz ${q.their_snr != null ? fmtSnr(q.their_snr) + " dB" : ""}`);
  if (q.rst_sent) parts.push(`sent ${q.rst_sent}`);
  if (q.rst_rcvd) parts.push(`rcvd ${q.rst_rcvd}`);
  if (q.logged) parts.push("LOGGED");
  $("#qso-info").textContent = parts.join(" · ");
}

/* ---------- slot clock ---------- */
setInterval(() => {
  const t = now();
  $("#utc").textContent = hms(t);
  const slot = Math.floor(t / 15) * 15;
  const f = $("#slot-fill");
  f.style.width = `${((t - slot) / 15) * 100}%`;
  const tx = S.status && S.status.transmitting && S.status.transmitting.slot === slot;
  f.className = tx ? "tx" : parity(slot) ? "odd" : "";
}, 200);

/* ---------- waterfall ---------- */
/* Rows are kept oldest first. The canvas shows the ones around the scroll position; WF.head is
   the time of the row at scroll position 0, frozen while looking back so the picture stands still. */
const WF = {
  cv: $("#wf"), ov: $("#wf-calls"), box: $("#wf-box"), pad: $("#wf-pad"), pal: null,
  rows: [], calls: new Map(), head: null, busy: false, end: false, raf: 0,
  ROW: 2, PAGE: 600, KEEP: 14400,
};
WF.ctx = WF.cv.getContext("2d", { alpha: false });
WF.octx = WF.ov.getContext("2d");
WF.pal = (() => {
  const stops = [[0, 0, 0, 0], [70, 0, 0, 110], [130, 0, 120, 200], [180, 30, 220, 120], [220, 250, 220, 0], [245, 255, 80, 0], [255, 255, 255, 255]];
  const p = new Uint8ClampedArray(256 * 3);
  for (let i = 0; i < 256; i++) {
    let k = 0; while (k < stops.length - 2 && i > stops[k + 1][0]) k++;
    const [a, ...ca] = stops[k], [b, ...cb] = stops[k + 1], u = (i - a) / (b - a || 1);
    for (let c = 0; c < 3; c++) p[i * 3 + c] = ca[c] + (cb[c] - ca[c]) * u;
  }
  return p;
})();
const wfSlot = (t) => Math.floor(t / 15) * 15;
function wfParse(buf) {
  const out = [], dv = new DataView(buf);
  for (let o = 0; o + 15 <= buf.byteLength;) {
    const n = dv.getUint16(o + 9, true);
    out.push({ t: dv.getFloat64(o + 1, true), v: new Uint8Array(buf, o + 15, n) });
    o += 15 + n;
  }
  return out;
}
function onWaterfall(buf) {
  if (!S.waterfall) return;
  WF.rows.push(...wfParse(buf));
  if (WF.head == null && WF.rows.length > WF.KEEP + 600) {
    WF.rows.splice(0, WF.rows.length - WF.KEEP);
    for (const k of WF.calls.keys()) if (k < WF.rows[0].t - 15) WF.calls.delete(k);
  }
  wfPaint();
}
function wfCalls(decodes) {
  for (const d of decodes) {
    const call = d.from_call || d.from;
    if (!call || call.includes("<")) continue;
    if (!WF.calls.has(d.slot)) WF.calls.set(d.slot, new Map());
    WF.calls.get(d.slot).set(call + "@" + d.freq, {
      call, freq: d.freq, snr: d.snr, band: d.band, cq: /^CQ /.test(d.text),
      me: d.to_me ?? !!(S.status && d.to_call === S.status.callsign),
    });
  }
  wfPaint();
}
async function wfFetch(query) {
  const r = await fetch(`/api/waterfall?limit=${WF.PAGE}&${query}`, { headers: S.token ? { Authorization: `Bearer ${S.token}` } : {} });
  if (!r.ok) throw new Error(r.statusText);
  const rows = wfParse(await r.arrayBuffer());
  if (rows.length) {
    api(`/api/decodes?from=${wfSlot(rows[0].t)}&to=${Math.ceil(rows[rows.length - 1].t)}&limit=5000`).then(wfCalls).catch(() => {});
  }
  return rows;
}
function wfMerge(rows) {
  const byT = new Map(WF.rows.map((r) => [r.t, r]));
  for (const r of rows) byT.set(r.t, r);
  WF.rows = [...byT.values()].sort((a, b) => a.t - b.t);
  wfPaint();
}
/* After a connect or a return to the tab: fetch what was missed. */
async function wfSync() {
  if (!S.waterfall || !S.ws || S.ws.readyState !== 1) return;
  const last = WF.rows.length ? WF.rows[WF.rows.length - 1].t : 0;
  try {
    const rows = await wfFetch(`after=${last}`);
    if (rows.length >= WF.PAGE) {  // missed more than a page: start afresh, older rows load on scrolling
      WF.rows = WF.rows.filter((r) => r.t > last);
      WF.end = false;
      wfLive();
    }
    wfMerge(rows);
  } catch (e) { /* the next connect tries again */ }
}
async function wfOlder() {
  if (WF.busy || WF.end || !WF.rows.length) return;
  WF.busy = true;
  try {
    const rows = await wfFetch(`before=${WF.rows[0].t}`);
    WF.end = rows.length < WF.PAGE;
    wfMerge(rows);
  } catch (e) { toast(`Older waterfall did not load: ${e.message}`, true); WF.end = true; }
  WF.busy = false;
}
function wfLive() { WF.head = null; WF.box.scrollTop = 0; wfPaint(); }
function wfPaint() {
  if (!WF.raf) WF.raf = requestAnimationFrame(() => { WF.raf = 0; wfDraw(); });
}
function wfDraw() {
  const { cv, ctx, rows, ROW } = WF, W = WF.box.clientWidth, H = WF.box.clientHeight;
  if (!W || !rows.length) return;
  let head = rows.length - 1;
  if (WF.head != null) while (head > 0 && rows[head].t > WF.head) head--;
  WF.pad.style.height = `${Math.max(H, (head + 1) * ROW)}px`;
  const vis = Math.ceil(H / ROW), top = head - Math.floor(WF.box.scrollTop / ROW), n = rows[head].v.length;
  if (cv.width !== n || cv.height !== vis) { cv.width = n; cv.height = vis; cv.style.height = `${vis * ROW}px`; }
  const img = ctx.createImageData(n, vis), px = img.data;
  const slots = new Map();   // slot -> y of its newest row
  for (let y = 0; y < vis; y++) {
    const r = rows[top - y], older = rows[top - y - 1];
    const edge = r && older && wfSlot(older.t) !== wfSlot(r.t);
    if (r && !slots.has(wfSlot(r.t))) slots.set(wfSlot(r.t), y);
    for (let i = 0, o = y * n * 4; i < n; i++, o += 4) {
      const j = r ? r.v[i] * 3 : 0;
      px[o] = WF.pal[j]; px[o + 1] = WF.pal[j + 1]; px[o + 2] = WF.pal[j + 2]; px[o + 3] = 255;
      if (edge && i % 4 < 2) px[o] = px[o + 1] = px[o + 2] = 110;
    }
  }
  ctx.putImageData(img, 0, 0);
  // the top slot may begin above the view: find where it really ends, so its labels scroll with it
  if (rows[top]) {
    const s = wfSlot(rows[top].t);
    let k = top; while (k < rows.length - 1 && wfSlot(rows[k + 1].t) === s) k++;
    slots.set(s, top - k);
  }
  wfLabels(slots, W, H);
  if (top - vis < 100) wfOlder();
  const hist = WF.head != null, btn = $("#wf-live");
  $("#wf-wrap").classList.toggle("hist", hist);
  btn.hidden = !hist;
  if (hist && rows[top]) {
    const t = rows[top].t, c = WF.calls.get(wfSlot(t)), band = c && [...c.values()][0].band;
    btn.textContent = `${hms(t)}Z${band ? " " + band : ""} · back to live`;
  }
}
function wfLabels(slots, W, H) {
  const g = WF.octx, dpr = window.devicePixelRatio || 1, LINE = 13;
  if (WF.ov.width !== Math.round(W * dpr) || WF.ov.height !== Math.round(H * dpr)) {
    WF.ov.width = Math.round(W * dpr); WF.ov.height = Math.round(H * dpr);
  }
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.clearRect(0, 0, W, H);
  g.font = "11px ui-monospace, Menlo, Consolas, monospace";
  g.textBaseline = "top";
  const partner = S.status && S.status.qso && S.status.qso.call;
  const rank = (c) => (c.me ? 3000 : c.call === partner ? 2000 : c.cq ? 1000 : 0) + c.snr;
  for (const [slot, y] of slots) {
    const calls = WF.calls.get(slot);
    if (!calls) continue;
    const lines = [[], [], []];   // crowded band: the important and strong ones get the room
    for (const c of [...calls.values()].sort((a, b) => rank(b) - rank(a))) {
      const w = g.measureText(c.call).width + 4;
      const x = Math.max(0, Math.min(W - w, ((c.freq + 25) / 3000) * W - w / 2));  // FT8 is 50 Hz wide
      const k = lines.findIndex((l) => l.every(([a, b]) => x >= b + 1 || x + w + 1 <= a));
      if (k < 0) continue;
      lines[k].push([x, x + w]);
      const ly = y * WF.ROW + 2 + k * LINE;
      g.fillStyle = "rgba(0, 0, 0, .65)"; g.fillRect(x, ly, w, LINE - 1);
      g.fillStyle = c.me ? "#ff7b72" : c.cq || c.call === partner ? "#56d364" : "#fff";
      g.fillText(c.call, x + 2, ly + 1);
    }
  }
}
WF.box.addEventListener("scroll", () => {
  if (WF.box.scrollTop <= 0) WF.head = null;
  else if (WF.head == null && WF.rows.length) WF.head = WF.rows[WF.rows.length - 1].t;
  wfPaint();
});
$("#wf-live").addEventListener("click", wfLive);
new ResizeObserver(wfPaint).observe(WF.box);
function renderMarks() {
  const st = S.status; if (!st) return;
  const marks = [];
  const tx = (st.qso && st.qso.tx_freq) || st.cq_freq || st.tx_freq;
  if (tx) marks.push({ f: tx, cls: "tx", label: `TX ${tx}` });
  if (st.qso && st.qso.their_freq) marks.push({ f: st.qso.their_freq, cls: "rx", label: st.qso.call });
  $("#wf-marks").innerHTML = marks.map((m) => `<div class="m ${m.cls}" style="left:${(m.f / 3000) * 100}%"><span>${esc(m.label)}</span></div>`).join("");
}
WF.box.addEventListener("click", (e) => {
  const r = WF.box.getBoundingClientRect();
  const f = Math.round(((e.clientX - r.left) / r.width) * 3000 / 5) * 5;
  if (f < 200 || f > 2900) return toast("TX frequency must be between 200 and 2900 Hz", true);
  $("#wf-f").textContent = f;
  const d = $("#wf-dlg");
  d.returnValue = "";
  d.onclose = () => {
    if (d.returnValue === "set") control({ action: "tx_freq", freq: f });
    if (d.returnValue === "auto") control({ action: "tx_freq", freq: 0 });
  };
  d.showModal();
});
function applyWaterfallPref() {
  $("#wf-wrap").classList.toggle("off", !S.waterfall);
  if (S.ws && S.ws.readyState === 1) S.ws.send(JSON.stringify({ type: "waterfall", on: S.waterfall }));
  wfSync();
}

/* ---------- input level, receive gain, output power ---------- */
const LV = { gain: null, gainT: null, pwr: null, pwrT: null };
const fmtW = (w) => (w >= 10 ? Math.round(w) : +w.toFixed(1)) + " W";
function onLevel(m) {
  const pos = (db) => Math.max(0, Math.min(100, ((db + 90) / 90) * 100));
  const off = m.tx || m.rms_db == null;
  const clip = !off && m.peak_db != null && m.peak_db > -1;
  $("#lvl-fill").style.width = off ? "0" : `${pos(m.rms_db)}%`;
  $("#lvl-peak").style.left = off || m.peak_db == null ? "0" : `calc(${pos(m.peak_db)}% - 2px)`;
  $("#lvl-txt").textContent = m.tx ? "TX" : m.rms_db == null ? "silent" : `${Math.round(m.rms_db)} dBFS`;
  const el = $("#lvl");
  el.classList.toggle("clip", clip);
  el.classList.toggle("low", !off && !clip && m.rms_db < -80);
  el.title = m.tx ? "Transmitting: the receiver is muted."
    : `Receiver input over the last second: ${m.rms_db == null ? "silent" : m.rms_db.toFixed(1) + " dBFS"} RMS, peak ${m.peak_db == null ? "—" : m.peak_db.toFixed(1) + " dBFS"} (the white tick; the right end of the bar is 0 dBFS, where it clips).\n`
      + "Lower the gain if the peak reaches the end. ft8d evens out the level before decoding, so anything from about −80 to −10 dBFS decodes the same.";
}
function renderRig(st) {
  const r = st.radio, who = r.model || r.backend;
  const g = $("#gain-box");
  g.hidden = !r.gain_range;
  if (r.gain_range) {
    const v = LV.gain ?? r.gain_db;
    $("#gain-txt").textContent = v == null ? "—" : `${v} dB`;
    g.title = `Receive gain of the ${who} on ${st.band}, ${r.gain_range[0]}–${r.gain_range[1]} dB. ft8d remembers it per band and sets it again when the radio reconnects.`;
    $$("#gain-box .step").forEach((b) => (b.disabled = !r.connected || v == null || v + +b.dataset.gain < r.gain_range[0] || v + +b.dataset.gain > r.gain_range[1]));
  }
  const p = $("#pwr-box");
  const m = r.meter && r.meter.w != null ? r.meter : null;
  let txt = "—", title;
  if (r.power_settable) {
    const pct = LV.pwr ?? r.power_pct;
    txt = pct == null ? "—" : `${Math.round(pct)}%${r.power_w && LV.pwr == null ? " · " + fmtW(r.power_w) : ""}`;
    title = `Output power set on the ${who}.`;
  } else if (r.power_w) {
    txt = fmtW(r.power_w);
    title = r.backend === "qmx"
      ? `The ${who} always transmits at full power, which only its supply voltage sets (about 5 W). It cannot be changed or measured over CAT; this figure is radio.power_w from config.toml.`
      : "Nominal output from radio.power_w in config.toml.";
  }
  if (m) {
    txt = `${fmtW(m.w)}${m.swr ? " · SWR " + m.swr.toFixed(1) : ""}`;
    title = `Measured by the ${who} at ${hms(m.ts)}Z, during the last transmission.` + (r.power_settable ? "" : " It cannot be changed over CAT: the supply voltage sets it.");
  }
  $("#pwr-txt").textContent = txt;
  p.title = title || "";
  p.classList.toggle("on", !!st.transmitting);
  $$("#pwr-box .step").forEach((b) => {
    b.hidden = !r.power_settable;
    const v = (LV.pwr ?? r.power_pct) + +b.dataset.pwr;
    b.disabled = !r.connected || r.power_pct == null || v < 10 || v > 100;
  });
}
function nudge(kind, delta) {
  const st = S.status; if (!st) return;
  const r = st.radio;
  const cur = kind === "gain" ? LV.gain ?? r.gain_db : LV.pwr ?? r.power_pct;
  if (cur == null) return;
  const [lo, hi] = kind === "gain" ? r.gain_range : [10, 100];
  const v = Math.max(lo, Math.min(hi, kind === "gain" ? cur + delta : Math.round((cur + delta) / 10) * 10));
  LV[kind === "gain" ? "gain" : "pwr"] = v;
  renderRig(st);
  const key = kind === "gain" ? "gainT" : "pwrT";
  clearTimeout(LV[key]);
  LV[key] = setTimeout(async () => {
    await control(kind === "gain" ? { action: "rx_gain", db: v } : { action: "tx_power", pct: v });
    if ((kind === "gain" ? LV.gain : LV.pwr) === v) LV[kind === "gain" ? "gain" : "pwr"] = null;
    renderRig(S.status);
  }, 400);
}
$$("#gain-box .step").forEach((b) => b.addEventListener("click", () => nudge("gain", +b.dataset.gain)));
$$("#pwr-box .step").forEach((b) => b.addEventListener("click", () => nudge("pwr", +b.dataset.pwr)));

/* ---------- listen ---------- */
const LS = { on: false, ctx: null, out: null, next: 0, frames: 0, watch: null };
const LN256 = Math.log(256);
function onAudio(buf) {
  LS.frames++;
  if (!LS.on || !LS.ctx) return;
  const rate = new DataView(buf).getUint16(9, true);
  const u = new Uint8Array(buf, 11);
  const f = new Float32Array(u.length);
  for (let i = 0; i < u.length; i++) {
    const c = u[i] / 127.5 - 1;
    const m = Math.expm1(Math.abs(c) * LN256) / 255;
    f[i] = c < 0 ? -m : m;
  }
  let b;
  try {
    b = LS.ctx.createBuffer(1, f.length, rate);
    b.getChannelData(0).set(f);
  } catch (e) {
    const sr = LS.ctx.sampleRate, n = Math.round((f.length * sr) / rate);
    b = LS.ctx.createBuffer(1, n, sr);
    const d = b.getChannelData(0);
    for (let i = 0; i < n; i++) {
      const p = (i * rate) / sr, k = Math.floor(p), w = p - k;
      d[i] = f[k] * (1 - w) + (k + 1 < f.length ? f[k + 1] : f[k]) * w;
    }
  }
  const src = LS.ctx.createBufferSource();
  src.buffer = b;
  src.connect(LS.out);
  const t = LS.ctx.currentTime;
  if (LS.next < t + 0.05 || LS.next > t + 1.5) LS.next = t + 0.3;
  src.start(LS.next);
  LS.next += b.duration;
}
function setListen(on) {
  LS.on = on;
  LS.next = 0;
  LS.frames = 0;
  const b = $("#listen");
  b.setAttribute("aria-pressed", String(on));
  b.title = on ? "Stop listening" : "Listen to the receiver (about 12 kB/s)";
  if (S.ws && S.ws.readyState === 1) S.ws.send(JSON.stringify({ type: "listen", on }));
  clearTimeout(LS.watch);
  if (!on) {
    if (LS.ctx) LS.ctx.suspend().catch(() => {});
    return;
  }
  try {
    if (navigator.audioSession) navigator.audioSession.type = "playback";
    if (!LS.ctx) {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) throw new Error("no Web Audio support");
      LS.ctx = new AC();
      LS.out = LS.ctx.createGain();
      LS.out.connect(LS.ctx.destination);
    }
    LS.ctx.resume().catch(() => toast("The browser blocked audio playback", true));
  } catch (e) {
    toast(`This browser cannot play the audio: ${e.message}`, true);
  }
  LS.watch = setTimeout(() => {
    if (!LS.on) return;
    if (!LS.frames) toast("No audio is arriving from the station (is the connection up?)", true);
    else if (LS.ctx && LS.ctx.state !== "running") toast("The browser is holding audio paused: tap Listen again", true);
  }, 4000);
}
$("#listen").addEventListener("click", () => setListen(!LS.on));

/* ---------- band activity ---------- */
function passes(d) {
  switch (S.filter) {
    case "cq": return d.kind === "cq";
    case "me": return d.to_me;
    case "new": return d.from && !d.worked && (d.new_entity_band || d.kind === "cq");
    default: return true;
  }
}
function renderSlots() {
  const blocks = [];
  const txSlots = Object.values(S.txs);
  const all = [...S.slots.map((s) => ({ ...s, kind: "rx" })), ...txSlots.map((t) => ({ slot: t.slot, band: t.band, kind: "tx", tx: t }))]
    .sort((a, b) => b.slot - a.slot).slice(0, 14);
  for (const s of all) {
    const p = parity(s.slot) ? "odd" : "even";
    if (s.kind === "tx") {
      blocks.push(`<div class="slot"><div class="slot-head"><span><span class="par ${p}">${p}</span> · ${hms(s.slot)} · TX</span><span>${esc(s.band)}</span></div>
        <div class="dec tx"><span class="snr">TX</span><span class="freq mono">${s.tx.freq}</span><span class="txt">${esc(s.tx.text)}</span><span class="meta">${s.tx.ok ? "sent" : "not sent"}</span></div></div>`);
      continue;
    }
    const rows = s.decodes.filter(passes);
    if (!rows.length && S.filter !== "all") continue;
    blocks.push(`<div class="slot"><div class="slot-head"><span><span class="par ${p}">${p}</span> · ${hms(s.slot)} · ${s.decodes.length} decode${s.decodes.length === 1 ? "" : "s"}</span><span>${esc(s.band)}</span></div>
      ${rows.map((d) => decodeRow(d, s.slot)).join("")}</div>`);
  }
  $("#slots").innerHTML = blocks.join("");
  $("#slots-empty").hidden = blocks.length > 0;
}
function decodeRow(d, slot) {
  const cls = ["dec"];
  if (d.to_me) cls.push("me"); else if (d.kind === "cq") cls.push("cq");
  if (d.worked && !d.to_me) cls.push("worked");
  let badges = "";
  if (d.from && !d.worked && (d.kind === "cq" || d.to_me)) {
    if (d.new_entity) badges += '<span class="badge dxcc">NEW DXCC</span>';
    else if (d.new_entity_band) badges += '<span class="badge band">NEW BAND</span>';
  }
  if (d.worked && (d.kind === "cq" || d.to_me)) badges += '<span class="badge wkd">WKD</span>';
  const meta = [d.country, km(d.dist_km)].filter(Boolean).join(" · ");
  return `<div class="${cls.join(" ")}" data-slot="${slot}" data-freq="${d.freq}" data-text="${esc(d.text)}">
    <span class="snr mono ${snrClass(d.snr)}">${fmtSnr(d.snr)}</span><span class="freq mono">${d.freq}</span>
    <span class="txt">${esc(d.text)}${d.ap ? ` <span class="dim small">${esc(d.ap)}</span>` : ""}${badges}</span><span class="meta">${esc(meta)}</span>
    ${d.hunt_reason ? `<span class="hunt-reason">${esc(d.hunt_reason)}</span>` : ""}</div>`;
}
$("#slots").addEventListener("click", (e) => {
  const row = e.target.closest(".dec[data-slot]");
  if (!row) return;
  const slot = +row.dataset.slot, freq = +row.dataset.freq, text = row.dataset.text;
  const s = S.slots.find((x) => x.slot === slot);
  const d = s && s.decodes.find((x) => x.text === text && x.freq === freq);
  if (d) openDecode(d, slot);
});
function openDecode(d, slot) {
  const st = S.status;
  $("#dd-call").textContent = d.from || "—";
  $("#dd-msg").textContent = d.text;
  const info = [
    ["Country", d.country ? `${d.country} (${d.cont})` : "unknown"],
    ["Grid", d.known_grid || "—"], ["Distance", km(d.dist_km) || "—"],
    ["Signal", `${fmtSnr(d.snr)} dB · DT ${d.dt.toFixed(1)} s · ${d.freq} Hz`],
    ["Slot", `${hms(slot)}Z (${parity(slot) ? "odd" : "even"}), ${d.band}`],
    ["Status", d.worked ? `worked on ${d.band}` : d.new_entity ? "new DXCC" : d.new_entity_band ? `new DXCC on ${d.band}` : "not worked on this band"],
  ];
  if (d.hunt_reason) info.push(["Hunt", d.hunt_reason]);
  $("#dd-info").innerHTML = info.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("");
  const btn = $("#dd-callbtn");
  const can = d.from && st && st.tx_allowed && st.radio.connected;
  btn.disabled = !can;
  btn.textContent = d.from ? `Call ${d.from}` : "Call";
  $("#dd-why").textContent = !d.from ? "This message has no callsign to answer."
    : !st.tx_allowed ? `TX is not allowed on ${st.band}.`
    : !st.radio.connected ? "The radio is not connected."
    : "Calling arms TX and the station finishes the QSO automatically. HALT stops it.";
  const q = $("#dd-qrz");
  q.hidden = !d.from;
  if (d.from) q.href = `https://www.qrz.com/db/${encodeURIComponent(d.from)}`;
  const dlg = $("#decode-dlg");
  dlg.returnValue = "";
  dlg.onclose = () => { if (dlg.returnValue === "call") control({ action: "call", slot, text: d.text, freq: d.freq }); };
  dlg.showModal();
}
$$(".chips[role=radiogroup] button").forEach((b) => b.addEventListener("click", () => {
  S.filter = b.dataset.filter; store("ft8d.filter", S.filter);
  $$(".chips[role=radiogroup] button").forEach((x) => x.classList.toggle("active", x === b));
  renderSlots();
}));
$$(".chips[role=radiogroup] button").forEach((x) => x.classList.toggle("active", x.dataset.filter === S.filter));

/* ---------- controls ---------- */
$$(".seg button").forEach((b) => b.addEventListener("click", () => control({ action: "mode", mode: b.dataset.mode })));
$("#arm").addEventListener("change", async (e) => {
  const want = e.target.checked;
  e.target.checked = !want;
  await control({ action: "arm", on: want });
});
$("#halt").addEventListener("click", () => control({ action: "halt" }));
$("#qso-skip").addEventListener("click", () => control({ action: "skip" }));
$("#band-btn").addEventListener("click", () => {
  const st = S.status; if (!st) return;
  $("#band-list").innerHTML = st.bands.map((b) => `<button value="${b}" class="${b === st.band ? "active" : ""} ${st.tx_bands.includes(b) ? "" : "notx"}">${b}</button>`).join("");
  $("#tx-bands").textContent = st.tx_bands.join(", ");
  const d = $("#band-dlg");
  d.returnValue = "";
  d.onclose = () => { if (d.returnValue && d.returnValue !== "cancel" && d.returnValue !== st.band) control({ action: "band", band: d.returnValue }); };
  d.showModal();
});

/* ---------- tabs ---------- */
$$(".tabs button").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));
function showTab(t) {
  S.tab = t;
  $$(".tabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === t));
  $$(".tab").forEach((s) => s.classList.toggle("active", s.id === `tab-${t}`));
  if (t === "log") loadLog();
  if (t === "map") loadMap();
  if (t === "stats") loadStats();
  if (S.loaders[t]) S.loaders[t]();
}

/* ---------- log ---------- */
let logT;
$("#log-q").addEventListener("input", (e) => { S.logQ = e.target.value; clearTimeout(logT); logT = setTimeout(loadLog, 250); });
if (![...$("#log-sort").options].some((o) => o.value === S.logSort)) S.logSort = "time";
$("#log-sort").value = S.logSort;
$("#log-sort").addEventListener("change", (e) => { S.logSort = e.target.value; store("ft8d.logsort", S.logSort); loadLog(); });
async function loadLog() {
  $("#adif").href = `/api/log.adi${S.token ? "?token=" + encodeURIComponent(S.token) : ""}`;
  let j;
  try { j = await api(`/api/qsos?limit=300&q=${encodeURIComponent(S.logQ)}&sort=${S.logSort}`); } catch (e) { return; }
  loadImports();
  loadQsl();
  const el = $("#log-list");
  if (!j.items.length) { el.innerHTML = `<p class="empty">${S.logQ ? "No match." : "No QSOs yet."}</p>`; return; }
  el.innerHTML = j.items.map((q) => {
    const imp = (q.source || "").startsWith("import:");
    const how = imp ? "imported" : q.auto ? "auto" : "manual";
    return `<div class="qrow">
      <div><span class="c">${esc(q.call)}</span> <span class="dim mono">${esc(q.grid || "")}</span>${imp ? ' <span class="badge wkd">IMPORTED</span>' : ""}${qslBadge(q.qsl)}</div>
      <div class="r">${S.logSort.startsWith("dist") && q.dist_km != null ? `<b>${km(q.dist_km)}</b> · ` : ""}${esc(q.band || "?")}${q.mode && q.mode !== "FT8" ? " " + esc(q.mode) : ""} · ${esc(q.rst_sent || "")}/${esc(q.rst_rcvd || "")}</div>
      <div class="d">${ymd(q.start)} ${hm(q.start)}Z · ${esc([q.country, S.logSort.startsWith("dist") ? "" : km(q.dist_km), how].filter(Boolean).join(" · "))}</div>
      <div class="x"><button class="ghost" data-del="${q.id}" title="Delete from log">✕</button></div></div>`;
  }).join("");
}
function qslBadge(list) {
  if (!list || !list.length) return "";
  const t = list.map((c) => c.via + (c.rcvd ? ` ${c.rcvd.slice(0, 4)}-${c.rcvd.slice(4, 6)}-${c.rcvd.slice(6, 8)}` : "")).join(", ");
  const card = list.find((c) => c.card);
  if (card) return ` <a class="badge qsl" target="_blank" rel="noopener" href="/api/qsl/card/${encodeURIComponent(card.card)}${S.token ? "?token=" + encodeURIComponent(S.token) : ""}" title="QSL received: ${esc(t)}. Open the card">QSL ▸</a>`;
  return ` <span class="badge qsl" title="QSL received: ${esc(t)}">QSL</span>`;
}
async function loadQsl() {
  let s;
  try { s = await api("/api/qsl"); } catch (e) { return; }
  const el = $("#qsl-info");
  el.hidden = !s.cards;
  if (!s.cards) return;
  const un = s.unmatched.slice(-8).map((c) => `${esc(c.call)} ${ymd(c.start)} ${esc(c.band || "")}`).join(", ");
  el.innerHTML = `${s.confirmed} QSO${s.confirmed === 1 ? "" : "s"} confirmed by ${s.cards} QSL${s.cards === 1 ? "" : "s"}.` +
    (s.unmatched_count ? ` ${s.unmatched_count} QSL${s.unmatched_count === 1 ? " has" : "s have"} no QSO in this log: ${un}${s.unmatched_count > 8 ? ", …" : ""}.` : "") +
    ` <a href="#" id="qsl-del">Remove QSLs</a>`;
}
$("#qsl-info").addEventListener("click", async (e) => {
  if (e.target.id !== "qsl-del") return;
  e.preventDefault();
  if (!confirm("Remove all imported QSL confirmations? The QSOs stay.")) return;
  try { const j = await api("/api/qsl", { method: "DELETE" }); toast(`Removed ${j.removed} QSLs`); loadLog(); } catch (err) { toast(err.message, true); }
});
$("#qsl-file").addEventListener("change", async (e) => {
  const files = [...e.target.files];
  e.target.value = "";
  if (!files.length) return;
  const fd = new FormData();
  files.forEach((f) => fd.append("file", f, f.name));
  try {
    const r = await fetch("/api/import/qsl", { method: "POST", body: fd, headers: S.token ? { Authorization: `Bearer ${S.token}` } : {} });
    if (r.status === 401) return askToken();
    const j = await r.json();
    if (!r.ok) throw new Error(j.error || r.statusText);
    toast(j.files.map((f) => `${f.file}: ${f.added} QSLs added, ${f.matched} matched to a QSO${f.duplicates ? `, ${f.duplicates} already known` : ""}`).join(" · "));
    loadLog();
    if (S.tab === "stats") loadStats();
  } catch (err) { toast(err.message, true); }
});
async function loadImports() {
  let list;
  try { list = await api("/api/import"); } catch (e) { return; }
  const el = $("#import-info");
  const n = list.reduce((a, x) => a + x.qsos, 0);
  el.hidden = !n;
  if (n) el.innerHTML = `${n} imported QSO${n === 1 ? "" : "s"} from ${list.length} file${list.length === 1 ? "" : "s"} count as worked before (not exported). <a href="#" id="import-del">Remove imported</a>`;
}
$("#import-info").addEventListener("click", async (e) => {
  if (e.target.id !== "import-del") return;
  e.preventDefault();
  if (!confirm("Remove all imported QSOs? QSOs made by this station stay.")) return;
  try { const j = await api("/api/import", { method: "DELETE" }); toast(`Removed ${j.removed} imported QSOs`); loadLog(); } catch (err) { toast(err.message, true); }
});
$("#adif-file").addEventListener("change", async (e) => {
  const files = [...e.target.files];
  e.target.value = "";
  if (!files.length) return;
  const fd = new FormData();
  files.forEach((f) => fd.append("file", f, f.name));
  toast(`Importing ${files.length} file${files.length === 1 ? "" : "s"}…`);
  try {
    const r = await fetch("/api/import/adif", { method: "POST", body: fd, headers: S.token ? { Authorization: `Bearer ${S.token}` } : {} });
    if (r.status === 401) return askToken();
    const j = await r.json();
    if (!r.ok) throw new Error(j.error || r.statusText);
    toast(j.files.map((f) => `${f.file}: ${f.imported} added, ${f.duplicates} already known${f.skipped ? `, ${f.skipped} unusable` : ""}`).join(" · "));
    loadLog();
  } catch (err) { toast(err.message, true); }
});
$("#log-list").addEventListener("click", async (e) => {
  const b = e.target.closest("[data-del]"); if (!b) return;
  if (!confirm("Delete this QSO from the log?")) return;
  try { await api(`/api/qsos/${b.dataset.del}`, { method: "DELETE" }); loadLog(); } catch (err) { toast(err.message, true); }
});

/* ---------- map ---------- */
function loadScript(src) {
  return new Promise((ok, fail) => { const s = document.createElement("script"); s.src = src; s.onload = ok; s.onerror = fail; document.head.appendChild(s); });
}
function loadCss(href) { const l = document.createElement("link"); l.rel = "stylesheet"; l.href = href; document.head.appendChild(l); }
function gridToLatLon(g) {
  if (!g || !/^[A-R]{2}\d{2}([A-X]{2})?$/i.test(g)) return null;
  g = g.toUpperCase();
  let lon = (g.charCodeAt(0) - 65) * 20 - 180 + +g[2] * 2;
  let lat = (g.charCodeAt(1) - 65) * 10 - 90 + +g[3];
  if (g.length >= 6) { lon += (g.charCodeAt(4) - 65) / 12 + 1 / 24; lat += (g.charCodeAt(5) - 65) / 24 + 1 / 48; } else { lon += 1; lat += 0.5; }
  return [lat, lon];
}
function nightPolygon(date) {
  const rad = Math.PI / 180, d = date / 86400000 + 2440587.5 - 2451545.0;
  const g = (357.529 + 0.98560028 * d) % 360, q = (280.459 + 0.98564736 * d) % 360;
  const L = q + 1.915 * Math.sin(g * rad) + 0.02 * Math.sin(2 * g * rad), e = 23.439 - 0.00000036 * d;
  const ra = Math.atan2(Math.cos(e * rad) * Math.sin(L * rad), Math.cos(L * rad)) / rad;
  const dec = Math.asin(Math.sin(e * rad) * Math.sin(L * rad)) / rad;
  const gmst = (18.697374558 + 24.06570982441908 * d) % 24;
  const sunLon = ((ra - gmst * 15 + 540) % 360) - 180;
  const pts = [];
  for (let lon = -180; lon <= 180; lon += 2) pts.push([Math.atan(-Math.cos((lon - sunLon) * rad) / Math.tan(dec * rad)) / rad, lon]);
  const pole = dec > 0 ? -90 : 90;
  pts.push([pole, 180], [pole, -180]);
  return pts;
}
$$("#map-range button").forEach((b) => b.addEventListener("click", () => {
  S.mapMin = +b.dataset.min;
  $$("#map-range button").forEach((x) => x.classList.toggle("active", x === b));
  loadMap();
}));
async function loadMap() {
  if (!window.L) {
    loadCss("https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.min.css");
    try { await loadScript("https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.min.js"); }
    catch (e) { $("#map").innerHTML = '<p class="empty">The map library could not be loaded (no internet on this device?).</p>'; return; }
  }
  let j;
  try { j = await api(`/api/heard?minutes=${S.mapMin}`); } catch (e) { return; }
  const dark = matchMedia("(prefers-color-scheme: dark)").matches;
  const me = gridToLatLon(j.me.grid) || [50, 15];
  if (!S.map) {
    S.map = L.map("map", { worldCopyJump: true, minZoom: 1, renderer: L.canvas({ tolerance: 8 }) }).setView(me, 3);
    S.map.on("zoomend", scaleDots);
    L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
      maxZoom: 10, className: "osm-tiles",
    }).addTo(S.map);
    S.mapLayers = L.layerGroup().addTo(S.map);
  }
  setTimeout(() => S.map.invalidateSize(), 50);
  const lg = S.mapLayers; lg.clearLayers();
  S.dots = [];
  const hidden = mapHidden();
  L.polygon(nightPolygon(Date.now()), { stroke: false, fillColor: "#000", fillOpacity: dark ? 0.35 : 0.18, interactive: false }).addTo(lg);
  const tip = (lines) => lines.filter(Boolean).map(esc).join("<br>");
  const dot = (layer, ll, color, r, lines) => {
    if (hidden.has(layer)) return;
    const m = L.circleMarker(ll, { radius: r, stroke: false, fillColor: color, fillOpacity: 0.9 }).bindPopup(tip(lines)).addTo(lg);
    m.baseRadius = r;
    S.dots.push(m);
  };
  for (const h of j.heard_by || []) {
    const ll = spread(h.grid, h.call); if (!ll) continue;
    dot("heardby", ll, "#f778ba", 2.5, [`${h.call} heard me`, `${h.grid} ${km(h.dist_km)}`, h.snr != null ? `${fmtSnr(h.snr)} dB` : "", `${(h.freq / 1e6).toFixed(4)} MHz ${h.mode || ""}`, `${hm(h.time)}Z`]);
  }
  for (const h of j.heard) {
    const ll = spread(h.grid, h.call); if (!ll) continue;
    dot("heard", ll, "#58a6ff", 2.5, [`${h.call} ${h.grid}`, `${h.country || ""} ${km(h.dist_km)}`, `best ${fmtSnr(h.snr)} dB · ${h.n}× · ${h.band}`, `last ${hm(h.last)}Z`]);
  }
  for (const q of j.qsos) {
    const ll = spread(q.grid, q.call); if (!ll) continue;
    dot("worked", ll, "#e3b341", 3.5, [`QSO ${q.call} ${q.grid}`, `${q.country || ""} ${km(q.dist_km)}`, `${q.band} ${q.rst_sent}/${q.rst_rcvd}`, `${ymd(q.end)} ${hm(q.end)}Z`]);
  }
  const home = L.circleMarker(me, { radius: 4.5, color: "#fff", weight: 1.5, fillColor: "#f85149", fillOpacity: 1 }).bindPopup(esc(`${j.me.call} ${j.me.grid}`)).addTo(lg);
  home.baseRadius = 4.5;
  S.dots.push(home);
  scaleDots();
}
function mapHidden() {
  try { return new Set(JSON.parse(load("ft8d.maphidden") || "[]")); } catch (e) { return new Set(); }
}
function syncLegend() {
  const hidden = mapHidden();
  $$(".legend .lg").forEach((b) => b.setAttribute("aria-pressed", String(!hidden.has(b.dataset.layer))));
}
$$(".legend .lg").forEach((b) => b.addEventListener("click", () => {
  const hidden = mapHidden();
  hidden.has(b.dataset.layer) ? hidden.delete(b.dataset.layer) : hidden.add(b.dataset.layer);
  store("ft8d.maphidden", JSON.stringify([...hidden]));
  syncLegend();
  loadMap();
}));
syncLegend();
function spread(grid, call) {
  const ll = gridToLatLon(grid);
  if (!ll || grid.length > 4) return ll;
  let h = 0;
  for (const c of call || "") h = (h * 31 + c.charCodeAt(0)) >>> 0;
  return [ll[0] + ((h & 1023) / 1023 - 0.5) * 0.8, ll[1] + (((h >>> 10) & 1023) / 1023 - 0.5) * 1.6];
}
function scaleDots() {
  if (!S.map || !S.dots) return;
  const k = Math.min(2.2, Math.max(1, 1 + (S.map.getZoom() - 4) * 0.3));
  for (const m of S.dots) m.setRadius(m.baseRadius * k);
}

/* ---------- stats ---------- */
async function loadStats() {
  let j;
  try { j = await api("/api/stats?hours=24"); } catch (e) { return; }
  const t = j.qso_totals || {};
  const stations = new Set(); let decodes = 0;
  const perHour = {};
  for (const h of j.hourly) { decodes += h.decodes; perHour[h.hour] = (perHour[h.hour] || 0) + h.decodes; }
  const heardStations = j.countries.reduce((a, c) => a + c.stations, 0);
  const best = j.best_heard[0];
  const tiles = [
    [t.qsos || 0, "QSOs in log"], [t.entities || 0, "DXCC worked"], [t.grids || 0, "grids worked"],
    [t.best_km ? km(t.best_km) : "—", "best DX worked"], [decodes.toLocaleString(), "decodes, 24 h"],
    [heardStations, "stations heard, 24 h"], [j.countries.length, "countries heard, 24 h"],
    [best ? km(best.dist_km) : "—", best ? `best heard: ${best.from_call}` : "best heard"],
  ];
  loadQslStats(t);
  const h0 = Math.floor(now() / 3600) * 3600 - 23 * 3600;
  const hours = Array.from({ length: 24 }, (_, i) => h0 + i * 3600);
  const max = Math.max(1, ...hours.map((h) => perHour[h] || 0));
  $("#stats").innerHTML = `
    <div class="tiles">${tiles.map(([v, k]) => `<div class="tile"><div class="v">${esc(v)}</div><div class="k">${esc(k)}</div></div>`).join("")}</div>
    <h3>Decodes per hour (UTC)</h3>
    <div class="bars">${hours.map((h) => `<div style="height:${((perHour[h] || 0) / max) * 100}%" title="${hm(h)}Z: ${perHour[h] || 0}"></div>`).join("")}</div>
    <div class="bars-x"><span>${hm(hours[0])}</span><span>${hm(hours[12])}</span><span>${hm(hours[23])}</span></div>
    <h3>Countries heard, last 24 h</h3>
    <table class="plain"><tr><th>Country</th><th>Cont</th><th class="n">Stations</th><th class="n">Farthest</th></tr>
    ${j.countries.slice(0, 20).map((c) => `<tr><td>${esc(c.country)}</td><td>${esc(c.cont)}</td><td class="n">${c.stations}</td><td class="n">${km(c.dist_km)}</td></tr>`).join("")}</table>
    <h3>QSOs by band</h3>
    <table class="plain"><tr><th>Band</th><th class="n">QSOs</th><th class="n">DXCC</th><th class="n">QSL</th></tr>
    ${j.qso_bands.map((b) => `<tr><td>${esc(b.band)}</td><td class="n">${b.qsos}</td><td class="n">${b.entities}</td><td class="n">${b.confirmed || 0}</td></tr>`).join("") || '<tr><td colspan="4" class="dim">none yet</td></tr>'}</table>`;
}
async function loadQslStats(t) {
  let s, log;
  try { [s, log] = await Promise.all([api("/api/qsl"), api("/api/qsos?limit=10&sort=qsl")]); } catch (e) { return; }
  const rows = log.items.filter((q) => q.qsl && q.qsl.length);
  const tiles = [[t.confirmed || 0, "QSOs confirmed"], [t.entities_confirmed || 0, "DXCC confirmed"],
    [s.cards, "QSLs imported"], [s.unmatched_count, "QSLs without a QSO here"]];
  $("#stats-qsl").innerHTML = `
    <div class="tiles">${tiles.map(([v, k]) => `<div class="tile"><div class="v">${esc(v)}</div><div class="k">${esc(k)}</div></div>`).join("")}</div>
    ${rows.length ? `<table class="plain"><tr><th>Latest confirmed</th><th>Country</th><th>Band</th><th>Date</th></tr>
    ${rows.map((q) => `<tr><td>${esc(q.call)}${qslBadge(q.qsl)}</td><td>${esc(q.country || "")}</td><td>${esc(q.band || "")}</td><td>${ymd(q.start)}</td></tr>`).join("")}</table>`
    : `<p class="small dim">${s.cards ? "None of the imported QSLs matches a QSO in this log." : "No QSLs imported yet. Download your confirmations as an ADIF file from LoTW or eQSL, then choose it with Import QSLs."}</p>`}`;
}
$("#qsl-log").addEventListener("click", () => {
  S.logSort = "qsl"; store("ft8d.logsort", S.logSort); $("#log-sort").value = S.logSort;
  showTab("log");
});

/* ---------- activity ---------- */
function renderEvents() {
  $("#events").innerHTML = S.events.slice(0, 200).map((e) =>
    `<li><time>${hms(e.ts)}</time><span class="${esc(e.level)}">${esc(e.text)}</span></li>`).join("");
}

/* ---------- settings ---------- */
const huntFlags = ["hunt_ignore_snr", "hunt_skip_today", "hunt_directed", "hunt_busy", "hunt_open"];
const huntModes = ["hunt_order", "hunt_first", "hunt_country_mode", "hunt_continent_mode"];
const continents = { AF: "Africa", AN: "Antarctica", AS: "Asia", EU: "Europe", NA: "North America", OC: "Oceania", SA: "South America" };
$("#hunt-continents").innerHTML = Object.entries(continents).map(([code, name]) =>
  `<label><input type="checkbox" name="hunt_continents" value="${code}"> ${name}</label>`).join("");

let countries = [], selectedCountries = new Set();
const countryQuery = $("#country-query");
function renderCountries() {
  const query = countryQuery.value.trim().toLowerCase();
  const button = (name, remove) =>
    `<button type="button" data-country="${esc(name)}" aria-label="${remove ? "Remove" : "Add"} ${esc(name)}">${esc(name)} ${remove ? "×" : "+"}</button>`;
  $("#country-selected").innerHTML = [...selectedCountries].sort().map(name => button(name, true)).join("");
  const matches = countries.filter(name => !selectedCountries.has(name) && name.toLowerCase().includes(query));
  $("#country-results").innerHTML = matches.map(name => button(name, false)).join("") ||
    (countries.length ? "No more matches" : "Country list unavailable");
}
S.loaders.settings = async () => {
  try {
    countries = (await api("/api/countries")).sort();
    renderCountries();
  } catch (e) { toast(e.message, true); }
};
countryQuery.addEventListener("input", renderCountries);
countryQuery.addEventListener("keydown", e => {
  if (e.key === "Enter") {
    e.preventDefault();
    $("#country-results button:only-child")?.click();
  }
});
$("#settings").addEventListener("click", e => {
  const name = e.target.dataset.country;
  if (!name) return;
  if (!selectedCountries.delete(name)) selectedCountries.add(name);
  $("#settings").dataset.dirty = "1";
  renderCountries();
  countryQuery.focus();
});
function updateSnr(f) {
  f.hunt_ignore_snr.disabled = f.hunt_order.value !== "farthest";
  f.hunt_min_snr.disabled = !f.hunt_ignore_snr.disabled && f.hunt_ignore_snr.checked;
}
$("#settings").addEventListener("change", e => updateSnr(e.currentTarget));
function fillSettings(st) {
  const f = $("#settings");
  f.hunt_filter.value = st.hunt_filter;
  for (const key of huntFlags) f[key].checked = !!st[key];
  for (const key of huntModes) f[key].value = st[key] || f[key].options[0].value;
  f.hunt_min_km.value = st.hunt_min_km || 0;
  f.hunt_daily_limit.value = st.hunt_daily_limit || 0;
  f.skip_band.checked = !st.hunt_dupes;
  updateSnr(f);
  for (const input of f.hunt_continents) input.checked = (st.hunt_continents || []).includes(input.value);
  const names = st.hunt_countries || [];
  if (names.length !== selectedCountries.size || names.some(name => !selectedCountries.has(name))) {
    selectedCountries = new Set(names);
    renderCountries();
  }
  f.hunt_min_snr.value = st.hunt_min_snr;
  f.cq_modifier.value = st.cq_modifier || "";
  f.max_tries.value = st.max_tries || 5;
  f.txf_mode.value = st.tx_freq ? "fixed" : "auto";
  f.tx_freq.value = st.tx_freq || 1500;
  f.hop_minutes.value = st.hop_minutes;
  f.hop_mode.value = st.hop_mode || "rotate";
  f.waterfall.checked = S.waterfall;
  $("#hop-bands").innerHTML = st.bands.map((b) => `<label><input type="checkbox" name="hop" value="${b}" ${st.hop.includes(b) ? "checked" : ""}> ${b}</label>`).join("");
}
$("#settings").addEventListener("input", e => {
  if (e.target !== countryQuery) e.currentTarget.dataset.dirty = "1";
});
$("#settings").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = e.target;
  S.waterfall = f.waterfall.checked; store("ft8d.waterfall", S.waterfall ? "1" : "0"); applyWaterfallPref();
  const values = {
    hunt_filter: f.hunt_filter.value, hunt_min_snr: +f.hunt_min_snr.value, cq_modifier: f.cq_modifier.value.trim(),
    max_tries: +f.max_tries.value, hop: $$("input[name=hop]:checked", f).map((x) => x.value), hop_minutes: +f.hop_minutes.value,
    hop_mode: f.hop_mode.value,
    hunt_min_km: +f.hunt_min_km.value, hunt_daily_limit: +f.hunt_daily_limit.value,
    hunt_dupes: !f.skip_band.checked, hunt_countries: [...selectedCountries],
    hunt_continents: $$("input[name=hunt_continents]:checked", f).map(x => x.value),
  };
  for (const key of huntModes) values[key] = f[key].value;
  for (const key of huntFlags) values[key] = f[key].checked;
  const ok = (await control({ action: "settings", values })) &&
    (await control({ action: "tx_freq", freq: f.txf_mode.value === "fixed" ? +f.tx_freq.value : 0 }));
  if (ok) { delete f.dataset.dirty; toast("Saved"); }
});
function renderHopLast(st) {
  const c = st.band_check, el = $("#hop-last");
  el.hidden = !c || st.hop_mode !== "best";
  if (!c) return;
  const parts = Object.entries(c.scores).map(([b, n]) => `${b} ${n}`).join(", ");
  const closed = c.closed && c.closed.length ? `${c.closed.join(", ")} closed${c.muf != null ? ` (MUF ${c.muf.toFixed(1)} MHz)` : ""}` : "";
  el.textContent = `Last check ${hm(c.ts)}Z: ` + [parts && `stations not worked yet in ${c.slots} slots: ${parts}`, closed, c.storm && "storm: 20 m and up counted 30 % less"].filter(Boolean).join("; ") + `. Chose ${c.band}.`;
}
function renderWx(st) {
  const w = st.spacewx, el = $("#wx-box");
  el.hidden = !w;
  if (!w) return;
  const i = w.iono;
  const bits = [];
  if (i) bits.push(`MUF ${i.muf.toFixed(1)}`);
  if (w.kp != null) bits.push(`<span class="${w.storm ? "storm" : ""}">Kp ${(+w.kp).toFixed(1)}</span>`);
  if (w.sfi != null) bits.push(`SFI ${Math.round(w.sfi)}`);
  const hop = st.hop || [];
  const shut = (w.closed || []).filter((b) => hop.includes(b));
  if (shut.length) bits.push(shut.map((b) => `<span class="shut">${esc(b)}</span>`).join(" "));
  $("#wx-txt").innerHTML = bits.join(" · ") || "—";
  el.title = [
    i ? `${i.name} ionosonde (${i.code}), ${i.km} km away, at ${hm(i.time)}Z: MUF(3000) ${i.muf.toFixed(2)} MHz${i.fof2 != null ? `, foF2 ${i.fof2} MHz` : ""}. Bands above it count as closed for band checks.` : "No ionosonde within range has fresh data, so every band counts as open.",
    w.kp != null ? `Kp ${(+w.kp).toFixed(2)} (NOAA, ${hm(w.kp_time)}Z)${w.storm ? ": geomagnetic storm, 20 m and up count 30 % less in band checks" : ""}.` : "",
    w.sfi != null ? `Solar flux ${Math.round(w.sfi)} (10.7 cm, ${ymd(w.sfi_time)}).` : "",
  ].filter(Boolean).join("\n");
}
$("#logout").addEventListener("click", () => { store("ft8d.token", null); S.token = ""; askToken(); });
function renderSysinfo(st) {
  const ok = (b) => (b ? '<span class="ok">ok</span>' : '<span class="bad">no</span>');
  const up = Math.floor(st.uptime / 3600) + " h " + Math.floor((st.uptime % 3600) / 60) + " min";
  const rows = [
    ["Radio", `${ok(st.radio.connected)} ${esc(st.radio.model || st.radio.backend)}${st.radio.firmware ? " fw " + esc(st.radio.firmware) : ""}${st.radio.keyed ? ' <span class="bad">KEYED</span>' : ""} ${esc(st.radio.error || "")}`],
    ["Audio", `${ok(st.audio.ok)} ${esc(st.audio.device || "")} ${esc(st.audio.error || "")}`],
    ["Decoder", st.decoder.ms != null ? `${st.decoder.ms} ms per slot, input ${st.decoder.level_db != null ? st.decoder.level_db.toFixed(1) + " dBFS" : "—"}` : "—"],
    ["RX gain", st.radio.gain_range ? (st.radio.gain_db != null ? `${st.radio.gain_db} dB on ${esc(st.band)}` : "—") : "not adjustable from ft8d"],
    ["TX power", st.radio.power_settable ? `${st.radio.power_pct}%${st.radio.power_w ? " (" + fmtW(st.radio.power_w) + ")" : ""}` : st.radio.power_w ? `${fmtW(st.radio.power_w)}${st.radio.backend === "qmx" ? ", fixed by the supply voltage" : ", nominal"}` : "—"],
    ["Last decode", st.decoder.last ? `${hms(st.decoder.last.slot)}Z, ${st.decoder.last.count} messages` : "—"],
    ["Clock", `${ok(st.ntp !== false)} NTP${st.clock_dt != null ? `, median DT ${st.clock_dt.toFixed(2)} s` : ""}`],
    ["TX bands", esc(st.tx_bands.join(", "))],
    ["PSK Reporter upload", st.psk_upload ? "on" : "off"],
    ["Uptime", up], ["Version", esc(st.version)],
  ];
  $("#sysinfo").innerHTML = rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${v}</dd>`).join("");
}

/* ---------- boot ---------- */
applyWaterfallPref();
connect();
if (S.startTab) showTab(S.startTab);
