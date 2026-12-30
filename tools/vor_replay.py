#!/usr/bin/env python3
"""Replay an IQ capture through the production DSP chain.

Reference: implementation plan M3. This is the offline half of the daemon: the
same `rbvor.dsp.VorDemod` the live service uses, fed from a file instead of the
SDR. A bearing problem seen in the aircraft is reproduced on a desk with this.

Outputs a per-window CSV and a summary. Bearing conversion (sign, offset) is
M4; until then the raw phase difference is reported, which is the radial up to
one constant.

A capture on an ILS localizer channel (odd 100 kHz digit below 112 MHz) is
decoded by `rbvor.loc.LocDemod` instead (CLAUDE.md A33), chosen from the
sidecar's frequency; `--navaid` overrides the choice.

`--check` turns the replay into a yes/no answer for scripts: does this capture
hold a fix? It decodes with the configuration's DSP settings and judges every
window with the daemon's own quality flags (issue #10). Exit 0 = a fix, 1 = no
fix, 2 = could not judge. `tools/prune_captures.sh` runs it over a folder.

Examples
--------
    ./vor_replay.py capture.cu8 --check && echo keep             # exit code only
    ./vor_replay.py captures/capture_20260724T101530Z_109400.cu8
    ./vor_replay.py synth_loc.cu8 --csv /tmp/loc.csv          # a localizer
    ./vor_replay.py synth_cvor_137deg.cu8 --csv /tmp/obs.csv --integration 3
"""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rbvor.dsp import DspParams, VorDemod  # noqa: E402
from rbvor.record import iq_blocks, read_sidecar  # noqa: E402

FIELDS = ["t", "delta_phi_deg", "phi_a_deg", "phi_b_deg", "amp_a", "amp_b",
          "sub_level", "carrier", "noise_est", "snr_db", "carrier_offset_hz", "overrun"]


def band_survey(file, meta, block=1 << 17, nfft=1 << 14, search_khz=None):
    """Power spectrum of the whole recorded band, and where the carrier really is.

    The decoder assumes the VOR sits at `-tuner_offset_hz` in baseband (i.e. the
    carrier the tuner was steered to). If the real signal is shifted -- ppm
    error, a wrong offset in the sidecar, or simply a different station in the
    passband -- the decoder looks in the wrong place and recovers nothing. This
    finds the actual peak and reports the discrepancy.

    Returns a dict of findings; prints nothing.
    """
    fs = meta.sample_rate_hz
    # Welch-style average of |FFT|^2 over the whole file, no extra deps.
    acc = np.zeros(nfft, dtype=np.float64)
    win = np.hanning(nfft).astype(np.float32)
    n_seg = 0
    for blk in iq_blocks(file, block_samples=block, meta=meta):
        # chop the block into nfft segments
        m = (blk.size // nfft) * nfft
        if m == 0:
            continue
        segs = blk[:m].reshape(-1, nfft)
        for s in segs:
            acc += np.abs(np.fft.fft(s * win)) ** 2
            n_seg += 1
    if n_seg == 0:
        return {"ok": False}
    psd = np.fft.fftshift(acc / n_seg)
    freqs = np.fft.fftshift(np.fft.fftfreq(nfft, 1.0 / fs))   # baseband Hz
    psd_db = 10 * np.log10(psd / psd.max() + 1e-20)

    # Where the decoder EXPECTS the carrier in baseband (A22): the tuner was
    # parked at nav + tuner_offset_hz, so the navaid appears at
    # nav - LO = -tuner_offset_hz. With the default -256 kHz offset that is
    # +256 kHz, above centre. `dsp.py` mixes by +tuner_offset_hz to bring it
    # to zero; `vor_gen.py` places it at the same spot.
    expected_hz = -meta.tuner_offset_hz

    # search for the real peak. by default within +/- 100 kHz of expected, so a
    # strong adjacent FM broadcast image does not win.
    span = (search_khz or 100) * 1000
    mask = np.abs(freqs - expected_hz) <= span
    if not mask.any():
        mask = np.ones_like(freqs, dtype=bool)
    idx_local = np.argmax(np.where(mask, psd, -np.inf))
    peak_hz = float(freqs[idx_local])
    peak_db = float(psd_db[idx_local])

    # noise floor = median of the whole band; carrier-to-floor in dB
    floor_db = float(np.median(psd_db))
    peak_snr = peak_db - floor_db

    shift_hz = peak_hz - expected_hz
    # Translate the shift into the `sdr.ppm` value that would correct it. A
    # crystal running p ppm FAST parks the LO p ppm high, so the carrier lands
    # p ppm LOW in baseband: shift = -centre_rf * p * 1e-6, hence the sign.
    centre_rf = meta.nav_freq_hz + meta.tuner_offset_hz
    ppm = (-shift_hz / centre_rf) * 1e6 if centre_rf else float("nan")

    # Mirror check: is there strong energy at the MIRROR of the expected
    # position (i.e. at -expected_hz)? A standard RTL-SDR does not mirror the
    # band (A22); this fires for a genuinely inverted device, an I/Q-swapped
    # capture path, or a synthetic file generated before A22.
    mirror_hz = -expected_hz
    # compare a small band around each (avoid the DC spike at centre)
    def band_peak_db(centre):
        b = np.abs(freqs - centre) <= 3000
        return float(psd_db[b].max()) if b.any() else -200.0
    exp_db = band_peak_db(expected_hz)
    mir_db = band_peak_db(mirror_hz)
    mirrored = mir_db > exp_db + 3.0        # mirror clearly stronger

    # If mirrored, the real signal is at mirror_hz; measure its precise offset
    # from the ideal mirror position so we can report a real ppm (not the
    # peak-finder's artifact on the wrong side).
    mirror_shift_hz = 0.0
    mirror_ppm = float("nan")
    if mirrored:
        b = np.abs(freqs - mirror_hz) <= 5000
        if b.any():
            real_peak = float(freqs[b][np.argmax(psd[b])])
            mirror_shift_hz = real_peak - mirror_hz
            if centre_rf:
                # on the mirrored side the baseband axis is inverted too
                mirror_ppm = (mirror_shift_hz / centre_rf) * 1e6

    return {
        "ok": True, "freqs": freqs, "psd_db": psd_db,
        "expected_hz": expected_hz, "peak_hz": peak_hz, "peak_db": peak_db,
        "floor_db": floor_db, "peak_snr": peak_snr, "shift_hz": shift_hz,
        "ppm": ppm, "n_seg": n_seg, "nfft": nfft, "fs": fs,
        "mirror_hz": mirror_hz, "exp_db": exp_db, "mir_db": mir_db,
        "mirrored": mirrored, "mirror_shift_hz": mirror_shift_hz,
        "mirror_ppm": mirror_ppm,
    }


def print_survey(s, meta):
    if not s.get("ok"):
        print("  band survey: capture too short for the FFT size")
        return
    fs = s["fs"]
    print("  band survey (whole recorded passband)")
    print(f"    resolution     {fs / s['nfft']:.0f} Hz/bin over "
          f"{fs / 1e3:g} kHz, {s['n_seg']} segments")
    print(f"    carrier found  {s['peak_hz'] / 1e3:+.1f} kHz from centre, "
          f"{s['peak_snr']:.1f} dB above floor")
    print(f"    decoder expects{s['expected_hz'] / 1e3:+.1f} kHz "
          f"(= -tuner_offset, A22)")
    if s.get("mirrored"):
        print(f"    MIRROR DETECTED: energy at {s['mirror_hz']/1e3:+.1f} kHz is "
              f"{s['mir_db']-s['exp_db']:.1f} dB stronger than at the")
        print("                   expected position. The spectrum is FLIPPED --")
        print("                   the real signal is on the wrong side of centre.")
        if meta.synthetic is not None and "carrier_at" not in meta.synthetic:
            print("                   This is a synthetic file generated before "
                  "amendment A22,")
            print("                   which placed the carrier on the wrong side. "
                  "Decode it with")
            print("                   --swap-iq, or regenerate it.")
        else:
            print("                   A standard RTL-SDR does not do this (A22). "
                  "Check for an I/Q")
            print("                   swap in the capture path; if the dongle "
                  "really is inverted,")
            print("                   decode with --swap-iq or set "
                  '"swap_iq": true in config.')
    if s.get("mirrored"):
        # When the band is mirrored, the peak-finder locks onto the real signal's
        # image and any "shift"/"ppm" it reports is an artifact of that, not a
        # tuning error. Measure the true offset on the MIRROR side (where the
        # real signal is) and only warn if THAT is genuinely displaced.
        mir_shift = s.get("mirror_shift_hz", 0.0)
        if abs(mir_shift) < fs / s["nfft"] * 2:
            print("    shift          none once un-mirrored -- the carrier is on "
                  "frequency")
            print("                   (ignore any ppm hint: the apparent shift is "
                  "the mirror)")
        else:
            mir_ppm = s.get("mirror_ppm", float("nan"))
            print(f"    shift          {mir_shift:+.0f} Hz ({mir_ppm:+.1f} ppm) "
                  "on the mirror side")
            print("                   real residual offset after un-mirroring; "
                  "ppm may be worth setting")
    else:
        shift = s["shift_hz"]
        if abs(shift) < 2 * fs / s["nfft"]:          # within the peak-finder's resolution
            print(f"    shift          {shift:+.0f} Hz -- on target, "
                  "decoder is looking in the right place")
        else:
            rf_hint = (meta.nav_freq_hz + shift) / 1e6
            print(f"    shift          {shift:+.0f} Hz  ({s['ppm']:+.1f} ppm)  <-- "
                  "SIGNAL IS DISPLACED")
            print(f"                   the real peak is at ~{rf_hint:.4f} MHz RF")
            if abs(s["ppm"]) > 1:
                print(f"                   set sdr.ppm to about {s['ppm']:+.0f}, "
                      "or the station is off-frequency")

    # a compact ASCII spectrum so a displaced or absent carrier is visible in
    # a terminal, no plotting library needed.
    _ascii_spectrum(s)


def _ascii_spectrum(s, width=64, rows=12):
    freqs, psd_db = s["freqs"], s["psd_db"]

    # downsample to `width` columns by taking the max in each bucket (peaks show)
    n = len(psd_db)
    bucket = n // width
    if bucket < 1:
        return
    cols = np.array([psd_db[i * bucket:(i + 1) * bucket].max() for i in range(width)])
    fcols = np.array([freqs[i * bucket + bucket // 2] for i in range(width)])
    lo, hi = float(cols.min()), float(cols.max())
    rng = max(hi - lo, 1.0)
    print("    spectrum (dB, peak-per-column):")
    for r in range(rows):
        level = hi - (r / rows) * rng
        line = "".join("#" if c >= level else " " for c in cols)
        print(f"      {level:6.0f} |{line}")
    # frequency axis: mark centre and edges
    axis = [" "] * width
    for target, ch in ((freqs.min(), "["), (0.0, "|"), (freqs.max(), "]")):
        j = int(np.argmin(np.abs(fcols - target)))
        axis[min(j, width - 1)] = ch
    # mark the expected and found carrier positions
    je = int(np.argmin(np.abs(fcols - s["expected_hz"])))
    jf = int(np.argmin(np.abs(fcols - s["peak_hz"])))
    axis[min(je, width - 1)] = "E"
    axis[min(jf, width - 1)] = "^"
    print(f"             {''.join(axis)}")
    print(f"             {freqs.min() / 1e3:+.0f} kHz{' ' * (width - 16)}"
          f"centre{' ' * (width - 20)}{freqs.max() / 1e3:+.0f} kHz")
    print("             E = decoder expects carrier,  ^ = carrier found,  "
          "| = centre")


def sense_score(obs, skip: int = 2) -> tuple[float, float]:
    """(mean 30 Hz AM depth, mean 30 Hz SNR) over the usable windows.

    AM depth is the discriminator: it is the field that carries the bearing,
    and it is ~0.30 on a healthy station against ~0.00 on noise. `sub_level`
    would not do -- it reads its own noise floor either way (D7).
    """
    kept = [o for o in obs[skip:] if not o.overrun]
    if not kept:
        return 0.0, 0.0
    return (float(np.mean([o.amp_a for o in kept])),
            float(np.mean([o.snr_db for o in kept])))


def pick_sense(normal: tuple[float, float], swapped: tuple[float, float]) -> tuple[bool, str]:
    """Which spectral sense decodes this capture? Returns (swap_needed, verdict).

    A28/O21: the tuner decides this. librtlsdr runs the R820T in low-IF with
    spectrum inversion; the FC0012 is zero-IF, so the two families can deliver
    opposite senses and a convention measured on one is wrong on the other.
    The answer is a measurement, not a judgement -- hence this.
    """
    am_n, am_s = normal[0], swapped[0]
    best, other = max(am_n, am_s), min(am_n, am_s)
    if best < 0.05:
        return False, ("NEITHER sense decodes anything (AM depth ~0 both ways): no "
                       "station on this channel, or nothing reaching the antenna -- "
                       "the sense is not your problem")
    if best < 2.0 * max(other, 1e-6):
        return am_s > am_n, ("inconclusive: both senses read a similar AM depth, "
                             "which should not happen on a real station -- check "
                             "the capture before trusting either")
    if am_s > am_n:
        return True, ('SWAPPED sense decodes: set "swap_iq": true for THIS tuner '
                      "(sdr.tuner_profiles), not globally")
    return False, ('NORMAL sense decodes: leave "swap_iq" false for this tuner')


LOC_FIELDS = ["t", "ddm", "ddm_corrected", "m90", "m150", "sdm", "tone_offset",
              "carrier", "noise_est", "snr_db", "carrier_offset_hz", "overrun"]


def replay_loc(a, meta, gs: bool = False) -> int:
    """Decode a localizer capture (A33), or with `gs` a glide-path capture
    (A39-A44: same modulation, SDM nominal 0.80, full scale 0.175, + = fly up,
    with the coarse carrier search of A41), and print a summary."""
    from rbvor.loc import DDM_FULL_SCALE, LocDemod, LocDspParams, LocQuality
    if gs:
        from rbvor import gs as gsmod
        DDM_FULL_SCALE = gsmod.DDM_FULL_SCALE                        # noqa: N806
        d = gsmod.GsDemod(gsmod.GsDspParams(
            fs=meta.sample_rate_hz, offset_hz=meta.tuner_offset_hz,
            integration_s=a.loc_integration, hop_s=a.loc_hop, acquire_hz=30_000.0))
    else:
        d = LocDemod(LocDspParams(fs=meta.sample_rate_hz, offset_hz=meta.tuner_offset_hz,
                                  integration_s=a.loc_integration, hop_s=a.loc_hop))
    obs = []
    for blk in iq_blocks(a.file, block_samples=a.block, meta=meta):
        obs += d.push(np.conj(blk) if a.swap_iq else blk)
    if len(obs) <= a.skip:
        print(f"{a.file}: only {len(obs)} windows -- capture too short", file=sys.stderr)
        return 1
    kept = [o for o in obs[a.skip:] if not o.overrun]
    if gs:
        from rbvor.gs import GsQualityParams
        q = LocQuality(GsQualityParams())
    else:
        q = LocQuality()
    verdicts = [q.update(o, o.ddm_corrected) for o in kept]
    valid = sum(not v.flagged for v in verdicts)
    if a.csv:
        a.csv.parent.mkdir(parents=True, exist_ok=True)
        with a.csv.open("w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(LOC_FIELDS)
            for o in obs:
                w.writerow([f"{o.t:.3f}", f"{o.ddm:+.5f}", f"{o.ddm_corrected:+.5f}",
                            f"{o.m90:.5f}", f"{o.m150:.5f}", f"{o.sdm:.5f}",
                            f"{o.tone_offset:+.5f}", f"{o.carrier:.6g}",
                            f"{o.noise_est:.6f}", f"{o.snr_db:.2f}",
                            f"{o.carrier_offset_hz:.1f}", int(o.overrun)])
    ddm = np.array([o.ddm_corrected for o in kept])
    print(f"file            {a.file}")
    print(f"source          {'synthetic' if meta.synthetic else 'live'}  "
          f"{meta.station} {meta.site} {meta.notes}".rstrip())
    print(f"fs {meta.sample_rate_hz/1e3:g} kHz  offset {meta.tuner_offset_hz/1e3:+g} kHz  "
          f"nav {meta.nav_freq_hz/1e6:.3f} MHz  "
          f"{'ILS GLIDE SLOPE' if gs else 'ILS LOCALIZER'}")
    print(f"windows         {len(obs)} total, {a.skip} skipped, "
          f"{len(obs) - a.skip - len(kept)} overrun, {len(kept)} used  "
          f"({a.loc_integration:g} s window, {a.loc_hop:g} s hop)")
    print()
    print(f"  DDM             {ddm.mean():+8.4f}   std {ddm.std():.4f}   "
          f"({100 * ddm.mean() / DDM_FULL_SCALE:+.0f} % of full scale; "
          f"+ = 150 Hz = {'below the path, fly up' if gs else 'fly left'})")
    print(f"  raw m150 - m90  {np.mean([o.ddm for o in kept]):+8.4f}   "
          f"(before the compression correction, {'A42' if gs else 'D9'})")
    print(f"  SDM             {np.mean([o.sdm for o in kept]):8.3f}   "
          f"nominal {0.80 if gs else 0.40:.2f}")
    print(f"  tone SNR        {np.mean([o.snr_db for o in kept]):8.1f} dB")
    print(f"  tone offset     {100 * np.mean([o.tone_offset for o in kept]):+8.2f} %  "
          "(Cat I allows +/-2.5 %)")
    afc = kept[-1].carrier_offset_hz
    if abs(afc) >= 50 and meta.nav_freq_hz:
        print(f"  carrier offset  {afc:+8.0f} Hz  ({afc / meta.nav_freq_hz * 1e6:+.1f} ppm)")
    if gs:
        found = (f"found {d.acquired_hz:+.0f} Hz" if d.acquired_hz
                 else "nothing above threshold")
        print(f"  carrier search  {found}  (peak {d.acquire_peak_db:.1f} dB over the "
              "median; A41)")
    print(f"  valid windows   {valid} of {len(kept)} "
          f"({'GsQualityParams' if gs else 'LocQuality'} defaults)")
    syn = meta.synthetic or {}
    if "ddm" in syn:
        print()
        print(f"  expected DDM    {syn['ddm']:+8.4f}   (synthetic sidecar)")
        print(f"  error           {ddm.mean() - syn['ddm']:+8.4f}")
    if a.csv:
        print(f"\n  wrote {a.csv}")
    return 0


CHECK_FIX, CHECK_NO_FIX, CHECK_ERROR = 0, 1, 2


def check_capture(a) -> tuple[int, str]:
    """Does the capture hold a fix? Returns (exit code, one-line verdict).

    A fix is a window that passes every validity flag of the daemon: the same
    DSP chain and the same `QualityEstimator` (VOR) or `LocQuality` (localizer,
    glide slope), with the parameters of the configuration in use. So a capture
    is a fix offline exactly when the receiver would have published a usable
    status from those samples. Window settings come from the config, not from
    `--integration` / `--hop`, for the same reason.

    Anything that prevents judging (no sidecar, bad config, unreadable file)
    is CHECK_ERROR, never CHECK_NO_FIX: a deletion script must not remove a
    file nobody could read.
    """
    import dataclasses

    from rbvor import config as rbconfig
    from rbvor.bearing import radial
    from rbvor.freqrules import gs_channels, is_loc_frequency
    from rbvor.loc import LocQuality
    from rbvor.quality import QualityEstimator

    try:
        cfg = rbconfig.load(a.config)
        meta = read_sidecar(a.file)
        if a.navaid != "auto":
            navaid = a.navaid
        elif int(round(meta.nav_freq_hz / 1000)) in gs_channels():
            navaid = "gs"
        elif is_loc_frequency(meta.nav_freq_hz / 1e6)[0]:
            navaid = "loc"
        else:
            navaid = "vor"
        front = {"fs": meta.sample_rate_hz, "offset_hz": meta.tuner_offset_hz}
        if navaid == "vor":
            from rbvor.dsp import VorDemod as Demod
            dsp = dataclasses.replace(cfg.dsp, **front)
            q = QualityEstimator(cfg.quality)
            cal = cfg.bearing

            def judge(o):
                # q_stab is a circular std: invariant to phase_sign and offset,
                # so an uncalibrated config judges stability the same way.
                dp = float(np.rad2deg(o.delta_phi)) % 360.0
                return q.update(o, radial(o.delta_phi, cal) if cal.calibrated else dp)
        else:
            if navaid == "gs":
                from rbvor.gs import GsDemod as Demod
                settings = cfg.gs
            else:
                from rbvor.loc import LocDemod as Demod
                settings = cfg.loc
            dsp = dataclasses.replace(settings.dsp, **front)
            lq = LocQuality(settings.quality)

            def judge(o):
                return lq.update(o, o.ddm_corrected)

        d = Demod(dsp)
        obs = []
        for blk in iq_blocks(a.file, block_samples=a.block, meta=meta):
            obs += d.push(np.conj(blk) if a.swap_iq else blk)
    except Exception as e:                       # noqa: BLE001 -- any failure = cannot judge
        return CHECK_ERROR, f"ERROR  {a.file}: {type(e).__name__}: {e}"

    judged = [o for o in obs[a.skip:] if not o.overrun]
    valid = sum(not judge(o).flagged for o in judged)
    code = CHECK_FIX if judged and valid >= a.min_valid else CHECK_NO_FIX
    word = "FIX   " if code == CHECK_FIX else "NOFIX "
    return code, (f"{word} {valid:4d}/{len(judged):<4d} valid  {navaid:3s} "
                  f"{meta.nav_freq_hz / 1e6:.3f} MHz  {a.file}")


def circ_mean_deg(x: np.ndarray) -> float:
    return float(np.rad2deg(np.angle(np.mean(np.exp(1j * np.deg2rad(x))))) % 360.0)


def circ_std_deg(x: np.ndarray) -> float:
    r = float(np.abs(np.mean(np.exp(1j * np.deg2rad(x)))))
    return float(np.rad2deg(np.sqrt(-2.0 * np.log(max(r, 1e-12)))))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file", type=Path)
    ap.add_argument("--csv", type=Path, default=None)
    ap.add_argument("--integration", type=float, default=1.0,
                    help="seconds; must be a whole number of 30 Hz cycles")
    ap.add_argument("--hop", type=float, default=1.0)
    ap.add_argument("--skip", type=int, default=2,
                    help="leading windows to discard (filter transient)")
    ap.add_argument("--block", type=int, default=1 << 17)
    ap.add_argument("--survey", action="store_true",
                    help="spectral survey of the whole band; finds a shifted or "
                         "absent carrier before decoding")
    ap.add_argument("--survey-nfft", type=int, default=1 << 14,
                    help="FFT size for --survey (default 16384)")
    ap.add_argument("--survey-span-khz", type=float, default=100,
                    help="+/- kHz around the expected carrier to search for the peak")
    ap.add_argument("--swap-iq", action="store_true",
                    help="conjugate IQ to un-mirror a spectrally-flipped capture: "
                         "a genuinely inverted device, or a synthetic file made "
                         "before amendment A22 (the survey says which)")
    ap.add_argument("--list", action="store_true",
                    help="print every window's radial, not just the mean -- shows "
                         "how the bearing moves within one capture")
    ap.add_argument("--phase-sign", type=int, choices=(1, -1), default=None,
                    help="apply this phase_sign so --list prints true radials, "
                         "not raw delta_phi")
    ap.add_argument("--phase-offset", type=float, default=0.0,
                    help="phase_offset_deg + station_cal_deg to add after phase_sign")
    ap.add_argument("--fm-estimator", choices=("discriminator", "harmonic"),
                    default="discriminator", help="reference-tone estimator (D7)")
    ap.add_argument("--auto-swap", action="store_true",
                    help="decode BOTH spectral senses and report which one works, "
                         "then continue with the winner. This is the test for "
                         "'does my dongle need swap_iq' (A28/O21)")
    ap.add_argument("--navaid", choices=("auto", "vor", "loc", "gs"), default="auto",
                    help="decode as VOR or localizer; auto = from the sidecar "
                         "frequency (A33)")
    ap.add_argument("--loc-integration", type=float, default=1.0,
                    help="localizer window, s (whole 1/30 s)")
    ap.add_argument("--loc-hop", type=float, default=0.5)
    ap.add_argument("--check", action="store_true",
                    help="exit 0 if the capture holds a fix (a window passing every "
                         "validity flag of the daemon), 1 if not, 2 if it cannot be "
                         "judged; prints one line. Uses the config's DSP and quality "
                         "settings (issue #10)")
    ap.add_argument("--wav", type=Path, default=None,
                    help="VOR only: write what the pilot would hear to this WAV file "
                         "(RBP-003), to compare with the published identifier")
    ap.add_argument("--wav-voice", action="store_true",
                    help="--wav: the voice band instead of the identifier alone")
    ap.add_argument("--min-valid", type=int, default=1,
                    help="--check: valid windows needed to call it a fix (default 1)")
    ap.add_argument("--config", type=Path, default=None,
                    help="--check: configuration to judge with (default: the "
                         "daemon's search path)")
    a = ap.parse_args(argv)

    if a.check:
        if a.min_valid < 1:
            ap.error("--min-valid must be at least 1")
        code, line = check_capture(a)
        print(line, file=sys.stderr if code == CHECK_ERROR else sys.stdout)
        return code

    meta = read_sidecar(a.file)
    if (meta.synthetic is not None and "carrier_at" not in meta.synthetic
            and not a.swap_iq):
        print(f"{a.file}: synthetic file generated before amendment A22 -- the "
              "carrier is on the wrong side of centre. Decoding it needs "
              "--swap-iq, or regenerate it with the current tools/vor_gen.py.",
              file=sys.stderr)

    if a.survey:
        s = band_survey(a.file, meta, block=a.block, nfft=a.survey_nfft,
                        search_khz=a.survey_span_khz)
        print(f"file            {a.file}")
        print(f"fs {meta.sample_rate_hz/1e3:g} kHz  "
              f"offset {meta.tuner_offset_hz/1e3:+g} kHz  "
              f"nav {meta.nav_freq_hz/1e6:.3f} MHz")
        print()
        print_survey(s, meta)
        print()

    from rbvor.freqrules import gs_channels, is_loc_frequency
    if a.navaid == "gs" or (a.navaid == "auto"
                            and int(round(meta.nav_freq_hz / 1000)) in gs_channels()):
        return replay_loc(a, meta, gs=True)
    if a.navaid == "loc" or (a.navaid == "auto"
                             and is_loc_frequency(meta.nav_freq_hz / 1e6)[0]):
        return replay_loc(a, meta)

    # The 30 Hz tone integration must span a whole number of cycles, or spectral
    # leakage biases the phase and the demodulator produces nothing. Catch the
    # common mistake (e.g. --integration 0.25 = 7.5 cycles) with a clear message
    # instead of silent empty output.
    cycles = a.integration * 30.0
    if abs(round(cycles) - cycles) > 1e-6:
        nearest = [n / 30.0 for n in (round(cycles) - 1, round(cycles),
                                      round(cycles) + 1) if n > 0]
        print(f"{a.file}: --integration {a.integration:g}s is {cycles:.2f} cycles "
              "of the 30 Hz tone, which must be a whole number.", file=sys.stderr)
        print("  Valid nearby values: "
              + ", ".join(f"{v:.4g}s ({v*30:.0f} cyc)" for v in nearest),
              file=sys.stderr)
        print("  Common choices: 0.1 (3), 0.2 (6), 0.5 (15), 1.0 (30 cycles).",
              file=sys.stderr)
        return 2

    p = DspParams(fs=meta.sample_rate_hz, offset_hz=meta.tuner_offset_hz,
                  integration_s=a.integration, hop_s=a.hop,
                  fm_estimator=a.fm_estimator)
    d = VorDemod(p)
    heard = []
    if a.wav:
        from rbvor.identaudio import AUDIO_RATE_HZ, IDENT, VOICE, AudioFilter, to_pcm
        listen = AudioFilter(VOICE if a.wav_voice else IDENT)
        d.audio_tap = lambda env: heard.append(to_pcm(listen(env), 100))

    if a.auto_swap:
        d_swapped = VorDemod(p)
        obs, obs_swapped = [], []
        for blk in iq_blocks(a.file, block_samples=a.block, meta=meta):
            obs += d.push(blk)
            obs_swapped += d_swapped.push(np.conj(blk))
        normal, swapped = sense_score(obs, a.skip), sense_score(obs_swapped, a.skip)
        use_swapped, verdict = pick_sense(normal, swapped)
        print(f"file            {a.file}")
        print("  spectral sense test (A28)")
        print(f"    normal       AM depth {normal[0]:.3f}   30 Hz SNR {normal[1]:6.1f} dB")
        print(f"    swapped      AM depth {swapped[0]:.3f}   30 Hz SNR {swapped[1]:6.1f} dB")
        print(f"    -> {verdict}")
        print()
        if use_swapped:
            obs = obs_swapped
    else:
        obs = []
        for blk in iq_blocks(a.file, block_samples=a.block, meta=meta):
            obs += d.push(np.conj(blk) if a.swap_iq else blk)

    if a.wav:
        import wave
        with wave.open(str(a.wav), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(AUDIO_RATE_HZ)
            w.writeframes(b"".join(heard))
        print(f"wrote {a.wav}")

    if len(obs) <= a.skip:
        print(f"{a.file}: only {len(obs)} windows -- capture too short", file=sys.stderr)
        return 1
    kept = [o for o in obs[a.skip:] if not o.overrun]
    dropped = len(obs) - a.skip - len(kept)

    if a.csv:
        a.csv.parent.mkdir(parents=True, exist_ok=True)
        with a.csv.open("w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(FIELDS)
            for o in obs:
                w.writerow([f"{o.t:.3f}", f"{np.rad2deg(o.delta_phi) % 360:.4f}",
                            f"{np.rad2deg(o.phi_a):.4f}", f"{np.rad2deg(o.phi_b):.4f}",
                            f"{o.amp_a:.5f}", f"{o.amp_b:.2f}", f"{o.sub_level:.5f}",
                            f"{o.carrier:.6g}", f"{o.noise_est:.6f}",
                            f"{o.snr_db:.2f}", f"{o.carrier_offset_hz:.1f}",
                            int(o.overrun)])

    dphi = np.array([np.rad2deg(o.delta_phi) % 360.0 for o in kept])
    mean = circ_mean_deg(dphi)

    print(f"file            {a.file}")
    print(f"source          {'synthetic' if meta.synthetic else 'live'}  "
          f"{meta.station} {meta.site} {meta.notes}".rstrip())
    print(f"fs {meta.sample_rate_hz/1e3:g} kHz  offset {meta.tuner_offset_hz/1e3:+g} kHz  "
          f"nav {meta.nav_freq_hz/1e6:.3f} MHz")
    print(f"windows         {len(obs)} total, {a.skip} skipped, "
          f"{dropped} overrun, {len(kept)} used  "
          f"({a.integration:g} s integration, {a.hop:g} s hop)")
    print()
    print(f"  delta_phi       {mean:8.3f} deg   circular std {circ_std_deg(dphi):.3f}")
    print(f"  30 Hz AM depth  {np.mean([o.amp_a for o in kept]):8.3f}   nominal 0.30")
    print(f"  subcarrier      {np.mean([o.sub_level for o in kept]):8.3f}   "
          "nominal 0.30 (band measurement, A7)")
    print(f"  deviation       {np.mean([o.amp_b for o in kept]):8.1f} Hz  nominal 480")
    print(f"  30 Hz SNR       {np.mean([o.snr_db for o in kept]):8.1f} dB")
    if a.fm_estimator == "harmonic":
        print(f"  subcarrier      {np.mean([o.sub_offset_hz for o in kept]):+8.1f} Hz from "
              f"9960, coherent level {np.mean([o.sub_coh for o in kept]):.3f} (D7)")
    afc = kept[-1].carrier_offset_hz
    if abs(afc) >= 50 and meta.nav_freq_hz:
        print(f"  carrier offset  {afc:+8.0f} Hz  ({afc / meta.nav_freq_hz * 1e6:+.1f} ppm, "
              "AFC-corrected, A25)")

    if a.list:
        # per-window radial, so a moving receiver (a car orbit, a flight leg)
        # shows the bearing evolving rather than collapsing to one mean.
        def to_radial(dp_deg):
            if a.phase_sign is None:
                return dp_deg                      # raw delta_phi
            return (a.phase_sign * dp_deg + a.phase_offset) % 360.0
        label = "radial" if a.phase_sign is not None else "delta_phi"
        print()
        print(f"  per-window {label} ({a.integration:g}s integration, "
              f"{a.hop:g}s hop):")
        print(f"    {'t (s)':>7}  {label:>8}  {'AM':>5}  {'SNR':>5}  {'lock'}")
        # per-window circular quality: compare each raw window to the running mean
        for o in kept:
            dp = np.rad2deg(o.delta_phi) % 360.0
            rad = to_radial(dp)
            lock = "ok" if o.amp_a > 0.15 and o.snr_db > 15 else "weak"
            print(f"    {o.t:7.1f}  {rad:8.1f}  {o.amp_a:5.3f}  "
                  f"{o.snr_db:5.1f}  {lock}")

    if meta.expected_radial_deg is not None:
        resid = (mean - meta.expected_radial_deg) % 360.0
        print()
        print(f"  expected radial {meta.expected_radial_deg:8.1f} deg")
        print(f"  residual        {resid:8.3f} deg  <-- constant to be measured "
              "as phase_offset_deg in M4")
    else:
        print()
        print("  no expected radial in the sidecar; delta_phi is the radial up to")
        print("  one constant. Bearing conversion is M4.")
    if a.csv:
        print(f"\n  wrote {a.csv}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
