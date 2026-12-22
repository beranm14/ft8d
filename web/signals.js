"use strict";

(function () {
  const DAY = 86400, HOUR = 3600;
  const DISTS = [["Any distance", null, null], ["< 1000 km", 0, 1000], ["1000 – 3000 km", 1000, 3000],
    ["3000 – 6000 km", 3000, 6000], ["6000 – 10000 km", 6000, 10000], ["> 10000 km", 10000, null]];
  const CONTS = [["EU", "Europe"], ["NA", "N. America"], ["SA", "S. America"], ["AS", "Asia"], ["AF", "Africa"], ["OC", "Oceania"], ["?", "no grid"]];
  const sg = { t0: null, t1: null, preset: "today", band: "", conts: new Set(), dist: 0, timeline: [], busy: false, last: null, knownBands: [] };
  const fmtDay = (t) => new Date(t * 1000).toISOString().slice(5, 10);
  const fmtDayHM = (t) => `${ymd(t)} ${hm(t)}Z`;

  function presetRange(p) {
    const n = Math.floor(now());
    if (p === "today") { const d = new Date(n * 1000); d.setHours(0, 0, 0, 0); return [d.getTime() / 1000, n + 60]; }
    if (p === "7d") return [n - 7 * DAY, n + 60];
    const first = sg.timeline.length ? sg.timeline[0].hour : n - DAY;
    return [first, n + 60];
  }

  function brushSvg() {
    const tl = sg.timeline;
    if (!tl.length) return "";
    const lo = tl[0].hour, hi = Math.max(tl[tl.length - 1].hour + HOUR, now());
    const max = Math.max(...tl.map((r) => r.decodes), 1);
    const f = Charts.frame({ h: 70, m: { l: 10, t: 4, b: 18 }, x: [lo, hi], y: [0, max], yt: [], xfmt: fmtDay });
    const bw = Math.max(0.6, f.iw / ((hi - lo) / HOUR) - 0.3);
    const marks = Charts.bars(f, tl.map((r) => [r.hour + HOUR / 2, r.decodes]), bw, "ch-bar");
    const x0 = f.x(Math.max(lo, sg.t0)), x1 = f.x(Math.min(hi, sg.t1));
    const sel = `<rect class="br-sel" x="${x0}" y="${f.mg.t}" width="${Math.max(2, x1 - x0)}" height="${f.ih}"/>` +
      `<rect class="br-handle" x="${x0 - 2}" y="${f.mg.t}" width="4" height="${f.ih}"/><rect class="br-handle" x="${x1 - 2}" y="${f.mg.t}" width="4" height="${f.ih}"/>`;
    sg.frame = { lo, hi, f };
    return Charts.wrap(f, marks + sel, "Decodes per hour with the selected date range");
  }

  function attachBrush(svg) {
    if (!svg || !sg.frame) return;
    const { lo, hi, f } = sg.frame;
    const toT = (ev) => {
      const r = svg.getBoundingClientRect();
      const px = ((ev.clientX - r.left) / r.width) * Charts.W;
      return lo + ((px - f.mg.l) / f.iw) * (hi - lo);
    };
    const tol = (hi - lo) * (10 / f.iw);
    let mode = null, anchor = 0, base = null;
    svg.addEventListener("pointerdown", (ev) => {
      const t = toT(ev);
      if (Math.abs(t - sg.t0) < tol) mode = "l";
      else if (Math.abs(t - sg.t1) < tol) mode = "r";
      else if (t > sg.t0 && t < sg.t1) { mode = "m"; anchor = t; base = [sg.t0, sg.t1]; }
      else { mode = "n"; anchor = t; sg.t0 = t; sg.t1 = t; }
      svg.setPointerCapture(ev.pointerId);
    });
    svg.addEventListener("pointermove", (ev) => {
      if (!mode) return;
      const t = Math.min(hi, Math.max(lo, toT(ev)));
      if (mode === "l") sg.t0 = Math.min(t, sg.t1 - HOUR);
      else if (mode === "r") sg.t1 = Math.max(t, sg.t0 + HOUR);
      else if (mode === "n") { sg.t0 = Math.min(anchor, t); sg.t1 = Math.max(anchor, t); }
      else {
        const d = Math.min(hi - base[1], Math.max(lo - base[0], t - anchor));
        sg.t0 = base[0] + d; sg.t1 = base[1] + d;
      }
      sg.preset = "";
      drawBrush(false);
    });
    const end = () => {
      if (!mode) return;
      mode = null;
      if (sg.t1 - sg.t0 < HOUR) sg.t1 = sg.t0 + HOUR;
      drawBrush();
      fetchSignals();
    };
    svg.addEventListener("pointerup", end);
    svg.addEventListener("pointercancel", end);
  }

  function drawBrush(rebind = true) {
    const box = $("#sg-brush");
    if (rebind) {
      box.innerHTML = brushSvg();
      attachBrush($("svg", box));
    } else {
      const sel = $(".br-sel", box), hs = $$(".br-handle", box);
      if (sel && sg.frame) {
        const { lo, hi, f } = sg.frame;
        const x0 = f.x(Math.max(lo, sg.t0)), x1 = f.x(Math.min(hi, sg.t1));
        sel.setAttribute("x", x0); sel.setAttribute("width", Math.max(2, x1 - x0));
        hs[0].setAttribute("x", x0 - 2); hs[1].setAttribute("x", x1 - 2);
      }
    }
    $("#sg-range").textContent = `${fmtDayHM(sg.t0)} – ${fmtDayHM(Math.min(sg.t1, now()))}`;
    $$("#sg-presets button").forEach((b) => b.classList.toggle("active", b.dataset.p === sg.preset));
  }

  function query() {
    const p = new URLSearchParams({ from: Math.floor(sg.t0), to: Math.ceil(sg.t1) });
    if (sg.band) p.set("band", sg.band);
    if (sg.conts.size) p.set("cont", [...sg.conts].join(","));
    const [, dmin, dmax] = DISTS[sg.dist];
    if (dmin != null) p.set("dmin", dmin);
    if (dmax != null) p.set("dmax", dmax);
    return p.toString();
  }

  async function fetchSignals() {
    if (sg.busy) { sg.again = true; return; }
    sg.busy = true;
    try {
      sg.last = await api(`/api/signals?${query()}`);
      renderCharts();
    } catch (e) { /* connection problems show in the status line */ }
    sg.busy = false;
    if (sg.again) { sg.again = false; fetchSignals(); }
  }

  const byBand = (a, b) => parseFloat(a) - parseFloat(b);

  function histChart(j) {
    const bands = Object.keys(j.hist).sort(byBand);
    const total = bands.reduce((a, b) => a + j.hist[b].reduce((x, y) => x + y, 0), 0);
    if (!total) return '<p class="empty">No decodes in this selection.</p>';
    const n = j.snr_max - j.snr_min + 1;
    const max = Math.max(...bands.map((b) => Math.max(...j.hist[b])));
    const f = Charts.frame({ h: 190, x: [j.snr_min - 0.5, j.snr_max + 0.5], y: [0, max * 1.05], xfmt: fmtSnr,
      xt: Charts.ticks(j.snr_min, j.snr_max, 12), ylabel: "decodes" });
    const colWidth = (f.iw / n) / bands.length;
    let marks = `<rect class="ch-limit" x="${f.x(j.snr_min - 0.5)}" y="${f.mg.t}" width="${f.x(-21) - f.x(j.snr_min - 0.5)}" height="${f.ih}"/>` +
      `<text class="ch-note" x="${f.x(-21) - 4}" y="${f.mg.t + 11}" text-anchor="end">below the FT8 limit</text>`;
    const legend = [];
    bands.forEach((b, i) => {
      const h = j.hist[b], tot = h.reduce((x, y) => x + y, 0), col = Charts.bandColor(b);
      marks += `<g fill="${col}">` + h.map((c, k) => [j.snr_min + k, c]).filter((p) => p[1]).map((p) =>
        `<rect x="${(f.x(p[0]) - (colWidth * bands.length) / 2 + i * colWidth).toFixed(1)}" y="${f.y(p[1]).toFixed(1)}" width="${Math.max(0.5, colWidth - 0.4).toFixed(1)}" height="${(f.y(0) - f.y(p[1])).toFixed(1)}"><title>${b}: ${p[1]} decodes at ${fmtSnr(p[0])} dB</title></rect>`).join("") + "</g>";
      let c = 0, k = 0;
      while (k < h.length && c + h[k] < tot / 2) c += h[k++];
      legend.push([col, `${b}: median ${fmtSnr(j.snr_min + k)} dB, ${tot.toLocaleString()} decodes`]);
    });
    return Charts.wrap(f, marks, "SNR histogram") + Charts.legend(legend);
  }

  function hourlyCharts(j) {
    const hr = j.hourly;
    if (!hr.length) return "";
    const lo = Math.min(j.from, hr[0].hour), hi = Math.min(j.to, now() + HOUR);
    const span = hi - lo, long = span > 3 * DAY;
    const xt = long ? Charts.ticks(lo / DAY, hi / DAY, 7).map((d) => d * DAY) : Charts.ticks(lo / HOUR, hi / HOUR, 8).map((d) => d * HOUR);
    const xf = long ? fmtDay : hm;
    const bw = Math.max(1, (Charts.W - 54) / (span / HOUR) - 0.4);
    const mid = (r) => r.hour + HOUR / 2;
    const out = [];
    const maxN = Math.max(...hr.map((r) => r.decodes), 1);
    let f = Charts.frame({ h: 130, x: [lo, hi], y: [0, maxN], xt, xfmt: xf, ylabel: "decodes / hour" });
    out.push(["Decodes per hour", Charts.wrap(f, Charts.bars(f, hr.map((r) => [mid(r), r.decodes]), bw, "ch-bar",
      (p) => `${fmtDayHM(p[0] - HOUR / 2)}: ${p[1]} decodes`), "Decodes per hour")]);
    const snrs = hr.flatMap((r) => [r.snr_median, r.snr_best]).filter((v) => v != null);
    if (snrs.length) {
      f = Charts.frame({ h: 140, x: [lo, hi], y: [Math.min(-24, ...snrs) - 1, Math.max(5, ...snrs) + 1], xt, xfmt: xf, ylabel: "SNR dB" });
      const med = hr.map((r) => [mid(r), r.snr_median]).filter((p) => p[1] != null), best = hr.map((r) => [mid(r), r.snr_best]).filter((p) => p[1] != null);
      out.push(["Signal strength per hour: median and best",
        Charts.wrap(f, `<line class="ch-limitline" x1="${f.mg.l}" x2="${Charts.W - f.mg.r}" y1="${f.y(-21)}" y2="${f.y(-21)}"/>` +
          Charts.path(f, Charts.gaps(best, 2 * HOUR), "ln ln-best") + Charts.path(f, Charts.gaps(med, 2 * HOUR), "ln ln-med") +
          Charts.dots(f, best, "dot-best", 2, (p) => `${fmtDayHM(p[0] - HOUR / 2)}: best ${p[1]} dB`) +
          Charts.dots(f, med, "dot-med", 2, (p) => `${fmtDayHM(p[0] - HOUR / 2)}: median ${p[1]} dB`), "SNR per hour") +
        Charts.legend([["var(--good)", "best"], ["var(--accent)", "median"], ["var(--muted)", "FT8 limit −21 dB"]])]);
    }
    const dmax = Math.max(...hr.map((r) => r.dist_max || 0), 1);
    f = Charts.frame({ h: 130, x: [lo, hi], y: [0, dmax * 1.05], xt, xfmt: xf, ylabel: "km", yfmt: (v) => v.toLocaleString() });
    out.push(["Longest distance per hour", Charts.wrap(f, Charts.bars(f, hr.filter((r) => r.dist_max).map((r) => [mid(r), r.dist_max]), bw, "ch-bar ch-bar2",
      (p) => `${fmtDayHM(p[0] - HOUR / 2)}: ${p[1].toLocaleString()} km`), "Longest distance per hour")]);
    const pw = hr.filter((r) => r.power_w != null);
    if (pw.length) {
      const pm = Math.max(...pw.map((r) => r.power_max_w || r.power_w), 1);
      f = Charts.frame({ h: 110, x: [lo, hi], y: [0, pm * 1.15], xt, xfmt: xf, ylabel: "W" });
      const pts = pw.map((r) => [mid(r), r.power_w]);
      out.push(["Our transmit power (hourly mean)", Charts.wrap(f, Charts.path(f, Charts.gaps(pts, 2 * HOUR), "ln ln-pw", true) +
        Charts.dots(f, pts, "dot-pw", 2, (p) => `${fmtDayHM(p[0] - HOUR / 2)}: ${p[1]} W`), "Transmit power")]);
    } else if (hr.some((r) => r.tx)) {
      out.push(["Our transmit power", '<p class="dim small">No power recorded in this range yet: it is stored from the first transmission after the update.</p>']);
    }
    const kp = (j.wx && j.wx.kp || []).filter((p) => p[0] >= lo - 3 * HOUR && p[0] <= hi);
    if (kp.length) {
      f = Charts.frame({ h: 100, x: [lo, hi], y: [0, 9], yt: [0, 3, 6, 9], xt, xfmt: xf, ylabel: "Kp" });
      out.push(["Geomagnetic activity (Kp)", Charts.wrap(f, Charts.bars(f, kp.map((p) => [p[0] + 5400, p[1]]),
        Math.max(1, (Charts.W - 54) / (span / 10800) - 0.5), "ch-bar ch-bar3", (p) => `${fmtDayHM(p[0] - 5400)}: Kp ${p[1]}`), "Kp")]);
    }
    return out.map(([t, svg]) => `<h3>${esc(t)} ${t.includes("(Kp)") ? termHelp("kp") : ""}</h3>${svg}`).join("");
  }

  function summary(j) {
    const hr = j.hourly;
    const dec = hr.reduce((a, r) => a + r.decodes, 0);
    const best = Math.max(-99, ...hr.map((r) => r.snr_best ?? -99));
    const far = Math.max(0, ...hr.map((r) => r.dist_max || 0));
    const tiles = [[dec.toLocaleString(), "decodes", "decode"], [hr.reduce((a, r) => a + r.stations, 0).toLocaleString(), "station-hours"],
      [best > -99 ? fmtSnr(best) + " dB" : "—", "best SNR", "snr"], [far ? km(far) : "—", "longest distance"]];
    return `<div class="tiles">${tiles.map(([v, k, term]) => `<div class="tile"><div class="v">${esc(v)}</div><div class="k">${esc(k)} ${term ? termHelp(term) : ""}</div></div>`).join("")}</div>`;
  }

  function renderControls() {
    $("#sg-band").innerHTML = ["", ...sg.knownBands].map((b) =>
      `<button type="button" data-b="${esc(b)}" class="${b === sg.band ? "active" : ""}">${b || "All bands"}</button>`).join("") + termHelp("band");
    $("#sg-cont").innerHTML = CONTS.map(([c, n]) =>
      `<button type="button" data-c="${c}" class="${sg.conts.has(c) ? "active" : ""}" title="${esc(n)}">${c === "?" ? "no grid" : c}</button>`).join("");
  }

  function renderCharts() {
    const j = sg.last;
    for (const b of Object.keys(j.hist)) if (!sg.knownBands.includes(b)) sg.knownBands.push(b);
    sg.knownBands.sort(byBand);
    renderControls();
    $("#sg-out").innerHTML = summary(j) + `<h3>Signal strength of stations heard (SNR) ${termHelp("snr")}</h3>${histChart(j)}` + hourlyCharts(j);
  }

  async function loadSignals() {
    if (!sg.built) {
      sg.built = true;
      $("#sg-presets").addEventListener("click", (e) => {
        const p = e.target.dataset.p;
        if (!p) return;
        sg.preset = p;
        [sg.t0, sg.t1] = presetRange(p);
        drawBrush(); fetchSignals();
      });
      $("#sg-band").addEventListener("click", (e) => { if (e.target.dataset.b === undefined) return; sg.band = e.target.dataset.b; fetchSignals(); });
      $("#sg-cont").addEventListener("click", (e) => {
        const c = e.target.dataset.c;
        if (!c) return;
        sg.conts.has(c) ? sg.conts.delete(c) : sg.conts.add(c);
        fetchSignals();
      });
      $("#sg-dist").innerHTML = DISTS.map((d, i) => `<option value="${i}">${d[0]}</option>`).join("");
      $("#sg-dist").addEventListener("change", (e) => { sg.dist = +e.target.value; fetchSignals(); });
    }
    try { sg.timeline = await api("/api/signals/timeline"); } catch (e) { return; }
    if (sg.preset) [sg.t0, sg.t1] = presetRange(sg.preset);
    drawBrush();
    fetchSignals();
  }

  S.loaders.signals = loadSignals;
  if (S.tab === "signals") loadSignals();
})();
