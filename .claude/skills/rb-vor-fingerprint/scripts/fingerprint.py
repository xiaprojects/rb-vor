#!/usr/bin/env python3
"""Fingerprint rb-vor's decode path (the method of CLAUDE.md A33 / A39).

SHA-256 over every field of every observation for:
  - the real capture under four DSP settings (default, pre-A25, 2 s window, harmonic),
  - a synthetic VOR, localizer and glide slope generated in memory.

Run from the repository root, with the project's venv:
    python .claude/skills/rb-vor-fingerprint/scripts/fingerprint.py > before.json
    ...edit...
    python .claude/skills/rb-vor-fingerprint/scripts/fingerprint.py --compare before.json

Hashes are not portable across numpy/scipy builds: compare only on the same machine
and venv. The controller-payload fingerprint (every POST through Controller) is not
covered here; see SKILL.md.
"""
from __future__ import annotations

import os

for _v in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_v, "1")        # A23: same numerics as the daemon

import argparse  # noqa: E402
import dataclasses  # noqa: E402
import hashlib  # noqa: E402
import json  # noqa: E402
import sys  # noqa: E402
from pathlib import Path  # noqa: E402

import numpy as np  # noqa: E402

sys.path.insert(0, os.getcwd())

from rbvor.dsp import DspParams, VorDemod  # noqa: E402
from rbvor.gs import GsDemod, GsDspParams  # noqa: E402
from rbvor.loc import LocDemod, LocDspParams  # noqa: E402
from rbvor.record import iq_blocks, read_sidecar  # noqa: E402

CAPTURE = Path("captures/capture_20260413T195020Z_109400.cu8")
BLOCK = 65536


def _digest(obs) -> tuple[str, int]:
    h = hashlib.sha256()
    for o in obs:
        for f in dataclasses.fields(o):
            v = getattr(o, f.name)
            if isinstance(v, np.ndarray):
                h.update(v.tobytes())
            else:
                h.update(repr(v).encode())
            h.update(b"|")
        h.update(b"\n")
    return h.hexdigest(), len(obs)


def _run(demod, blocks) -> list:
    out = []
    for b in blocks:
        out += demod.push(b)
    return out


def capture_cases() -> dict:
    if not CAPTURE.exists():
        print(f"warning: {CAPTURE} missing (gitignored; not in a worktree) -- "
              "capture cases skipped", file=sys.stderr)
        return {}
    meta = read_sidecar(CAPTURE)
    front = {"fs": meta.sample_rate_hz, "offset_hz": meta.tuner_offset_hz}
    settings = {
        "capture/default": DspParams(**front),
        "capture/pre-A25": DspParams(**front, channel_lp_hz=12_000.0,
                                     channel_taps=255, sub_taps=127),
        "capture/2s": DspParams(**front, integration_s=2.0, hop_s=1.0),
        "capture/harmonic": DspParams(**front, fm_estimator="harmonic"),
    }
    res = {}
    for name, p in settings.items():
        res[name] = _digest(_run(VorDemod(p), iq_blocks(CAPTURE, BLOCK, meta)))
    return res


def synthetic_cases() -> dict:
    sys.path.insert(0, str(Path("tools").resolve()))
    from tools.gs_gen import GsParams
    from tools.loc_gen import LocParams
    from tools.loc_gen import generate_blocks as loc_blocks
    from tools.vor_gen import VorParams
    from tools.vor_gen import generate_blocks as vor_blocks

    res = {}
    vp = VorParams(radial_deg=137.0, seconds=10.0, snr_db=20.0, seed=0, block=BLOCK)
    res["synthetic/vor"] = _digest(_run(VorDemod(DspParams()), vor_blocks(vp)))
    lp = LocParams(ddm=0.0775, seconds=10.0, snr_db=20.0, seed=0, block=BLOCK)
    res["synthetic/loc"] = _digest(_run(LocDemod(LocDspParams()), loc_blocks(lp)))
    gp = GsParams(ddm=0.0875, seconds=10.0, snr_db=20.0, seed=0, block=BLOCK,
                  drift_hz=16_750.0)
    res["synthetic/gs"] = _digest(
        _run(GsDemod(GsDspParams(acquire_hz=30_000.0)), loc_blocks(gp)))
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--compare", type=Path, help="earlier output to compare against")
    a = ap.parse_args(argv)
    if not Path("rbvor").is_dir():
        print("run from the rb-vor repository root", file=sys.stderr)
        return 2
    res = {**capture_cases(), **synthetic_cases()}
    out = {k: {"sha256": h, "windows": n} for k, (h, n) in res.items()}
    if not a.compare:
        json.dump(out, sys.stdout, indent=2)
        print()
        return 0
    old = json.loads(a.compare.read_text())
    bad = 0
    for k in sorted(set(old) | set(out)):
        o, n = old.get(k), out.get(k)
        same = o == n
        bad += not same
        print(f"{'same   ' if same else 'DIFFERS'} {k}"
              + ("" if same else f"  before={o}  now={n}"))
    print("IDENTICAL" if not bad else f"{bad} case(s) differ")
    return 0 if not bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
