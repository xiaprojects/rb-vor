# RB-VOR calibration

Two constants must be measured before the daemon will publish a bearing.
Amendment A2: they ship as `null` and `radial()` raises rather than guess.

| Constant | Property of | Measured against | When |
|---|---|---|---|
| `bearing.phase_sign` | the implementation | synthetic generator | once, per release |
| `bearing.phase_offset_deg` | the implementation | synthetic generator | once, per release |
| `bearing.station_cal_deg` | the installation | a real station | per aircraft (T8) |

## 1. Implementation constants

```bash
tools/vor_calibrate.py --json /etc/rb-vor/bearing.json
```

The model is `radial = sign * delta_phi + offset`. For the correct sign the
offset solved from two radials 90° apart agrees; for the wrong sign it differs
by 180°. The tool then verifies on a third unrelated radial, checks that DVOR
decodes identically at the same sign (amendment A6), and checks that a
sense-reversed DVOR does not — that last check is what stops the verification
passing vacuously.

Measured on this baseline (after F8, 2026-11-28: the generator's CVOR now
makes the variable phase lag the reference, as a real one does):

```
  sign +1: offsets  358.034 /  178.048  disagreement 179.986
  sign -1: offsets    1.966 /    1.952  disagreement   0.014  <-- chosen
  decision margin 179.972 deg

phase_sign        -1
phase_offset_deg  +1.9589   (dsp.fm_estimator: discriminator)

verify  CVOR   radial 213 ->  213.000  error 0.0001 deg
        DVOR   radial 213 ->  212.993  error 0.0070 deg
        DVOR-R radial 213 ->  146.993  error 66.0070 deg
```

~~Before F8 the same tool chose `+1 / −1.9657`.~~ That was the mirror: the
generator made the variable *lead*, and the real stations of F8 decode with
`−1`.

The offset is close to the 1.35° predicted for the conjugate-product
discriminator's one-sample delay at 4 kHz; the remainder is residual
decimation-phase mismatch between the two paths.

> ~~**This does not close open item O1.**~~ **O1 is closed by F8:** the
> generator and the demodulator *were* consistently wrong together, exactly as
> this note warned. Campagnano CMP, flown against GPS, decodes with `−1 / +1.72`
> — within 0.24° of the corrected synthetic constant.

**Two estimators, two constants (D7).** `dsp.fm_estimator` selects how the
reference tone is recovered, and the calibration must be derived with the
same setting:

| `dsp.fm_estimator` | command | result on this baseline |
|---|---|---|
| `discriminator` (shipped default) | `tools/vor_calibrate.py` | `−1`, `+1.9589` (before F8: ~~`+1`, `−1.9663`~~) |
| `harmonic` | `tools/vor_calibrate.py --fm-estimator harmonic` | `−1`, `+0.6080` (before F8: ~~`+1`, `−0.6077`~~) |

A config that pairs one estimator with the other's constant publishes
bearings 1.35° off. The self-test reports which estimator the config uses.

## 2. Closing O1 with one capture

```bash
tools/vor_capture.py -f <station MHz> -t 60 \
    --site "..." --lat .. --lon .. --expected-radial <from the map> \
    --antenna "..." --filter-chain "FM bandstop"
tools/vor_replay.py captures/<file>.cu8
```

`vor_replay.py` prints the residual against the sidecar's expected radial.

| Residual | Meaning |
|---|---|
| ≈ +1.96° at sign −1 | implementation constants confirmed; set `station_cal_deg = 0` |
| ≈ +1.96° ± small | the difference is `station_cal_deg` for this installation |
| mirrored (radial error that drifts with the radial) | `phase_sign` is inverted — what F8 found with the pre-F8 generator |
| anything else | investigate before flying; do not calibrate it away |

Record the outcome in `docs/first-light.md` and in `CLAUDE.md`.

## 3. Station constant

`station_cal_deg` absorbs installation residuals only, and is set from T8 over
at least 10 minutes on a known station. It is never shipped in the default
config, and a value larger than a few degrees means something is wrong with the
antenna or the site rather than with the software.
