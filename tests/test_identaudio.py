"""Listening to the VOR (rb-platform RBP-003): the core. Still to write: the copied
player tests, the daemon end to end, and the localizer / dead-dongle cases."""

from __future__ import annotations

import time

import numpy as np
import pytest

from rbvor.dsp import DspParams, VorDemod
from rbvor.identaudio import IDENT, NO_SOUND_CARD, OFF, VOICE, AudioFilter, IdentAudio
from tools.vor_gen import VorParams, generate_blocks

FS = 256_000
CFG = {"device": "default", "player": "/nonexistent/aplay", "buffer_ms": 250,
       "retry_s": 5.0, "volume": 50}


def blocks():
    return generate_blocks(VorParams(radial_deg=137, fs=FS, offset_hz=-FS // 4,
                                     seconds=4.0, snr_db=25.0, ident="TST", block=1 << 14))


def decode(tap=None):
    d = VorDemod(DspParams(fs=FS, offset_hz=-FS // 4))
    d.audio_tap = tap
    return [repr(o) for b in blocks() for o in d.push(b)]


@pytest.fixture
def audio():
    a = IdentAudio(CFG)
    yield a
    a.close()


@pytest.mark.parametrize("mode", [IDENT, VOICE])
def test_the_bearing_tones_are_40_db_down(mode):
    """Covers: RBP-003-10"""
    t = np.arange(64_000) / 32_000

    def level(hz):
        return np.std(AudioFilter(mode)(0.05 * np.cos(2 * np.pi * hz * t))[2000:])
    for hz in (30.0, 9960.0):
        assert level(hz) < 0.01 * level(1020.0)


def test_observations_are_identical_with_a_missing_sound_card(audio):
    """Covers: RBP-003-20, RBP-003-30"""
    audio.command(IDENT)
    assert decode(audio.push) == decode()
    deadline = time.monotonic() + 3.0
    while audio.state != NO_SOUND_CARD and time.monotonic() < deadline:
        time.sleep(0.01)
    assert audio.state == NO_SOUND_CARD


def test_a_state_read_never_turns_the_sound_on(audio):
    """Covers: RBP-003-20. A command left on the bridge by an earlier run."""
    assert audio.state == OFF
    audio.command(IDENT, state_read=True)
    audio.command(IDENT)                       # RB-01 repeats its whole state
    assert audio.state == OFF and audio.reset_wanted
    audio.command(OFF)
    audio.command(IDENT)                       # the pilot
    assert audio.state != OFF
    audio.off("no channel")
    assert audio.state == OFF and audio.reset_wanted
