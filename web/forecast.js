"use strict";

(function () {
  const HOUR = 3600;
  const LEVELS = { good: "Good", fair: "Fair", poor: "Poor", closed: "Closed" };
  const SECT = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"];
  const EDGES = [0, 707, 1225, 2121, 3873, 6325, 9798, 13856, 20000];
  const fc = { band: null, ant: null, data: null, hour: null, busy: false, inp: {}, details: {} };

  function loadPrefs() {
    try { Object.assign(fc.inp, JSON.parse(load("ft8d.fc.inp") || "{}")); Object.assign(fc.details, JSON.parse(load("ft8d.fc.details") || "{}")); } catch (e) { /* bad json */ }
    fc.band = load("ft8d.fc.band") || null;
  }
  const savePrefs = () => { store("ft8d.fc.inp", JSON.stringify(fc.inp)); store("ft8d.fc.details", JSON.stringify(fc.details)); store("ft8d.fc.band", fc.band); };

  function query() {
    const p = new URLSearchParams({ band: fc.band });
    const m = { sfi: "sfi", kp: "kp", muf: "muf", power: "power", heading: "heading", limit: "limit" };
    for (const [k, v] of Object.entries(m)) if (fc.inp[k] !== undefined && fc.inp[k] !== "") p.set(v, fc.inp[k]);
    p.set("profile", fc.inp.profile || fc.ant.default);
    const d = Object.fromEntries(Object.entries(fc.details).filter(([, v]) => v !== "" && v != null));
    if (Object.keys(d).length) p.set("details", JSON.stringify(d));
    return p.toString();
  }

  async function fetchForecast() {
    if (fc.busy) { fc.again = true; return; }
    fc.busy = true;
    try {
      fc.data = await api(`/api/forecast?${query()}`);
      if (fc.hour === null) fc.hour = Math.floor((now() - fc.data.day) / HOUR);
      fc.hour = Math.min(23, Math.max(0, fc.hour));
      render();
    } catch (e) { toast(`Forecast: ${e.message}`, true); }
    fc.busy = false;
    if (fc.again) { fc.again = false; fetchForecast(); }
  }

  function controls() {
    const a = fc.ant, d = fc.data, inp = d ? d.inputs : {};
    const prof = fc.inp.profile || a.default;
    const cur = a.profiles.find((p) => p.key === prof);
    const ph = (v) => (v == null ? "auto" : v);
    const num = (k, label, step, placeholder, title) =>
      `<label title="${esc(title)}"><span>${label} ${["kp", "muf", "sfi", "limit"].includes(k) ? termHelp(k) : ""}</span><input type="number" step="${step}" data-k="${k}" value="${esc(fc.inp[k] ?? "")}" placeholder="${esc(placeholder)}"></label>`;
    const endfed = prof === a.default;
    const dt = fc.details;
    return `
    <div class="chips" id="fc-bands">${a.bands.map((b) => `<button type="button" data-b="${b}" class="${b === fc.band ? "active" : ""}">${b}</button>`).join("")}</div>
    <div class="fc-inputs">
      ${num("sfi", "Solar flux", 1, ph(inp.sfi), "10.7 cm solar flux index; empty = the latest measured")}
      ${num("kp", "Kp", 0.33, ph(inp.kp), "Planetary K index, 0 (quiet) to 9; empty = the latest")}
      ${num("muf", "MUF MHz", 0.1, ph(inp.muf), "Maximum usable frequency (3000 km) from the nearest ionosonde; empty = latest if recent")}
      ${num("power", "Power W", 1, `${inp.power_w ?? ""} (radio)`, "Your transmit power; empty = what the station used so far")}
      ${num("limit", "Decode limit dB", 1, "-21", "Weakest signal the decoder still copies")}
      <label>Antenna<select id="fc-ant">${a.profiles.map((p) => `<option value="${p.key}" ${p.key === prof ? "selected" : ""}>${esc(p.name)}</option>`).join("")}</select></label>
      ${cur && cur.directional ? num("heading", "Beam heading °", 5, "0", "Where the beam points (0 = north)") : ""}
      <button type="button" id="fc-reset" class="ghost">Reset</button>
    </div>
    <p class="dim small" id="fc-antnote">${esc(cur ? cur.note : "")}${cur && fc.band && cur.bands[fc.band] == null ? ` <b class="warn-t">This antenna is not usable on ${fc.band}.</b>` : ""}</p>
    ${endfed ? `<details class="fc-details" ${Object.keys(dt).some((k) => dt[k] !== "" && dt[k] != null) ? "open" : ""}><summary>My end-fed wire: details (optional)</summary>
      <div class="fc-inputs">
        <label>Wire length m<input type="number" step="0.5" data-d="length_m" value="${esc(dt.length_m ?? "")}" placeholder="unknown"></label>
        <label>Transformer<select data-d="transformer">${["unknown", "49:1", "9:1", "none"].map((o) => `<option ${dt.transformer === o ? "selected" : ""}>${o}</option>`).join("")}</select></label>
        <label>Tuner<select data-d="tuner"><option value="1" ${dt.tuner !== false ? "selected" : ""}>yes</option><option value="0" ${dt.tuner === false ? "selected" : ""}>no</option></select></label>
        <label>Height m<input type="number" step="0.5" data-d="height_m" value="${esc(dt.height_m ?? "")}" placeholder="unknown"></label>
        <label>Slope °<input type="number" step="5" data-d="slope_deg" value="${esc(dt.slope_deg ?? "")}" placeholder="0"></label>
      </div>
      <p class="dim small">Leave it empty and the station's own decodes calibrate the wire: ${calNote()}</p></details>` : ""}`;
  }

  function calNote() {
    const c = fc.ant.calibration && fc.ant.calibration.bands || {};
    const ks = Object.keys(c);
    return ks.length ? ks.map((b) => `${b}: ${c[b].band_hours} listened band-hours`).join(", ") : "no data yet";
  }

  function tiles(d) {
    const day = d.hours.reduce((a, h) => a + h.decodes.mid, 0), q = d.hours.reduce((a, h) => a + h.qsos, 0);
    const nowH = Math.floor((now() - d.day) / HOUR), cur = d.hours[Math.min(23, Math.max(0, nowH))];
    const best = d.hours.reduce((a, h) => (h.decodes.mid > a.decodes.mid ? h : a), d.hours[0]);
    const far = Math.max(0, ...d.hours.map((h) => h.dist_max || 0));
    const t = [[LEVELS[cur.level], `now (${String(cur.hour).padStart(2, "0")}Z)`], [day.toLocaleString(), "decodes expected today", "decode"],
      [`${String(best.hour).padStart(2, "0")}:00Z`, "best hour"], [far ? km(far) : "—", "farthest expected"], [q.toFixed(0), "QSOs if you transmit", "qso"]];
    return `<div class="tiles">${t.map(([v, k, term]) => `<div class="tile"><div class="v">${esc(v)}</div><div class="k">${esc(k)} ${term ? termHelp(term) : ""}</div></div>`).join("")}</div>`;
  }

  const SUN = { day: "#f2cc60", grey: "#f0883e", night: "var(--line)" };

  function hourlyChart(d) {
    const hs = d.hours, max = Math.max(1, ...hs.map((h) => h.decodes.hi), ...d.today.hours.map((h) => h.rate || 0));
    const f = Charts.frame({ h: 215, m: { b: 46 }, x: [-0.5, 23.5], y: [0, max * 1.05], xt: [0, 3, 6, 9, 12, 15, 18, 21, 23], xfmt: (v) => String(v).padStart(2, "0"), ylabel: "decodes / hour" });
    const bw = f.iw / 24 - 2;
    let m = "";
    hs.forEach((h) => {
      const sel = h.hour === fc.hour ? " sel" : "";
      m += `<rect class="fc-hit" data-h="${h.hour}" x="${f.x(h.hour - .5)}" y="${f.mg.t}" width="${f.iw / 24}" height="${f.ih}"/>`;
      m += `<rect class="fc-bar lv-${h.level}${sel}" x="${(f.x(h.hour) - bw / 2).toFixed(1)}" y="${f.y(h.decodes.mid).toFixed(1)}" width="${bw.toFixed(1)}" height="${(f.y(0) - f.y(h.decodes.mid)).toFixed(1)}"><title>${String(h.hour).padStart(2, "0")}:00Z ${LEVELS[h.level]}: ${h.decodes.lo}–${h.decodes.hi} decodes, SNR ${h.snr.p10 ?? "?"}…${h.snr.p90 ?? "?"} dB</title></rect>`;
      m += `<line class="fc-whisk" x1="${f.x(h.hour)}" x2="${f.x(h.hour)}" y1="${f.y(h.decodes.lo)}" y2="${f.y(h.decodes.hi)}"/>`;
      const bx = f.x(h.hour) - bw / 2, by = f.h - 38;
      m += `<rect x="${bx.toFixed(1)}" y="${by}" width="${bw.toFixed(1)}" height="7" fill="${SUN[h.sun.near]}"><title>Your end: ${h.sun.near}</title></rect>`;
      m += `<rect x="${bx.toFixed(1)}" y="${by + 9}" width="${bw.toFixed(1)}" height="7" fill="${h.sun.far ? SUN[h.sun.far] : "none"}"><title>Far end: ${h.sun.far || "?"}</title></rect>`;
    });
    d.today.hours.forEach((o) => {
      if (o.rate != null && o.exposure >= 0.1) {
        const i = Math.floor((o.t - d.day) / HOUR);
        m += `<circle class="fc-obs" cx="${f.x(i)}" cy="${f.y(o.rate)}" r="4"><title>Heard ${o.decodes} decodes in ${Math.round(o.exposure * 60)} min (${o.rate}/h)</title></circle>`;
      }
    });
    const nh = (now() - d.day) / HOUR;
    if (nh >= 0 && nh < 24) m += `<line class="fc-now" x1="${f.x(nh - .5)}" x2="${f.x(nh - .5)}" y1="${f.mg.t}" y2="${f.y(0)}"/>`;
    m += `<text class="ch-tick" x="${f.mg.l - 5}" y="${f.h - 31}" text-anchor="end">you</text><text class="ch-tick" x="${f.mg.l - 5}" y="${f.h - 22}" text-anchor="end">far</text>`;
    return Charts.wrap(f, m, "Expected decodes per hour of the day, UTC") +
      Charts.legend([["var(--accent)", "forecast (whisker: likely range)"], ["var(--good)", "heard today so far"], ["#f2cc60", "day"], ["#f0883e", "grey line"], ["var(--line)", "night"]]);
  }

  function snrChart(d) {
    const hs = d.hours.filter((h) => h.snr.p50 != null);
    const f = Charts.frame({ h: 150, x: [-0.5, 23.5], y: [-26, 12], yt: [-24, -18, -12, -6, 0, 6, 12], xt: [0, 3, 6, 9, 12, 15, 18, 21, 23], xfmt: (v) => String(v).padStart(2, "0"), ylabel: "SNR dB" });
    const top = hs.map((h) => [h.hour, h.snr.p90]), bot = hs.map((h) => [h.hour, h.snr.p10]).reverse();
    const poly = [...top, ...bot].map(([x, y]) => `${f.x(x).toFixed(1)},${f.y(y).toFixed(1)}`).join(" ");
    let m = `<line class="ch-limitline" x1="${f.mg.l}" x2="${Charts.W - f.mg.r}" y1="${f.y(d.inputs.limit_db)}" y2="${f.y(d.inputs.limit_db)}"/>`;
    m += hs.length ? `<polygon class="fc-band" points="${poly}"/>` : "";
    m += Charts.path(f, hs.map((h) => [h.hour, h.snr.p50]), "ln ln-med");
    d.today.hours.forEach((o) => { if (o.snr_p50 != null && o.exposure >= 0.1) m += `<circle class="fc-obs" cx="${f.x(Math.floor((o.t - d.day) / HOUR))}" cy="${f.y(o.snr_p50)}" r="3.5"><title>median ${o.snr_p50} dB, best ${o.snr_max}</title></circle>`; });
    return Charts.wrap(f, m, "Expected SNR range per hour") + Charts.legend([["var(--accent)", "median (shaded: weak to strong decodes)"], ["var(--good)", "heard today"], ["var(--muted)", `limit ${d.inputs.limit_db} dB`]]);
  }

  function polar(d, h) {
    const R = 120, rad = (dist) => (dist <= 0 ? 0 : Math.max(0, Math.log(dist / 250) / Math.log(20000 / 250)) * R);
    const cells = h.cells, mx = Math.max(...cells, 1e-6);
    const pt = (r, az) => { const a = (az - 90) * Math.PI / 180; return [(r * Math.cos(a)).toFixed(1), (r * Math.sin(a)).toFixed(1)]; };
    let s = "";
    for (let ring = 0; ring < 8; ring++) for (let sec = 0; sec < 8; sec++) {
      const v = cells[ring * 8 + sec] / mx, r0 = rad(EDGES[ring]), r1 = rad(EDGES[ring + 1]);
      const a0 = sec * 45 - 22.5, a1 = sec * 45 + 22.5;
      const [x0, y0] = pt(r1, a0), [x1, y1] = pt(r1, a1), [x2, y2] = pt(r0, a1), [x3, y3] = pt(r0, a0);
      s += `<path class="fc-cell" style="opacity:${(0.06 + 0.94 * Math.sqrt(v)).toFixed(2)}" d="M${x0},${y0}A${r1},${r1} 0 0 1 ${x1},${y1}L${x2},${y2}A${r0},${r0} 0 0 0 ${x3},${y3}Z"><title>${SECT[sec]} ${EDGES[ring]}–${EDGES[ring + 1]} km: ${cells[ring * 8 + sec].toFixed(1)} decodes/h</title></path>`;
    }
    for (const dist of [1000, 3000, 8000]) s += `<circle class="fc-ring" r="${rad(dist).toFixed(1)}"/><text class="ch-tick" x="3" y="${(-rad(dist) - 2).toFixed(1)}">${dist / 1000} Mm</text>`;
    SECT.forEach((n, i) => { const [x, y] = pt(R + 11, i * 45); s += `<text class="ch-tick" x="${x}" y="${(+y + 3.5).toFixed(1)}" text-anchor="middle">${n}</text>`; });
    for (const x of S.heardBy || []) {
      if (x.band !== d.band || x.az == null || !x.dist_km) continue;
      const [px, py] = pt(rad(x.dist_km), x.az);
      s += `<circle class="fc-psk" cx="${px}" cy="${py}" r="3"><title>${esc(x.call)} heard you: ${x.dist_km} km${x.snr != null ? `, ${x.snr} dB` : ""} (PSK Reporter, last hour)</title></circle>`;
    }
    return `<svg class="polar" viewBox="-145 -140 290 280" role="img" aria-label="Where the signals come from">${s}</svg>`;
  }

  function hourDetail(d) {
    const h = d.hours[fc.hour];
    const regs = h.regions.map((r) => `<li><b>${esc(r.continent || "")}</b> ${esc(r.label)} <span class="dim">(${Math.round(r.share * 100)} %)</span></li>`).join("");
    return `<div class="fc-hour"><div>${polar(d, h)}</div><div>
      <h3>${String(h.hour).padStart(2, "0")}:00–${String(h.hour).padStart(2, "0")}:59 UTC · ${LEVELS[h.level]}</h3>
      <ul class="fc-list"><li>${h.decodes.lo.toLocaleString()}–${h.decodes.hi.toLocaleString()} decodes, about ${h.stations} stations</li>
      <li>signals ${h.snr.p10 ?? "?"} to ${h.snr.p90 ?? "?"} dB (median ${h.snr.p50 ?? "?"})</li>
      <li>farthest ${h.dist_max ? km(h.dist_max) : "none expected"}</li>
      <li>about ${h.qsos} QSOs if you transmit</li>
      <li>sun: you ${h.sun.near}, far end ${h.sun.far || "?"}</li></ul>
      ${(S.heardBy || []).some((x) => x.band === d.band && x.az != null) ? `<p class="dim small"><span class="fc-psk-key"></span> pink dots: stations that reported hearing you in the last hour (PSK Reporter) ${termHelp("psk")}</p>` : ""}<p class="dim small">Where from (top regions):</p><ul class="fc-list">${regs || "<li class='dim'>nothing expected</li>"}</ul></div></div>`;
  }

  function table(d) {
    return `<table class="plain fc-table"><tr><th>UTC</th><th></th><th class="n">Decodes</th><th class="n">SNR dB</th><th class="n">Farthest</th><th class="n">QSOs</th></tr>` +
      d.hours.map((h) => `<tr data-h="${h.hour}" class="${h.hour === fc.hour ? "cur" : ""}"><td>${String(h.hour).padStart(2, "0")}</td><td><span class="pill lv-${h.level}">${LEVELS[h.level]}</span></td>
      <td class="n">${h.decodes.lo}–${h.decodes.hi}</td><td class="n">${h.snr.p10 ?? "–"} … ${h.snr.p90 ?? "–"}</td><td class="n">${h.dist_max ? km(h.dist_max) : ""}</td><td class="n">${h.qsos}</td></tr>`).join("") + "</table>";
  }

  function todayCard(d) {
    const t = d.today;
    if (!t.listened_h) return `<div class="fc-today dim">Nothing heard yet today on ${d.band}. Listen on this band and your results appear here against the forecast.</div>`;
    const ratio = t.ratio == null ? "" : `${Math.round(t.ratio * 100)} % of the forecast`;
    const msg = t.beats.length ? `<b class="good-t">Beating the forecast: ${t.beats.map((b) => ({ rate: "more decodes", distance: "farther DX", snr: "stronger signals" }[b])).join(", ")}!</b>` : "Close to what was expected.";
    return `<div class="fc-today ${t.beats.length ? "beat" : ""}"><div>Today so far on ${d.band}: <b>${t.decodes.toLocaleString()}</b> decodes in ${Math.round(t.listened_h * 60)} min of listening vs ${t.expected_decodes.toLocaleString()} expected${ratio ? ` (${ratio})` : ""}.
      ${t.dist_max ? ` Farthest ${km(t.dist_max)}${t.forecast_dist_max ? ` (forecast ${km(t.forecast_dist_max)})` : ""}.` : ""} ${msg}</div></div>`;
  }

  function celebrate(d) {
    const t = d.today;
    const key = `ft8d.fc.cele.${d.day}.${d.band}`;
    const done = (load(key) || "").split(",");
    const fresh = t.beats.filter((b) => !done.includes(b));
    if (!fresh.length) return;
    store(key, t.beats.join(","));
    const box = document.createElement("div");
    box.className = "confetti";
    box.innerHTML = Array.from({ length: 36 }, (_, i) => `<i style="left:${Math.random() * 100}%;animation-delay:${(Math.random() * .6).toFixed(2)}s;background:${["#e3b341", "#3fb950", "#58a6ff", "#ff7b72", "#bc8cff"][i % 5]}"></i>`).join("");
    document.body.appendChild(box);
    setTimeout(() => box.remove(), 3500);
    toast("Today beats the forecast! 🎉");
  }

  function dataNote(d) {
    const c = d.calibration;
    return `<p class="dim small">Model: ${esc(d.model)}${d.physics ? ` (history plus VOACAP physics) ${termHelp("voacap")}` : " (history only)"}, from ${d.data.listened_hours} listened hours over ${d.data.days} days (${d.data.samples} band-hours). ` +
      `${c ? `Calibrated on ${c.band_hours} band-hours of ${d.band}.` : `${d.band} has not been listened to yet: physics only, treat with care.`} ` +
      `Solar flux ${d.inputs.sfi ?? "?"}, sunspot number about ${d.ssn ?? "?"}, Kp ${d.inputs.kp ?? "?"}${d.inputs.muf ? `, MUF ${d.inputs.muf} MHz` : ""}. ` +
      `${d.shift_db.rx ? `Antenna effect vs the wire: ${d.shift_db.rx > 0 ? "+" : ""}${d.shift_db.rx} dB receive, ${d.shift_db.tx > 0 ? "+" : ""}${d.shift_db.tx} dB transmit (power included).` : ""}</p>`;
  }

  function render() {
    const d = fc.data;
    if (!d) return;
    const out = $("#fc-out");
    out.innerHTML = !d.usable ? `<p class="empty">This antenna can't be used on ${esc(d.band)}.</p>` :
      !d.data.samples ? `<p class="empty">No history on ${esc(d.band)} yet. Let the station listen on this band for a few hours and the forecast fills in.</p>` :
      tiles(d) + todayCard(d) + '<div id="reach"></div>' + `<h3>Expected decodes per hour (UTC) ${termHelp("decode")} · day, grey line ${termHelp("grey")} and night</h3>` + hourlyChart(d) +
      `<h3>Expected signal strength (SNR) ${termHelp("snr")}</h3>` + snrChart(d) + "<h3>Hour in detail</h3>" + '<div id="selected-hour">' + hourDetail(d) + '</div>' + "<h3>All hours</h3>" + table(d) + dataNote(d);
    Reach.stop();
    if ($("#reach")) Reach.mount($("#reach"), d, fc.hour, S.heardBy || [], hour => {
      fc.hour = hour;
      $("#selected-hour").innerHTML = hourDetail(d);
      out.querySelectorAll(".fc-bar").forEach((bar,i) => bar.classList.toggle("sel", i === hour));
      out.querySelectorAll("tr[data-h]").forEach(row => row.classList.toggle("cur", +row.dataset.h === hour));
    });
    celebrate(d);
  }

  function build() {
    $("#fc").innerHTML = `<div id="fc-ctl"></div><div id="fc-out"></div>`;
    const ctl = $("#fc-ctl");
    ctl.addEventListener("click", (e) => {
      const b = e.target.closest("[data-b]");
      if (b) { fc.band = b.dataset.b; fc.hour = null; savePrefs(); drawControls(); fetchForecast(); }
      if (e.target.id === "fc-reset") { fc.inp = {}; fc.details = {}; savePrefs(); drawControls(); fetchForecast(); }
    });
    let t;
    const later = () => { clearTimeout(t); t = setTimeout(fetchForecast, 450); };
    ctl.addEventListener("input", (e) => {
      const el = e.target;
      if (el.dataset.k) { fc.inp[el.dataset.k] = el.value; }
      else if (el.dataset.d) { fc.details[el.dataset.d] = el.dataset.d === "tuner" ? el.value === "1" : (el.type === "number" ? el.value : el.value); }
      else return;
      savePrefs(); later();
    });
    ctl.addEventListener("change", (e) => {
      if (e.target.id === "fc-ant") { fc.inp.profile = e.target.value; savePrefs(); drawControls(); fetchForecast(); }
    });
    $("#fc-out").addEventListener("click", (e) => {
      const el = e.target.closest("[data-h]");
      if (el) { fc.hour = +el.dataset.h; render(); }
    });
  }

  function drawControls() {
    const act = document.activeElement, k = act && (act.dataset.k || act.dataset.d);
    $("#fc-ctl").innerHTML = controls();
    if (k) { const n = $(`[data-k="${k}"], [data-d="${k}"]`, $("#fc-ctl")); if (n) n.focus(); }
  }

  async function loadForecast() {
    if (!fc.built) { fc.built = true; loadPrefs(); build(); }
    try { fc.ant = await api("/api/antennas"); } catch (e) { return; }
    if (!fc.band || !fc.ant.bands.includes(fc.band)) fc.band = (S.status && S.status.band) || "20m";
    drawControls();
    fetchForecast();
  }

  S.loaders.forecast = loadForecast;
  if (S.tab === "forecast") loadForecast();
})();
