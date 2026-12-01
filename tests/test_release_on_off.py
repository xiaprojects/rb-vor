"""A50 -- VOR OFF frees the dongle, and an idle daemon does not repeat itself.

Bench report: 1) SDR free, 2) VOR engaged, 3) VOR OFF, 4) SDR still not free.
And the console printed the same dashboard line every 2 s while off.

The release path was right in the controller; what A49 had made possible was a
reader thread that outlived `close()`'s 2 s join leaving the device open and
referenced for ever. These tests pin, at both levels:
- through the real `_run()` against a bridge: OFF (`vorfreq` 0) closes the
  device, and while off the dashboard line is printed once;
- in `SdrReader`: a device whose read outlives the join is closed by the
  reader thread as soon as the read returns, exactly once;
- every release is in the journal.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path

import numpy as np

from rbvor.sdr import SdrReader

ROOT = Path(__file__).resolve().parents[1]
CFG = {"block_samples": 1024, "tuner_offset_hz": 0, "buffer_blocks": 8}


class Device:
    name = "test double"
    tuner = ""

    def __init__(self):
        self.closes = 0
        self.tuned: list[int] = []

    def set_frequency(self, hz):
        self.tuned.append(hz)

    def read(self, n):
        time.sleep(0.01)
        return np.zeros(n, np.complex64)

    def close(self):
        self.closes += 1


class SlowDevice(Device):
    """A read that outlives close()'s 2 s join, then returns."""

    name = "slow"

    def __init__(self):
        super().__init__()
        self.reading = threading.Event()
        self.release = threading.Event()

    def read(self, n):
        self.reading.set()
        self.release.wait()
        return np.zeros(n, np.complex64)


# -- SdrReader ------------------------------------------------------------------ #

def test_close_releases_the_device_and_says_so(caplog):
    dev = Device()
    r = SdrReader(CFG, device=dev)
    r.set_frequency(109_400_000)
    with caplog.at_level(logging.INFO, logger="rbvor.sdr"):
        r.close()
        r.close()                              # idempotent: nothing to release
    assert dev.closes == 1
    assert r.device is None and r._agc_device is None
    assert [m for m in caplog.messages if m.startswith("SDR released")] == [
        "SDR released: test double"]


def test_a_read_that_outlives_the_join_still_releases_the_device():
    """A49 abandoned this handle, open, for the life of the process."""
    dev = SlowDevice()
    r = SdrReader(CFG, device=dev)
    r.set_frequency(109_400_000)
    assert dev.reading.wait(2.0)
    r.close()                                  # join times out
    assert dev.closes == 0                     # never under a read in progress (A49)
    dev.release.set()                          # the read returns late
    deadline = time.monotonic() + 2.0
    while dev.closes == 0 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert dev.closes == 1                     # the thread released it on its way out
    time.sleep(0.1)
    assert dev.closes == 1                     # and only once


def test_a_late_read_does_not_close_the_device_opened_after_it():
    slow, good = SlowDevice(), Device()
    r = SdrReader(CFG, device=slow)
    r.set_frequency(109_400_000)
    assert slow.reading.wait(2.0)
    r.close()
    r.device = good
    r.set_frequency(109_400_000)
    slow.release.set()
    time.sleep(0.2)
    assert slow.closes == 1 and good.closes == 0
    assert r.device is good
    r.close()
    assert good.closes == 1


# -- through the daemon ----------------------------------------------------------- #

def _config(tmp_path: Path, port: int) -> Path:
    cfg = json.loads((ROOT / "config" / "rb-vor.json").read_text())
    cfg["sdr"].update(sample_rate_hz=256000, tuner_offset_hz=-64000)
    cfg["sdr"].pop("devices", None)    # the aircraft's dongle list (F8), not a test double
    cfg["record"]["enabled"] = False
    cfg["log"]["solution_csv"] = str(tmp_path / "vor.csv")
    if "loc" in cfg:
        cfg["loc"]["solution_csv"] = str(tmp_path / "loc.csv")
    if "gs" in cfg:
        cfg["gs"]["solution_csv"] = str(tmp_path / "gs.csv")
    cfg["bridge"].update(ws_url=f"ws://127.0.0.1:{port}/bridge/float/ws",
                         rest_url=f"http://127.0.0.1:{port}/bridge/float",
                         alert_url="")
    p = tmp_path / "off.json"
    p.write_text(json.dumps(cfg))
    return p


def test_vor_off_frees_the_dongle_and_the_idle_line_is_printed_once(
        tmp_path, monkeypatch, capsys):
    """The bench procedure, through the real `_run()`: engage 109.40, then OFF
    the way RB-01 sends it (`vorfreq` 0)."""
    import argparse
    import asyncio

    from aiohttp import web

    from rbvor import sdr as sdr_mod
    from rbvor.__main__ import _run
    from rbvor.config import load

    opened: list[Device] = []

    def open_device(cfg, order=None):
        opened.append(Device())
        return opened[-1]

    monkeypatch.setattr(sdr_mod, "open_device", open_device)
    sockets: list = []

    async def state(request):
        return web.json_response({})

    async def post(request):
        await request.read()
        return web.json_response({})

    async def socket(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        sockets.append(ws)
        async for _ in ws:
            pass
        return ws

    async def until(cond, timeout=10.0):
        deadline = time.monotonic() + timeout
        while not cond() and time.monotonic() < deadline:
            await asyncio.sleep(0.02)
        return cond()

    async def scenario():
        app = web.Application()
        app.router.add_get("/bridge/float", state)
        app.router.add_post("/bridge/float", post)
        app.router.add_get("/bridge/float/ws", socket)
        runner = web.AppRunner(app, shutdown_timeout=0.1)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        args = argparse.Namespace(dry_run=False, replay=None, freq=None, quiet=False,
                                  status_every=0.1, log_level=None, csv=None)
        daemon = asyncio.create_task(_run(load(_config(tmp_path, port)), args))
        try:
            assert await until(lambda: sockets), "the daemon never connected"
            await sockets[0].send_str(json.dumps({"vorfreq": 109.4}))
            assert await until(lambda: opened and opened[0].tuned), "never engaged"
            await asyncio.sleep(0.5)
            capsys.readouterr()                    # the engaged part is not under test
            await sockets[0].send_str(json.dumps({"vorfreq": 0}))
            assert await until(lambda: opened[0].closes == 1), "OFF did not free the SDR"
            await asyncio.sleep(1.5)               # ~15 dashboard periods while off
            assert not daemon.done(), daemon.exception()
        finally:
            daemon.cancel()
            await asyncio.gather(daemon, return_exceptions=True)
            await runner.cleanup()

    asyncio.run(asyncio.wait_for(scenario(), timeout=30))

    assert len(opened) == 1                        # OFF never reopens anything
    off = [ln for ln in capsys.readouterr().out.splitlines()
           if ln.startswith("[INVALID_FREQ")]
    assert len(off) == 1, off
