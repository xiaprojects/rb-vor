---
name: rb-vor-flight-analysis
description: Evaluate an rb-vor flight or bench session from ../roastbeef/test-data/<YYYYMMDD>/ — inventory the flight logs, solution CSVs and IQ captures, judge every published VOR radial / localizer / glide-slope deviation against the GPS track and charted station geometry, replay captures through the real decoders, and write the finding up as a CLAUDE.md F-entry. Use whenever the user says they flew or tested and points at a test-data folder, asks to "investigate/evaluate/verify the recordings", suspects a wrong or inverted direction, wants thresholds lowered and checked against GPS, or asks which captures are useful.
---

# Flight / field analysis

The lesson of F8 governs everything here. **"Working well" is not evidence. A residual
against GPS is.** Every claim about a bearing or a needle needs an independent truth.
Usually that is the GPS track plus the charted station position.

## 1. Inventory (state what is missing)

`../roastbeef/test-data/<date>/` usually holds:

| file | content |
|---|---|
| `flightlog-<stamp>.sqlite` (one per boot; copy `-wal`/`-shm` too, or recent rows are missing) | `bridgefloat(SensorName, SensorValue, timestamp_id)` holds every published `vor*`/`loc*`/`gs*` key plus `sdrradio*`. `mySituation` has GPS/AHRS (`GPSLatitude`, `GPSLongitude`, `GPSAltitudeMSL` in ft, `GPSTrueCourse`, `GPSGroundSpeed`). `timestamp.GPSClock_value` is the time. |
| `rb-vor/vor.csv`, `loc.csv`, `gs.csv` | solution logs, one row per window, `iq_ref` names the capture of a flag |
| `rb-vor/capture_*.cu8` + `.json` | flag captures (ring up to 30 s), sidecar per file |
| `<date>.txt` / journal, `stratux.log*` | daemon journal: tunes, states, `SDR released`, tuner type, gain |

Traps, all seen before:
- **Copies are partial.** Captures and sidecars may not pair by name: pair them by size
  (`samples × 2` bytes for cu8).
- **The Pi clock is fake** without GPS (boots at 2026-04-13, A24). File names and sidecar
  `utc` do not date anything. Align on GPS time, or on the first `vor.csv` row whose
  `iq_ref` names the file.
- A flight log may have no `vor*` keys at all: say so, don't infer.
- Ask the user for context the data cannot give: route, which receivers were switched
  when, which dongle/antenna was fitted (FC0012 vs R820T, see `config/rb-vor.json`
  `sdr.devices`).

## 2. Truth geometry

- VOR: magnetic radial FROM = true bearing station→aircraft − station declination. Use
  the declination from roastbeef `web/RB-01/addons/js/vor.js`, the station list RB-01
  uses. Station coordinates come from there or openAIP. A DB entry marked `unconfirmed`
  may be a withdrawn station (F8 "BOL").
- Localizer and glide slope: see the `rb-vor-gps-truth-method` memory (LIRZ ILS 01
  model, two-frequency carriers, Cat I full scale).
- Compute, per published window: residual = published − GPS. Report **mean and sd for
  the calibration as flown AND for the mirrored model** (`phase_sign` flipped). A sweep
  in radial (passing near the station) separates them decisively (CHI on 12-06: sd 1.3°
  vs 82°).

## 3. Replay through the real decoders

```bash
PY=~/.cache/rbvor-venv/bin/python
$PY tools/vor_replay.py FILE                         # summary; --csv out.csv for per-window
$PY tools/vor_replay.py FILE --survey                # where is the carrier, floor, mirror
$PY tools/vor_replay.py FILE --check                 # exit 0 fix / 1 no fix / 2 cannot judge (A51)
$PY tools/vor_replay.py FILE --auto-swap             # spectral sense, both ways
tools/prune_captures.sh DIR                          # lists no-fix captures; deletes nothing
```

- The verdict of `--check` follows the thresholds of the config in force (`--config`).
  Name the config when reporting.
- For threshold questions ("lowest safe threshold"), run the windows through the real
  `QualityEstimator` / `LocQuality` with candidate values. Tabulate valid-count, RMS, max
  and wrong-side counts against GPS (F9 is the template). Say how many windows support
  the conclusion, and where the evidence runs out.
- Noise fingerprints for "nothing decoded" cases: raw ADC RMS counts and clipping %,
  carrier over the floor per bin, 19 kHz FM pilot (F7), 2×RPM modulation (`ems`).
- Put scripts in the session scratchpad. Charts follow the `dataviz` skill.

## 4. Separate the receiver from the display

rb-vor publishes values. RB-01 draws them. Before "fixing" rb-vor for a needle that looks
wrong, compare the **published** value (bridgefloat) with GPS. On 12-06 the decoder was
right to 0.1–1.4° on five stations, and the "inversion" was the RB-01 VOR plate
(roastbeef #212, `8b97b76f`). That plate had cancelled the mirrored rb-vor before F8. So
two errors can hide each other. Also: `vorto` is named backwards on the plate (1 = FROM).
Findings for roastbeef go to its session or to the user, not into this repo.

## 5. Write it up

- Answer in the reply with a compact table: station, range/altitude, GPS radial,
  published − GPS, sd, mirrored sd.
- If the user agrees, record it as the next `F<n>` in CLAUDE.md (`grep -n '^### F' CLAUDE.md`).
  Include the data path, dongle/gain/calibration/estimator, the method, the numbers, what
  is hypothesis vs measured, what is *not* established, and the open items it closes or
  opens (`docs/open-items.md`). Strike through any earlier statement it refutes, with a
  pointer.
- Do not move a calibration constant or threshold from one short window without saying how
  many windows and stations back it.
