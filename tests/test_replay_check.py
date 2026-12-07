"""`vor_replay.py --check` and `prune_captures.sh` (issue #10).

The exit code says whether a capture holds a fix: 0 a fix, 1 none, 2 could
not judge. The cases that must fail are what give these tests teeth: a noise
capture must not pass, and an unjudgeable file must never read as "no fix",
because the prune script would then list it for deletion.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from rbvor.record import IQMeta, write_sidecar
from tools import gs_gen, loc_gen, vor_gen
from tools.vor_replay import main as replay_main

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config" / "rb-vor.json"
FS, OFFSET = 256_000, -64_000          # fast, and the daemon's front end accepts it


def check(path: Path, *extra: str) -> int:
    return replay_main([str(path), "--check", "--config", str(CONFIG), *extra])


def _noise(path: Path, nav_freq_hz: int, seconds: float = 8.0) -> Path:
    """A capture of receiver noise only: nothing a receiver may call a fix."""
    rng = np.random.default_rng(7)
    n = int(seconds * FS)
    iq = np.clip(np.round(127.5 + 20 * rng.standard_normal(2 * n)), 0, 255)
    path.write_bytes(iq.astype(np.uint8).tobytes())
    write_sidecar(path, IQMeta(format="cu8", sample_rate_hz=FS,
                               center_freq_hz=nav_freq_hz + OFFSET,
                               nav_freq_hz=nav_freq_hz, tuner_offset_hz=OFFSET))
    return path


@pytest.fixture(scope="module")
def captures(tmp_path_factory) -> dict[str, Path]:
    d = tmp_path_factory.mktemp("caps")
    return {
        "vor": vor_gen.write_file(vor_gen.VorParams(
            radial_deg=137, fs=FS, offset_hz=OFFSET, seconds=8, snr_db=20),
            d / "vor.cu8"),
        "loc": loc_gen.write_file(loc_gen.LocParams(
            ddm=0.05, fs=FS, offset_hz=OFFSET, seconds=6, snr_db=20), d / "loc.cu8"),
        "gs": gs_gen.write_file(gs_gen.GsParams(
            ddm=0.05, fs=FS, offset_hz=OFFSET, seconds=6, snr_db=20), d / "gs.cu8"),
        "vor_noise": _noise(d / "vor_noise.cu8", 109_400_000),
        "loc_noise": _noise(d / "loc_noise.cu8", 109_500_000, 6),
        "gs_noise": _noise(d / "gs_noise.cu8", 332_600_000, 6),
    }


@pytest.mark.parametrize("kind", ["vor", "loc", "gs"])
def test_a_good_signal_is_a_fix(captures, kind, capsys):
    assert check(captures[kind]) == 0
    out = capsys.readouterr().out
    assert out.startswith("FIX")
    assert f" {kind} " in out                  # routed by the sidecar frequency


@pytest.mark.parametrize("kind", ["vor_noise", "loc_noise", "gs_noise"])
def test_noise_is_not_a_fix(captures, kind, capsys):
    assert check(captures[kind]) == 1
    assert capsys.readouterr().out.startswith("NOFIX")


def test_min_valid_beyond_the_windows_available_is_not_a_fix(captures):
    assert check(captures["vor"], "--min-valid", "1000") == 1


def test_a_capture_too_short_to_judge_is_not_a_fix(tmp_path):
    p = vor_gen.write_file(vor_gen.VorParams(radial_deg=10, fs=FS, offset_hz=OFFSET,
                                             seconds=1, snr_db=20), tmp_path / "s.cu8")
    assert check(p) == 1


def test_no_sidecar_is_an_error_not_no_fix(captures, tmp_path, capsys):
    lone = tmp_path / "lone.cu8"
    shutil.copy(captures["vor"], lone)
    assert check(lone) == 2
    assert "ERROR" in capsys.readouterr().err


def test_a_bad_config_is_an_error_not_no_fix(captures, tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{}")
    assert replay_main([str(captures["vor"]), "--check", "--config", str(bad)]) == 2


def test_check_judges_with_the_config_thresholds(captures, tmp_path):
    """The verdict follows the config, not built-in defaults: an AM threshold
    no station reaches turns the same good capture into no fix."""
    cfg = json.loads(CONFIG.read_text())
    cfg["quality"]["flag_am_threshold"] = 0.99
    strict = tmp_path / "strict.json"
    strict.write_text(json.dumps(cfg))
    assert replay_main([str(captures["vor"]), "--check", "--config", str(strict)]) == 1


# --------------------------------------------------------------------------- #
# prune_captures.sh
# --------------------------------------------------------------------------- #

@pytest.fixture()
def tree(captures, tmp_path) -> Path:
    """good/vor (fix), sub/deeper/noise (no fix), orphan.cu8 (no sidecar)."""
    root = tmp_path / "tree"
    (root / "good").mkdir(parents=True)
    (root / "sub" / "deeper").mkdir(parents=True)
    for src, dst in ((captures["vor"], root / "good" / "vor.cu8"),
                     (captures["vor_noise"], root / "sub" / "deeper" / "noise.cu8")):
        shutil.copy(src, dst)
        shutil.copy(src.with_suffix(".json"), dst.with_suffix(".json"))
    shutil.copy(captures["vor"], root / "orphan.cu8")
    return root


def run_prune(*args: str) -> subprocess.CompletedProcess:
    import sys
    return subprocess.run(
        ["bash", str(ROOT / "tools" / "prune_captures.sh"), *args],
        capture_output=True, env={"PYTHON": sys.executable, "PATH": "/usr/bin:/bin"},
        timeout=300)


def test_prune_lists_only_the_captures_without_a_fix_and_their_sidecars(tree):
    r = run_prune(str(tree), "--", "--config", str(CONFIG))
    listed = r.stdout.decode().splitlines()
    noise = tree / "sub" / "deeper" / "noise.cu8"
    assert listed == [str(noise), str(noise.with_suffix(".json"))]
    err = r.stderr.decode()
    assert "orphan.cu8" in err                 # reported, never listed
    assert r.returncode == 2                   # one capture could not be judged


def test_prune_nul_separated_and_all_judged(tree):
    (tree / "orphan.cu8").unlink()
    r = run_prune("-0", str(tree), "--", "--config", str(CONFIG))
    assert r.returncode == 0
    noise = tree / "sub" / "deeper" / "noise.cu8"
    assert r.stdout == f"{noise}\0{noise.with_suffix('.json')}\0".encode()


def test_prune_refuses_a_missing_folder(tmp_path):
    assert run_prune(str(tmp_path / "nope")).returncode == 64
