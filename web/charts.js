"use strict";

const Charts = (() => {
  const W = 720;
  const PALETTE = ["#58a6ff", "#bc8cff", "#3fb950", "#e3b341", "#ff7b72", "#39c5cf", "#f778ba", "#a5d6ff", "#7ee787"];
  const BAND_COLOR = {};
  const bandColor = (b) => BAND_COLOR[b] || (BAND_COLOR[b] = PALETTE[Object.keys(BAND_COLOR).length % PALETTE.length]);

  function ticks(lo, hi, n) {
    const span = hi - lo || 1, raw = span / n, p = 10 ** Math.floor(Math.log10(raw)), f = raw / p;
    const step = (f < 1.5 ? 1 : f < 3 ? 2 : f < 7 ? 5 : 10) * p, out = [];
    for (let v = Math.ceil(lo / step - 1e-9) * step; v <= hi + 1e-9; v += step) out.push(+v.toFixed(10));
    return out;
  }

  function frame({ h = 150, m = {}, x: [x0, x1], y: [y0, y1], xt, yt, xfmt = String, yfmt = String, ylabel = "" }) {
    const mg = { l: 44, r: 10, t: ylabel ? 16 : 8, b: 20, ...m };
    const iw = W - mg.l - mg.r, ih = h - mg.t - mg.b;
    const x = (v) => mg.l + ((v - x0) / (x1 - x0 || 1)) * iw;
    const y = (v) => mg.t + ih - ((v - y0) / (y1 - y0 || 1)) * ih;
    let g = "";
    for (const v of yt || ticks(y0, y1, 4)) {
      g += `<line class="ch-grid" x1="${mg.l}" x2="${W - mg.r}" y1="${y(v)}" y2="${y(v)}"/>` +
        `<text class="ch-tick" x="${mg.l - 5}" y="${y(v) + 3.5}" text-anchor="end">${esc(yfmt(v))}</text>`;
    }
    for (const v of xt || ticks(x0, x1, 6)) {
      const X = x(v);
      g += `<text class="ch-tick" x="${X}" y="${h - 5}" text-anchor="${X < 22 ? "start" : "middle"}">${esc(xfmt(v))}</text>`;
    }
    if (ylabel) g += `<text class="ch-tick" x="4" y="9">${esc(ylabel)}</text>`;
    return { x, y, g, mg, iw, ih, h };
  }

  const wrap = (f, inner, label = "") =>
    `<svg class="chart" viewBox="0 0 ${W} ${f.h}" role="img" aria-label="${esc(label)}">${f.g}${inner}</svg>`;

  function path(f, pts, cls, step = false) {
    let d = "", pen = false;
    for (const [px, py] of pts) {
      if (py == null) { pen = false; continue; }
      const X = f.x(px).toFixed(1), Y = f.y(py).toFixed(1);
      d += !pen ? `M${X},${Y}` : step ? `H${X}V${Y}` : `L${X},${Y}`;
      pen = true;
    }
    return d ? `<path class="${cls}" d="${d}"/>` : "";
  }

  function dots(f, pts, cls, r = 2.2, title = () => "") {
    return pts.filter((p) => p[1] != null).map((p) =>
      `<circle class="${cls}" cx="${f.x(p[0]).toFixed(1)}" cy="${f.y(p[1]).toFixed(1)}" r="${r}"><title>${esc(title(p))}</title></circle>`).join("");
  }

  function bars(f, pts, w, cls, title = () => "") {
    const bw = Math.max(0.6, w);
    return pts.map((p) => {
      const top = f.y(p[1]), base = f.y(0);
      return `<rect class="${cls}" x="${(f.x(p[0]) - bw / 2).toFixed(1)}" y="${Math.min(top, base).toFixed(1)}" width="${bw.toFixed(1)}" height="${Math.abs(base - top).toFixed(1)}"><title>${esc(title(p))}</title></rect>`;
    }).join("");
  }

  function gaps(pts, maxGap) {
    const out = [];
    pts.forEach((p, i) => { if (i && p[0] - pts[i - 1][0] > maxGap) out.push([p[0], null]); out.push(p); });
    return out;
  }

  function legend(items) {
    return `<div class="ch-legend">${items.map(([c, t]) => `<span><i style="background:${c}"></i>${esc(t)}</span>`).join("")}</div>`;
  }

  return { W, ticks, frame, wrap, path, dots, bars, gaps, legend, bandColor };
})();
