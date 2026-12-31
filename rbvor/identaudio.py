"""Listening to the tuned VOR: the Morse identifier, or the voice (RBP-003).

The pilot compares what is heard with the published identifier. This module makes
sound and reports whether sound is being made. It never says which station it is.

::

    VorDemod.push -- normalised envelope, 32 kHz --> IdentAudio.push   (event loop)
        bounded deque: the oldest block is lost, never the bearing
    worker thread: band-pass, /2 -> 16 kHz, gain, limiter, volume --> aplay

The bearing comes first, and three things keep it so (RBP-003-20, -30):

* the demodulator hands over a reference to an array it has finished with. It does
  no arithmetic for the audio, and `push` only appends to a deque;
* filtering, starting and stopping the player happen in a worker thread. A sound
  card that hangs, is busy or is missing stalls that thread and nothing else;
* the state goes to the bridge in POSTs of its own (`AudioReporter`), over a
  connection of its own, so it cannot use up the bearing's in-flight limit.

Off means off: no player process, so another program can have the sound card.

The command is `voraudio` on the bridge, which outlives this daemon. So a state read
on connect never turns the sound on, and whenever the receiver switches itself off (new
frequency, not a VOR, no dongle) it writes `voraudio` 0 back. Without that the next
press of LISTEN would change no value, and RB-01 forwards only changes.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
import time
from collections import deque
from collections.abc import Callable

import numpy as np
from scipy import signal

from rbvor.audio import AlsaSink, AudioError, volume_gain
from rbvor.dsp import INTERMEDIATE_HZ, PolyDecimator

__all__ = ["AudioFilter", "IdentAudio", "AudioReporter", "AUDIO_RATE_HZ",
           "OFF", "IDENT", "VOICE", "WAITING", "NO_SOUND_CARD"]

log = logging.getLogger("rbvor.identaudio")

AUDIO_RATE_HZ = 16_000

# `voraudio` (command) and `voraudioactive` (state) share 0..2
OFF = 0
IDENT = 1            # 1020 Hz only: the Morse stands clear of voice and noise
VOICE = 2            # 300-3000 Hz: voice, ATIS, and the Morse with them
WAITING = 3          # state only: asked for, and nothing to play yet
NO_SOUND_CARD = 4    # state only: the player cannot start, or died

_TAPS = 511
_BAND_HZ = {IDENT: (920.0, 1120.0), VOICE: (300.0, 3000.0)}
#: Judgement, not measurement: an identifier 10 % deep and voice 30 % deep both
#: come out at about half to three quarters of full scale, below the limiter's knee.
_GAIN = {IDENT: 5.0, VOICE: 2.5}

_QUEUE_BLOCKS = 8          # 0.5 s at the shipped 64 ms blocks
_CHUNK_BYTES = 2048        # half the pipe, so that a write is whole or refused
_FRESH_S = 1.0             # samples older than this are not "playing"
_IDLE_CLOSE_S = 2.0        # no samples for this long: let go of the sound card
_PROVEN_S = 0.5            # a player alive this long has the device


class AudioFilter:
    """Normalised envelope at 32 kHz -> float samples at 16 kHz within +/-1. Pure."""

    def __init__(self, mode: int):
        taps = signal.firwin(_TAPS, _BAND_HZ[mode], pass_zero=False, fs=INTERMEDIATE_HZ)
        self._bp = PolyDecimator(taps, INTERMEDIATE_HZ // AUDIO_RATE_HZ, np.float32)
        self._gain = _GAIN[mode]

    def __call__(self, env: np.ndarray) -> np.ndarray:
        # The first samples after a retune divide by a carrier estimate that has
        # not settled, and can be anything at all
        x = np.clip(np.nan_to_num(env), -2.0, 2.0)
        return np.tanh(self._gain * self._bp(x))


def to_pcm(x: np.ndarray, volume: int) -> bytes:
    return (x * (volume_gain(volume) * 32767.0)).astype("<i2").tobytes()


class IdentAudio:
    """The listening function. Every public method returns at once and never raises
    for a sound-card fault; the controller may call them from the bearing path."""

    def __init__(self, cfg_audio: dict, sink: AlsaSink | None = None,
                 clock: Callable[[], float] = time.monotonic):
        self.sink = sink or AlsaSink(cfg_audio, AUDIO_RATE_HZ)
        self.retry_s = float(cfg_audio["retry_s"])
        self.clock = clock
        self.volume = int(cfg_audio["volume"])
        self.dropped = 0
        self.reset_wanted = False           # `voraudio` 0 has to go to the bridge
        #: A replay with --listen: the command line decides how it starts, not a
        #: value left on the bridge, and the bridge is told.
        self.bench = False
        self.assert_wanted = False          # the present mode has to go to the bridge
        self._mode = OFF
        self._seen: int | None = None       # last `voraudio` the bridge showed
        self._epoch = 0                     # a new one means a new station
        self._queue: deque[tuple[int, np.ndarray]] = deque(maxlen=_QUEUE_BLOCKS)
        self._last_push = -1e9
        self._playing = False
        self._failed = False
        self._stop = False
        self._wake = threading.Event()
        self._thread = threading.Thread(target=self._run, name="rbvor-audio", daemon=True)
        self._thread.start()

    # -- what the pilot asks ------------------------------------------------ #

    def command(self, value: int, state_read: bool = False) -> None:
        """`voraudio` from the bridge. Edge-triggered: RB-01 sends its whole state on
        every change of anything. `state_read` marks the read made on connect, which
        may switch the sound off but never on (RBP-003-20)."""
        if value not in (OFF, IDENT, VOICE):
            log.warning("voraudio is not 0, 1 or 2: %r", value)
            return
        if state_read:
            self._seen = value
            if self.bench:
                return
            if value and not self._mode:
                self.reset_wanted = True
                return
        elif value == self._seen:
            return
        self._seen = value
        self.reset_wanted = self.assert_wanted = False
        self._set(value)

    def set_volume(self, value: float) -> None:
        self.volume = int(max(0, min(100, value)))

    def off(self, reason: str) -> None:
        """The receiver stops listening by itself: a new frequency, not a VOR, no dongle."""
        if self._mode:
            log.info("listening off: %s", reason)
            self._set(OFF)
        if self._seen or self.bench:
            self.reset_wanted = True

    @property
    def mode(self) -> int:
        return self._mode

    def _set(self, mode: int) -> None:
        if mode != self._mode:
            self._mode = mode
            self.flush()
            self._wake.set()

    # -- from the demodulator ------------------------------------------------ #

    def push(self, env: np.ndarray) -> None:
        if not self._mode:
            return
        if len(self._queue) == _QUEUE_BLOCKS:
            self.dropped += 1
        self._queue.append((self._epoch, env))
        self._last_push = self.clock()
        self._wake.set()

    def flush(self) -> None:
        """Retune: what is queued belongs to the station before."""
        self._epoch += 1
        self._queue.clear()

    # -- what the page shows -------------------------------------------------- #

    @property
    def state(self) -> int:
        """`voraudioactive`. 1 and 2 mean sound is going to the card, not that a
        station has been identified (RBP-003-50)."""
        mode = self._mode
        if not mode:
            return OFF
        if self._failed:
            return NO_SOUND_CARD
        fresh = self.clock() - self._last_push < _FRESH_S
        return mode if self._playing and fresh else WAITING

    # -- worker ---------------------------------------------------------------- #

    def close(self, timeout_s: float = 2.0) -> None:
        self._stop = True
        self._wake.set()
        self._thread.join(timeout_s)

    def _run(self) -> None:
        retry_at = 0.0
        opened_at = 0.0
        key = None
        filt = None
        while not self._stop:
            self._wake.wait(0.2 if self._mode else None)
            self._wake.clear()
            mode, now = self._mode, self.clock()
            if not mode or now - self._last_push > _IDLE_CLOSE_S:
                self._playing = False
                self.sink.close()
                if not mode:
                    self._failed, retry_at = False, 0.0
                continue
            try:
                self.sink.poll()
                if not self.sink.is_open:
                    if now < retry_at:
                        self._queue.clear()
                        continue
                    self.sink.open()
                    opened_at = now
                elif not self._playing and now - opened_at >= _PROVEN_S:
                    self._playing, self._failed = True, False
                while self._queue:
                    epoch, env = self._queue.popleft()
                    if key != (epoch, mode):
                        key, filt = (epoch, mode), AudioFilter(mode)
                    pcm = to_pcm(filt(env), self.volume)
                    for i in range(0, len(pcm), _CHUNK_BYTES):
                        self.sink.write(pcm[i:i + _CHUNK_BYTES])
            except Exception as e:                   # noqa: BLE001 - never the bearing's problem
                if not self._failed:
                    log.warning("no sound, the bearing is not affected: %s", e)
                if not isinstance(e, AudioError):
                    log.debug("audio worker", exc_info=True)
                self._playing, self._failed = False, True
                self.sink.close()
                retry_at = now + self.retry_s
        self.sink.close()


class AudioReporter:
    """Puts `voraudioactive` on the bridge when it changes, and `voraudio` 0 when the
    receiver switched itself off. Not part of the bearing's payload or its transport."""

    PERIOD_S = 0.1

    def __init__(self, audio: IdentAudio, url: str, timeout_s: float = 2.0,
                 retry_s: float = 1.0):
        self.audio = audio
        self.url = url
        self.timeout_s = timeout_s
        self.retry_s = retry_s
        self._sent: int | None = None

    def bridge_connected(self) -> None:
        self._sent = None                   # RB-01 may have restarted with nothing
        self.audio.assert_wanted = self.audio.bench

    def pending(self) -> dict[str, int]:
        body: dict[str, int] = {}
        if self.audio.state != self._sent:
            body["voraudioactive"] = self.audio.state
        if self.audio.reset_wanted:
            body["voraudio"] = OFF
        elif self.audio.assert_wanted:
            body["voraudio"] = self.audio.mode
        return body

    async def _flush(self, session) -> bool:
        try:
            body = self.pending()
            if not body:
                return True
            async with session.post(self.url, json=body) as r:
                if r.status >= 400:
                    log.debug("bridge returned HTTP %d for the audio state", r.status)
                    return False
        except Exception as e:                       # noqa: BLE001
            log.debug("audio state POST failed: %s", e)
            return False
        self._sent = body.get("voraudioactive", self._sent)
        if "voraudio" in body:
            self.audio.reset_wanted = self.audio.assert_wanted = False
        return True

    async def run(self) -> None:
        import aiohttp
        async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=self.timeout_s)) as session:
            try:
                while True:
                    ok = await self._flush(session)
                    await asyncio.sleep(self.PERIOD_S if ok else self.retry_s)
            except asyncio.CancelledError:
                self.audio.off("daemon stopping")
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._flush(session), 1.0)
                raise
