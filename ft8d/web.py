"""HTTP + WebSocket API, and the static web client."""

import asyncio
import hmac
import json
import logging
import os
import time

from aiohttp import WSMsgType, web

from . import adif, signals as sig
from .bands import FT8_DIAL
from .forecast import antennas

log = logging.getLogger("ft8d.web")
ASSETS = ("app.js", "style.css", "charts.js", "signals.js", "forecast.js", "reach.js", "help.js")
WEB_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")


class Client:
    def __init__(self, ws):
        self.ws = ws
        self.q = asyncio.Queue(maxsize=400)
        self.waterfall = True
        self.listen = False

    def push(self, data, droppable=False, limit=40):
        if droppable and self.q.qsize() > limit:
            return
        try:
            self.q.put_nowait(data)
        except asyncio.QueueFull:
            pass


def _details(d):
    """The end-fed form, checked: wire length, transformer, tuner, height, slope."""
    if not d:
        return None
    out = {}
    if d.get("length_m") not in (None, ""):
        out["length_m"] = min(max(float(d["length_m"]), 1.0), 300.0)
    if d.get("transformer") in ("49:1", "9:1", "none", "unknown"):
        out["transformer"] = d["transformer"]
    if "tuner" in d:
        out["tuner"] = bool(d["tuner"])
    if d.get("height_m") not in (None, ""):
        out["height_m"] = min(max(float(d["height_m"]), 0.5), 100.0)
    if d.get("slope_deg") not in (None, ""):
        out["slope_deg"] = min(max(float(d["slope_deg"]), 0.0), 90.0)
    return out or None


def make_app(engine):
    token = engine.cfg["server"].get("token", "")

    @web.middleware
    async def auth(request, handler):
        if request.path.startswith("/api/"):
            if token:
                given = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
                given = given or request.query.get("token", "")
                if not hmac.compare_digest(given.encode(), token.encode()):
                    return web.json_response({"error": "unauthorized"}, status=401)
            engine.last_client = time.time()
        try:
            return await handler(request)
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)

    app = web.Application(middlewares=[auth], client_max_size=64 * 1024 * 1024)

    async def close_clients(app):
        for c in list(engine.clients):
            await c.ws.close(code=1001, message=b"server shutting down")

    app.on_shutdown.append(close_clients)

    async def countries(request):
        return web.json_response(engine.cty.countries())

    async def state(request):
        return web.json_response(engine.snapshot())

    async def decodes(request):
        limit = int(request.query.get("limit", 2000))
        t0, t1 = _num(request.query, "from"), _num(request.query, "to")
        if t0 is None:
            t0 = time.time() - min(24 * 60, int(request.query.get("minutes", 15))) * 60
        return web.json_response(engine.store.decodes_since(int(t0), limit, None if t1 is None else int(t1)))

    async def waterfall(request):
        q = request.query
        body = engine.waterfall_history(_num(q, "before"), _num(q, "after"),
                                        max(1, min(1200, int(q.get("limit", 600)))))
        return web.Response(body=body, content_type="application/octet-stream",
                            headers={"Cache-Control": "no-store"})

    async def qsos(request):
        rows = engine.store.qsos(int(request.query.get("limit", 200)),
                                 int(request.query.get("offset", 0)), request.query.get("q") or None,
                                 request.query.get("sort") or "time")
        return web.json_response({"total": engine.store.qso_count(), "items": rows})

    async def qso_delete(request):
        engine.store.delete_qso(int(request.match_info["id"]))
        engine.event("info", f"QSO #{request.match_info['id']} deleted from the log")
        return web.json_response({"ok": True})

    async def log_adi(request):
        body = adif.export(engine.store.all_qsos(include_imported=request.query.get("all") == "1"))
        name = f"{engine.me.replace('/', '_')}_ft8d_{time.strftime('%Y%m%d')}.adi"
        return web.Response(text=body, content_type="text/plain",
                            headers={"Content-Disposition": f'attachment; filename="{name}"'})

    async def import_adif(request):
        files = []
        if request.content_type.startswith("multipart/"):
            reader = await request.multipart()
            async for part in reader:
                if part.filename:
                    files.append((part.filename, (await part.read()).decode("utf-8", "replace")))
        else:
            files.append((request.query.get("name") or "upload.adi", await request.text()))
        if not files:
            raise ValueError("no ADIF file in the request")
        out = []
        for name, text in files:
            recs = adif.parse(text)
            rows = [q for q in (adif.to_qso(r, engine.cty, engine.my_ll) for r in recs) if q]
            imported, dupes = engine.store.import_qsos(rows, f"import:{name}")
            out.append({"file": name, "records": len(recs), "imported": imported,
                        "duplicates": dupes, "skipped": len(recs) - len(rows)})
            engine.event("info", f"ADIF import {name}: {imported} QSOs added, {dupes} already known, "
                                 f"{len(recs) - len(rows)} unusable")
        engine.push_status()
        return web.json_response({"files": out, "imported": engine.store.imported_summary()})

    card_dir = os.path.join(engine.cfg["server"].get("data_dir", "."), "qsl-cards")

    async def import_qsl(request):
        files, cards = [], 0
        if request.content_type.startswith("multipart/"):
            reader = await request.multipart()
            async for part in reader:
                if not part.filename:
                    continue
                name = adif.card_name(part.filename)
                if name:  # a card image the ADIF names in APP_HAMQSL_CARD
                    os.makedirs(card_dir, exist_ok=True)
                    with open(os.path.join(card_dir, name), "wb") as f:
                        f.write(await part.read())
                    cards += 1
                else:
                    files.append((part.filename, (await part.read()).decode("utf-8", "replace")))
        else:
            files.append((request.query.get("name") or "qsl.adi", await request.text()))
        if not files:
            raise ValueError("no ADIF file in the request")
        out = []
        for name, text in files:
            recs = adif.parse(text)
            every = request.query.get("all") == "1" or adif.looks_like_eqsl_inbox(text)
            rows = [c for c in (adif.to_qsl(r, every) for r in recs) if c]
            added, dupes, matched = engine.store.add_qsls(rows, name)
            out.append({"file": name, "records": len(recs), "confirmations": len(rows),
                        "added": added, "duplicates": dupes, "matched": matched})
            engine.event("info", f"QSL import {name}: {added} confirmations added ({matched} matched to"
                                 f" a QSO), {dupes} already known, {len(recs) - len(rows)} not a QSL")
        return web.json_response({"files": out, "card_images": cards,
                                  "summary": engine.store.qsl_summary()})

    async def qsl_card(request):
        name = adif.card_name(request.match_info["name"])
        path = os.path.join(card_dir, name) if name else None
        if not path or not os.path.isfile(path):
            return web.json_response({"error": "no such card"}, status=404)
        return web.FileResponse(path)

    async def qsl_list(request):
        return web.json_response(engine.store.qsl_summary())

    async def qsl_delete(request):
        n = engine.store.delete_qsls()
        engine.event("info", f"Removed {n} QSL confirmations")
        return web.json_response({"removed": n})

    async def import_list(request):
        return web.json_response(engine.store.imported_summary())

    async def import_delete(request):
        n = engine.store.delete_imported()
        engine.event("info", f"Removed {n} imported QSOs")
        engine.push_status()
        return web.json_response({"removed": n})

    async def heard(request):
        minutes = min(7 * 24 * 60, int(request.query.get("minutes", 60)))
        return web.json_response({"me": {"call": engine.me, "grid": engine.grid},
                                  "heard": engine.store.heard(int(time.time() - minutes * 60)),
                                  "heard_by": engine.heard_by,
                                  "qsos": engine.store.qsos(500)})

    async def stats(request):
        hours = min(24 * 30, int(request.query.get("hours", 24)))
        return web.json_response(engine.store.stats(int(time.time() - hours * 3600)))

    def _num(q, k):
        v = q.get(k)
        return float(v) if v not in (None, "") else None

    async def signals(request):
        q = request.query
        now = time.time()
        t0 = _num(q, "from") or now - 86400
        t1 = _num(q, "to") or now + 60
        conts = [c for c in (q.get("cont") or "").split(",") if c]
        out = await asyncio.to_thread(sig.signals, engine.store.db, t0, t1, q.get("band") or None,
                                      conts, _num(q, "dmin"), _num(q, "dmax"))
        out["wx"] = {k: engine.store.wx_series(k, t0 - 86400, t1) for k in ("kp", "sfi")}
        return web.json_response(out)

    async def forecast(request):
        q = request.query
        band = q.get("band") or engine.band
        if band not in FT8_DIAL:
            return web.json_response({"error": "unknown band"}, status=400)
        profile = q.get("profile") or antennas.DEFAULT
        if profile not in antennas.PROFILES:
            return web.json_response({"error": "unknown antenna profile"}, status=400)
        try:
            details = json.loads(q["details"]) if q.get("details") else None
            details = _details(details)
            args = dict(sfi=_num(q, "sfi"), kp=_num(q, "kp"), muf=_num(q, "muf"), power_w=_num(q, "power"),
                        heading=_num(q, "heading"), limit_db=_num(q, "limit") or -21.0)
        except (ValueError, TypeError) as e:
            return web.json_response({"error": f"bad input: {e}"}, status=400)

        def run():
            fc = engine.forecast.forecast(band, profile=profile, details=details, **args)
            fc["today"] = engine.forecast.today(band, fc)
            return fc
        return web.json_response(await asyncio.to_thread(run))

    async def antennas_list(request):
        return web.json_response({"profiles": antennas.profile_summary(), "default": antennas.DEFAULT,
                                  "bands": sorted((b for b in FT8_DIAL if b not in ("6m", "2m")), key=FT8_DIAL.get),
                                  "calibration": engine.forecast.calibration_report()})

    async def signals_timeline(request):
        return web.json_response(await asyncio.to_thread(sig.timeline, engine.store.db))

    async def events(request):
        return web.json_response(engine.store.events(int(request.query.get("limit", 200))))

    async def tx_log(request):
        return web.json_response(engine.store.tx_log(int(request.query.get("limit", 100))))

    async def control(request):
        try:
            cmd = await request.json()
        except json.JSONDecodeError:
            raise ValueError("body must be JSON") from None
        await engine.control(cmd)
        return web.json_response({"ok": True, "status": engine.status()})

    async def ws_handler(request):
        ws = web.WebSocketResponse(heartbeat=25, max_msg_size=1 << 16)
        await ws.prepare(request)
        c = Client(ws)
        engine.clients.add(c)
        c.push(json.dumps({"type": "snapshot", **engine.snapshot()}, separators=(",", ":")))

        async def writer():
            while True:
                data = await c.q.get()
                if isinstance(data, bytes):
                    await ws.send_bytes(data)
                else:
                    await ws.send_str(data)

        wt = asyncio.create_task(writer())
        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                engine.last_client = time.time()
                try:
                    m = json.loads(msg.data)
                except json.JSONDecodeError:
                    continue
                if m.get("type") == "waterfall":
                    c.waterfall = bool(m.get("on"))
                elif m.get("type") == "listen":
                    c.listen = bool(m.get("on"))
                    engine.listen_count = sum(1 for x in engine.clients if x.listen)
        finally:
            wt.cancel()
            engine.clients.discard(c)
            engine.listen_count = sum(1 for x in engine.clients if x.listen)
        return ws

    def asset_version():
        return str(int(max(os.path.getmtime(os.path.join(WEB_DIR, f))
                           for f in ASSETS)))

    async def index(request):
        with open(os.path.join(WEB_DIR, "index.html"), encoding="utf-8") as f:
            html = f.read()
        v = asset_version()
        for f in ASSETS:
            html = html.replace(f'="{f}"', f'="{f}?v={v}"')
        return web.Response(text=html, content_type="text/html", headers={"Cache-Control": "no-cache"})

    async def no_cache(request, response):
        if not request.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-cache")

    app.on_response_prepare.append(no_cache)

    app.router.add_get("/", index)
    app.router.add_get("/api/state", state)
    app.router.add_get("/api/decodes", decodes)
    app.router.add_get("/api/waterfall", waterfall)
    app.router.add_get("/api/qsos", qsos)
    app.router.add_delete("/api/qsos/{id}", qso_delete)
    app.router.add_get("/api/log.adi", log_adi)
    app.router.add_post("/api/import/adif", import_adif)
    app.router.add_get("/api/import", import_list)
    app.router.add_post("/api/import/qsl", import_qsl)
    app.router.add_get("/api/qsl", qsl_list)
    app.router.add_get("/api/qsl/card/{name}", qsl_card)
    app.router.add_delete("/api/qsl", qsl_delete)
    app.router.add_delete("/api/import", import_delete)
    app.router.add_get("/api/heard", heard)
    app.router.add_get("/api/stats", stats)
    app.router.add_get("/api/signals", signals)
    app.router.add_get("/api/signals/timeline", signals_timeline)
    app.router.add_get("/api/countries", countries)
    app.router.add_get("/api/forecast", forecast)
    app.router.add_get("/api/antennas", antennas_list)
    app.router.add_get("/api/events", events)
    app.router.add_get("/api/tx", tx_log)
    app.router.add_post("/api/control", control)
    app.router.add_get("/api/ws", ws_handler)
    app.router.add_static("/", WEB_DIR, show_index=False, append_version=False)
    return app
