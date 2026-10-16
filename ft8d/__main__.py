"""python -m ft8d -c config.toml [--sim]"""

import argparse
import asyncio
import logging
import signal

from aiohttp import web

from . import config
from .engine import Engine
from .web import make_app


async def main(args):
    cfg = config.load(args.config)
    if args.sim:
        cfg["radio"]["backend"] = "sim"
        cfg["audio"]["backend"] = "sim"
        cfg["radio"]["ptt"] = "cat"
        cfg["server"]["data_dir"] = cfg["server"]["data_dir"].rstrip("/") + "-sim"
    if args.port:
        cfg["server"]["port"] = args.port
    eng = Engine(cfg)
    await eng.start()
    runner = web.AppRunner(make_app(eng), access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, cfg["server"]["listen"], int(cfg["server"]["port"]))
    await site.start()
    logging.getLogger("ft8d").info("web client on http://%s:%s/", cfg["server"]["listen"],
                                   cfg["server"]["port"])
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for s in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(s, stop.set)
    await stop.wait()
    await eng.stop()
    await runner.cleanup()


def run():
    ap = argparse.ArgumentParser(prog="ft8d", description="Headless FT8 station server")
    ap.add_argument("-c", "--config", help="TOML config file")
    ap.add_argument("--sim", action="store_true",
                    help="simulated band: no radio, virtual stations, separate database")
    ap.add_argument("--port", type=int)
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname).1s %(message)s", datefmt="%H:%M:%S")
    asyncio.run(main(args))


if __name__ == "__main__":
    run()
