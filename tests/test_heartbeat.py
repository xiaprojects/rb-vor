"""`vorheartbeat` tells a dead receiver from a quiet one (CLAUDE.md A54, IF v2.6)."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from aiohttp import web

from rbvor import IF_VERSION
from rbvor.heartbeat import Heartbeat
from tools.mock_bridge import validate

ROOT = Path(__file__).resolve().parents[1]


class Bridge:
    """RB-01's part: takes a POST, keeps the values, remembers when they came."""

    def __init__(self):
        self.beats: list[tuple[float, int]] = []
        self.state: dict = {}
        self.problems: list[str] = []
        self.fail = 0

    async def __aenter__(self):
        async def post(request):
            body = await request.json()
            self.problems += validate(body)
            if "vorheartbeat" in body:
                if self.fail:
                    self.fail -= 1
                    return web.Response(status=500)
                self.beats.append((time.monotonic(), body["vorheartbeat"]))
            self.state.update(body)
            return web.json_response({})

        app = web.Application()
        app.router.add_post("/b", post)
        self.runner = web.AppRunner(app, shutdown_timeout=0.1)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}/b"
        return self

    async def __aexit__(self, *exc):
        await self.runner.cleanup()

    async def until(self, n, timeout=5.0):
        end = time.monotonic() + timeout
        while len(self.beats) < n and time.monotonic() < end:
            await asyncio.sleep(0.01)
        assert len(self.beats) >= n, self.beats


@pytest.fixture
def fast(monkeypatch):
    monkeypatch.setattr(Heartbeat, "PERIOD_S", 0.1)
    monkeypatch.setattr(Heartbeat, "RETRY_S", 0.02)
    monkeypatch.setattr(Heartbeat, "POLL_S", 0.01)


def test_it_beats_only_with_a_channel_selected_and_wraps(fast):
    async def go():
        async with Bridge() as b:
            on = [False]
            h = Heartbeat(lambda: on[0], b.url)
            h.value = 998
            t = asyncio.create_task(h.run())
            await asyncio.sleep(0.3)
            assert b.beats == []
            on[0] = True
            await b.until(4)
            assert [v for _, v in b.beats[:4]] == [998, 999, 0, 1]
            on[0] = False
            await asyncio.sleep(0.05)
            n = len(b.beats)
            await asyncio.sleep(0.3)
            assert len(b.beats) == n
            t.cancel()
            assert not b.problems
    asyncio.run(go())


def test_a_failed_beat_is_repeated_and_never_ends_the_task(fast):
    async def go():
        async with Bridge() as b:
            b.fail = 3
            t = asyncio.create_task(Heartbeat(lambda: True, b.url).run())
            await b.until(2)
            assert not t.done()
            t.cancel()
        t = asyncio.create_task(Heartbeat(lambda: True, b.url).run())   # bridge gone
        await asyncio.sleep(0.2)
        assert not t.done()
        t.cancel()
    asyncio.run(go())


def test_the_shipped_period_leaves_room_for_a_lost_beat():
    lost_one = 2 * Heartbeat.PERIOD_S + Heartbeat.TIMEOUT_S + Heartbeat.POLL_S
    assert lost_one < 6.0


@pytest.mark.parametrize("sig", [signal.SIGKILL, signal.SIGTERM], ids=["killed", "stopped"])
def test_a_dead_daemon_stops_beating_and_leaves_its_values(tmp_path, sig):
    """The real process, bench mode, with a dongle that delivers noise."""
    code = """
import sys, time
import rbvor._threadcaps
import numpy as np
from rbvor import sdr
class D:
    name, tuner = "test double", ""
    def set_frequency(self, hz): pass
    def close(self): pass
    def read(self, n):
        time.sleep(n / 256000)
        return np.full(n, 0.3, np.complex64)
sdr.open_device = lambda cfg, order=None: D()
from rbvor.__main__ import main
sys.exit(main(["--config", sys.argv[1], "--freq", "109.4", "--quiet"]))
"""
    raw = json.loads((ROOT / "config" / "rb-vor.json").read_text())
    raw["sdr"].update(sample_rate_hz=256000, tuner_offset_hz=-64000, block_samples=16384)
    raw["sdr"].pop("devices", None)
    raw["record"]["enabled"] = False
    for k, name in (("log", "vor"), ("loc", "loc"), ("gs", "gs")):
        raw[k]["solution_csv"] = str(tmp_path / f"{name}.csv")

    async def go():
        async with Bridge() as b:
            raw["bridge"]["rest_url"] = b.url
            cfg = tmp_path / "c.json"
            cfg.write_text(json.dumps(raw))
            p = subprocess.Popen([sys.executable, "-c", code, str(cfg)], cwd=ROOT,
                                 env={**os.environ, "PYTHONPATH": str(ROOT)},
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                await b.until(4, timeout=25.0)
                gaps = [t2 - t1 for (t1, _), (t2, _) in zip(b.beats, b.beats[1:],
                                                            strict=False)]
                assert max(gaps) < 3.0
                assert [v for _, v in b.beats[:4]] == [0, 1, 2, 3]
                p.send_signal(sig)
                while p.poll() is None:
                    await asyncio.sleep(0.02)
                n = len(b.beats)
                await asyncio.sleep(2.5)
                assert len(b.beats) == n
                assert b.state["vorheartbeat"] == b.beats[-1][1]
                assert "vorstatus" in b.state         # still there: hence the counter
            finally:
                if p.poll() is None:
                    p.kill()
                p.wait()
            assert not b.problems
    asyncio.run(go())


def test_the_interface_document_states_the_rule():
    spec = (ROOT / "docs" / f"{IF_VERSION.replace(' ', '-')}.md").read_text()
    assert "`vorheartbeat` has not changed for 6 s" in spec
    assert f"every **{Heartbeat.PERIOD_S:g} s while a channel is selected**" in spec
