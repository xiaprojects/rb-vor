"""Listening to the tuned VOR (rb-platform RBP-003, CLAUDE.md A52)."""

from __future__ import annotations

import copy
import json
import stat
import time
import wave
from pathlib import Path

import numpy as np
import pytest

from rbvor import IF_VERSION
from rbvor.config import Config, load
from rbvor.controller import Controller, State
from rbvor.dsp import DspParams, VorDemod
from rbvor.identaudio import (
    AUDIO_RATE_HZ,
    IDENT,
    NO_SOUND_CARD,
    OFF,
    VOICE,
    WAITING,
    AudioFilter,
    IdentAudio,
)
from rbvor.sdr import SdrError
from tools.mock_bridge import validate
from tools.vor_gen import VorParams, generate_blocks, morse_intervals, write_file

ROOT = Path(__file__).resolve().parents[1]
FS = 256_000
CFG = {"device": "test", "player": "/nonexistent/aplay", "buffer_ms": 250,
       "retry_s": 0.2, "volume": 100}


def wait_until(cond, timeout=5.0):
    deadline = time.monotonic() + timeout
    while not cond() and time.monotonic() < deadline:
        time.sleep(0.01)
    return cond()


def player(tmp_path, body):
    p = tmp_path / "player"
    p.write_text("#!/bin/sh\n" + body + "\n")
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    return {**CFG, "player": str(p)}


def params(seconds=6.0):
    return VorParams(radial_deg=137, fs=FS, offset_hz=-FS // 4, seconds=seconds,
                     snr_db=25.0, ident="TST", block=1 << 14)


@pytest.fixture(scope="module")
def signal_blocks():
    return list(generate_blocks(params()))


@pytest.fixture
def audio():
    a = IdentAudio(CFG)
    yield a
    a.close()


# -- the sound (RBP-003-10) ------------------------------------------------------ #

@pytest.mark.parametrize("mode", [IDENT, VOICE])
def test_the_bearing_tones_are_40_db_down(mode):
    """Covers: RBP-003-10"""
    t = np.arange(64_000) / 32_000

    def level(hz):
        return np.std(AudioFilter(mode)(0.05 * np.cos(2 * np.pi * hz * t))[2000:])
    for hz in (30.0, 9960.0):
        assert level(hz) < 0.01 * level(1020.0)


def test_the_morse_is_keyed_at_the_transmitted_times(signal_blocks):
    """Covers: RBP-003-10"""
    d, f, out = VorDemod(DspParams(fs=FS, offset_hz=-FS // 4)), AudioFilter(IDENT), []
    d.audio_tap = lambda env: out.append(f(env))
    for b in signal_blocks:
        d.push(b)
    x = np.concatenate(out)
    n = AUDIO_RATE_HZ // 50                                  # 20 ms
    level = np.sqrt(np.mean(x[:x.size // n * n].reshape(-1, n) ** 2, axis=1))
    t = (np.arange(level.size) + 0.5) * 0.02 - 255 / 32_000  # the filter's delay
    keys = morse_intervals("TST", 0.15)
    on = np.zeros(t.size, bool)
    edge = np.zeros(t.size, bool)
    for a, b in keys:
        on |= (t > a) & (t < b)
        edge |= (abs(t - a) < 0.03) | (abs(t - b) < 0.03)
    use = ~edge & (t > 0.5)
    assert np.array_equal(level[use] > 0.15, on[use])


def test_wild_input_cannot_leave_the_range_or_poison_the_filter():
    f = AudioFilter(IDENT)
    f(np.array([np.nan, np.inf, -np.inf, 1e9] * 512, np.float32))
    for _ in range(3):
        y = f(np.zeros(2048, np.float32))
    assert np.all(np.isfinite(y)) and np.max(np.abs(y)) < 1e-6


# -- the bearing (RBP-003-20, -30) ------------------------------------------------- #

class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


class Publisher:
    def __init__(self):
        self.sent = []

    def publish(self, *a, **kw):
        self.sent.append(repr((a, sorted(kw.items()))))


class Sdr:
    fail = False

    def set_frequency(self, hz):
        if self.fail:
            raise SdrError("busy")

    def close(self):
        pass


def controller(audio):
    raw = copy.deepcopy(json.loads((ROOT / "config" / "rb-vor.json").read_text()))
    raw["sdr"].update(sample_rate_hz=FS, tuner_offset_hz=-FS // 4)
    raw["loc"]["enabled"] = True
    clock, pub, sdr = Clock(), Publisher(), Sdr()
    return Controller(Config(raw=raw), sdr, pub, clock=clock, audio=audio,
                      sdr_retry_s=5.0), clock, pub, sdr


def tune(c, clock, mhz):
    c.set_channel(mhz)
    for _ in range(2):
        clock.t += 0.5
        c.tick()


def fly(audio, blocks):
    c, clock, pub, _ = controller(audio)
    tune(c, clock, 109.4)
    if audio is not None:
        c.set_audio(IDENT)
    worst = 0.0
    for b in blocks:
        clock.t += b.size / FS
        t0 = time.perf_counter()
        if audio is not None:
            audio.push(np.zeros(2048, np.float32))
            worst = max(worst, time.perf_counter() - t0)
        c.push(b)
        c.tick()
    assert c.state is State.TRACKING
    return pub.sent, worst


@pytest.mark.parametrize("body", [
    "exec cat > /dev/null", "exec sleep 60", "exit 1", None,
], ids=["works", "hangs", "busy", "missing"])
def test_every_payload_and_its_time_are_the_same_with_any_sound_card(
        tmp_path, signal_blocks, body):
    """Covers: RBP-003-20, RBP-003-30. The controller's clock is the signal's, so the
    list holds which payload went out after which samples."""
    a = IdentAudio(CFG if body is None else player(tmp_path, body))
    try:
        sent, worst = fly(a, signal_blocks)
        assert sent == fly(None, signal_blocks)[0]
        assert worst < 0.05                      # handing over a block never waits
        if body == "exit 1" or body is None:
            c_state = wait_until(lambda: a.state == NO_SOUND_CARD)
            assert c_state
    finally:
        a.close()


def test_the_card_is_found_again_and_freed_when_off(tmp_path):
    """Covers: RBP-003-30"""
    flag, out = tmp_path / "card", tmp_path / "heard"
    a = IdentAudio(player(tmp_path, f'[ -e "{flag}" ] || exit 1\nexec cat > "{out}"'))
    env = 0.1 * np.cos(2 * np.pi * 1020 * np.arange(2048) / 32_000).astype(np.float32)

    def push_until(state):
        def step():
            a.push(env)
            time.sleep(0.02)
            return a.state == state
        return wait_until(step)
    try:
        a.command(IDENT)
        assert a.state == WAITING
        assert push_until(NO_SOUND_CARD)
        flag.touch()
        assert push_until(IDENT)
        assert out.stat().st_size > 0
        a.command(OFF)
        assert a.state == OFF
        assert wait_until(lambda: not a.sink.is_open)
    finally:
        a.close()


# -- on and off (RBP-003-20) -------------------------------------------------------- #

def test_a_state_read_never_turns_the_sound_on(audio):
    """Covers: RBP-003-20. A command left on the bridge by an earlier run."""
    assert audio.state == OFF
    audio.command(IDENT, state_read=True)
    audio.command(IDENT)                       # RB-01 repeats its whole state
    assert audio.state == OFF and audio.reset_wanted
    audio.command(OFF)
    audio.command(IDENT)                       # the pilot
    assert audio.state != OFF


def test_every_change_of_frequency_switches_it_off(audio):
    """Covers: RBP-003-20"""
    c, clock, _, _ = controller(audio)
    tune(c, clock, 109.4)
    c.set_audio(IDENT)
    c.set_channel(109.4)                       # a repeat is not a change (A16)
    assert audio.state == WAITING
    c.set_channel(111.4)
    assert audio.state == OFF and audio.reset_wanted
    c.set_audio(IDENT)                         # the bridge still repeats the old 1
    assert audio.state == OFF
    c.set_audio(OFF)
    c.set_audio(IDENT)                         # pressed again before the retune: kept
    tune(c, clock, 111.4)
    assert audio.state == WAITING


@pytest.mark.parametrize("mhz", [109.5, 0, None], ids=["localizer", "off", "null"])
def test_only_a_vor_can_be_listened_to(audio, mhz):
    """Covers: RBP-003-10. Also with the glide slope of that localizer selected."""
    c, clock, _, _ = controller(audio)
    tune(c, clock, 109.4)
    c.set_audio(IDENT)
    tune(c, clock, mhz)
    assert audio.state == OFF
    for gs in (0, 1):
        c.set_gs_select(gs)
        clock.t += 0.5
        c.tick()
        c.set_audio(OFF)
        c.set_audio(IDENT)
        assert audio.state == OFF and audio.reset_wanted


def test_a_press_during_a_change_to_a_localizer_does_not_survive_it(audio):
    c, clock, _, _ = controller(audio)
    c.set_channel(109.5)
    c.set_audio(IDENT)
    tune(c, clock, 109.5)
    assert c.mode == "loc" and audio.state == OFF


def test_a_lost_dongle_switches_it_off(audio):
    c, clock, _, sdr = controller(audio)
    tune(c, clock, 109.4)
    c.set_audio(IDENT)
    sdr.fail = True
    c._tune()
    assert c.state is State.NO_SDR and audio.state == OFF


# -- settings and wire ---------------------------------------------------------------- #

def test_an_empty_device_is_the_shipped_setting_and_the_default():
    cfg = load(ROOT / "config" / "rb-vor.json")
    assert cfg.audio["device"] == ""
    raw = copy.deepcopy(cfg.raw)
    del raw["audio"]
    assert Config(raw=raw).audio["device"] == ""


def test_listen_without_a_device_says_so(capsys):
    from rbvor.__main__ import main
    assert main(["--config", str(ROOT / "config" / "rb-vor.json"), "--freq", "109.4",
                 "--listen", "ident"]) == 2
    assert "audio.device is empty" in capsys.readouterr().err


def test_the_audio_keys_are_in_the_interface_document():
    spec = (ROOT / "docs" / f"{IF_VERSION.replace(' ', '-')}.md").read_text()
    for k in ("voraudio", "vorvolume", "voraudioactive", "vorradial", "gsselect"):
        assert f"`{k}`" in spec
    assert "does not mean that the station is identified" in spec


@pytest.mark.parametrize("device", ["test", ""], ids=["device", "no device"])
def test_through_the_daemon_and_a_bridge(tmp_path, monkeypatch, device):
    """Covers: RBP-003-10, RBP-003-20. A bridge that behaves like RB-01: the whole map
    to everyone on a change, nothing otherwise. It holds a voraudio 1 of an earlier run."""
    import argparse
    import asyncio

    from aiohttp import WSMsgType, web

    from rbvor import sdr as sdr_mod
    from rbvor.__main__ import _run

    class Device:
        name, tuner = "test double", ""

        def set_frequency(self, hz):
            pass

        def read(self, n):
            time.sleep(n / FS)
            return (0.3 + 0.05 * RNG.standard_normal((n, 2)).view(complex)[:, 0]
                    ).astype(np.complex64)

        def close(self):
            pass

    RNG = np.random.default_rng(0)                              # noqa: N806
    monkeypatch.setattr(sdr_mod, "open_device", lambda cfg, order=None: Device())
    state = {"vorfreq": 109.4, "voraudio": 1}
    sockets, problems, posts = [], [], []

    async def change(body):
        if any(state.get(k) != v for k, v in body.items()):
            state.update(body)
            for ws in sockets:
                await ws.send_json(state)

    async def get(request):
        return web.json_response(state)

    async def post(request):
        body = await request.json()
        posts.append(body)
        problems.extend(validate(body))
        await change(body)
        return web.json_response({})

    async def socket(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        sockets.append(ws)
        async for m in ws:
            assert m.type is WSMsgType.TEXT
        return ws

    async def until(key, value, timeout=8.0):
        end = time.monotonic() + timeout
        while state.get(key) != value and time.monotonic() < end:
            await asyncio.sleep(0.02)
        assert state.get(key) == value, (key, state)

    async def scenario():
        app = web.Application()
        app.router.add_get("/bridge/float", get)
        app.router.add_post("/bridge/float", post)
        app.router.add_get("/bridge/float/ws", socket)
        runner = web.AppRunner(app, shutdown_timeout=0.1)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        raw = json.loads((ROOT / "config" / "rb-vor.json").read_text())
        raw["sdr"].update(sample_rate_hz=FS, tuner_offset_hz=-FS // 4, block_samples=16384)
        raw["sdr"].pop("devices", None)
        raw["record"]["enabled"] = False
        for k, name in (("log", "vor"), ("loc", "loc"), ("gs", "gs")):
            raw[k]["solution_csv"] = str(tmp_path / f"{name}.csv")
        raw["bridge"].update(ws_url=f"ws://127.0.0.1:{port}/bridge/float/ws",
                             rest_url=f"http://127.0.0.1:{port}/bridge/float", alert_url="")
        raw["audio"].update(device=device,
                            player=player(tmp_path, "exec cat > /dev/null")["player"])
        path = tmp_path / "c.json"
        path.write_text(json.dumps(raw))
        args = argparse.Namespace(dry_run=False, replay=None, freq=None, quiet=True,
                                  status_every=1.0, log_level=None, csv=None)
        daemon = asyncio.create_task(_run(load(path), args))
        try:
            await until("vorfreqactive", 109400)
            if not device:
                await asyncio.sleep(1.0)
                return
            await until("voraudio", 0)                 # the earlier run's command
            assert state["voraudioactive"] == OFF
            await change({"voraudio": 1})
            await until("voraudioactive", IDENT)
            await change({"vorfreq": 111.4})
            await until("voraudio", 0)
            await until("voraudioactive", OFF)
            await until("vorfreqactive", 111400)
            await change({"voraudio": 2})
            await until("voraudioactive", VOICE)
        finally:
            daemon.cancel()
            await asyncio.gather(daemon, return_exceptions=True)
            if device:
                assert (state["voraudio"], state["voraudioactive"]) == (0, OFF)
            await runner.cleanup()

    asyncio.run(asyncio.wait_for(scenario(), 40))
    assert not problems
    if not device:
        assert not any(k.startswith("voraudio") for p in posts for k in p)


def test_replay_writes_what_the_pilot_would_hear(tmp_path):
    """Covers: RBP-003-10"""
    from tools import vor_replay
    cap = write_file(params(4.0), tmp_path / "t", fmt="cu8", nav_freq_hz=109_400_000)
    out = tmp_path / "ident.wav"
    assert vor_replay.main([str(cap), "--wav", str(out)]) == 0
    with wave.open(str(out)) as w:
        assert w.getframerate() == AUDIO_RATE_HZ
        assert 3.8 < w.getnframes() / AUDIO_RATE_HZ <= 4.0


@pytest.mark.parametrize("listen", [True, False])
def test_a_replay_is_heard_at_normal_speed_only_when_asked(tmp_path, listen):
    from rbvor.__main__ import main
    cap = write_file(params(4.0), tmp_path / "t", fmt="cu8", nav_freq_hz=109_400_000)
    heard = tmp_path / "heard"
    raw = json.loads((ROOT / "config" / "rb-vor.json").read_text())
    raw["sdr"].update(sample_rate_hz=FS, tuner_offset_hz=-FS // 4, block_samples=16384)
    raw["record"]["enabled"] = False
    for k, name in (("log", "vor"), ("loc", "loc"), ("gs", "gs")):
        raw[k]["solution_csv"] = str(tmp_path / f"{name}.csv")
    raw["audio"].update(device="test",
                        player=player(tmp_path, f'exec cat > "{heard}"')["player"])
    path = tmp_path / "c.json"
    path.write_text(json.dumps(raw))
    t0 = time.monotonic()
    assert main(["--config", str(path), "--replay", str(cap), "--dry-run", "--quiet",
                 *(["--listen", "ident"] if listen else [])]) == 0
    took = time.monotonic() - t0
    if not listen:
        assert not heard.exists() and took < 4.0
        return
    assert took >= 4.0
    pcm = np.frombuffer(heard.read_bytes(), "<i2")
    assert 3.5 < pcm.size / AUDIO_RATE_HZ <= 4.1            # nothing lost on the way
    assert np.abs(pcm).max() > 1000


def test_the_page_switches_a_repeated_replay(tmp_path):
    """A bridge that holds an old voraudio 2 and an old vorfreq of another station."""
    import argparse
    import asyncio

    from aiohttp import web

    from rbvor.__main__ import _run
    cap = write_file(params(7.0), tmp_path / "t", fmt="cu8", nav_freq_hz=109_400_000)
    state = {"vorfreq": 111.4, "voraudio": 2}
    sockets, problems, freqs = [], [], []

    async def change(body):
        if any(state.get(k) != v for k, v in body.items()):
            state.update(body)
            for ws in sockets:
                if not ws.closed:
                    await ws.send_json(state)

    async def get(request):
        return web.json_response(state)

    async def post(request):
        body = await request.json()
        problems.extend(validate(body))
        if "vorfreqactive" in body:
            freqs.append(body["vorfreqactive"])
        await change(body)
        return web.json_response({})

    async def socket(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        sockets.append(ws)
        async for _ in ws:
            pass
        return ws

    async def until(**want):
        end = time.monotonic() + 8.0
        while any(state.get(k) != v for k, v in want.items()) and time.monotonic() < end:
            await asyncio.sleep(0.02)
        assert {k: state.get(k) for k in want} == want

    async def scenario():
        app = web.Application()
        app.router.add_get("/bridge/float", get)
        app.router.add_post("/bridge/float", post)
        app.router.add_get("/bridge/float/ws", socket)
        runner = web.AppRunner(app, shutdown_timeout=0.1)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        raw = json.loads((ROOT / "config" / "rb-vor.json").read_text())
        raw["sdr"].update(sample_rate_hz=FS, tuner_offset_hz=-FS // 4, block_samples=16384)
        raw["record"]["enabled"] = False
        for k, name in (("log", "vor"), ("loc", "loc"), ("gs", "gs")):
            raw[k]["solution_csv"] = str(tmp_path / f"{name}.csv")
        raw["bridge"].update(ws_url=f"ws://127.0.0.1:{port}/bridge/float/ws",
                             rest_url=f"http://127.0.0.1:{port}/bridge/float", alert_url="")
        raw["audio"].update(device="test",
                            player=player(tmp_path, "exec cat > /dev/null")["player"])
        path = tmp_path / "c.json"
        path.write_text(json.dumps(raw))
        args = argparse.Namespace(dry_run=False, replay=cap, freq=None, quiet=True,
                                  status_every=1.0, log_level=None, csv=None,
                                  listen="ident", repeat=True)
        daemon = asyncio.create_task(_run(load(path), args))
        try:
            await until(voraudio=1, voraudioactive=IDENT)     # not the stored 2
            await change({"voraudio": 0})
            await until(voraudioactive=OFF)
            await change({"vorfreq": 112.0})
            await change({"voraudio": 1})
            await until(voraudioactive=IDENT)
            await change({"voraudio": 2})
            await until(voraudioactive=VOICE)
            await asyncio.sleep(9.0)                          # past the end of the file
            assert not daemon.done() and state["voraudioactive"] == VOICE
            await until(vorstatus=5)
        finally:
            daemon.cancel()
            await asyncio.gather(daemon, return_exceptions=True)
            await runner.cleanup()
        assert (state["voraudio"], state["voraudioactive"]) == (0, OFF)

    asyncio.run(asyncio.wait_for(scenario(), 50))
    assert not problems
    assert set(freqs) <= {0, 109400}


def test_repeat_needs_a_replay_that_is_listened_to(capsys):
    from rbvor.__main__ import main
    with pytest.raises(SystemExit):
        main(["--repeat", "--freq", "109.4"])
    assert "--repeat needs" in capsys.readouterr().err
