"""A49: a dongle that dies during reception is detected, released, retried,
and reported to RB-01 through its alert API (POST /alert).

Controller tests drive real synthetic signals through the controller with the
harness of test_gs_controller. "Pulled" is a FakeSdr that stops delivering
blocks; "unplugged" is one whose reopen is refused; "re-plugged" is one that
reopens. The REST client is tested against a stand-in for RB-01's handler
written from roastbeef `main/managementinterface.go` (`handleAlertPost`).
"""

from __future__ import annotations

import asyncio
import threading
import time

import numpy as np
import pytest

from rbvor.alerts import RecordingAlerts, RestAlerts, alert_url_for
from rbvor.controller import Controller, GsReceiver, State
from rbvor.sdr import SdrError, SdrReader
from tests.test_gs_controller import LOC_HZ, Sky, last, make, run, select

NAV = Controller.NAV_ALERT_KEY
GS = GsReceiver.ALERT_KEY


def tracking(kind="loc", dead_s=5.0, **kw):
    """A controller decoding a usable station on the nav dongle."""
    alerts = RecordingAlerts()
    c, clock, sdr, gsd, tr = make(gs=False, sdr_dead_s=dead_s, alerts=alerts, **kw)
    if kind == "loc":
        sky = Sky().loc()
        select(c, clock, LOC_HZ / 1e6)
        key = "locstatus"
    else:
        sky = Sky().vor()
        select(c, clock, 109.4)
        key = "vorstatus"
    run(c, clock, sky, 8.0, sdr)
    assert last(tr)[key] >= 4
    return c, clock, sdr, tr, sky, alerts, key


@pytest.mark.parametrize("kind", ["loc", "vor"])
def test_a_dongle_pulled_mid_reception_is_released_retried_and_alerted(kind):
    c, clock, sdr, tr, sky, alerts, key = tracking(kind)
    closed = sdr.closed
    sdr.open = False                       # pulled: no more blocks
    sdr.refuse = 1000                      # and it cannot be reopened
    run(c, clock, sky, 6.0, sdr)
    assert c.state is State.NO_SDR
    assert "no samples" in c.last_reason
    assert sdr.closed > closed             # released, so a re-plug can be opened
    assert last(tr)[key] == 1              # nothing usable left on the bridge
    assert alerts.events == [("raise", NAV, Controller.NAV_ALERT_TITLE)]

    run(c, clock, sky, 20.0, sdr)          # several refused retries
    assert c.state is State.NO_SDR
    assert len(alerts.events) == 1         # raised once, not per retry

    sdr.refuse = 0                         # re-plugged
    run(c, clock, sky, 12.0, sdr)
    assert last(tr)[key] >= 4
    assert alerts.events[-1][0] == "clear" and not alerts.active


def test_a_dongle_that_reopens_but_stays_silent_keeps_the_alert():
    """Wedged: the reopen succeeds and still no block comes."""
    c, clock, sdr, tr, sky, alerts, key = tracking()
    sdr_freq = type(sdr).freq
    type(sdr).freq = property(lambda self: None)     # never delivers
    try:
        run(c, clock, sky, 30.0, sdr)
    finally:
        type(sdr).freq = sdr_freq
    assert alerts.active == {NAV: Controller.NAV_ALERT_TITLE}
    assert len(alerts.events) == 1
    assert len(sdr.tuned) > 2              # it kept trying


def test_the_check_is_off_without_sdr_dead_s():
    """The tests feed observations without blocks; the daemon turns it on."""
    c, clock, sdr, tr, sky, alerts, key = tracking(dead_s=None)
    sdr.open = False
    run(c, clock, sky, 10.0, sdr)
    assert c.state is not State.NO_SDR and not alerts.events


def test_bench_mode_stops_on_a_dead_dongle():
    """F3: with --freq nothing will retry, so it is exit 3 (SdrError)."""
    c, clock, sdr, tr, sky, alerts, key = tracking()
    c.sdr_retry_s = None
    sdr.open = False
    with pytest.raises(SdrError, match="no samples"):
        run(c, clock, sky, 6.0, sdr)


def test_a_busy_dongle_at_tune_is_not_an_alert():
    """A30: refused because rb-sdr-radio holds it -- normal use."""
    alerts = RecordingAlerts()
    c, clock, sdr, gsd, tr = make(gs=False, sdr_dead_s=5.0, alerts=alerts)
    sdr.refuse = 1000
    select(c, clock, LOC_HZ / 1e6)
    run(c, clock, Sky().loc(), 20.0, sdr)
    assert c.state is State.NO_SDR and not alerts.events


def test_deselecting_the_channel_clears_the_alert():
    c, clock, sdr, tr, sky, alerts, key = tracking()
    sdr.open = False
    sdr.refuse = 1000
    run(c, clock, sky, 6.0, sdr)
    assert alerts.active
    c.set_channel(None)
    c.tick()
    assert c.state is State.IDLE and not alerts.active


def test_a_dedicated_glide_slope_dongle_that_dies_is_alerted_and_recovers():
    alerts = RecordingAlerts()
    c, clock, sdr, gsd, tr = make(two=True, sdr_dead_s=5.0, alerts=alerts)
    sky = Sky().loc().gs()
    select(c, clock, 109.5)
    run(c, clock, sky, 8.0, sdr, gsd)
    assert last(tr)["gsstatus"] >= 4
    gsd.open = False
    gsd.refuse = 1000
    run(c, clock, sky, 4.0, sdr, gsd)
    assert c.gs_rx.state is State.NO_SDR and last(tr)["gsdev"] == 0
    assert alerts.events == [("raise", GS, GsReceiver.ALERT_TITLE)]
    assert last(tr)["locstatus"] >= 4      # each axis fails alone
    run(c, clock, sky, 10.0, sdr, gsd)
    assert len(alerts.events) == 1
    gsd.refuse = 0
    run(c, clock, sky, 12.0, sdr, gsd)
    assert last(tr)["gsstatus"] >= 4 and not alerts.active


# -- SdrReader ------------------------------------------------------------------ #

class BlockingDevice:
    """A dongle whose read hangs until released, then returns one block."""

    name = "blocking"

    def __init__(self):
        self.release = threading.Event()
        self.reading = threading.Event()
        self.closed = False

    def set_frequency(self, hz):
        pass

    def read(self, n):
        self.reading.set()
        self.release.wait()
        return np.ones(n, np.complex64)

    def close(self):
        self.closed = True


class GoodDevice(BlockingDevice):
    name = "good"

    def read(self, n):
        time.sleep(0.01)
        return np.zeros(n, np.complex64)


def test_a_reader_stuck_in_a_read_never_feeds_the_next_device():
    cfg = {"block_samples": 1024, "tuner_offset_hz": 0, "buffer_blocks": 8}
    stuck = BlockingDevice()
    r = SdrReader(cfg, device=stuck)
    r.set_frequency(109_400_000)
    assert stuck.reading.wait(2.0)
    r.close()                              # join times out: the thread is stuck
    assert not stuck.closed                # never closed under a read in progress
    good = GoodDevice()
    r.device = good
    r.set_frequency(109_400_000)
    stuck.release.set()                    # the dead read returns late
    time.sleep(0.2)
    blocks = [b for b, _ in r.blocks()]
    r.close()
    assert blocks and all(not b.any() for b in blocks)   # only the good device's


# -- RestAlerts against a stand-in for RB-01 -------------------------------------- #

class FakeRb01:
    """handleAlertPost: raise with Type, update with Id, 404 for an unknown Id."""

    def __init__(self):
        self.posts: list[dict] = []
        self.alerts: dict[int, dict] = {}
        self.next_id = 100
        self.down = False

    async def handle(self, request):
        from aiohttp import web
        if self.down:
            return web.Response(status=503, text='{"Error":"down"}')
        body = await request.json()
        self.posts.append(body)
        if "Id" in body:
            if body["Id"] not in self.alerts:
                return web.json_response({"Error": "no alert with this Id"}, status=404)
            self.alerts[body["Id"]]["Active"] = body.get("Active", False)
            return web.json_response({"Id": body["Id"]})
        self.next_id += 1
        self.alerts[self.next_id] = dict(body)
        return web.json_response({"Id": self.next_id})


async def _serve(rb):
    from aiohttp import web
    app = web.Application()
    app.router.add_post("/alert", rb.handle)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    return runner, f"http://127.0.0.1:{port}/alert"


async def _until(cond, timeout=3.0):
    t = time.monotonic()
    while not cond():
        if time.monotonic() - t > timeout:
            raise AssertionError("timed out")
        await asyncio.sleep(0.01)


def test_alert_url_is_on_the_bridge_host():
    assert alert_url_for("http://192.168.10.1/bridge/float") == "http://192.168.10.1/alert"
    assert alert_url_for("http://localhost:8080/bridge/float") == "http://localhost:8080/alert"


def test_rest_alerts_raise_once_and_clear_by_id():
    async def go():
        rb = FakeRb01()
        runner, url = await _serve(rb)
        a = RestAlerts(url, retry_s=0.05)
        await a.start()
        a.raise_alert(NAV, "VOR/LOC: dead")
        a.raise_alert(NAV, "VOR/LOC: dead")          # idempotent
        await _until(lambda: a.in_sync)
        assert rb.posts == [{"Type": 5, "Title": "VOR/LOC: dead", "Active": True}]
        a.clear_alert(NAV)
        await _until(lambda: a.in_sync)
        assert rb.posts[-1] == {"Id": 101, "Active": False}
        assert rb.alerts[101]["Active"] is False
        a.clear_alert(NAV)                           # idempotent
        await asyncio.sleep(0.1)
        assert len(rb.posts) == 2
        await a.close()
        await runner.cleanup()
    asyncio.run(go())


def test_rest_alerts_retry_while_rb01_is_down_and_close_clears():
    async def go():
        rb = FakeRb01()
        rb.down = True
        runner, url = await _serve(rb)
        a = RestAlerts(url, retry_s=0.05)
        await a.start()
        a.raise_alert(GS, "GS: dead")
        await asyncio.sleep(0.2)
        assert not rb.posts and not a.in_sync
        rb.down = False
        await _until(lambda: a.in_sync)
        assert len(rb.alerts) == 1
        await a.close()                              # a stopped daemon clears
        assert rb.posts[-1] == {"Id": 101, "Active": False}
        await runner.cleanup()
    asyncio.run(go())


def test_rest_alerts_a_dropped_alert_is_not_retried_for_ever():
    """404: RB-01 restarted or dropped the alert; the clear is done."""
    async def go():
        rb = FakeRb01()
        runner, url = await _serve(rb)
        a = RestAlerts(url, retry_s=0.05)
        await a.start()
        a.raise_alert(NAV, "x")
        await _until(lambda: a.in_sync)
        rb.alerts.clear()
        a.clear_alert(NAV)
        await _until(lambda: a.in_sync)
        n = len(rb.posts)
        await asyncio.sleep(0.2)
        assert len(rb.posts) == n
        await a.close()
        await runner.cleanup()
    asyncio.run(go())


def test_rest_alerts_a_condition_that_came_and_went_while_unreachable_costs_nothing():
    async def go():
        a = RestAlerts("http://127.0.0.1:9/alert", retry_s=0.05, timeout_s=0.2)
        await a.start()
        a.raise_alert(NAV, "x")
        await asyncio.sleep(0.1)
        a.clear_alert(NAV)
        await _until(lambda: a.in_sync)
        await a.close()
    asyncio.run(go())
