"use strict";

const Reach = (() => {
  const rad = Math.PI / 180, radius = 300;
  const rings = [500, 1000, 1500, 3000, 5000, 8000, 12000, 16000];
  const directions = "N NE E SE S SW W NW".split(" ");
  const {sin, cos, atan2, hypot} = Math;
  const visible = [true, true, true, true];
  let land, pending, scale = 20000, timer, coast, key;

  function project([lat, lon], [x, y], extent) {
    const a = lat * rad, b = y * rad, delta = (x - lon) * rad;
    const east = cos(b) * sin(delta);
    const north = cos(a) * sin(b) - sin(a) * cos(b) * cos(delta);
    const up = sin(a) * sin(b) + cos(a) * cos(b) * cos(delta);
    const len = hypot(east, north);
    const k = len ? radius * 6371 * atan2(len, up) / (extent * len) : 0;
    return [east * k, -north * k];
  }

  function coastline(home) {
    if (!land) return "";
    const id = [scale, ...home].join("/");
    if (key !== id) {
      coast = land.map(line => {
        let prev;
        return line.map(point => {
          const [x,y] = project(home, point, scale);
          const cut = !prev || hypot(x-prev[0],y-prev[1]) > 120 * 20000 / scale;
          prev = [x,y];
          return (cut ? "M" : "L") + x.toFixed(1) + "," + y.toFixed(1);
        }).join("");
      }).join("");
      key = id;
    }
    return coast;
  }

  function interpolate(cells, km, az) {
    const s = az / 45, i = Math.floor(s);
    const row = r => cells[r*8+i%8]*(1-s+i) + cells[r*8+(i+1)%8]*(s-i);
    let r = 0;
    while (r < 7 && km > rings[r+1]) r++;
    if (r === 7 || km <= rings[0]) return row(r);
    const f = (km-rings[r])/(rings[r+1]-rings[r]);
    return row(r)*(1-f) + row(r+1)*f;
  }

  function surface(h, max, heat, sun) {
    const canvas = document.createElement("canvas");
    const n = 360;
    canvas.width = canvas.height = n;
    const ctx = canvas.getContext("2d"), pixels = ctx.createImageData(n,n);
    const [up,north,east] = h.sun.vector;
    const mean = h.cells.slice(0,8).reduce((a,b)=>a+b,0)/8;
    for (let i=0; i<n*n; i++) {
      const x = i%n+.5-n/2, y = n/2-Math.floor(i/n)-.5;
      const r = hypot(x,y), km = r*scale*2/n;
      if (km > scale) continue;
      const angle = km/6371;
      const z = up*cos(angle)+(north*y+east*x)*sin(angle)/r;
      const light = !sun || z > .10453 ? 1 : z < -.10453 ? .42 : .73;
      const f = Math.min(1,km/500);
      const value = heat ? interpolate(h.cells,km,(atan2(x,y)/rad+360)%360)*f + mean*(1-f) : 0;
      const v = Math.sqrt(value/max);
      const grey = sun && Math.abs(z)<.10453;
      pixels.data.set([(22+233*v)*light+(grey?36:0), (52+133*v)*light+(grey?32:0),
        (74-46*v)*light+(grey?30:0),255],4*i);
    }
    ctx.putImageData(pixels,0,0);
    return canvas.toDataURL();
  }

  function stop() {
    clearInterval(timer);
    timer = null;
  }

  function mount(box, d, hour, heard, change) {
    stop();
    const max = Math.max(.01,...d.hours.flatMap(h=>h.cells));
    box.innerHTML = `<h3>Great-circle forecast · ${esc(d.band)}</h3>
      <div class="reach-controls"><button class="play">Play</button>
      <input type="range" min="0" max="23" value="${hour}" aria-label="Forecast hour UTC">
      <b></b><button data-range="20000">World</button><button data-range="3000">Europe</button></div>
      <div class="reach-controls">${["Forecast","Night & grey line","Received today","PSK Reporter"].map((l,i)=>`<label><input type="checkbox" ${visible[i]?"checked":""}> ${l}</label>`).join("")}</div>
      <div class="reach-view"></div>
      <div class="reach-info" aria-live="polite"></div>
      <p class="dim small"><span class="reach-key"></span> 0 to ${max.toFixed(1)} expected decodes/h per cell (approximate, smoothed across 64 cells).
      Latest located decode per call today · <span style="color:#67cbff">● below −15</span> · <span style="color:#52efae">● −15 to −6</span> · <span class="reach-white">●</span> −5 dB or better.
      <span style="color:#ff72c2">◆ heard you in the last hour</span>. Rings every 5,000 km on World and 1,000 km on Europe. Dark is night, grey is twilight at half past the hour. Dots stay fixed during playback.</p>`;
    const get = s => box.querySelector(s), slider = get("[type=range]"), play = get(".play");
    function draw() {
      const h = d.hours[+slider.value];
      const [heat,sun,rx,psk] = visible;
      get("b").textContent = String(h.hour).padStart(2,"0")+":00 UTC";
      box.querySelectorAll("[data-range]").forEach(b=>b.setAttribute("aria-pressed",+b.dataset.range===scale));
      const info = get(".reach-info");
      const hint = () => info.textContent = `From home · ${scale.toLocaleString()} km to rim · point or tap for details${land?"":" · coastlines unavailable"}`;
      hint();
      function dot(p, tx) {
        if (p.az == null || p.dist_km == null || p.dist_km > scale) return "";
        const r = radius*p.dist_km/scale, a = p.az*rad;
        const color = tx?"#ff72c2":p.snr < -15?"#67cbff":p.snr < -5?"#52efae":"white";
        return `<g transform="translate(${r*sin(a)},${-r*cos(a)})" fill="${color}" stroke="#091828" data-info="${esc(p.call)} · ${tx?"heard you":"received"} · ${p.dist_km} km · ${p.snr??"?"} dB">
          ${tx?'<path d="M0 -6L6 0L0 6L-6 0Z"/>':'<circle r="3.6"/>'}</g>`;
      }
      const step = scale===3000?1000:5000;
      get(".reach-view").innerHTML = `<svg viewBox="-330 -330 660 660" role="img" aria-label="Forecast by true heading and distance">
        <defs><clipPath id="reach-disc"><circle r="300"/></clipPath></defs>
        <g clip-path="url(#reach-disc)">
        <image x="-300" y="-300" width="600" height="600" href="${surface(h,max,heat,sun)}"/>
        <path stroke="#d3e5e9" stroke-width="1.1" fill="none" d="${coastline(d.home)}"/>
        ${Array.from({length:scale/step},(_,i)=>`<circle r="${(i+1)*step*radius/scale}" fill="none" stroke="#fff7" stroke-dasharray="3 5"/>`).join("")}
        ${rx?d.today.dots.map(p=>dot(p,false)).join(""):""}
        ${psk?heard.filter(p=>p.band===d.band).map(p=>dot(p,true)).join(""):""}
        <path d="M-8 0H8M0 -8V8" stroke="#fff" stroke-width="2" pointer-events="none"/></g>
        ${directions.map((l,i)=>`<text fill="currentColor" text-anchor="middle" x="${315*sin(i*Math.PI/4)}" y="${5-315*cos(i*Math.PI/4)}">${l}</text>`).join("")}</svg>`;
      const svg = get("svg");
      svg.onpointerleave = hint;
      svg.onpointerdown = svg.onpointermove = e => {
        const dot = e.target.closest("[data-info]");
        if (dot) { info.textContent = dot.dataset.info; return; }
        const {x,y} = new DOMPoint(e.clientX,e.clientY).matrixTransform(svg.getScreenCTM().inverse());
        const km = hypot(x,y)*scale/radius;
        if (km>scale) return hint();
        const az = (atan2(x,-y)/rad+360)%360, sector = Math.round(az/45)%8;
        let ring = 0;
        while (ring<7 && km>=Math.sqrt(rings[ring]*rings[ring+1])) ring++;
        const edge = i => Math.floor(Math.sqrt(rings[i]*rings[i+1]));
        const label = directions[sector]+" "+(ring?edge(ring-1):0)+"–"+(ring===7?20000:edge(ring))+" km";
        const cell = ring*8+sector, region = h.regions.find(r=>r.cell===cell);
        info.textContent = `${region?.continent||""} ${region?.label||label} · ${Math.round(az)%360}° / ${Math.round(km)} km · ${h.cells[cell].toFixed(1)} decodes/h in cell · band SNR ${h.snr.p10??"?"}…${h.snr.p90??"?"} dB`;
      };
    }
    const pause = () => {stop(); play.textContent="Play";};
    const update = () => {draw(); change(+slider.value);};
    slider.oninput = () => {pause(); update();};
    play.onclick = () => {
      if (timer) return pause();
      play.textContent="Pause";
      timer = setInterval(()=>{
        if (!box.isConnected || S.tab!=="forecast" || document.hidden) return pause();
        slider.value=(+slider.value+1)%24;
        update();
      },1100);
    };
    box.querySelectorAll("[data-range]").forEach(b=>b.onclick=()=>{scale=+b.dataset.range;draw();});
    box.querySelectorAll("[type=checkbox]").forEach((b,i)=>b.onchange=()=>{visible[i]=b.checked; draw();});
    draw();
    if (!land) {
      pending ||= fetch("land.json").then(r=>r.json()).then(data=>land=data).catch(()=>pending=null);
      pending.then(()=>{if (box.isConnected && land) draw();});
    }
  }
  return {mount,stop,project,interpolate};
})();
