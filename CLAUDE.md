# RB-VOR — working log

Normative documents: `docs/rb-vor-architecture.md` (doc A),
`docs/rb-vor-implementation-plan.md` (plan A). For the wire format,
`docs/RB-VOR-IF-v2.1.md` supersedes doc A §10 (A20, A21). This file records decisions,
amendments and **corrected hypotheses**. Superseded statements are struck
through, never deleted — the correction history is part of the deliverable.
`docs/development-process.md` is how every change goes to GitHub: issue
first, then one commit per step, field check against an independent truth,
deploy from a tag.
Project skills in `.claude/skills/`: `rb-vor-change` (that process, operationally),
`rb-vor-flight-analysis` (field data against GPS), `rb-vor-fingerprint` (prove the
decode path did not move).

---

## Decisions

### D1 — Python, not C/C++ (2026-07-24)
Front-end load is ~35 Mflop/s against a Pi 5 core in the ~10 Gflop/s class:
roughly 5–10 % of one core in numpy with 32 k blocks, dominated by interpreter
overhead rather than arithmetic. The project's unknowns (CVOR/DVOR sign, filter
group delay, quality thresholds) are all discovered by experiment, and C makes
that loop 5–10× slower for no measurable gain at 1 Hz output.
There is no library called `libSDR`; the real candidates are `librtlsdr`
(device only), **SoapySDR** (multi-vendor HAL) and **liquid-dsp** (C DSP).
Native port is a *gated* decision, not a design choice — see plan A, M8.
`dsp.py` is therefore written as block functions over `np.ndarray`, no Python
objects in the inner loop, all state in a plain dataclass, so the port stays
mechanical and the Python version remains the test oracle.

---

## Amendments to doc A

### A1 — tuner offset −250 kHz → **−256 kHz** (2026-07-24)
−fs/4 at 1.024 Msps. The digital down-mix degenerates to the ±1/±j sequence:
no multiplies, no trig. Free in either language. Applied to `config/rb-vor.json`.

### A2 — `phase_sign` and `phase_offset_deg` ship as `null` (2026-07-24)
Not `0`. The daemon must refuse to publish a bearing before calibration is
recorded. Mitigates F1 (wrong bearing published as valid) and F4 (sign
inversion). Applied to `config/rb-vor.json`.

### A3 — native-port trigger table gates M8 (2026-07-24)
CPU >25 % of one core sustained, any overrun in 8 h, >0.1 % dropped windows, or
measurable contention with RB-01 render / `dump1090`. Measured, not assumed.

### A4 — record format `cs8` → **`cu8`** (2026-07-24)
~~Doc A §11 specifies `record.format: "cs8"`.~~ Wrong for RTL-SDR: librtlsdr
delivers **unsigned** 8-bit offset-binary samples centred on 127.5 (`cu8`), not
signed `cs8`. Mislabelling cu8 as cs8 injects a 127-count DC offset that lands
exactly on the carrier after down-mix and silently corrupts the AM envelope, and
therefore every bearing. Format is now recorded per file in the sidecar and
never assumed; `read_sidecar()` raises rather than guess. Regression test:
`tests/test_record.py::test_cu8_is_centred_not_offset`.
SoapySDR can be asked for `CS8` directly and the capture tool does so — hence
both formats are supported, and the sidecar is what distinguishes them.

### A5 — rule ordering in `freqrules.classify()` (2026-07-24)
First implementation band-checked the **raw** value before snapping to the grid,
which classified 107.999 as out-of-band and 117.975 as out-of-band rather than
off-grid. Corrected order is now normative:
1. coarse band reject (±one grid step), so 0 MHz / 1090 MHz report as
   out-of-band rather than as a grid problem;
2. snap to the 50 kHz grid;
3. band-check the **snapped** channel.
Consequence, deliberate and tested: a value within the snap tolerance of a
band-edge channel *is* that channel (107.999 → 108.000, VOR); 118.000 snaps to
itself and is out of band; 117.975 is off-grid.
Found by `tests/test_freqrules.py`, not by review — which is the point of
deriving the expected classification independently in the test.

### A6 — DVOR does NOT need a flipped `phase_sign` (2026-07-24, M2)
~~Plan A, M4/T4: "DVOR identical with `phase_sign` flipped".~~ Wrong. Making the
receiver output indistinguishable is the entire *purpose* of the DVOR
arrangement: the reference/variable roles swap **and** the rotation sense
reverses, and the two inversions cancel. A real receiver cannot tell CVOR from
DVOR, and neither should ours.

**T4 is corrected to:** CVOR and DVOR must decode to the *same* bearing with the
*same* `phase_sign`; and a deliberately sense-reversed DVOR must decode to the
negation. `tools/vor_gen.py --type dvor-reversed` exists solely to give that
equivalence test teeth — without a case that must fail, the test would pass even
if the generator ignored `--type` entirely.

`phase_sign` remains a calibration constant (O1), but for a real and different
reason: our own choice of which path is A and which is B, and the sign
convention of the FM demodulator, are implementation freedoms that must be
pinned by measurement. Not because of CVOR/DVOR.

### A7 — subcarrier level is a BAND measurement, never a bin (2026-07-24, M2)
Found by a failing test, not by review. The FM modulation index is
`beta = deviation / tone = 480 / 30 = 16`. The residual component at the
subcarrier frequency itself is `J0(16) = -0.175`, i.e. **about 3 % of the
subcarrier power**; the rest is in the sidebands out to roughly ±510 Hz.

A narrowband detector sitting on 9960 Hz therefore reads near-zero on a
perfectly healthy station. Measured on a 0.30-depth synthetic signal: band
figure 0.247, bin figure 0.043.

Consequence for M4: `quality.q_sub` **must** integrate the 9960 ± 900 Hz band.
Doc A §9 says "subcarrier depth vs 30 % nominal" without specifying how it is
measured — that ambiguity is now closed. Pinned by
`tests/test_vor_gen.py::test_subcarrier_bin_at_9960_is_almost_empty`.

### A8 — `q_am` and `q_snr` are correlated, not independent (2026-07-24, M2)
An envelope detector's DC output rises with noise (Rician bias): `mean|z+n|` is
greater than `|z|`. Since modulation depth is measured *against* that DC
estimate, the apparent 30 Hz depth falls as SNR falls even though the
transmitted depth is constant. Measured: 0.30 nominal reads 0.245 at 25 dB SNR
in a 12 kHz channel.

This is correct receiver behaviour and is fine for a quality metric — it
degrades in the right direction. But doc A §9 presents `q_am`, `q_sub`, `q_snr`
and `q_stab` as four independent terms with fixed weights, and three of them
move together. M4 must therefore (a) not treat the 0.30 nominal as achievable at
low SNR, and (b) re-derive the weights empirically from the
`tools/vor_sweep.py` SNR curve rather than keeping the assumed 0.25/0.25/0.30/
0.20 split. The assumed weights stay in the default config as a starting point
and are flagged in `docs/open-items.md` as O10.

### A9 — path B chain ordering: demodulate at 4 kHz, not 1 kHz (2026-07-24, M3)
Doc A §7.2 for path B reads
`BPF 9960±600 → mix → LPF 600 → /32 → 1 kHz → d/dt unwrap(angle) → LPF 100`,
i.e. it decimates to 1 kHz **before** FM demodulation. With β = 16 the
subcarrier occupies ≈ ±600 Hz against a Nyquist limit of 500 Hz, so orders
n = 17…20 fold back.

**Retraction.** The first draft of this amendment stated the ordering "cannot
work". ~~That claim was wrong and is withdrawn.~~ Measured: at nominal
parameters it works. The folded orders carry ~2 % of the power, the
discriminator tolerates the truncation, and the resulting error is a *constant*
offset that calibration removes — the residual spread across radials was
identical for both orderings (0.159°).

**The real objection is margin.** ICAO Annex 10 allows a deviation ratio of
16 ± 1, i.e. 450–510 Hz. Measured THD of the recovered reference tone:

| deviation | ratio | A9 ordering | doc A ordering |
|---|---|---|---|
| 450 Hz | 15.0 | 0.26 % | 0.37 % |
| 480 Hz | 16.0 | 0.29 % | 0.39 % |
| **510 Hz** | **17.0** | **0.32 %** | **85.7 %** |
| 525 Hz | 17.5 | 0.34 % | 242 % |

Doc A's ordering collapses at ratio 17.0 — the upper limit of the *legal*
tolerance, not an abuse case. A station transmitting lawfully would produce
nonsense. Phase stability under noise is also ~6× worse (std 0.779° vs 0.132°
at 10 dB SNR over six seeds).

Corrected chain: demodulate at 4 kHz, decimate to 1 kHz afterwards. Two changes
follow from the same review:
- the pre-mix band-pass is dropped — after mixing by −9960 Hz the image lands at
  −19920 Hz and the post-mix low-pass removes it, so the band-pass was redundant,
  and every redundant filter is another uncalibrated group delay;
- **both paths now share the same two filter stages at the same rates** (LPF 700
  @ 32 kHz then /8; TONE LPF 100 @ 4 kHz then /4). Doc A only required the final
  100 Hz filter to match, leaving the earlier stages contributing an uncancelled
  differential delay.

`DspParams.__post_init__` now refuses any configuration with
`sub_lp_hz >= TONE_RATE_HZ/2` — the guard that would have caught this before it
shipped. Evidence lives in `tests/test_dsp.py::test_docA_ordering_fails_inside_icao_tolerance`.

### A10 — measured residual, ready for M4 (2026-07-24, M3)
The corrected chain yields a residual of **+1.96°**, constant across radials
0–359 (spread < 0.04° noiseless, < 0.2° at 25 dB SNR). This is the value M4 will
formalise as `bearing.phase_offset_deg`. It is close to the 1.35° predicted for
the one-sample conjugate-product discriminator delay at 4 kHz; the remainder is
residual decimation-phase mismatch between the paths. ~~`phase_sign` is **+1** for
this implementation~~ — but O1 stays open until a real station confirms it, since
the synthetic generator and the demodulator share my sign conventions and could
be consistently wrong together. **They were.** The config that decoded a real
station carries `phase_sign −1, phase_offset_deg +2.12` — see F1 in the field
section below. The synthetic +1 / −1.9657 pair remains what `vor_calibrate.py`
produces and is now known to be the *mirrored* row of the `docs/calibration.md`
table.

### A11 — quality metric re-derived from measurement, closing O10 (2026-07-24, M4)
Doc A §9 specified four terms with weights 0.25/0.25/0.30/0.20 and an SNR
mapping of 0–20 dB. The first sweep exposed three defects.

**1. The SNR mapping was against the wrong quantity.** Doc A's 0–20 dB is a
*channel* SNR. What the DSP reports is the post-integration 30 Hz tone against
the off-tone bins, which carries ~28 dB of processing gain from the 1 s window
and spans **17–68 dB** in practice. `q_snr` therefore read 1.000 at every SNR
from +40 down to −6 dB — a constant 0.30 added to every score, inflating
`vorsignal` precisely where it needed to fall. Remapped to 26–46 dB.

**2. The flag thresholds let F1 through.** With a single 0.15 threshold on
`q_am`/`q_sub`, a signal at −3 dB channel SNR — **17.6° RMS bearing error** —
was published unflagged, because `q_am` was 0.199. Thresholds are now per term
and set from the measured error curve: `q_sub` 0.15 (presence check only, its
range is compressed to 0.62–0.96), `q_am` 0.35, and a new flag on `q_stab` 0.40.
Acquisition with fewer than two bearings is also flagged.

**3. Weights.** With the SNR term fixed, all four terms correlate with error at
ρ ≈ −0.98, confirming A8's point that they are not independent. `q_stab` has the
widest usable range and collapses exactly where the error explodes, so it takes
the largest weight. Final: **am 0.25, sub 0.10, snr 0.25, stab 0.40.**

Resulting behaviour (12 radials × 8 SNRs, `docs/sweep.md`):

| channel SNR | RMS err | vorsignal | flagged |
|---|---|---|---|
| 30 dB | 0.041° | 99 | 0 % |
| 10 dB | 0.474° | 85 | 0 % |
| 3 dB | 2.33° | 55 | 0 % |
| 0 dB | 6.54° | 6 | 83 % |
| −3 dB | 17.4° | 0 | 100 % |

The flag now asserts as the error crosses the 5° T11 limit, which is what
`vorsignal` exists to do. **O10 is closed.**

### A12 — `wrap360` could return 360.0 (2026-07-24, M4)
`x % 360.0` on a tiny negative float returns exactly 360.0, because
360.0 − 1e-15 is not representable. `circular_mean([359, 1])` produces exactly
such a value, so the correct answer 0° was published as 360° — outside the 0–359
range declared by RB-VOR-IF v1.0. Also `round()` uses banker's rounding, so
`round(180.5)` is 180. Both fixed; `to_int_bearing()` now uses `floor(x + 0.5)`,
matching the convention already adopted in `freqrules.channel_khz`.

### A13 — DEGRADED reconciled with the A11 flag (2026-07-24, M6)
Doc A §7.1 defines DEGRADED as "quality below threshold but > 0", publishing the
last good bearing with a "true low vorsignal". A11 then made the NAV flag force
`vorsignal` to 0. Read together, DEGRADED and NO_SIGNAL became identical on the
wire, leaving DEGRADED meaningless as a published distinction.

Normative reconciliation:

| state | entered when | publishes |
|---|---|---|
| TRACKING | not flagged, value ≥ 40 | current bearing, real value |
| DEGRADED | not flagged, value < 40 | current bearing, real value |
| NO_SIGNAL | flagged | last good bearing, value 0 |

`hold_s` now governs how long NO_SIGNAL repeats the last bearing before the
tracker and quality history are flushed and the machine returns to ACQUIRING —
stale dispersion from a departed signal must not make the next acquisition look
healthy.

Observed: the DEGRADED band is narrow (roughly vorsignal 27–39), because
`q_stab` carries both the largest weight and its own flag threshold at the same
value. Left alone deliberately — widening it would mean publishing more marginal
bearings, and the weights came from measurement, not taste.

### A14 — "warming up" is not "no signal" (2026-07-24, M6)
The quality estimator flags when it has fewer than two bearings, because it
cannot judge stability. The controller initially treated that flag like any
other and entered NO_SIGNAL — so a perfectly healthy acquisition was reported as
a signal failure, and `hold_s` began running against a good station.
`QualityResult` now carries `warming` separately from `flagged`; the controller
stays in ACQUIRING for it. Both still publish `vorsignal` 0, so consumers are
unaffected — this is about not lying in the state and the reason string.

### A15 — `q_stab` was judging the smoothed bearing (2026-07-24, M6)
Found because a test that should have produced DEGRADED produced TRACKING.
The controller passed `tracker.update(...)` — the **smoothed** bearing — to the
quality estimator, so `q_stab` measured the dispersion of an already-smoothed
series. With `smooth_n = 3` a ±6° alternation arrives as ±2° and scores as
stable: smoothing hides precisely the jitter `q_stab` exists to detect, and the
term with the largest weight in the whole metric was being fed a laundered
input.

Corrected: the **raw** bearing is what gets judged, the **smoothed** bearing is
what gets published. This matters most in the case the metric is for — a marginal
signal that wanders — which is exactly where it was weakest.

### A16 — a repeated frequency restarted the retune, blocking acquisition forever (2026-07-24, M7)
**Found by the first end-to-end run against a live socket. No unit test caught
it, and none would have.**

`set_channel()` treated a repeat of the *same* frequency as a no-op only when
already in a decoding state:

```python
if ch == self.channel_khz and self.state in DECODING_STATES:   # wrong
```

So a repeat arriving during TUNING or ACQUIRING fell through to the debounce
path and started the retune over — flushing the demodulator, the tracker and the
quality history.

Bridges re-assert their whole state periodically. That is the normal design, and
the mock bridge does it at 2 Hz. Against such a bridge the daemon would reset
itself faster than it could settle and **would never acquire at all**. In the
live run this showed up as `tune 109.400 MHz` twice and nothing but
`{"vordir": 0, "vorsignal": 0}` on the wire.

Corrected to `if ch == self.channel_khz: return`. `channel_khz` is cleared
whenever the machine drops to IDLE or INVALID_FREQ, so the comparison is
sufficient on its own and a genuinely new channel still retunes.

Unit tests missed this because they set the channel once, the way a person
would. The bridge does not behave like a person. Three regression tests added:
repeat-during-tuning, a genuine change while acquiring, and repeat after IDLE.

### A19 — self-test hard-failed when no config was present (2026-07-24, bench)
Found by walking the bench procedure on a clean checkout. `python3 -m rbvor
--self-test` from a bare source tree -- exactly stage 1, run before install
places the config in /etc -- reported a red **FAIL** on "configuration loads and
validates" and told the builder "do not proceed to the bench".

That is backwards. The self-test's entire purpose is to prove the *software*
works independently of config; every stage below the config check already falls
back to built-in defaults when `cfg is None`. A missing config on a fresh
checkout is the normal case, not a defect. It is now a WARN, and the run passes.

A genuinely *malformed* config (schema rejection) is still a FAIL -- that is a
real problem a builder must fix. The distinction is the error message; matching
only "not found" missed the "no configuration found" phrasing from the
search-both-paths branch, which is why the first fix did not take. Regression:
`tests/test_main.py::test_self_test_passes_without_any_config_present`, which
runs the self-test in an isolated directory with no config on disk.

### A18 — replay and bench mode must not start the bridge client (2026-07-24, M5/bench)
Found in the release smoke test. `python3 -m rbvor --replay ... --dry-run`
started the WebSocket client anyway and flooded the log with
`bridge connection lost` / `Connect call failed` against a bridge that has no
reason to exist when the channel comes from a file. The client is now started
only when the channel actually comes from the bridge — i.e. neither `--freq`
nor `--replay` is given. Regression: `tests/test_main.py`.

### A17 — replay must yield to the event loop (2026-07-24, M7)
Same live run: `__main__` pushed replay blocks in a tight loop inside a
coroutine, so the tick task never ran, the state machine's timers never fired,
and replay sat in TUNING indefinitely. Fixed with `await asyncio.sleep(0)` per
block. Note that replay compresses time — the publish cadence follows wall clock,
not signal time — so a 10 s capture replayed in 0.5 s yields ~1 periodic POST,
not 10. That is correct, not a defect.

### A20 — RB-VOR-IF v2.0: `vordir` / `vorsignal` are no longer on the wire (recorded 2026-09-11)
Undated work, reconstructed from `CHANGELOG.md`, `docs/RB-VOR-IF-v2.0.md`,
`publisher.py` and `tests/test_bridge_io.py`. Breaking change to the published
interface, and the reason the "frozen at v1.0" statements in `README.md` and
the 0.9.0 changelog entry are stale:

| v1.0 | v2.0 | why |
|---|---|---|
| `vordir` | `vorradial` | same semantics (radial FROM), clearer name |
| `vorsignal` 0–100 | `vorsnr` (dB) + `voram` (depth ×100) | measurements, not a synthetic score; the consumer sets its own threshold |
| `publish.mode` periodic / on_change | always transmit-on-change + `keepalive_s` | one policy, no configuration branch |

Consequences that the code carries but nothing had written down:
- `vorsignal` survives **internally** as the validity gate and as the
  TRACKING / DEGRADED split of A13. On the wire both states are `vorstatus 4`
  (A21), so the A13 distinction is now visible only in the solution log.
- **Q1 and Q3 of the open-questions table are closed by this change**, not by
  an answer: Q1 (`vorsignal` 0–100 vs 0/1) is moot, Q3 (periodic vs on-change)
  is decided. Q2 (FROM vs TO) is still open and still `bearing_ref: "from"`.
- `publish.mode`, `period_s`, `deadband_deg` and `signal_scale` are **dead**:
  no code reads them (`publisher.py` reads only `bearing_ref` and
  `keepalive_s`; `controller.py` reads `hold_s`). ~~Yet the schema still lists
  all four as `required` and `config.py` still validates the `on_change` /
  `keepalive_s` relationship … the schema wins today.~~ **Cleaned up
  2026-09-11:** the four keys are optional and marked deprecated in the schema,
  gone from the shipped config, accepted with a warning naming them
  (`config.DEPRECATED_PUBLISH_KEYS`), the `on_change` rule is removed, and
  `keepalive_s` may be 0 as the spec says (the staleness timeout is the
  consumer's, spec §4 item 2).

### A21 — RB-VOR-IF v2.1: `vorstatus`, `vorsub`, SDR released when idle (recorded 2026-09-11)
Additive. `vorstatus` (0 idle/off/invalid, 1 no-signal, 2 tuning, 3 acquiring,
4 tracking/degraded) and `vorsub` (9960 Hz level ×100) are **not** gated by
bearing validity — while ACQUIRING or NO_SIGNAL, `vorsub` is the one number
that says whether the antenna hears anything. `rbvor.__init__.IF_VERSION` is
`"RB-VOR-IF v2.1"`; `tools/mock_bridge.py` validates the five-key payload.

Same change: entering IDLE or INVALID_FREQ now closes the SDR
(`Controller._enter` → `_release_sdr`) so the dongle is free and cool when no
VOR is selected; `SdrReader.set_frequency()` reopens it. Tested in
`tests/test_statemachine.py::test_no_frequency_releases_the_sdr` and
`::test_invalid_frequency_releases_the_sdr`.

### A22 — the "spectral mirror" is our sign convention, not the dongle's (2026-09-11)
Every real capture in the tree that contains a signal (85 of 89 in
`new_Antenna_test.txt`, taken with `tuner_offset_hz = −256 kHz`; the four
exceptions have SNR ≤ 4 dB, i.e. nothing on either side) reports
`MIRROR DETECTED`: 18–43 dB more energy at **+256 kHz** than at the −256 kHz
the decoder expects. `sdr.swap_iq` and
`vor_replay.py --swap-iq` (conjugate every block) were added as the fix, with
the comment ~~"some RTL-SDR setups deliver a spectrally-mirrored band"~~.

That hypothesis is wrong, and the code shows why. `vor_gen.py` places the
carrier at `exp(+j·2π·offset_hz·t)`, i.e. at **−256 kHz** in baseband, and
`dsp.py` down-mixes by `−offset_hz` (the `[1, j, −1, −j]` sequence shifts the
spectrum *up* by fs/4) to bring exactly that back to DC. Generator and
demodulator agree with each other. But a tuner parked at `nav + offset`
= nav − 256 kHz delivers the carrier at nav − LO = **+256 kHz**, under the
I + jQ convention that librtlsdr, pyrtlsdr and SoapySDR all use. So the
synthetic signal sits on the wrong side of centre, the DSP was built to match
it, and the hardware is the one telling the truth. No RTL-SDR "mirrors".

`swap_iq` is nevertheless a *correct* workaround: conjugation moves +256 kHz to
−256 kHz, and because `dsp.py` takes `np.abs(z)` before either path, the
envelope — and with it the AM depth, subcarrier, SNR and bearing — is
unchanged. It cannot explain the `phase_sign` flip of F1.

~~**Pending decision, not taken here:** flip the sign … or keep the
workaround.~~ **Decided and done — see D5.** The mix in `dsp.py`, the
placement in `vor_gen.py`, `band_survey()`'s `expected_hz`, `vor_spectrum.py`
and the two reference decoders in the tests were flipped together; `swap_iq`
is back to being a per-dongle override. A correct field config is now
`tuner_offset_hz: −256000` **and `swap_iq: false`** — see F2 for what happens
when the offset is set to 0 instead.

### A23 — D4's CPU figure did not transfer to the Pi (2026-07-25, recorded 2026-09-11)
Recorded only in the docstring of `rbvor/_threadcaps.py`. On the Pi the daemon
pegged **100 % of all four cores** while doing ~4 % of real work: the polyphase
FIR (`wins @ taps`) and the scipy filters hand off to OpenBLAS, which spawns a
worker per core and **busy-waits** between calls. The A3 trigger table
(>25 % sustained, contention with RB-01 / `dump1090`) therefore fired on the
first Pi run — for a reason unrelated to the arithmetic that D3/D4 measured.

Fix: `_threadcaps.py` pins `OPENBLAS_NUM_THREADS` and five siblings to 1
**before numpy is imported** (`__main__.py` imports it first, `isort: off`).
The startup banner prints `threads BLAS/OpenMP capped to 1` when it acted.
D4 stands, with the caveat that the "container is not the aircraft" warning
was justified within a day. **The post-fix figure on the Pi is not recorded
anywhere** — open item O13.

### A24 — Pi timestamps are not evidence (recorded 2026-09-11)
`stderr.txt` holds three separate daemon runs; all three start at
`2026-04-13 20:38:18–19`. The capture sidecars carry `utc` ≈ 2026-04-13 for
software that `_threadcaps.py` dates 2026-07-25. The Pi has no RTC and no
network in the car, so its clock restarts from the same fake-hwclock value on
every boot. Consequences: capture file names (`capture_20260413T…`) do not
order events across boots, the field work in this file is *undated*, and any
future capture must carry GPS time — `vor_capture.sh` already folds `GPSTime`
into `--site` for exactly this reason. Date the work by GPS, never by the Pi.

### A25 — where the signal quality was being lost, and three fixes that measure (2026-09-12)
Asked "how can the software improve signal quality", the answer came from
measuring, not from the textbook. Split of the bearing noise by path
(synthetic, 24 s; and the six real captures with the car's motion removed by
a linear detrend):

| | AM path | FM path |
|---|---|---|
| synthetic, 10 dB channel SNR | 0.51° | 0.39° |
| synthetic, 3 dB | 1.40° | **3.90°**, deviation reads 194 Hz |
| real, strong captures | 0.46–0.59° | **1.2–1.6°** |
| real, weak captures | 1.3–3.0° | **7–18°** |

The AM path sits at its Cramér-Rao bound. **The FM subcarrier path is the
weak link** — 3× noisier on every real capture, and its recovered deviation
collapses below ~400 Hz in 35 % of the orbit captures that had a healthy tone
SNR: the conjugate-product discriminator is at or below its threshold in the
car. That is where the next real gain is (see the D7 experiment).

Three things done now, each measured:

1. **The "12 kHz" channel filter was −2.45 dB at 9960 Hz and −3.3 dB at the
   upper sideband** (255 taps at 1.024 Msps: a 13 kHz-wide transition band),
   i.e. rolling off inside the band it existed to pass, asymmetrically —
   FM-to-AM conversion, and the reason every real capture read `subcarrier
   0.17–0.21` against 0.30 (and the A7 synthetic 0.247). Now 511 taps at
   13 kHz: −0.1 / −0.3 dB across 9960 ± 600, −40 dB at the 32 kHz Nyquist.
   The sub LPF goes 127 → 255 taps (was −1.9 dB at 540 Hz). Real capture:
   subcarrier 0.171 → **0.223**, deviation 313 → 333 Hz; weak captures' FM
   path 7.3° → 4.7°, 18° → 11°. Calibration constant moved by 0.0006°.
   Decimator cost doubles — from 97 µs, after D6 irrelevant.
2. **`integration_s` 1 → 2 s, `hop_s` 1 s.** Bearing noise 0.74 → 0.56° at
   10 dB, 4.1 → 2.7° at 3 dB; output stays 1 Hz; the constant is independent
   of the window (0.001° across 1–3 s). Costs 0.5 s of lag: under 0.5° at the
   0.3–0.8°/s a radial changes in cruise.
3. **AFC.** The residual carrier frequency is measured on the 32 kHz baseband
   every block (mean phase advance per sample — unbiased for a VOR, whose
   sidebands are all symmetric about the carrier), smoothed over 1 s, and
   once it exceeds 300 Hz the down-mix is corrected by that amount before the
   channel filter. Below the threshold the chain is **bit-identical** to a
   build without AFC (pinned by test), so the common case costs nothing. At
   −4 kHz (a 40 ppm dongle, or a station at its ±0.002 % tolerance limit)
   the subcarrier level fell 0.275 → 0.152 and the bearing noise doubled;
   with AFC both recover fully and the offset is reported as
   `carrier_offset_hz` (observation, solution log, status line, replay
   summary with ppm). Noise alone never triggers it (symmetric about zero).

The accuracy sweep re-run with the new chain (`docs/sweep.md`; the sweep tool
also had the A15 bug — it judged the smoothed bearing — now fixed):

| channel SNR | A11 RMS | **now RMS** | max | flagged |
|---|---|---|---|---|
| 30 dB | 0.041° | **0.019°** | 0.04° | 0 % |
| 10 dB | 0.474° | **0.261°** | 0.59° | 0 % |
| 3 dB | 2.33° | **1.63°** | 4.0° | 0 % |
| 0 dB | 6.54° | **3.46°** | 9.5° | 100 % |
| −3 dB | 17.4° | **9.8°** | 33° | 100 % |

Error roughly halved at every SNR; the flag still asserts exactly where the
max error crosses the 5° T11 limit, with more margin than before. The A11
thresholds and weights stand unchanged; O10 stays closed.

Not done, and why: a PLL on the 30 Hz tones (the whole-cycle DFT already is
the matched filter, and the AM path is at its bound); more taps on the tone
LPF; a shorter `agc_tau_s` (O11 is about amplitude, the bearing is phase).

### A27 — the receiver could not choose its dongle; gain raised (2026-09-29)
Found by F6. `rbvor/sdr.py` opened `RtlSdr()` with no arguments, i.e. **device
index 0, always**; `sdr.device_args` was read only by the SoapySDR backend,
which is not installed on the Pi (F4). `tools/vor_capture.py` had the same
hole in all three of its backends and hard-coded `device: "index=0"` into
every sidecar it wrote. With one dongle that is invisible. The aircraft has at
least three (RB-01's own status row reports `Devices: 2`, plus the VOR
dongle), and index order follows USB enumeration, which changes between boots.

Added `sdr.device_serial` (preferred) and `sdr.device_index`, honoured by both
backends and by the capture tool. The policy is one pure function,
`sdr.resolve_device(cfg, serials)`, so it is testable on a machine where
`rtlsdr` cannot even be imported (see below) — and so a capture and a live
decode can never disagree about which antenna they heard. Rules:

- a serial that is not present is an **error naming every serial that is**,
  never a silent fall back to index 0. The failure it guards against —
  decoding the 1090 MHz antenna — is invisible in the output, so it has to be
  loud at startup;
- two dongles sharing a serial is an error (`rtl_eeprom -s` fixes it);
- more than one dongle with no serial pinned logs a warning naming the index
  and serial actually opened, so the next log says what was listened to.

`gain_db` 14.4 → **32.8**, the value the config shipped before the field
edit and a real R820T2 step (the tuner quantises to its own ladder; a value
off it is silently rounded, which a test now pins). 14.4 was enough in the car
at short range; an aircraft antenna plus the mandatory FM band-stop is a
different budget. **This is a starting point, not a measurement** — the right
value comes from a gain sweep judged on carrier-to-floor in
`vor_replay.py --survey`, which is O19.

Fixed on the way, same code path: `import rtlsdr` binds librtlsdr at **import**
time, so a version mismatch raises `AttributeError` (`undefined symbol:
rtlsdr_set_dithering` on a stock librtlsdr where pyrtlsdr wants the blog fork,
O7) — not `ImportError`. It escaped the handler and took the daemon down with
a raw ctypes message naming neither cause nor fix. Now a clean `SdrError`
pointing at RUN.md §7, so the backend falls through and F3 turns it into exit
3. It surfaced only because this session installed pyrtlsdr on the dev machine
to check its API; on a Pi with the stock driver it would have been a crash in
the aircraft.

### A28 — the aircraft's VOR dongle is an FC0012, and every convention here was measured on an R820T (2026-09-29)
The owner, after F6: **index 0 = FC0012 = VOR antenna; index 1 = R820T2 =
1090 MHz**. That single fact overturns two conclusions and explains why the
allocation is the way it is — the FC0012 tops out at 948.6 MHz and physically
cannot do 1090, so the only 1090-capable tuner went to ADS-B and the VOR
antenna got the weaker one.

**Retraction 1.** ~~A27's leading hypothesis, "the wrong dongle": rb-vor opened
index 0, which may have been the ADS-B antenna.~~ Wrong — index 0 *is* the VOR
antenna. rb-vor was listening to the right coax all along. A27's device
selection is still worth having (enumeration order is not stable, and the
capture tool was writing `index=0` into sidecars it had never checked), but it
is **not** the explanation for F6.

**Retraction 2.** ~~A27 raised `gain_db` to 32.8, "a real R820T2 step".~~ The
fitted tuner is not an R820T2. The **FC0012 has five gain steps: −9.9, −4.0,
7.1, 17.9, 19.2 dB**. So 32.8 would have been silently clamped to 19.2, and the
14.4 that flew was silently rounded to 17.9 — the config described neither the
request nor the hardware. pyrtlsdr documents this rounding; nothing surfaced
it. Now `snap_gain()` snaps to the device's own ladder and **logs when it had
to**, the tuner type is logged at open, and the shipped `gain_db` is **19.2**,
a real FC0012 step at the top of its range (a starting point; O19 still wants
a measured sweep). The test I wrote a day earlier pinning "a real R820T2 step"
was itself the bug — it would have passed a value this aircraft cannot produce.

**The new leading hypothesis for F6: spectral sense is tuner-dependent.**
librtlsdr runs the R820T/R828D in low-IF with spectrum inversion enabled in
the demodulator; the FC0012 is zero-IF and gets no such inversion. Every
convention in this project — A22, D5, `swap_iq: false` — was measured against
captures from an **R820T** (`stderr.txt`: "Found Rafael Micro R820T tuner").
If the two families deliver opposite senses, then `swap_iq: false` is correct
for the bench dongle and **wrong for the aircraft's FC0012**, and the decoder
spent the whole flight looking at the mirror of the signal: AM ≈ 0, subcarrier
at the noise floor, flat with geometry. That is exactly F6.

This is precisely the case D5 kept `swap_iq` for — "a per-dongle override".
**Refuted 2026-11-28 (F8):** an FC0012 with `swap_iq: false` puts the
carrier at +256 kHz, where the decoder expects it, and decoded CMP to
TRACKING. The two tuners have the same sense. ~~**It is a hypothesis, not a
measurement, and it is not written into the config** (D8)~~ — `swap_iq` is deliberately absent from the shipped FC0012
profile, and a test pins that absence.

**The settings that make it testable** (`sdr.tuner_profiles`): per-tuner
overrides of `swap_iq`, `gain_db` and `ppm`, applied once the device reports
its tuner, with the `sdr` block as the fallback. Three properties of the
*tuner* rather than of the installation, so one config serves both dongles and
swapping hardware needs no edit. Gain is resolved inside the device (it needs
the handle); `swap_iq` is consumed by `SdrReader`, so the overlay is applied
again after `open()` and logged, because it changes how the band is read.
A config with no profiles behaves exactly as before, pinned by a test.

**And the measurement itself**: `vor_replay.py --auto-swap` decodes a capture
**both ways in one pass** and prints a verdict, so the answer is a number
rather than a judgement. Verified in both directions against real data — the
tree's own R820T capture, and a deliberately conjugated copy of it:

```
    normal       AM depth 0.260   30 Hz SNR   38.1 dB
    swapped      AM depth 0.021   30 Hz SNR   11.6 dB
    -> NORMAL sense decodes: leave "swap_iq" false for this tuner
```

Note the losing sense reads **AM 0.021 / SNR 11.6 dB** — the flight read
0.005 / 2.6 dB. That is the shape of F6, which is what makes the hypothesis
worth testing first. It refuses to choose when both senses read ~0 (that is
F6's own data, and picking from noise would send the next flight after a fault
that may not exist), and flags an implausible tie.

Third candidate, worth knowing before buying a flight: the FC0012 is a poor
VHF receiver — far worse noise figure than the R820T2, and some dongles switch
their VHF/UHF front end on a GPIO that not every board wires. The project's
own BOM asks for an R820T2/V4. **Replacing the FC0012 with a second R820T2
eliminates this entire class of unknown**, including the sense question, and
puts the aircraft on the hardware every measurement in this file was taken
with.

### A26 — the payload is never zeroed; `vorstatus` 4/5; `vorfreqactive`; `--csv` (1.0.0 lineage, ported 2026-09-13)
The 1.0.0 commit (`becaf78`) carries a set of changes to the publish path that
my working copy never had — see the incident note under D8 for how that
happened. They are the RB-VOR-IF **v2.2** semantics and are now the code:

- **No field is gated by validity.** Every field carries the last measurement
  the receiver made; `vorstatus` is the single validity signal (`>= 4`
  usable). A field is 0 only when nothing has been measured since the last
  retune — `_flush()` drops `_last_obs`, so station A's numbers can never be
  attributed to station B (F3). The 1.0.0 lineage recorded this in code as
  "AMENDMENT A20"; that number was already taken here (IF v2.0), so it is A26.
- **The radial is published while ACQUIRING** (status 3: "not yet judged")
  and while warming — it exists and it is calibrated. Uncalibrated is the one
  case that still forces the radial to 0, because `vorstatus` has no code for
  "off by an unknown constant" (A2); the measurements go out regardless, which
  is what a builder needs while calibrating.
- **`vorstatus` 4 = DEGRADED, 5 = TRACKING** (was 4 for both). A consumer that
  tested `== 4` for "tracking" must test `>= 4`.
- **`vorfreqactive`**, the tuned channel in kHz (109400), sixth field; 0 when
  idle or rejected.
- **Retune order**: enter TUNING and flush *before* building the payload, so
  the retune POST says "tuning, nothing measured" rather than carrying the old
  station's SNR behind a usable status.
- **`--csv FILE`**: one row per demodulated window (`rbvor/obscsv.py`), before
  any gating, with the tuned channel — the live twin of `vor_replay.py`'s CSV.

Ported by taking 1.0.0's `controller.py`, `publisher.py`, `obscsv.py`,
`mock_bridge.py`, the v2.2 spec and its seven new tests wholesale, then
re-applying the two D6/A25 lines the controller had gained (recorder channel,
solution-log fields) and `--csv` into the F3-hardened `__main__`. Three of my
tests that pinned the old zeroing are gone; theirs replace them. A2's tests
now build the uncalibrated case explicitly, because since 1.0.0 the shipped
config carries the flight calibration (see D8).

### A29 — the bridge link is lost only when the socket is; no WebSocket ping (2026-10-31)
Seen on the console against the real RB-01:
`bridge connection lost: sent 1011 (internal error) keepalive ping timeout; no
close frame received`. The owner: **RB-01 has no ping/pong and echoes nothing.**
`BridgeClient` called `websockets.connect(url)` with the library defaults, i.e.
a ping every 20 s and a 20 s pong deadline — so a healthy link was torn down on
a timer. ~~Doc A §10.1 / IF v2.2 §2: "sends no WS frames except protocol
pings".~~ It now sends none.

Reproduced against a stand-in that, like RB-01, never reads after the
handshake (a `websockets` server cannot play that part: it always answers).
The cycle is ~50 s, not 40: ping at 20 s, no pong by 40 s, then 10 s waiting
for a close frame that never comes — and **no `vorfreq` is delivered during
those last 10 s**, so a channel change in that window waited for the
reconnect. The drop itself stayed under `ws_grace_s`, which is why it showed as
a warning and not as IDLE. The same wait cost every daemon stop 10 s (up to
30 s on the legacy client, which spends up to three close timeouts —
inferred from 3 × 1 s measured, not run at 10 s).

Changed, `rbvor/bridge_client.py`:
- `ping_interval=None`. RB-01 cannot answer, so the ping can only ever lie.
- `close_timeout` 10 → 0.5 s. Stop measured 10.0 → 0.5 s (websockets 17),
  1.5 s on websockets 12, the floor `pyproject.toml` allows.
- **Kernel TCP keepalive on the socket** (idle 10 s, 5 s × 3 probes: dead
  after ~25 s of silence, then `ws_grace_s`). Not asked for, and the one
  judgement call here: the ping was also, incidentally, the only thing that
  noticed a peer vanishing *without* closing — a power cut or WiFi drop on a
  bridge at `192.168.10.1`. A client that never writes never gets an RST, so
  without a replacement it would sit on the dead socket for ever and still be
  deaf to `vorfreq` after the bridge came back. Keepalive probes are answered
  by the peer's kernel, not by RB-01, so they ask nothing of its protocol;
  "timeout only on disconnection of the socket" is exactly what they detect.
  Harmless when the bridge is on the same host (a dead process closes its
  sockets).

Regressions, `tests/test_bridge_io.py`, all against the never-reads stand-in
and each confirmed failing on the old client: the link survives the library's
keepalive compressed 100× (old: re-made, 2 connections), stop does not wait
for a close frame (old: 10.0 s), the live socket carries `SO_KEEPALIVE` with
the configured idle (old: never set).

### A30 — a dongle that cannot be had is a state, not a crash (2026-11-06)
Found by `test/integration/test_vor_radio.py` in roastbeef, which alternates this
daemon and rb-sdr-radio on one dongle from the real RB-01 screen. A VOR picked
while the radio held the dongle made `SdrReader.open()` raise in `_retune`, which
F3 had made fatal: exit 3, restart after 2 s, exit 3 again, for as long as the
radio held it, with the plate stuck on TUNING.

F3 stays right about what it fixed, a task that dies silently. What it assumed
no longer holds: that an unopenable SDR is a broken installation. With one dongle
shared between two receivers it is normal use, and a pilot action can end it.

Changed: `Controller._tune` catches `SdrError` when `sdr_retry_s` is set and
enters `State.NO_SDR`. The channel stays selected, `vorstatus` is 1, and the
dongle is tried again every `sdr.retry_s`, optional, default 5, the same as
rb-sdr-radio. `_enter` releases the SDR on NO_SDR, because a retune can fail with
the device already open and waiting must not hold what the other program wants.

Three judgement calls:
- **`vorstatus` 1, not 2.** TUNING promises it is on the way, and this can last
  as long as the radio is on. The wire format is unchanged: a consumer reading
  `vorstatus` needs nothing new. The reason is in the journal and the solution log.
- **A refused attempt publishes nothing.** Going through TUNING on the wire
  would flash the plate every 5 s.
- **Every `SdrError` is retried, not only "busy".** Telling them apart would mean
  parsing libusb strings through two backends. A dongle missing when a channel
  is selected recovers the same way once it is plugged in. The cost is that a
  broken installation now waits at NO_SDR with its reason in the journal, where
  it used to crash-loop.

**Not covered:** a dongle pulled during reception. `SdrReader._run` still loops on
read errors with the dead handle, and only a retune reaches `_tune`. Unchanged by
this amendment and not tested.

**Bench mode is deliberately untouched**: with `--freq` the daemon passes no
`sdr_retry_s`, the error propagates and F3's exit 3 stands, because nothing will
free the dongle. So does its regression test.

Verified on a real Nano 3 (R820T, x86), refused by a real rb-sdr-radio. Not run
on a Pi or an FC0012.

### A31 — the bridge is read on connect (2026-11-06)
Same test. `/bridge/float/ws` sends nothing on connect, and RB-01 rebroadcasts
only when a value changes. So a restarted daemon heard `vorfreq` only if something
on the bridge changed after it connected, and its own startup publish won that
race by about 2 ms (seen in 1 of 16 runs). A station picked while it was down was
lost every time. The plate said OFF with `vorfreq` still on the bridge, and pressing
the same station did nothing, because an unchanged value reaches nobody. rb-sdr-radio
already had this read, and its tests name this gap.

Changed: after every connection, `BridgeClient` calls `fetch_state`, a `GET` of
`bridge.rest_url` (`HttpTransport.fetch`), and handles the answer as a frame.
It is subscribed first, so a change during the GET cannot be missed, and it
consumes frames only after, so the answer cannot overwrite a newer frame.

**Differs from rb-sdr-radio on purpose:** there a failed read logs a warning and
keeps the link. Here it is a failed connection, so it reconnects with backoff and
reads again, because carrying on without the state is the deafness this read
exists to end. Hence `tools/mock_bridge.py` gained a `GET`.

"Absent" stays "no change", as in a frame: `vorfreq` missing from the answer
does not idle the daemon. A side effect worth having: after a bridge outage longer
than `ws_grace_s` the daemon used to stay IDLE until the next change, and now
returns to the channel.

Known, not addressed: a dead daemon's last `vorstatus` stays on the bridge. RB-01
has no timeout (section 4 item 2 of IF v2.2), and cannot have one yet, because it
rebroadcasts only changes, so the keep-alive reaches no client. Tracked in
roastbeef `docs/tech-debt/radio-active-status.md`.

### A32 — CI had never run a test (2026-11-06)
All five runs since the first push failed at `ruff check .` on the loose
`test_dongle.py`, so the `pytest` step was skipped every time. The ruff failure
was hiding two more, each of which would have failed the step on its own:

- Bare `pytest` could not import `rbvor` from `tests/conftest.py`. `python -m
  pytest` puts the working directory on the path and bare `pytest` does not, so
  this never showed by hand. `pyproject.toml` now sets `pythonpath = ["."]`.
  `pip install -e .` would not do: the tests also import `tools.*`, which is not
  packaged.
- `ci.yml` kept its own package list, without `websockets` or `aiohttp`. It now
  installs `requirements.txt`, so the two cannot drift.

`test_dongle.py`'s late `import numpy` keeps a `noqa: E402` instead of moving to
the top, so the script still reports on the dongle where numpy is missing.

Verified on a replica, not yet on a GitHub runner: Python 3.11.18, a fresh venv
from `requirements.txt`, a `git archive` of HEAD plus these files, and CI's exact
commands. Ruff clean, 604 passed, and 604 again pinned to two CPUs.

### A33 — ILS localizer, phase A: channel rules, mode, wire v2.3, VOR untouched (2026-11-10)
Brief: `docs/loc-plan.md` (L0–L6). Localizer decoding is in, **shipped
disabled** (`loc.enabled: false`, pinned by
`tests/test_loc_controller.py::test_shipped_config_has_the_localizer_disabled`)
until a real localizer has been decoded (L7, O23).

**L0 baseline — the plan's figures were stale.** The plan (and D5/D6) quote
the real capture `capture_20260413T195020Z_109400.cu8` as Δφ 135.467°, AM
0.271, SNR 38.2 dB. Run before any change, `vor_replay.py` gives **135.220°,
0.260, 38.1 dB**. The plan's figures reproduce to the digit only with the
pre-A25 filters (`channel_lp_hz` 12000, `channel_taps` 255, `sub_taps` 127),
so they date from before A25 and nobody updated them. The baseline used
instead: a SHA-256 over every field of every observation of the real capture
under four DSP settings (default, pre-A25, 2 s windows, harmonic) plus a
synthetic run, taken before any edit and again at the end — **identical**;
the `vor_replay.py` text output is also byte-identical. Suite at L0: 604
collected, 604 passed; ruff clean.

**Channel rules (L1).** `is_loc_frequency()` and `loc_channels()` (40
channels, 108.10–111.95, checked against a list written out as text in
`tests/test_loc_freqrules.py`). The denylist trap the plan named was real:
`classify()` returned `LOC` for a denylisted VOR channel, so once LOC is
decodable a denied 109.4 would have been tuned as a localizer. New
`NavaidClass.DENIED`, returned by a new `classify_navaid()`. **Deviation from
the plan:** `classify()` itself still returns `LOC` for a denied channel,
because `tests/test_freqrules.py` pins that and the brief requires existing
tests unmodified; it is now a thin wrapper that folds DENIED into LOC, and
everything that may tune a localizer uses `classify_navaid()`.
`is_vor_frequency()` returns the same booleans as before; its reason for a
denied channel no longer claims "odd 100 kHz digit".

**Mode.** The mode is fixed per tuned channel at retune; only the tuned
mode's demodulator runs. States are reused; A16 (repeat = no-op), `_flush()`
across a VOR↔LOC change, `vorfreq` 0 releasing the dongle, NO_SDR (A30) and
the read on connect (A31) each have a LOC test. LOC needs no bearing
calibration.

**Wire (RB-VOR-IF v2.3, `docs/RB-VOR-IF-v2.3.md`).** Six `loc*` fields as
plan §6. **Deviation from the plan:** they are on the wire **only when
`loc.enabled`** — then on every payload, zeros on a VOR channel. Without it
the payload is v2.2's six keys exactly. Reason: `tests/test_bridge_io.py`
asserts the payload is exactly the six v2.2 keys, and a disabled feature
should not change the wire. The `vor*` and `loc*` halves go in one POST.

**Clean stop.** With `loc.enabled`, `Controller.shutdown()` publishes an idle
payload and `HttpTransport.drain()` waits for it before the session closes.
Disabled, nothing new is published (VOR behaviour unchanged). A killed daemon
is not covered (O25).

**Found writing the spec:** v2.2 §3.3 and §4.1 still describe the radial, SNR
and AM depth being forced to 0 without a valid bearing. The code has not done
that since 1.0.0 (A26). v2.3 states the A26 behaviour; v2.2 is left as
written because `tests/test_packaging.py` pins its text.

**Logs.** `SolutionLogger` appends to an existing file without reading its
header (it writes one only to a new or empty file — pinned by
`test_solution_logger_never_rewrites_an_existing_header`), so new columns in
`SOLUTION_SCHEMA` would have misaligned every row of an existing `vor.csv`.
The localizer has its own schema (`LOC_SOLUTION_SCHEMA`) and file
(`loc.solution_csv`, default `loc.csv` beside `log.solution_csv`); `--csv`
gains a `<name>-loc.csv` twin.

**Config.** Optional `loc` block, defaults in `config.LOC_DEFAULTS` (the
A25-style exception to "no default in code", for the boot-partition config).
**ICAO figures.** Plan §5 was written from memory. Checked against the only
text reachable, a scan of Annex 10 Vol I as amended to No. 74 (pages dated
4/11/99): band 108–111.975 MHz (3.1.3.2.1), 20 % per tone, 18–22 % (3.1.3.5.1–2),
tones ±2.5 / 1.5 / 1 % for Cat I / II / III (3.1.3.5.3), phase lock 20° Cat
I/II (3.1.3.5.3.3), 150 Hz predominating on the right facing the localizer
from the approach end (3.1.3.1.2), ident 1020 ± 50 Hz at 5–15 % (3.1.3.9.2),
two carriers 5–14 kHz apart and symmetric (3.1.3.2.1), course sector bounded
by DDM 0.155 (3.1.1) — all as the plan had them. Two things the plan did not
have: **SDM may legally be 30–60 % in coverage** (3.1.3.5.3.6.1), which
decided D9, and a single carrier may be 0.005 % off (5.6 kHz at 111.95 MHz).
Not verified: the odd-tenth channel plan (Vol V) and 0.155 as indicator full
scale (airborne convention). Later amendments not checked. O26.

**Roastbeef.** `../roastbeef/test/integration/test_vor_radio.py`, run
unmodified against this tree: 60 checks, 59 pass. The failure, "and played"
(rb-sdr-radio's playback file `heard.raw`), fails identically with
`RB_VOR` pointed at a `git archive` of HEAD, so it predates this work and is
not on rb-vor's side.

`tools/vor_gen.py` gained `add_channel_noise()` and a `gen=` argument to
`_autolevel()` so `loc_gen.py` reuses them; arithmetic and rng order
unchanged (synthetic fingerprint identical), `VorParams`/`generate_blocks`
unchanged.

### A34 — the localizer tones are found by search, not read from a bin (2026-11-10, L3)
Plan 4.2 measured (`docs/loc-sweep.md`, "Tone-frequency tolerance"; 1 s Hann
window, true DDM +0.100). A **fixed** bin at 90/150 Hz reads, noiseless:

| tone offset | fixed-bin DDM read | search | band power |
|---|---|---|---|
| ±1 % (inside even Cat III) | **−0.044** (wrong side) | +0.1001 | +0.1001 |
| ±2 % | −0.007 | +0.1001 | +0.1001 |
| ±2.5 % (Cat I limit) | −0.003 (a centred needle) | +0.1001 | +0.1001 |

The plan expected a "grossly wrong" DDM; the measurement is worse than that:
at 1 % the 150 Hz tone loses more than the 90 Hz one and the needle points
the **wrong way**. (`test_a_fixed_bin_points_the_needle_wrong_on_a_lawful_station`;
its first version asserted "near 0" and failed, which is how the sign was
found.) The two candidates of the plan both hold across ±3 %: noiseless
error ≤ 1e-4; at 10 dB, RMS 0.0120–0.0136 (search) vs 0.0124–0.0142 (band);
at 3 dB 0.0475–0.0505 vs 0.0476–0.0510. **Search chosen:** marginally better
at every point measured, and it reports the offset ε, which A37 uses as a
validity cue. Grid ±3 % in 0.25 % steps, parabola, amplitudes read at the
refined ε; `band` stays as `estimator: "band"` for comparison.

### A35 — the localizer primes its carrier estimate after the channel filter fills (2026-11-10, L3)
First smoke run: SDM read 0.402 for 0.400. Traced to a start-up transient,
not a scale error: `VorDemod` primes the one-pole carrier estimate with the
first output of a channel filter that starts from zeros, i.e. ~0, so the
first windows read depths **×1.83** (tau 0.5 s; ×13 at tau 5 s), decaying
over seconds. The VOR copes (the controller discards a window, quality warms
up) and is not touched. `LocDemod` drops the first ⌈taps/decim⌉ channel
samples and primes on the mean of the next 1/30 s: the first window then
read SDM 0.4006 (measured before the gain correction below). Residual steady scale ×1.0010/×1.0009 = the 700 Hz / 255-tap
envelope filter's gain at 90/150 Hz, divided out.

### A36 — AFC and two-frequency localizers (2026-11-10, L4)
Synthetic course + clearance carriers (Annex 10: 5–14 kHz apart, symmetric),
DDM +0.0775, 20 dB (`docs/loc-sweep.md`, "Carrier offset"). The AFC settles
on the **power-weighted mean** frequency, as its docstring predicts: clearance
−10 dB at 8 kHz → +3492 Hz (course carrier at +4000). At 14 kHz it centres the
course carrier exactly (+6999 Hz) and so pushes the clearance carrier out of
the 13 kHz channel, which *reduced* the DDM error (−0.0055 → −0.0020). In
every other case the DDM was identical with AFC on and off. The residual error
is envelope capture between carriers, not AFC: −0.005 at clearance −10 dB,
−0.019 at −3 dB, −0.041 at 0 dB; a clearance carrier 6 dB *stronger* with DDM
0.30 dominates (reads +0.27). Single carrier at +4 / −5.5 kHz (the 0.005 %
tolerance at 111.95 MHz is 5.6 kHz): DDM unchanged with AFC on or off. **AFC
stays on in LOC mode; the 13 kHz channel filter is kept.** Real two-frequency
behaviour is O24.

### A37 — localizer validity: thresholds from the sweep, never from the DDM (2026-11-10, L4)
Noise decodes as DDM ≈ 0 — a centred needle (plan 4.1). Measured on 1100
cu8-quantised noise windows (5 levels × 4 seeds × 30 s): DDM +0.0016 mean,
0.0075 std; SDM ≤ 0.034; tone SNR ≤ 11.2 dB; ε std 2 %.

`LocQuality` judges tone SNR, SDM, steadiness of ε and the DDM's residual
about a straight line, never the DDM value. Thresholds read off the error of
the published DDM binned by the tone SNR the receiver measures (channel SNR
−1…12 dB × 4 DDMs × 3 seeds):

| tone SNR | pub RMS / max, % of full scale |
|---|---|
| 24–26 dB | 9.8 / 28.8 |
| 26–28 dB | 7.8 / 21.2 |
| 28–30 dB | 6.8 / 16.2 |
| 30–32 dB | 4.6 / 11.2 |

- `flag_snr_db` **26** (≈ 5 dB channel SNR): the worst valid window about one
  dot (20 % FS) out. Noise maximum 11.2 dB: 15 dB margin.
- `flag_sdm` **0.20**: a lawful station reads ≥ 0.30 when strong.
- `flag_eps_std` **0.5 %**: a real signal's ε std over 5 windows is 0.014 %
  mean / 0.021 % max at the SNR threshold. **Not a guarantee on its own:**
  4 of 1100 noise windows passed it alone. Tone SNR and SDM each rejected all
  1100 on their own.
- Stability is the **detrended** residual: a plain std (the plan's wording)
  would flag an intercept. Measured: DDM ramp −0.2 → +0.2 at 0.02/s, 33
  windows judged, 0 flagged, no lag bias at the window centre (−0.0002).
- Weights sdm 0.10 / snr 0.70 / stab 0.20, snr mapped 26–46 dB: put the
  TRACKING/DEGRADED split at ≈ 29.5 dB tone SNR, where the RMS is ≈ 5 % FS.
  **This is judgement on a binned table, not A11's correlation method**; the
  terms are all driven by SNR on synthetic noise and a correlation would say
  nothing more. O27.

Result: 0 % flagged at ≥ 10 dB channel SNR, 28 % at 6 dB, 89 % at 3 dB,
100 % at ≤ 0 dB. The state-machine test (six noise runs, 20 s each) never
reaches `locstatus` ≥ 4 and `locdev` stays 0.

### A38 — publish rate: hysteresis on the localizer fields (2026-11-10, L5)
Every POST is also a flight-log row. Measured through the real Controller and
Publisher, steady DDM +0.0775, keep-alive 5 s, POSTs per minute
(`docs/loc-sweep.md`, "Publish rate"):

| channel SNR | plain rounding | shipped | VOR for comparison |
|---|---|---|---|
| 30 dB | 112 | 15 | 55 |
| 20 dB | 119 | 27 | 57 |
| 10 dB | 119 | 81 | 57 |

Shipped: `locdev` / `locddm` / `locsdm` / `locsnr` move only beyond a deadband
of 2 / 4 / 2 / 4 wire units of the value last sent, reset on any status or
channel change, so a shown `locdev` is at most 2 % FS (0.0031 DDM) from the
measurement. Two defects found on the way, both by test: moving to `round(x)`
when leaving the deadband overshot and **ping-ponged** between two values on
a flicker just over half the deadband (fixed: move the least distance back
into the deadband); and at 10 dB the TRACKING/DEGRADED split, where the score
sits, flipped `locstatus` **23 times in ~64 s** — ±5 points of hysteresis on
the split in LOC mode. At 10 dB 81/min remain: the 1 s DDM really moves by
3 % FS there; more would need smoothing, which costs lag.

### A39 — glide slope, phase A: pairing, generator, demodulator (2026-11-13)
Brief: `docs/gs-plan.md` (G0–G8, revised the same day). Glide-slope decoding
is in, **shipped disabled** (`gs.enabled: false`, pinned by
`tests/test_gs_controller.py::test_shipped_config_has_the_glide_slope_disabled`);
`gs.enabled` requires `loc.enabled` (config error naming both keys).

**G0 baseline.** `main` at `2cb8d0f` plus an uncommitted tree
(`config/rb-vor.json` with `loc.enabled` back to false, `rbvor.version` moved
to `ota/`, `ota/create_ota_package.sh`). **HEAD alone fails
`test_shipped_config_has_the_localizer_disabled`**: `2cb8d0f` commits
`loc.enabled: true` (read, not run; Q9). Working tree: 942 collected, 942
passed, ruff clean. Fingerprints, A33's method plus the controller: SHA-256
over every observation field for the real capture under four DSP settings,
a synthetic VOR and a synthetic localizer, and over every published payload
through the controller for VOR (loc off / on) and LOC — nine in all, taken
before any edit and **identical at the end** (script in the session
scratchpad; the method is what matters, the hashes are not portable across
numpy builds).

**Pairing.** `freqrules.GS_PAIRING_KHZ`, `gs_channel_khz()`, `gs_channels()`.
Written from memory, then agreed row by row with two secondary copies
(RadioReference wiki with TACAN channels; the FAA AIM table as a search result
quoted it). **Not checked against Annex 10 Vol I 3.1.6.1 itself** (O31). The
test holds the table a second time as text in another layout, and RB-VOR-IF
v2.4 a third time, checked by `tests/test_gs_docs.py`. Structure: 40 distinct
glide paths on the 150 kHz grid 329.15–335.00 and LOC column ==
`loc_channels()` — which, as plan 4.4 now says, does **not** catch two swapped
rows. `classify()` and friends unchanged.

**Generator.** `tools/gs_gen.py` is `loc_gen` with glide-path defaults
(`GsParams(LocParams)`: SDM 0.80, no ident), same `generate_blocks`. One
change to `loc_gen`: the two-carrier separation limit 30 → 40 kHz (glide
paths use up to 32 kHz); output unchanged (fingerprint). Independent reference
decoder in `tests/test_gs_gen.py`; the cases that must fail: swapped tones
negate, a localizer-depth signal reads SDM 0.40.

**Demodulator.** `rbvor/gs.py`: `GsDemod(LocDemod)`, `GsObservation`
(the derived DDMs at SDM 0.80), `GsDspParams(LocDspParams)`,
`GsQualityParams(LocQualityParams)`. The one change to `loc.py`:
`LocDemod.obs_cls`, the record `_emit` builds. With the search off `GsDemod`
is `LocDemod` field for field (tested). Measured (`docs/gs-sweep.md`):
DDM within 1e-3 over ±0.25 noiseless; SDM 0.75 / 0.85 with the 150 Hz phase
swept read as transmitted (envelope within 15 % of zero is not a problem);
A34's search holds at 40 % depth across ±3 % (a near-fixed bin reads −430 %
of full scale at 3 %).

### A40 — more than one SDR: the list, the allocation, the readers (2026-11-13)
Optional `sdr.devices`, an ordered list of `{device_serial | device_index,
use: [nav, gs], gain_db, ppm, swap_iq, bias_tee}`. Absent: A27 exactly, one
dongle for everything, the glide slope shares it. The policy is one pure
function, `sdr.allocate(cfg_sdr, serials) -> Allocation(nav, gs, shared,
notes)`, tested as a table (0–3 dongles, `use`, absent / duplicate / unlisted
serials, index entries) in `tests/test_gs_allocation.py`.

**Relaxes A27, list form only:** a listed dongle that is absent is a note
naming every serial present, not an error; allocation goes on with the rest;
none at all is NO_SDR. A27's guarantee holds — nothing is opened that the
list does not name. Two entries on one dongle, or two dongles sharing a
listed serial, is still an error. Precedence of overrides: entry, then
`tuner_profiles`, then the block — carried as `_device_overrides` so
`apply_tuner_profile` (which runs once the tuner is known) lets the entry win;
without entries it behaves as before (tested).

`SdrReader.bind(cfg | None, reason)` re-points a reader (None: the next open
raises `SdrError(reason)`, i.e. NO_SDR); `before_open` re-reads the
allocation at every open from a released dongle, and the controller asks
`allocate()` at every ILS tune attempt. So a dongle plugged in later is used
at the next retune or switch, and one that goes away turns the receiver
shared at the next glide-slope retry. Enumeration happens on those events
only, never per block. `python3 -m rbvor --devices` prints serials and the
allocation without opening anything (opening could take a dongle from
Stratux); the tuner type is logged at open, as before.

Busy is per receiver and **does not fall back to sharing** (plan 6.1; Q10).

### A41 — the glide path's carrier tolerance is wider than the channel filter (2026-11-13, G4)
Predicted in plan 4.2, then measured before any fix. Annex 10 allows 0.005 %:
16.75 kHz at 335 MHz. With the localizer front end alone (13 kHz channel
filter, AFC after it) the glide path is **received to 12 kHz and lost from
14 kHz** at fs 256 kHz (from 16.75 kHz at 1.024 Msps): SDM 0.019, tone SNR
2.5 dB — flagged as no signal, never a needle, but a lawful station at the
limit would never be heard. A9 again.

Fix: a coarse carrier search in `GsDemod` **before** the channel filter —
Hann FFT of the first 64 ms after every reset, peak within `acquire_hz` of
where the carrier belongs, parabola, accepted at ≥ 20 dB over the median of
the span (noise reads ≤ 11.5 dB over 1120 windows), and the down-mix
correction set from it; the AFC tracks from there. Shipped `acquire_hz`
30 kHz = the legal limit plus 27 ppm at 330 MHz (`GS_DEFAULTS`; the
`GsDspParams` default stays 0 = off, pure `LocDemod`). Result: every offset
to ±28 kHz decodes at 20 and 6 dB as at nominal.

Two corrections to the first version, both found by measuring it:
- it set a correction for any offset, so even a carrier on nominal paid a
  complex multiply per sample (1.81 vs 1.04 % of a core). Now a found offset
  below the AFC's own threshold (300 Hz) is left to the AFC and the chain
  stays `LocDemod` sample for sample (tested). Idle desktop: 1.0 % on
  nominal, 1.66 % with the correction active;
- it searched once per reset, so a glide path coming into coverage after the
  retune, far off nominal, would never be found. While nothing has been found
  it now searches a copy of the stream every `acquire_retry_s` (1 s) without
  holding samples back (tested: noise 3 s, then a carrier at +20 kHz, found).

Two-frequency glide paths (synthetic, separation 4–32 kHz from memory, O31):
with the clearance carrier 6–10 dB down the search locks the course carrier
at every separation; AFC-only at 32 kHz reads the wrong sign (−0.033 for
+0.0875) but 0 % of those windows pass validity. At **equal** power the
search may lock the clearance carrier and read its DDM, valid and steady —
O36.

### A42 — the glide slope's DDM form: D9 at SDM 0.80 (2026-11-13)
D9's three-way comparison, repeated (`docs/gs-sweep.md`, "Accuracy"). Raw
m150 − m90 under-reads by the envelope compression: scale 0.844 at 10 dB,
0.470 at 3 dB channel SNR — the unsafe direction, as for the localizer.
Normalised and one-sided read the same at every SNR measured (the SDM never
reads above 0.80 there): RMS 1.1 / 4.3 / 6.7 / 9.8 % of full scale at 20 /
10 / 6 / 3 dB. At lawful SDMs ≠ 0.80, noiseless, full scale: 0.75 →
+6.7 % (both), 0.85 → −5.8 % normalised, +0.1 % one-sided. **Published:
DDM × max(1, 0.80 / SDM)** (`gs.gs_ddm_corrected`), the same rule at the glide
path's nominal; errs, when it errs, towards more deviation.

### A43 — glide-slope validity and window, from the sweep (2026-11-13, G5)
Noise only, cu8-quantised, 5 levels × 4 seeds × 30 s, acquisition on: 1120
windows, tone SNR ≤ 10.6 dB, SDM ≤ 0.035, **0 windows pass**. The state-machine
tests (four noise runs on two receivers, one on a shared receiver) never reach
`gsstatus` ≥ 4.

`GsQualityParams`: A37's localizer figures at the glide path's scale —
`flag_snr_db` 26, `flag_sdm` 0.40 (half the nominal, as the localizer's 0.20),
`stab_full_ddm` 0.035 (20 % of 0.175), `flag_eps_std` 0.5 %, weights 0.10 /
0.70 / 0.20, SNR mapped 26–46 dB. **The SDM flag is the one that binds**: it
cuts at about 3.5 dB channel SNR, where the worst window that passes every
flag is 23.5 % of full scale out — A37's "about one dot" criterion. Measured
("Error of the windows that pass every flag"): raising `flag_snr_db` to 28 or
30 dB leaves the worst window at 23.5 % and only cuts availability at 4 dB
from 81 % to 60 / 31 %. So the SNR flag stays at 26. At 6 dB channel SNR 77 %
of the valid windows are TRACKING-grade. Judgement on synthetic noise, as A37
(O27 applies to the glide slope too).

Window: 1 s / 0.5 s hop, as the localizer. DDM std 3.1 / 5.2 % of full scale
at 10 / 6 dB, against 4.4 / 7.6 % for 0.5 s (lag 0.25 s) and 2.3 / 3.8 % for
2 s (lag 1 s). The plan asked whether a marker close in, which moves faster,
wants a shorter window; at 0.5 s the noise is 1.4× and the flag rate rises,
and 0.25 s of lag was judged worth less than that. Judgement, recorded as
such.

### A44 — the glide slope in the controller and on the wire: RB-VOR-IF v2.4 (2026-11-13, G6)
**`GsReceiver`** (`controller.py`): the glide slope's own state machine —
TUNING / NO_SDR / ACQUIRING / TRACKING / DEGRADED / NO_SIGNAL / IDLE, settle,
retry, hold, A38's split hysteresis — mirroring `_handle_loc` window by
window, on a port given at start: the GS dongle (dedicated) or the nav dongle
(shared). Validity never borrowed from the localizer; each axis fails alone
(tested both ways, and a nav dongle that will not open does not stop the
glide slope). The VOR / LOC paths of `Controller` are untouched except where
the glide slope must be stopped or started (retune, idle, invalid, bridge loss,
shutdown); fingerprints identical.

**One receiver: the pilot's switch.** Consumed key `gsselect` (0 LOC, 1 GS),
acted on only for a shared receiver on an ILS. Mode `"gs"` lends the nav
dongle to the `GsReceiver`, and the controller's own state mirrors it. Rules,
each with a test that fails without it (mutation-checked):
- the needle not received goes dark **in the same POST** that announces the
  other tuning (plan 4.5), both directions; the dongle is handed over, never
  released between;
- **edge-triggered**: only a value different from the last received counts.
  Without it a bridge re-asserting `gsselect: 1` undid the reset below;
- a new `vorfreq` resets to LOC; the bridge client applies `vorfreq` before
  `gsselect` from one frame, so the read on connect (A31) restores the pilot's
  choice after a restart (tested), while re-assertions after a station change
  do not;
- debounced like a frequency; repeats are no-ops mid-retune (A16).
A second dongle appearing is used at the next switch: the press of GS starts
the glide slope on its own dongle instead, and `gsshared` goes 1 → 0.

**Wire, v2.4** (`docs/RB-VOR-IF-v2.4.md`, `IF_VERSION`): seven `gs*` fields
(`gsstatus`, `gsdev` + = fly up and 0 unless usable, `gsddm`, `gssdm`,
`gssnr`, `gsfreqactive`, `gsshared`), on every payload only with
`gs.enabled`; without it the wire is v2.3 byte for byte (tested against a
config with no `gs` block). One POST carries everything, two receivers too.
Mock bridge validates v2.4 including the cross-field rules and scripts the
switch (`gs=1@10`). Deadbands as A38 in glide-slope units.

Publish rate (A38's method): LOC + GS on two receivers **152 POSTs/min at
10 dB** against 76 for the localizer alone; 19–25/min at 20–30 dB. Each chain
posts its own changes. Not coalesced: it would delay the marker by up to a hop
(O39).

Logs: `gs.csv` with its own schema (`GS_SOLUTION_SCHEMA`, adds the paired
localizer channel, `shared` and `acquired_hz`); `--csv` gains a `-gs.csv`
twin; `docs/cloud-schema.md` regenerated. ~~IQ recording stays nav-only.~~
**Superseded by A46.**
`vor_replay.py` picks the glide-slope decoder from a sidecar on a glide-path
channel (`--navaid gs`); `vor_capture.py` accepts the 40 glide-path channels;
the daemon replays a glide-path capture as its ILS with GS selected. Self-test
gains a glide-slope stage (decode at +16.75 kHz, invalid on noise) and an
allocation line.

End to end through the real `_run()` against the live mock bridge at 2 Hz
(`tests/test_gs_e2e.py`): one dongle switching GS and back (tunes
LOC, GS, LOC — one each), and two dongles listed by serial in the reverse of
USB order, both axes TRACKING together. Suite: 1082 collected, 1082 passed;
ruff clean. **Not run:** roastbeef's `test_vor_radio.py` (phase B has not
started; the plate does not read `gs*` yet), and anything on a Pi or a real
dongle.

### A45 — a glide slope that hears nothing says so (2026-11-13)
Found writing the open items, not by a test. A30 records that a dongle pulled
during reception is not handled: the reader loops on read errors, no window
comes, and the controller keeps its last state. For the glide slope that is a
**usable `gsstatus` and the last `gsdev` left on the bridge** for as long as
the silence lasts — a stale marker presented as valid. `GsReceiver.tick` now
drops to NO_SIGNAL ("no samples from the glide-slope dongle", `gsdev` 0) after
3 s without a window while decoding (six hops; well clear of the first window
after a retune). Tested for both arrangements. **The nav side keeps the A30
gap** (O35): the same check there changes the VOR/LOC state machine the G0
fingerprints pin, which this work was not to touch.

### A46 — the glide slope records its own IQ (2026-11-14)
Asked for by the owner. A44 kept IQ recording nav-only, so a glide-slope flag
wrote nothing, and on one dongle with GS selected nothing was recorded at all.

`GsReceiver` takes an optional `recorder`: a **second** `RingRecorder`, built
by the daemon only when `record.enabled` and `gs.enabled` are both set, with
the same `dir`, `format` and `max_seconds`. It is fed whatever the glide slope
decodes from — its own dongle, or the nav dongle lent on GS select — so GS
samples never enter the nav ring. `start()` resets it and sets the glide-path
channel, so a capture is named `capture_<utc>_332600.cu8` and its sidecar
places the carrier. A glide-slope flag triggers it (`on_flag` only, D6), the
sidecar note starts "glide slope:", and `gs.csv` gains an `iq_ref` column
(`GS_SOLUTION_SCHEMA`, still `/1`: the glide slope has never shipped enabled).

Cost: with two receivers, a second ring of up to 61 MB (30 s of cu8) in RAM,
and both can write at once. On one dongle only one ring fills at a time. O18
(total disk over a flight) applies twice. Tests in
`tests/test_gs_controller.py`: a dedicated-dongle flag, a shared-dongle flag
(nav ring untouched), and a good glide slope writing nothing, with an empty
ring after a retune. Suite 1085 passed; ruff clean. Not run on a Pi.

### A47 — automatic gain within a configured range (2026-11-20)
Asked for by the owner after F7. Optional `sdr.auto_gain` (`enabled`, `min_db`,
`max_db`, tuning keys with defaults in `rbvor/gainctl.py`), also allowed per
tuner in `tuner_profiles` (replacing the block's as a whole: an FC0012's
ladder is not an R820T's). **Shipped disabled** (pinned by
`test_the_shipped_config_carries_automatic_gain_disabled`); absent or disabled,
`set_gain` is never called (tested).

**What it optimises is the carrier against the floor, not the noise.** Under
F7's overload less gain is better; with the receiver's own noise as the floor,
more is. Which applies is found by trying: once per `eval_s` (1 s) the reader
thread measures clipping, ADC RMS and carrier/floor (16384-point averaged
spectrum, peak within `search_hz` of where the carrier belongs over the median
20–150 kHz either side), and `GainController` applies, in order: clipping
≥ `clip_severe_pct` (5 %) → two steps down, even while tracking; tracking →
nothing else; a probe in progress → kept if carrier/floor rose ≥ `improve_db`
(1 dB) without clipping, else undone and the direction turned; clipping
≥ `clip_max_pct` (1 %), or no carrier and RMS > `rms_high_counts` → down;
no carrier and RMS < `rms_low_counts` (4) → up; a carrier and `probe_s` (30 s)
since the last probe → probe one step. The first period after any change is
not judged. VHF and UHF remember their own gains (a shared nav/GS dongle).

**Policy from the state** (`controller.gain_policy_for`): TRACKING "protect",
ACQUIRING / NO_SIGNAL / DEGRADED "free", anything else "hold". A step costs
the windows that span it, so it is not done to a good bearing.

**A step is not an overrun.** The block after a step carries
`sdr.GAIN_STEP` — truthy, so the demodulator poisons the window as for any gap
— and the controller drops `ceil((integration_s + settle_s) / hop_s)` windows
silently instead of entering NO_SIGNAL (F9 stands for real gaps; both cases
tested on a synthetic VOR, a 6 dB step mid-track). The ring keeps the samples
of a step (they are continuous); sidecars now record the gain in force
(`RingRecorder.gain_source`), which also fixes F7's `gain_db: null`.
Not done on the glide-slope receiver: there a severe-clipping step reads as one
overrun window.

Three defects found by measuring, before any field use:
- the first closed-loop run against F7's FM-overload model cycled every 2.5 s:
  at the best gain the ADC is nearly idle and the idle rule stepped up again.
  The idle rule now applies only with no carrier in view (regression test);
- `carrier_min_db` 10 → **6**: at 10 the loop stopped with a 5.8 dB carrier
  it could have improved. Noise alone, 15 averaged spectra per second as
  live: mean peak 3.3 dB, worst 4.2 dB over 30 one-second periods (the test
  asserts < 4.5). **Under 2 dB of margin** — if probing on noise shows up in
  the journal, raise it or `eval_s`;
- `rms_high_counts` 40 → **20**: a no-carrier ADC at 20–40 counts fired no
  rule, and the loop stalled at 38.6 dB on the model — exactly 11-14's VOR
  (28–55 counts, 0.2 % clipping). Under FM overload the carrier appears before
  the level falls to 20; with an external floor, 4–20 counts costs nothing.
- and a wiring one: built in `open()`, the controller never started for a
  reader handed a device; it is now built at the first tune of each device.

Measured on the physical model of F7 (16 Msps FM stations through a Rapp
LNA, IF filter, 8-bit ADC; session scratchpad): from 40.2 dB, 30 % clipping and
no carrier, it reaches 28.0 dB in ~9 s with the carrier **35 dB** over the
floor, then only tries and undoes probes; a weak VOR on a quiet band stays put
(probes do not help); no station climbs to `max_db`. **Not run on a dongle,
a Pi or in the air** — the model's FM levels and LNA are assumed. Suite 1121
passed (1085 + 36 in `tests/test_gainctl.py`); ruff clean.

### A48 — localizer and glide slope ship enabled (2026-11-28)
The owner, after flying them: **LOC and GS "working very well" in flight.**
`loc.enabled`, `gs.enabled` and `record.enabled` were already `true` in the
committed config (since `2cb8d0f`, Q9) while three tests pinned them off, so
HEAD failed 48 tests. This makes the config the decision and the tests follow it.
**Closes Q9.**

- `test_shipped_config_has_the_localizer_enabled` /
  `…_glide_slope_enabled` replace the two `…_disabled` tests (A33, A39) and
  pin `true`.
- `test_statemachine.py`, `test_gainctl.py`, `test_sdr.py`, `test_bridge_io.py`
  test the **VOR path alone** (v2.2 payload, 109.50 rejected), so they now
  switch LOC/GS off in their own copy of the config instead of inheriting
  the shipped one. 41 of the 48 were their fake publishers rejecting
  `publish(loc=…)`; 4 were the extra `loc*`/`gs*` keys and 109.50 being
  tuned as a localizer. The LOC/GS paths keep their own tests, which turn the
  receivers on explicitly.
- `test_a_config_without_a_loc_block…` drops the `gs` block too: an old
  config has neither, and `gs.enabled` without `loc` is a config error.
- **Hidden by the `TypeError`:** three `test_statemachine.py` tests built
  Δφ 138.9657°, the input that gave radial 137 under the *mirrored* pair
  (+1 / −1.9657). F8 changed `make()` to −1 / +1.9589 but not `obs()`, so
  they read 223. Δφ is now 224.9589°. A stale fixture, not a decoder fault —
  and a reminder that a test failing for one reason can hide a second one (A32).

Suite: 1121 collected, 1121 passed; ruff clean; self-test PASS.
`sdr.auto_gain` stays **off**: never run on a dongle (A47), not part of what
flew. What the flight claim does **not** settle, and is not written as
settled: localizer and glide-slope sense and scale against a known geometry
(O23, O32 — "working well" is not a recorded deviation against a GPS track,
the F8 lesson), the TACAN odd-tenth rows in RB-01's list that now tune a
localizer (O29), and the synthetic validity thresholds (O27). The flight log
of that flight, analysed like F8, would close O23/O32.

### A49 — a dead dongle is detected, released, retried, and alerted on RB-01 (2026-11-29)
Asked for by the owner. Closes O35, the A30 gap A45 left open on the nav side:
a dongle pulled or wedged mid-reception made `SdrReader._run` loop on read
errors with the dead handle, the controller kept its last state, and a usable
`vorstatus` / `locstatus` stayed on the bridge until the next retune.

**Detection is by silence, not by error.** `rtlsdr_read_sync` waits with no
timeout, so a wedged dongle may never raise at all; a pulled one raises
repeatedly. Both show as "no block". The controller stamps every block in
`push()` (any state, any mode); in a decoding state, `sdr.dead_s` (default 5,
0 = off) without one is a dead dongle: flush, NO_SDR (`vorstatus` 1), SDR
released, retried every `sdr.retry_s` as A30. So a re-plugged dongle is found
without a pilot action. The A45 glide-slope check (3 s) now enters NO_SDR
instead of NO_SIGNAL, for the same recovery; its wire result is unchanged
(`gsstatus` 1, `gsdev` 0). Bench mode: exit 3 (F3). The `Controller`
parameter `sdr_dead_s` defaults to None, because the existing tests feed
observations without blocks; the daemon sets it whenever the dongle is live.

**The alert** (`rbvor/alerts.py`): RB-01's `POST /alert` (roastbeef
`handleAlertPost`), `{"Type": 5, "Title": …, "Active": true}` → `{"Id": n}`,
cleared with `{"Id": n, "Active": false}`. Type 5 is
`EVENT_TYPE_SYSTEM_DANGER_SDR`, "Error on the SDR receiver", which RB-01 uses
for its own SDR faults. Two keys, `nav-dongle` and `gs-dongle`. The controller
only states what it wants (`raise_alert` / `clear_alert`, idempotent, never
blocking); one worker task reconciles with RB-01 and retries every 5 s while
it does not answer. Raised once per condition (not per retry), cleared at the
first block from that dongle, on deselecting the channel (nothing is expected
of the dongle then), and at a clean stop (a stopped daemon cannot tell when it
ends). A 404 on the clear counts as cleared (RB-01 restarted). Only when the
channel comes from the bridge; `--dry-run` logs instead of posting.
Config: `bridge.alert_url` (absent: `/alert` on the `rest_url` host; `""`
turns alerts off), `bridge.alert_type` (default 5), `sdr.dead_s`.
**Not alerted:** a dongle refused at tune (A30: busy with the radio is normal
use).

**Found on the way, `SdrReader`:** `start()` cleared the one shared stop
event, so a thread still blocked in a read on the old handle would wake up and
carry on reading the *new* device beside the new thread. Each thread now has
its own event and drops a block that returns after its stop. ~~And `close()` no
longer closes a device whose reader thread did not join in 2 s: closing
librtlsdr under a read in progress can crash the process, so the handle is
abandoned and the reopen is refused and retried as NO_SDR.~~ **Superseded by
A50:** "abandoned" meant open for the life of the process. It is still never
closed under a read; the thread closes it when the read returns. Cost: `close()`
can block the event loop for those 2 s, once.

Tests: `tests/test_dead_dongle.py` (14): pulled, unplugged then re-plugged,
wedged (reopen succeeds, still silent: one alert, kept), off by default, bench
exit 3, busy-at-tune not alerted, deselect clears, dedicated GS dongle dies
and recovers while the localizer stays usable, the stuck reader thread, and
`RestAlerts` against a stand-in for `handleAlertPost` (raise once, clear by
Id, retry while down, 404, close clears). Suite 1135 collected, 1135 passed;
ruff clean. **Not run** on a dongle, a Pi or against the real RB-01; in
particular what pyrtlsdr does on a real unplug (raise vs hang) is not measured
— the silence check covers both.

### A50 — VOR OFF must free the dongle; the console prints on change only (2026-12-01, #9)
The owner, bench and aircraft: **1) SDR free, 2) VOR engaged, 3) VOR OFF,
4) SDR not free.** And the dashboard line repeated every 2 s while off.

**Checked first, and not the cause.** RB-01 turns the VOR off with
`vorfreq: 0` (`addons/js/vor.js`), i.e. INVALID_FREQ, and `Controller._enter`
releases on it. Driven through the real `_run()` against the mock bridge with
a device that records open/close, `close()` was reached in every arrangement
tried: VOR, localizer, glide slope selected on the shared dongle, two listed
dongles with the glide slope on its own (both closed). pyrtlsdr 0.5.1's
`RtlSdr.close()` does call `rtlsdr_close`. And the field shows it working
**before A49**: 2026-11-21 15:30:57 rb-vor INVALID_FREQ, 15:31:00
rb-sdr-radio opened the same dongle (61935323).

**The hole A49 opened.** `SdrReader.close()` joins the reader thread for 2 s;
if the thread was still inside a read it *abandoned* the handle
(`self.device = None`, no close). The thread's local and `_agc_device` still
referenced the device, so not even pyrtlsdr's `__del__` could run: the dongle
stayed claimed until the process exited. Before A49 it was closed after the
2 s whatever happened. **Not reproduced on hardware**: what makes a read on
the Pi outlast 2 s (a 65536-sample read is 64 ms) is not known. It is the one
path in the code where OFF leaves the dongle held, and it is new since the
release last worked in the field.

Changed, `rbvor/sdr.py`:
- one `_ReaderRun` per thread (stop event, device, lock). `close()` closes the
  device if the thread has exited; otherwise it marks the run orphaned and
  **the thread closes the device the moment its read returns**. A49's safety
  (never close librtlsdr under a read) holds, the lock makes it exactly one
  close, and a late read never touches a device opened after it.
- `close()` drops `_agc_device` too.
- every release is in the journal: `SDR released: <device>` (with
  `(after its read returned)` in the late case). A failed release is a warning
  in `controller.py`, not debug. Until now the journal could not show whether
  rb-vor had let go.

Console (`__main__.py`): the dashboard line is printed when it differs from
the last one printed, still at most once per `--status-every`; the 30 s
`sdr {...}` journal line when the counters move. An idle receiver prints once;
while decoding the counters change, so the line still appears every period.

Tests, `tests/test_release_on_off.py`, each confirmed failing on the old code:
OFF through `_run()` closes the device and prints the INVALID_FREQ line once
in ~15 periods; a read outliving the join still closes the device, once; a
late read does not close the device opened after it; the release is logged.
Suite 1139 passed; ruff clean; self-test PASS. **Not run** on a dongle or the
Pi. If OFF still leaves the dongle held, the journal now decides it: no
`SDR released` line → rb-vor never closed it; the line present → another
program took it (`sudo fuser -v /dev/bus/usb/*/*` names the holder;
`stx:868:0` is a Stratux serial, F8).

### A51 — a capture's exit code says whether it holds a fix (2026-12-07, #10)
Asked for by the owner: which script tells, by return code, whether a `.cu8`
contains a fix. None did: `vor_replay.py` exited 0 on any capture long
enough to decode, noise included, and never ran a validity flag.

`vor_replay.py FILE --check`: exit **0** = at least `--min-valid` (1)
windows pass every flag, **1** = none (a capture too short to judge is
none), **2** = cannot judge (no sidecar, unreadable, bad config). Exit 2
is never folded into 1, so a deletion script cannot remove a file nobody read.
**The judgement is the daemon's**: `config.load()` (`--config`, else the
search path), its `dsp` / `loc.dsp` / `gs.dsp` with the sidecar's fs and
offset, and `QualityEstimator` / `LocQuality` with that config's quality
block. VOR, localizer or glide slope comes from the sidecar frequency, as
`--navaid auto`. `--integration` / `--hop` are ignored: a different window
would not be the receiver's verdict. An uncalibrated config still judges:
`q_stab` is a circular std, invariant to sign and offset.

Consequence worth knowing: **the verdict follows the thresholds in force**.
Under F9's flight-test `flag_am_threshold` 0.17, the 31 PRU captures of
2026-11-28 12:01:27–12:02:01, all flagged in flight (0.35), read FIX.

`tools/prune_captures.sh DIR [-- options]` lists the captures with no fix
and their sidecars (`-0` for `xargs -0`), reports unjudged files on stderr,
and deletes nothing. Over `../roastbeef/test-data/20261128` (173 captures,
6.9 GB, 9 min 47 s on the desktop): 31 FIX, all PRU morning; 142 NOFIX: every
110.80 (26) and 114.40 (57) capture, and 59 at 109.40. That matches F8's
reading of the same flight. Not run on the Pi.

Tests, `tests/test_replay_check.py` (14): synthetic VOR / localizer / glide
slope are a fix; cu8 noise on each channel type is not; a strict config
turns the same capture into no fix; no sidecar and a bad config are 2;
the script lists exactly the no-fix capture and its sidecar in a nested
tree, reports the orphan, and `-0` separates with NUL. That last one failed
first: a bash variable cannot hold a NUL, so the first version printed the
paths joined together.

### A52 — listening to the VOR: the Morse identifier (2026-12-30, rb-platform RBP-003)
The needle can be steady on the wrong station, and rb-vor gave the pilot no way to
hear which one it is. `docs/ident-audio-plan.md` option A: the demodulator's normalised
envelope, band-passed and played through `aplay`, on the dongle that gives the bearing.

**The bearing is not touched.** `VorDemod.audio_tap` hands over a reference to an array the
chain has finished writing; `IdentAudio.push` appends it to a bounded deque; everything
else is in a worker thread. The state goes out in POSTs of its own over its own
connection: inside the payload, a change of audio state would have moved the bearing's
POSTs, and through the same transport it could have used up `max_inflight`.
Fingerprint (A33 method, 7 cases) identical. Every payload through the controller, and the
sample after which it goes out, identical with audio off and with a player that works,
hangs, exits at once or is missing.

**Rules decided by the maintainer:** an empty `audio.device` disables the function, as in
rb-sdr-radio, and is what ships; the pilot switches it on and off in flight from the VOR
page; **every change of frequency switches it off**; VOR only, not localizer or glide slope.
Off at the request, not at the retune, so a press made for the new station during the
debounce is kept.

**`voraudio` is written by both sides.** RB-01 forwards only changes and keeps the value
after rb-vor stops. So when the receiver switches itself off it posts `voraudio` 0, or the
next press would change nothing (the deafness of A31); and a state read may switch the
sound off, never on.

**The service now runs as `pi`**, not as `rb-vor`. The aircraft's shared sound device is the
dmix `mixout` in `/home/pi/.asoundrc`. ALSA creates it for one user (`ipc_perm` 0600 by
default) and the unit hid `/home`, so a second user could neither read nor join it.
rb-sdr-radio runs as `pi` for the same reason. Never root; the other restrictions stay
(`ProtectHome` read-only). systemd gives `/var/log/rb-vor` to the new user at start.

**Evidence that the sound is right:** the real capture `20260413T195020Z_109400`, through
the identifier filter, reads `.--. .-. ..-`, PRU, the station tuned; tone on/off ratio 9.9.
Judged by level against time, not by ear. `vor_replay.py FILE --wav OUT` writes what the
pilot would hear. The two gains (identifier 5, voice 2.5) are judgement. Filter cost on the
desktop: 1.7–1.8 % of a core, only while listening.

**Not run:** a sound card, the shared device as `pi`, a Pi, a live dongle, the page in
roastbeef. O41.

### A53 — identical bearings stopped the daemon (2026-12-30, #12)
`circular_std` is `sqrt(-2 ln R)`, and the mean of n equal unit vectors can come out a
rounding error longer than 1: `sqrt` of −4e-16 raised, the pump task died, and F3's watch
stopped the daemon. With the shipped `history` of 5, 731 of 3600 bearings in 0.1° steps do
it when repeated exactly; with 2, 3, 4 or 8 none. That is why
`test_circular_std_behaviour`, which repeats one bearing three times, never saw it.

It needs agreement to about 1e-6°, so noise on a real signal practically rules it out; a
constant input does not. Found because the fake dongle of the A50 test delivers zeros, and
the test failed now and then. R is now limited to 1. Fingerprint identical. No flight log
was searched for it.

### A54 — `vorheartbeat`: a dead receiver told from a quiet one (2026-12-30)
Asked for by roastbeef, approved by the maintainer. RB-01's bridge keeps the last value of
a killed daemon (O25, O37), and forwards only changes. The page's stop-gap, "no change for
4 s", has no margin: a synthetic VOR with a fixed bearing, shipped settings, ~115 s each
at 15 / 25 / 35 / 45 dB, changed its payload 96–101 times and was silent for up to
3.0 / 4.0 / 4.0 / 4.0 s.

`rbvor/heartbeat.py`: 0–999 with wrap, every 2 s while a channel is selected, the first
beat at once, in a POST of its own over its own connection (as A52, for the same reason:
nothing else on the wire moves). 6 s without a change is no data: one beat may be lost
even if it runs into its 1 s timeout. It runs on the event loop of the pump and the
ticker, so a stuck loop stops it too. It does not say that samples arrive; that is A49.
Not configurable: it is a contract.

Cost: 30 more flight-log rows and broadcasts a minute while a channel is selected.
Limit: after a page load, a dead receiver's values can look alive for up to 6 s.

Tested with the real process, killed (SIGKILL) and stopped (SIGTERM). **Not run:** on a Pi,
against the real RB-01, or with the page, which does not read the key yet. O25 and O37 stay
open until it does.

### A55 — requirements and ETSO gap check; F9's thresholds measured end to end (2026-12-31, C7)
`docs/certification/requirements.md` (46 requirements, traced to tests by name and checked
by `tests/test_requirements.py`) and `docs/certification/etso-gap.md`. The ETSOs carry
almost no numbers; the limits are in ED-22B / ED-46B / ED-47B, to be bought.

**What writing them found.** F9 lowered the validity thresholds for a flight test, and they
still ship. Measured now through the real controller, as the error of what is on the bridge
while the status is ≥ 4 (synthetic, 3 truths × 3 seeds × 22–30 s):

| channel SNR | localizer 12 dB / 0 (shipped): max, % FS | localizer 26 dB / 0.20 (A37) | VOR `flag_am` 0.17 (shipped): max | VOR 0.35 (A11) |
|---|---|---|---|---|
| 6 dB | 14 | 14, usable 65 % of the time | 1° | – |
| 3 dB | 20 | 21, usable 8 % | 2° | – |
| 0 dB | **40** | never usable | 4° | never usable |
| −3 dB | **67** | never usable | **8°** | never usable |
| −6 dB | **115** | – | never usable | – |

Noise alone: never usable with the shipped values (18 runs of 40 s for each function). F9's
own warning ("the sweep's worst window at 20–22 dB is 44 % FS, a tail 17 windows would not
show") was right. **The thresholds are not changed here**: they are the maintainer's flight
test. Proposed: localizer back to 26 / 0.20.

---

## Decisions (continued)

### M9 — forensic logging added without touching the bearing path (2026-07-25)
Solution CSV + RB-Cloud schema (`rbvor/solutionlog.py`) and flag-triggered IQ
capture (`RingRecorder` in `record.py`). Both are wired into the controller as
**optional hooks** (`recorder=`, `solution_sink=`), default `None`. Every
pre-M9 test constructs the controller without them and still passes unchanged,
which is the guarantee that logging cannot alter a bearing.

The solution schema is the single source: the CSV header, the cloud record and
`docs/cloud-schema.md` are all generated from `SOLUTION_SCHEMA`, so they cannot
drift. Each row carries the quality terms, measured depths, deviation and SNR,
plus `iq_ref` naming the capture that produced a flag — enough to re-derive a
disputed bearing offline via `vor_replay.py` rather than trust it.

`gps_track` reaches the log via a dedicated callback and a structural test
(`test_gps_track_is_not_referenced_anywhere_in_the_bearing_path`) still asserts
it never enters `bearing.py`, `dsp.py` or `quality.py`.

### D4 — port gate closed: Python is final for v1.0 (2026-07-24, M8)
T12, 300 s of 1.024 Msps signal through the full chain plus bearing and quality:

| metric | measured | A3 threshold |
|---|---|---|
| sustained CPU | **3.6 %** of one core | 25 % |
| RSS growth | flat after warm-up | none |
| dropped windows | **0 of 300** | < 0.1 % |
| mean bearing error @ 25 dB | 0.072° | — |

No trigger fires. Decision D1 stands and the C99 + liquid-dsp port is **not**
undertaken for v1.0. Re-measure on the target Pi 5 with RB-01 and `dump1090`
running before treating this as settled — the container is not the aircraft.
**Amended by A23**: the first Pi run pegged four cores through OpenBLAS
busy-waiting, not DSP load; fixed by `_threadcaps.py`, post-fix figure not yet
recorded (O13).

### D5 — the offset convention follows the hardware; `swap_iq` is an override again (2026-09-11)
A22 left the choice open: flip generator and demodulator together, or keep
conjugating every block. Flipped. The argument that settled it: a decoder that
needs `swap_iq: true` on every standard RTL-SDR has the default wrong, and a
default that is wrong in the field is exactly the kind of thing this log
exists to prevent. Changed together, so the generate-and-decode tests could
not pass by accident: `dsp.py` mixes by `+offset_hz` (quarter-rate sequence
`[1, −j, −1, +j]`), `vor_gen.py` places the carrier at `−offset_hz` and tags
the sidecar with `synthetic.carrier_at = "-offset"`, `band_survey()` expects
`−tuner_offset_hz` and reports `sdr.ppm` with the physically correct sign,
`vor_spectrum.py` likewise, and the two independent reference decoders in
`tests/` flipped their own mixes.

Pinned without going through the generator:
`tests/test_dsp.py::test_carrier_where_real_hardware_puts_it_decodes` builds a
bare AM carrier with numpy at `−offset` and decodes it; its counterpart at
`+offset` must *not* decode against a noise floor; and `np.conj` moves it
back. A noiseless counterpart was tried first and passed vacuously — the
normalised depth `(env − carrier)/carrier` is scale-invariant, so a carrier
100 dB down in the stopband still reads 0.30. Worth knowing: **`amp_a` alone
never proves a signal is present**; `carrier` and `snr_db` do.

**Confirmed on real data:** `captures/capture_20260413T195020Z_109400.cu8`
now surveys as `carrier found +256.1 kHz … on target` and decodes *without*
`--swap-iq` to Δφ 135.467°, AM 0.271, SNR 38.2 dB — the same figures the
swap-iq decode in `new_Antenna_test.txt` produced. Files generated by the old
`vor_gen.py` lack `carrier_at`; `vor_replay.py` names them and they decode
with `--swap-iq`.

A `test_T12_no_state_growth_over_a_long_run` guard was added to CI. It cannot
run for eight hours, so it asserts the invariant that makes the eight-hour run
pass instead: internal buffers stay bounded and every expected window is
produced.

### D6 — hot path optimised from the profile, not from taste (2026-09-12)
`cProfile` over 20 s of 1.024 Msps signal, cu8 bytes in, observations out, on
the dev desktop (single-threaded BLAS per A23):

| stage | before | after | change |
|---|---|---|---|
| cu8 → complex64 | 0.275 s | 0.183 s | LUT built once; interleaved float32 pairs *are* complex64, so `.view()` replaces `re + 1j·im` and its three temporaries; `_PyRtlDevice.read` now shares the same function instead of rebuilding a LUT per read |
| `VorDemod.push` | 1.461 s | 0.324 s | see below |
| **total, 32768-sample blocks** | **8.7 %** of one core | **2.5 %** | 3.5× |
| total, 65536-sample blocks | — | 1.8 % | new shipped default |
| full chain through the controller, 65536 | — | **1.6 %** (62× realtime) | bearing, quality, publish policy included |

80 % of the DSP time was `PolyDecimator.__call__`, for two reasons that had
nothing to do with arithmetic. The taps were `float64`, so `wins @ taps`
promoted the entire `(M, 255)` sliding-window matrix of `complex64` to
`complex128` before the product — and then cast the result back. And the
sliding-window gather itself was an 8× expansion of the input. Replaced by a
true polyphase form: the input from the current phase viewed as `(M+K−1, D)`
rows, **one** product `rows @ H.T` giving every partial sum, and the output
read off the K diagonals through a strided view. One BLAS call plus one
reduction, independent of K, working precision throughout. Per call: channel
filter 1420 → 97 µs; the 32-phase tone filters 62 → 19 µs. Output identical
to float32 rounding (max |Δ| 1.2e-7 on noise), every DSP test unchanged, and
`capture_20260413T195020Z` replays to the same Δφ 135.467° / AM 0.271 /
SNR 38.2 dB to the digit. `scipy.signal.upfirdn` was tried and rejected:
slower (1.15 ms) and no streaming state.

Two things worth knowing that the profile taught:
- What is left is numpy dispatch on small arrays, not flops — so the strongest
  remaining lever is block size, which is configuration. `sdr.block_samples`
  goes 32768 → **65536** in the shipped config (1.62 % → 1.04 % for the DSP);
  131072 gains nothing more. 64 ms of latency is invisible at 1 Hz, the queue
  still holds 1 s, and an overrun still costs one window either way (F9).
- The quarter-rate mix is now a broadcast over rows of four (no per-sample
  index gather). Folding it into the channel taps would remove it entirely but
  couples the mixer's phase to the decimator's; not worth the coupling for
  ~0.3 % of a core, and D1 wants the port to stay mechanical.

The A3 gate now has 10× margin on the desktop. **O13 still stands**: this is
the container, not the aircraft; the Pi 5 figure with RB-01 and `dump1090`
running is the one that closes it.

**The ring recorder was a stall waiting to happen.** Measured with
`record.enabled`: the ring held 30 s of `complex64` (**246 MB** on a Pi), and
a flag `trigger()` concatenated, quantised and wrote all of it *inside*
`Controller.push()` — 2.14 s on the desktop, longer on a Pi writing to SD —
against an SDR queue holding ~1 s. Every flag capture would therefore have
caused an overrun and discarded the next window (F9): the forensic record
damaging the thing it records. Now the ring is held already quantised
(`encode_complex` rewritten on the float32 view, 2.7 ms → 0.26 ms per block,
so it can run per block; **61 MB**), and `trigger()` hands the chunks to a
writer thread and returns in 0.5 ms. A trigger arriving while a write is in
flight is skipped and counted, not queued — consecutive flags a second apart
would only copy the same samples. `flush()` joins the writer; the daemon calls
it at shutdown. Bytes on disk are identical to what the synchronous path wrote
(`test_ring_is_held_quantised_and_trigger_does_not_block_the_caller`).

Noticed on the way, not fixed: `record.trigger` accepts `manual` and `always`
in the schema, but nothing implements either — the controller handles
`on_flag` only and `__main__` never reads the key. Drift, listed below.

Side effect: the test suite went 1 min 51 s → 1 min 21 s (539 tests).

### D7 — the FM reference is now estimated, not demodulated: `fm_estimator: "harmonic"` (2026-09-12, gated)
A25 showed the FM subcarrier path to be the weak link — 3× noisier than the
AM path on every real capture, and below its threshold in 35 % of the orbit
windows that had a healthy tone SNR. The discriminator (doc A §7.2, A9)
differentiates a noisy phase; below ~10 dB subcarrier SNR it produces clicks
and the recovered deviation collapses (194 Hz at 3 dB channel SNR).

**The modulation is known.** The subcarrier baseband is
`b(t) = A·exp(j(β·sin(ωt + φ) + θ))` with ω = 2π·30 Hz and β ≈ 16; φ is
the reference phase we want, θ and A are nuisances. Its maximum-likelihood
estimate is the φ that maximises `|Σ b(t)·exp(−jβ sin(ωt+φ))|`, which never
differentiates anything and therefore has no threshold. By Jacobi–Anger,
`exp(−jβ sin x) = Σ_k J_k(β) e^{−jkx}`, so the correlation is a Fourier
series in φ, `C(φ) = Σ_k J_k(β)·B_k·e^{−jkφ}`, whose coefficients are the
DFT bins `B_k` of the window at k·30 Hz — one FFT of the window, one
3600-point inverse FFT to sweep φ, a parabola through the peak. Two
nuisances are handled explicitly: the station's subcarrier offset (ICAO
allows 9960 Hz ± 1 %; **the real station sits at +40.0 Hz**) is acquired by
a coarse scan that is a pure bin shift of the same FFT, accumulated over
three windows so a weak window cannot lock a harmonic alias (a ±30 Hz error
still correlates through neighbouring orders — the first prototype did
exactly that on the weakest capture), then tracked per window from the
correlation phase slope between the two half-windows; and β is taken from a
five-point grid, which makes the recovered deviation a by-product (the real
station: ~465 Hz, ratio 15.5). In this mode path A drops its tone LPF and
takes the 30 Hz DFT at 4 kHz, so **both paths now share exactly the same
filters** — A9's matched-delay principle without the exception it had to
make for the discriminator.

Measured (2 s windows; real captures with the car's motion removed):

| | discriminator | **harmonic** |
|---|---|---|
| FM-path noise, synthetic 10 / 3 / 0 dB | 0.25° / 2.45° / 9.1° | **0.04° / 0.12° / 0.19°** |
| bearing, synthetic 3 / 0 / −3 dB | 3.3° / 9.8° / 24.6° | **1.26° / 2.2° / 4.0°** |
| bearing, real strong captures ×3 | 0.79–0.88° | **0.36–0.44°** (now AM-limited) |
| bearing, real weak `195044` | 7.38° | **1.10°** |
| `sub_coh` no-signal vs signal | — | 0.010 vs 0.11–0.24 (`sub_level`: 0.164 vs 0.17–0.22) |
| calibration: radial disagreement, verify error | 0.004°, 0.017° | **0.000°, 0.0006°** |
| sweep RMS at 10 / 3 / 0 / −3 dB | 0.26 / 1.63 / 3.46 / 9.8° | **0.24 / 0.78 / 1.31 / 2.28°** |
| CPU | — | +0.4 % of a core (per window, independent of fs) |

`docs/sweep-harmonic.md` has the full sweep. A6 holds (CVOR = DVOR, reversed
DVOR fails). The constant differs from the discriminator's
(**+1 / −0.6077°** vs +1 / −1.9663°), so `vor_calibrate.py --fm-estimator`
must match `dsp.fm_estimator`; `docs/calibration.md` says so.

~~**Gated, not default.** The shipped config stays `"discriminator"` until a
live dongle has run it through the state machine (acquisition, retune,
relock). Everything else is in place: `vor_replay.py --fm-estimator
harmonic` on a real capture gives Δφ 134.19° with spread 0.65° (vs 0.93°),
and the daemon replays the same capture to TRACKING with the harmonic
constant. Flip = one config key plus a re-run of the calibration tool.~~ **Flipped by F9 (2026-11-29)** for a flight test, with the constant +0.368 confirmed on PRU.

Two consequences to act on later:
- With the FM path no longer the limit, the A11 flag thresholds are
  conservative by ~3 dB: at 0 dB the harmonic sweep shows 1.3° RMS / 2.8°
  max, yet `q_am` (0.313 < 0.35) flags 100 %. Re-derive after field
  confirmation — **O17**. The AM path is the limit now (4° at −3 dB), so the
  5° line moves to about −4 dB, not further.
- `sub_coh` is a far better subcarrier-presence measure than `sub_level`
  and should replace it in `q_sub` once the estimator is default (O17).

### D8 — the stale-snapshot incident, and git as the only source of truth (2026-09-13)
**What happened.** The tree I worked on from 2026-09-11 to 09-13 (D5, D6, D7,
A20–A25, F3, F5) was a copy of 0.9.0 at interface v2.1. The real code had
moved on to 1.0.0 / v2.2 (A26) on the Pi and on GitHub; that copy was not in
front of me, and the directory was not a git repository until today. When the
whole tree was synced to the Pi for the gate, it overwrote 1.0.0, and the
flight that followed showed every A26 feature as a regression: radial 0 until
TRACKING instead of during discovery, measurements zeroed on every flag,
`vorstatus` never 5, no `vorfreqactive`, no `--csv` — and, because my config
shipped `null` per A2 while 1.0.0 shipped the flight calibration, possibly no
bearing at all.

**Reconciliation.** `git diff HEAD` showed the 1.0.0 lineage confined to the
publish path (`controller.py` +46, `publisher.py` +11, `__main__.py` +14,
`obscsv.py`, `mock_bridge.py`, two test files, the v2.2 spec); every other
file differed from HEAD only by my own edits, line counts identical. Their
side was ported onto mine (A26). Resulting config: the committed flight values
(`phase_sign +1`, `phase_offset_deg +2.12`, bridge at `192.168.10.1`,
`gain_db 14.4`) **plus** `swap_iq: false` — the committed `true` was correct
for the 1.0.0 chain and is wrong under D5 (it mirrors the band; the daemon
warns) — and the measured A25/D6 DSP settings. 560 tests pass; the real
capture replays through the daemon to radial 137–138° with all six fields.

**Corrections this forces in this file.**
- ~~F1's premise is withdrawn: the committed 1.0.0 config says `phase_sign +1`,
  not −1. The −1 came from the older `rb-vor - Copy.json`; the sign the
  flight confirmed agrees with the synthetic calibration. The +4.09° between
  the flight constant (+2.12) and the synthetic one (−1.97) is the
  station/installation offset (T8), which the self-test now prints. O14
  (commit the orbit evidence) still stands; O1's *sign* question is answered.~~
  **Wrong — see F8.** Nothing in the tree ever showed that the 1.0.0 `+1` had
  been checked against a known radial; "the flown config" was taken as proof
  of itself. The older −1 was right.
- A2's rule "ship `null`" is superseded by 1.0.0's decision to ship the
  flight calibration in `config/rb-vor.json`; the mechanism (null → no
  bearing) is unchanged and its tests now construct that case explicitly.
- The "Copy" config row in the field table: its `phase_sign −1` is the older
  value; the flown one is +1.

**Rule from now on.** The repository is the source of truth. A session starts
with `git status` and `git log`; nothing is edited on a tree whose relation to
HEAD is unknown; the Pi is deployed from a commit, not from saved files. A
tree that shows files *deleted* relative to HEAD is not "clean", it is stale.

### D9 — localizer estimator, DDM form and window (2026-11-10, L4)
**Estimator: tone search** (A34). **Window 1 s, hop 0.5 s, no smoothing**
(`smooth_n` 1): DDM std at 10 dB is 4.4 / 3.2 / 2.7 / 2.4 % FS for windows of
0.5 / 1 / 1.5 / 2 s; a window lags by half its length, and 0.5 s of lag was
judged worth more on an approach than the 0.8 % FS a 2 s window saves.
Overlapped windows make further smoothing cheap in noise and dear in lag.

**DDM form (plan 4.3), measured, three candidates** (`docs/loc-sweep.md`):

| channel SNR | raw m150−m90 RMS %FS | normalised 0.40·DDM/SDM | published |
|---|---|---|---|
| 20 dB | 1.5 | 1.2 | 1.2 |
| 10 dB | 10.8 | 4.0 | 4.0 |
| 6 dB | 25.2 | 6.7 | 6.7 |
| 3 dB | 41.0 | 10.4 | 10.4 |

The raw form under-reads by exactly the SDM compression (A8): at 10 dB it
reads 87.5 % of the deviation, at 3 dB 51 % — the unsafe direction, as the
plan feared. The normalised form removes it at every SNR, **but** on a
lawful station whose SDM is not 0.40 it carries a scale error: the plan
assumed 0.40; Annex 10 Vol I allows 18–22 % per tone on course (3.1.3.5.2)
and an SDM of 30–60 % in coverage (3.1.3.5.3.6.1). Measured at full scale:
SDM 0.36 → +10.7 % FS, 0.44 → −9.4 %, 0.60 → −33.5 %, 0.30 → +32.8 %.
**Chosen: `DDM × max(1, 0.40 / SDM)`** — correct compression, never scale
down. Identical to the normalised form whenever the measured SDM is below
0.40 (every row above), raw when above: SDM 0.44 → −1.5 %, 0.60 → −1.6 %.
The cost: a station transmitting less than 0.40 over-reads (0.36 → +10.7 %
at full scale), i.e. errs towards *more* deviation. The SDM is published
(`locsdm`) and the raw DDM logged, so either can be re-derived.

### D10 — glide slope: what was decided rather than measured (2026-11-13)
- **One receiver means a pilot's switch, not alternation** (plan 6.2). A
  switch costs settle + filter fill + priming + two windows before a needle
  can be valid, ~1.5–2 s; alternating would leave each needle stale half the
  time.
- **A busy GS dongle does not fall back to sharing** (plan 6.1): allocation by
  presence is predictable, by who-got-there-first is not. Q10.
- **Allocation is re-read at every tune attempt**, never per block.
- **`gsselect` is edge-triggered** — the only way to make "a new station starts
  on LOC" survive a bridge that re-asserts its state (A44).
- **The no-samples check (A45) is on the glide slope only**, so the VOR/LOC
  state machine stays as fingerprinted.

### D3 — Python confirmed against the A3 port gate (2026-07-24, M3)
Full chain at 1.024 Msps measured at **6.5 % of one core** in this container
(15.5× realtime), against the A3 threshold of 25 %. The gate stays open;
decision D1 stands. Re-measure on the Pi 5 under T12 with RB-01 and dump1090
running before this is treated as settled.

### D2 — synthetic level is auto-scaled, not fixed (2026-07-24, M2)
A fixed digital level cannot span the SNR range. SNR is specified in the 12 kHz
channel, but the noise occupies the whole 1.024 MHz sample rate, so at 6 dB SNR
the wideband noise carries several times the signal power and the container peak
is set by noise, not by modulation depth. `--level auto` (default) generates a
0.25 s probe at unit level with the same seed and impairments, then backs off to
92 % of full scale from the measured 99.995th percentile. Deterministic, and it
is what a real AGC does for the same reason. A few clipped Gaussian tails
(< 0.01 %) are harmless and no longer warned about — a real dongle clips them
too.

---

## Field campaign (M10) — state of the evidence (2026-09-11)

`README.md` says "LIRZ orbit confirmed the bearing to 1.4°". Nothing in the
tree supports that number: `docs/first-light.md` has an empty log table and no
sidecar in `captures/` carries a position, a track or an expected radial. What
the tree *does* contain, none of it previously recorded here:

| artefact | what it is |
|---|---|
| `new_Antenna_test.txt` | `vor_replay.py --survey` output for **89 consecutive 10 s captures** at 109.400 MHz (`rtl_sdr` backend, offset −256 kHz, gain 14.4, ppm 2). Raw `delta_phi` sweeps smoothly 135° → 360° → 42° over ~12 min at ~22°/min — an orbit — then the signal collapses (AM 0.005, SNR −5 dB). Only 6 of the 89 `.cu8` files are in `captures/`. |
| `stdout.txt`, `stderr.txt` | three daemon runs in `--freq 109.4 --dry-run` bench mode with the field config below |
| ~~`config/rb-vor - Copy.json`~~ | the config those runs used — the only record of the field calibration. **Deleted 2026-09-13** when its SDR block was merged into `config/rb-vor.json`; the table below is now the only record. The merge brought `tuner_offset_hz: 0` and `swap_iq: true` back into the shipped config, which broke the synthetic replay test (a mirrored file, D5) — corrected the same morning to `−256000` / `false`; `driver: pyrtlsdr` and `ppm: 2` stay, being hardware facts. |

Field config against the shipped defaults:

| key | shipped | field | note |
|---|---|---|---|
| `bearing.phase_sign` | null (synthetic: +1) | ~~**−1**~~ ~~**+1** in the 1.0.0 commit~~ **−1** | ~~F1 as first written was wrong — D8~~ F1 as first written was right; D8 was wrong — F8 |
| `bearing.phase_offset_deg` | null (synthetic: −1.9657) | **+2.12** | +4.09° beyond the synthetic constant = station/installation offset (T8) |
| `sdr.tuner_offset_hz` | −256000 | **0** | F2 |
| `sdr.swap_iq` | false | true | A22 |
| `sdr.driver` / `gain_db` / `ppm` | soapy / 32.8 / 0 | pyrtlsdr / 14.4 / 2 | SoapySDR is not installed on the Pi (`stderr.txt`) |
| `bridge.ws_url` / `rest_url` | `ws://localhost/bridge`, `…/bridgeUpdate` | `ws://localhost/bridge/float/ws`, `http://localhost/bridge/float` | the real bridge; partially answers O5 (no token seen) |
| `quality.snr_lo/hi_db` | 26 / 46 | 20 / 40 | F2 — compensating, not measured |
| `quality.flag_am_threshold` | 0.35 | 0.20 | F2 — compensating |
| `quality.flag_stab_threshold` | 0.40 | 0.30 | F2 — compensating |

### F1 — ~~the sign was wrong, as O1 warned~~; the proof is still not in the tree
**2026-11-28: the sign *was* wrong, as O1 warned — proved in flight by F8.**
The D8 withdrawal below is itself withdrawn.
~~A real station decodes with `phase_sign −1`, the opposite of the synthetic
calibration.~~ **Withdrawn 2026-09-13 (D8):** the 1.0.0 commit — the flown
config — carries `phase_sign +1`; the −1 came from an older file. The sign
agrees with the synthetic calibration; what the real station adds is a
+4.09° offset (T8). The paragraph below is kept as written for the record.
A real station was first thought to decode with `phase_sign −1`, the opposite
of the synthetic calibration. This is precisely the O1 scenario: `vor_gen.py` and `dsp.py`
share one author's CVOR sense and were consistently wrong together. A22 does
**not** explain it (conjugation leaves the envelope untouched). The orbit in
`new_Antenna_test.txt` cannot settle the sign on its own — a sweep direction
means nothing without the GPS track that says which way the car went — and the
comparison that produced −1 and the "1.4°" figure was done outside the repo.
**O1 stays open** until a dated orbit with GPS track, expected radials and the
decoded radials is committed (O14). Until then −1 / +2.12 is the best available
value and is *not* to be copied into `config/rb-vor.json`, which ships null by
A2.

### F2 — `tuner_offset_hz: 0` re-creates the A4 failure through the tuner's DC spur (hypothesis)
Measured, same station, same ~135° radial:

| | captures, offset −256 kHz + swap | live run, offset 0 |
|---|---|---|
| 30 Hz AM depth | 0.27–0.33 | ≈ 0.06–0.16 (`q_am` 0.20–0.55) |
| subcarrier level | 0.17–0.24 | ≈ 0.09–0.10 |
| 30 Hz SNR | 22–44 dB | < 20 dB (`q_snr` = 0.00 in 434 of 473 dashboard lines) |
| deviation | 400–470 Hz when strong | not shown |
| state | — | NO_SIGNAL 328, DEGRADED 79, TRACKING 21, ACQUIRING 42 lines |

The offset was presumably zeroed because, before `swap_iq` existed, −256 kHz
decoded nothing (A22) and 0 works regardless of which side the signal is on.
But at 0 the carrier sits on the RTL2832U's DC/LO-leakage spur, which inflates
the `carrier` estimate and dilutes `(env − carrier)/carrier` — the A4 mechanism
by a different route — and the 30 Hz tone drops out of the A11 SNR window.
The relaxed field thresholds then let the diluted signal through instead of
fixing the cause. The causal part is a hypothesis; the numbers are not.
**Next step, before any threshold is touched:** restore `−256000` (with
`swap_iq: false` since D5), re-run the same bench, and expect the A11 defaults
to hold. The field thresholds must not become the shipped defaults on the
strength of this run. The daemon now warns at startup when `tuner_offset_hz`
is 0.

### F3 — an `SdrError` inside the tick task is swallowed; the daemon idles headless (defect, **fixed 2026-09-11**)
Third run in `stderr.txt`: both backends fail to open
(`LIBUSB_ERROR_IO`, `SoapySDR is not installed`), then ten minutes of
`sdr {'blocks_read': 0, …}` and nothing else. Trace: `ticker()` →
`Controller.tick()` → `_retune()` → `SdrReader.set_frequency()` → `open()`
raises `SdrError`; the exception kills the ticker task and is never awaited,
`main()`'s `except SdrError` only guards `asyncio.run`, and `pump()` keeps
reporting an empty reader. `stdout.txt` confirms it: one `[IDLE]` dashboard
line after the banner, then silence. Under systemd the watchdog would restart
the unit (the notify lives in the dead task), which hides the bug rather than
fixing it; in bench mode nothing recovers. ~~Needs: the tick task's exception to
stop the daemon with exit code 3, plus a regression test with a device that
fails to open. Not fixed in this pass.~~ **Fixed:** every task in `_run()` has
a done-callback; the first failure sets `stop`, is re-raised after cleanup, and
`main()` maps `SdrError` to exit code 3. Regression:
`tests/test_main.py::test_unopenable_sdr_stops_the_daemon_with_exit_code_3`,
which hangs to its timeout without the fix. The same review found a second
way for the pump to die silently — `circular_mean` raising on a smoothing
window that cancels exactly — closed in `BearingTracker.update`.
**Narrowed by A30 (2026-11-06):** exit 3 now applies in bench mode only. Under a
bridge the same error is the `NO_SDR` state, with the dongle retried. The
done-callback on every task stands: any other task failure still stops the daemon.

### F5 — the sample pump could starve the event loop under overload (defect, **fixed 2026-09-11**)
Found by the D5 change, indirectly: after the convention flip the full suite
hung in `test_reader_outrunning_the_consumer_publishes_nothing_rather_than_garbage`,
which had passed 527/527 an hour earlier with no change to the code it
exercises. The test loops `for block, gap in reader.blocks(): controller.push(…)`
and checks a wall-clock deadline *between* calls — but `SdrReader.blocks()`
was an unbounded generator that kept yielding as long as the queue had an
item, and a fake device producing faster than the consumer kept it non-empty
for ever. Timing had merely tipped the other way.

`__main__.pump()` has the identical loop. On a Pi whose reader outruns the
demodulator — the overload case F9 exists for — the pump would never return
to the event loop: no ticks, no state machine, no watchdog feed, until systemd
killed it. So the "flaky test" was a daemon defect with a test attached.
Fixed in `SdrReader.blocks()`: it yields at most the number of blocks queued
at the moment of the call, so every caller gets control back at least once
per `buffer_blocks`. Regression:
`tests/test_sdr.py::test_blocks_returns_control_even_when_the_reader_outruns_the_caller`.
Also: `tests/conftest.py` now applies `_threadcaps` before numpy, because the
suite itself was running at ~380 % CPU on four cores (A23 in miniature).

### F4 — the Pi deployment is not what `install.sh` builds
`stderr.txt` shows `/opt/addons/rb-vor/lib/python3.13/site-packages/rtlsdr/` and
`vor_capture.sh` sources `/opt/addons/rb-vor/bin/activate`: on the Pi, `/opt/addons/rb-vor`
is a **venv** holding pyrtlsdr, and SoapySDR is absent. `install.sh` installs
the source tree there and `python3-soapysdr` from apt, and
`systemd/rb-vor.service` runs `/usr/bin/python3 -m rbvor`, which would not see
that venv. O12 (clean-image install) is therefore not just unverified — the
working installation was made by hand and differs from the installer. Also
of note: `vor_capture.sh` reads GPS from `http://localhost/getSituation`
(the bridge exposes a Stratux-style situation API) and cycles five channels
(114.4, 109.4, 111.8, 114.7, 115.2) at 3 s each.

### F6 — first flight log, LIRZ, 2026-09-27: the receiver was correct and heard nothing
`~/roastbeef/test-data/flightlog-20260927175640.0159.sqlite`,
table `bridgefloat` (18,649 rows, 14 min 20 s). **The first real flight
evidence in the project.** The daemon tuned 109.400 at t=34 s, walked
TUNING → ACQUIRING in 0.3 s, dropped to NO_SIGNAL at t=38.7 s and stayed
there. `vorradial` never appears in the log at all — it never changed from 0,
so no bearing was ever published.

| | this flight | real station (car, 109.400) | nominal |
|---|---|---|---|
| `voram` (30 Hz AM ×100) | **0.5** mean, max 2 | 27 | 30 |
| `vorsnr` | **2.6 dB** mean, max 13 | 38–55 dB | — |
| `vorsub` | 17.7 ± 0.7 | 17–22 | 30 |

The AM depth — the field that carries the bearing — is 60× below nominal.
`vorsub` is *not* evidence of a subcarrier: 0.164 is what that band measure
reads on noise alone (D7), which is why `sub_coh` exists.

**It is noise, not a weak signal.** The readings are flat against everything
that would modulate a real station: ground (parked 5½ min) vs airborne is
2.50 vs 2.70 dB, 0.50 vs 0.55, 17.95 vs 17.72; range held 9.3–11.6 nm,
altitude 724–2493 ft, the radial swung 241°→273° true, banks reached 51°.
Nothing responds. The 26 above-median samples are scattered in time, not
clustered at closest range. Geometry was good and the signal should have been
easy: radio horizon ~94 nm against a 10 nm range. (Station position assumed
from the README example, `PRU` 43.0959/12.5132 — the charted frequency is
still unverified, O20.)

**The platform was healthy**: the ADS-B dongle logged 33,686 ES messages and
4,644 traffic targets in the same window, CPU 32–38 °C.

**The safety property held.** This is failure mode F1 *not* happening: given
nothing, the receiver published nothing rather than a plausible wrong needle.
A2/A11/A26 did their job in the air, which is the one thing that had never
been tested where it matters.

Causes, after the config was confirmed:
- ~~`swap_iq`/offset mismatch (the D5/D8 trap)~~ **eliminated.** The config
  carries `swap_iq: false` with `tuner_offset_hz: −256000`, the correct D5
  pairing — and it proves which code flew: `dsp` holds `afc_threshold_hz`,
  `afc_tau_s` and `fm_estimator`, three keys the 1.0.0 schema rejects
  (`additionalProperties: false`). On 1.0.0 that config fails to load and the
  daemon exits 2, publishing nothing; the log shows 1,038 publishes. Code and
  config were the matched merged pair, and the calibration was live
  (`phase_sign +1`, `phase_offset_deg +2.12`), so A2 was not suppressing the
  radial either.
- ~~**Leading hypothesis: the wrong dongle.**~~ **Eliminated by A28**: index 0
  is the VOR antenna. rb-vor was on the right coax. ~~The leading hypothesis is
  now tuner-dependent spectral sense — the dongle is an **FC0012** and every
  convention here was measured on an **R820T**.~~ **Refuted by F8**: an FC0012
  with `swap_iq: false` decoded CMP. F6 is unexplained; noise floor, gain and
  terrain (F8's PRU shadow) remain.
- Still open: `gain_db` was 14.4 (A27 raises it), and whether 109.400 carries
  a station there at all (O20).
- **No IQ exists from this flight**: `record.enabled` was false. Note before
  enabling it — with `trigger: on_flag` and a flag raised continuously, the
  recorder writes a 61 MB capture as fast as the card accepts one, ≈12 GB over
  a flight this length against the 17 GB free. D6 bounds the rate, not the
  total (O18).

### F7 — flights 2026-11-14 and 11-20: broadcast FM overloads the VHF front end (2026-11-20)
Data: `../roastbeef/test-data/20261114/` (FC0012 at 19.2 dB, from the journal;
232 captures) and `../roastbeef/test-data/20261120/` (new dongle and antenna,
tuner and gain unrecorded; 34 of the 93 captures `vor.csv` names were copied,
pair them by size, not name). Analysis scripts lived in the session
scratchpad; the method is what matters.

**What decoded.** The 11-20 glide slope, 330.65 MHz, on the nav dongle shared:
SDM 0.775 / 0.778, tone SNR 48–51 dB, `gsstatus` 5, DDM ≈ +0.20 (fly up) with
the aircraft ~16.5 km south of LIRZ at ~2.4° elevation — sign consistent,
magnitude unverified (GS position and path angle unknown). **Two-frequency**:
course carrier +3.88 kHz, clearance −4.12 kHz 12 dB down; A41's search locked
the course carrier. First real data for O31/O36. Nothing else decoded on
either flight: VOR and localizer AM 0.007–0.009, carrier 1–7 dB over the floor
in a 125 Hz bin against 23 dB in the April car capture; the 11-14 glide slope
(FC0012) also buried.

**Fingerprints of the VHF noise** (raw ADC, per capture): RMS 37–75 counts,
clipping 0.2–12 % (11-14 VOR / 11-20 VOR); stationary, Gaussian, clipping not
clustered (not impulsive); flat across ±512 kHz; on 11-20 the same dongle at
the same gain gave **RMS 8 at 330 MHz against 75 at 109 MHz** (19 dB). A weak
(0.1–0.5 dB) modulation at **exactly 2.000 × engine revolution rate** in 97 %
of 195 captures (EMS `enginerpm`): four-cylinder firing or a two-blade
propeller, not separable here. Inside the noise, FM-demodulated, the **19 kHz
stereo pilot**: 3–6 dB VOR, 8 dB LOC (11-20), 12–15 dB LOC (11-14 10:43); none
at UHF, none in the car. Where the pilot was strong the noise was higher
(LOC 70–73 vs 57–59 counts). One FM-demodulated slice measures like programme
audio (low-band +9.3 dB vs +4.8 for noise; 2–8 Hz envelope share 0.37 vs 0.20).

**Simulated root causes**, each scaled to the observed level: bad antenna —
cannot reach it (adds no noise); ignition / alternator impulses — kurtosis in
the hundreds, clustered clipping, ragged spectrum: ruled out as the bulk;
cabin EMI on a poorly grounded coax — fits the statistics, not the pilot;
**broadcast FM intermodulation in the LNA** (FM 7–14 dB below saturation) —
fits every fingerprint, VHF-only, clean at the car's low gain, and predicts the
carrier back from ~1 to 16–20 dB with 6–10 dB less gain (IM falls 3 dB per dB,
the VOR 1). ~~"Lower gain alone won't help"~~ — said first in the session from
a test of ADC clipping only (which costs < 1 dB); wrong when the overload is
upstream of the ADC.

Not established: a transmitter's spurious emission in the band would also
carry the pilot and does not respond to receiver gain — the gain sweep
separates the two. Remedies: an 88–108 MHz band-stop at the dongle (checked
for loss at 108–112 and 329–335 MHz), a gain sweep (O19), and automatic gain
(A47). Also seen: after a daemon restart at 08:09:53 the ADC sat at 0.4 counts
with no carrier (cause not in the data; the journal of that run is needed),
the AFC wandered to +3…+66 kHz on noise on both flights (A25 says noise never
triggers it), and sidecars carry a frozen `utc` (the template's daemon-start
time), `tool_version 0.9.0`, and `gain_db` null — the last fixed by A47.


### F8 — flights 2026-11-28: the first real bearing, and it was mirrored (2026-11-28)
Data: `../roastbeef/test-data/20261128/` — `rb-vor/vor.csv`, 167 flag
captures (84 of 109.400, 26 of 110.800, 57 of 114.400),
`flightlog-20261128115049.0608.sqlite` (morning), `…142220.0165.sqlite`
(afternoon, back to Montemelino), journal `20261128.txt`. Dongle: the
**FC0012**, serial `stx:868:0` (a Stratux serial: rb-vor got it after 30 s
of `LIBUSB_ERROR_BUSY`), gain 19.2, `swap_iq` false, offset −256 kHz.
Analysis scripts in the session scratchpad; the method is what matters.

**Campagnano CMP, 111.40, 14:34:04–14:35:14 UTC** (21–23 nm, ~4400 ft):
TRACKING 5 s after the tune, AM 0.21–0.29, 30 Hz SNR 32–46 dB, deviation
450 Hz. RB-01 received `vorstatus 5`, `vorradial` 28–33. GPS puts the
aircraft on the **331–334° magnetic** radial (openAIP magvar 3.6°).
Published radial against GPS, 68 windows:

| model | mean residual | sd |
|---|---|---|
| `phase_sign +1` (flown) | +59° | 2.1°, drifting 61 → 56° |
| `phase_sign −1` | −3.8° | **0.86°**, flat |

GPS moved 330.7 → 333.9°; the published value moved 33 → 30. Only −1 fits
the trend. **PRU 109.40, 12:01:31–12:02:01** (15–18 nm, weak, correctly
flagged: carrier 17 dB over the floor per 62 Hz bin, AM 0.05–0.09):
replayed windows average 233° at −1 / +1.72 against GPS 230–227°, and 130°
at +1. Two stations, two geometries, one sign.

**Root cause: the generator.** `vor_gen.py` built the CVOR as
`cos(ωt + radial)` — the variable *leading* the reference. A real CVOR's
pattern rotates clockwise, so at azimuth θ its maximum arrives θ/360 of a
cycle after north: the variable *lags*. Generator and demodulator agreed
with each other and calibrated to +1, the O1 scenario to the letter; the
1.0.0 config inherited it and D8 mistook "flown" for "verified". The error
of a mirrored calibration is about twice the radial (minus ~2°), so it looks
right near 0° and 180° and is easy to miss on the ground.

**Fixed:** the generator now makes the variable lag (`cvor` −radial, `dvor`
FM +radial, `dvor-reversed` −radial). `vor_calibrate.py` gives **−1 /
+1.9589°** (discriminator; the two radials agree to 0.014°) and **−1 /
+0.6080°** (harmonic). The shipped config carries the flight value **−1 /
+1.72°**: the station/installation offset is −0.24°, against the +4.09° the
mirrored pair implied (the "offset" was mirror error). `docs/calibration.md`
had predicted this row: "≈ +1.97°, mirrored → phase_sign inverted". The
self-test now warns on any sign other than −1. Tests updated to the new
synthetic constant; A6's three-way check (CVOR = DVOR, reversed fails)
still holds. Caveats: one strong station over 70 s and 3° of radial; the
offset depends on the station's published declination. More stations
before treating +1.72 as better than ±2°.

**The other channels, all correctly NO_SIGNAL:**
- PRU 109.40 in the afternoon (10–16 nm, ~2000 ft, over Trasimeno): carrier
  2.6 dB over the floor, against 17 dB at 2900 ft on the same bearing in the
  morning. Terrain shadow from the hills west of Perugia (hypothesis).
- 114.40 "BOL" (8–16 nm): **no carrier at 114.400**; the only peak is at
  114.4145 MHz. The DB entry is `unconfirmed` (ourairports); check the AIP —
  Bolsena may be withdrawn. Afternoon ADC 58–65 counts RMS, 3–7 % clipping
  at 4400 ft: F7's overload again.
- 110.80 RMC at 48 nm, 2800 ft: carrier 8 dB, nothing decodable.

**Also:** the FC0012's sense is the R820T's (A28/O21 closed); its residual
frequency error is +1–2 ppm over the applied 9. The config now lists
`sdr.devices` (the FC0012 by its current serial, the 11-21 R820T by
`61935323`), so `stx:1090:0` can never be opened (handoff 2026-11-21 §2);
renaming `stx:868:0` with `rtl_eeprom` is still to do. The recorder wrote a
new, longer capture about every second while flagged: 6.6 GB for two flights
(O18 in practice). 10 overruns on 109.40 at 14:48–14:50.

Suite: 1121 collected, 1073 passed, 48 failed — the **same 48 that fail on
HEAD before this change**, all because the committed `config/rb-vor.json` is
the aircraft's (`loc`, `gs`, `record` enabled) while tests pin them off (Q9's
pattern). The three end-to-end tests that fake dongles now drop the shipped
`sdr.devices`, since those serials belong to the aircraft. Ruff clean;
self-test PASS with the station/installation offset reported as −0.24°.
**Not run:** anything on the Pi, and no flight with the corrected sign yet.


### F9 — flight 2026-11-29: localizer and VOR checked against GPS; thresholds lowered for a flight test (2026-11-29)
Data: `../roastbeef/test-data/20261129/` (`rb-vor/loc.csv`, `vor.csv`, 35
localizer and 79 VOR captures, `flightlog-20261129111104.0631.sqlite`).
FC0012 at 19.2 dB, calibration −1 / +1.72, discriminator. Every window was
replayed through `LocDemod` / `VorDemod` and compared with the GPS track.
Localizer timing is exact: a ring that is not full replays the logged tone
SNR to 0.00 dB.

**Localizer, IPE 110.95 (LIRZ ILS 01).** Tuned 11:18–11:20 only, 64 s of IQ.
The aircraft crossed the approach course 9.3 km from the localizer at 2680 ft
heading 285°. **Sense correct** (east of the centreline +, west −) and
**scale correct**: a fit gives full scale at 2.46° and the centreline 0.06°
off, against the nominal Cat I 2.41° (localizer placed 300 m beyond the stop
end: an assumption, which the fit confirms). Two-frequency localizer: the AFC
sits on −3.8 kHz in the clearance region and +3.6 kHz near the course, and
the DDM stayed right across the change. Peak tone SNR only 27 dB, against
50 dB for the glide slope on the same dongle at the same moment (F7's VHF
overload again; the GS read fly down, consistent with ~5° elevation).

| validity | valid / 124 | in-sector RMS / max, % FS | wrong side |
|---|---|---|---|
| 26 dB, SDM 0.20 (A37) | 6 | 9.3 / 17.8 | 0 |
| 20 dB, SDM 0.20 | 16 | 7.4 / 17.8 | 0 |
| 18 dB, SDM off | 18 | 8.2 / 17.8 | 0 |
| 6 dB, SDM off | 26 | 8.2 / 17.8 | 0 |

At 20 dB the SDM flag binds (SDM 0.14–0.15 at 20–22 dB tone SNR, as the
synthetic table predicts). With the SDM flag off, the tone-frequency
steadiness flag rejected every noise window (they reached 12.7 dB). **Limit
of the evidence:** 17 in-sector windows from one crossing, the weakest at
18.8 dB (16 % FS); everything below is clearance (pegged), which shows the
side, not the accuracy. The synthetic sweep's worst window at 20–22 dB is
44 % FS, a tail 17 windows would not show.

**VOR, PRU 109.40.** 324 windows from 42 captures. The calibration holds on
a second station: −0.70° mean residual (discriminator, +1.72); with the
harmonic estimator (D7) at +0.368 (= synthetic +0.6080 plus F8's −0.24)
**+0.08°**. Discriminator by AM depth: ≥ 0.12 RMS 3.5–4.9°, 0.105–0.12
5.3° (max 12.8°), 0.09–0.105 12.5° (max 23°); recovered deviation 100–220 Hz
against 480, i.e. the FM path below threshold (A25). With the shipped
estimator 0.35 was already the lowest safe `flag_am_threshold`. Harmonic,
through the real `QualityEstimator`: 0.35 → 42 valid windows, 2.6° RMS;
**0.17 (AM ≈ 0.05) → 96 valid, 2.9° RMS, max 9.5°, 0 % over 10°**. Below
AM 0.05 the raw windows are noise (0.03–0.05: 59° RMS) and only the
stability flag protects, so 0.17 is the floor.

**Changed for the next flight, at the owner's request (a flight test, not a
settled default):**
- `loc.quality.flag_snr_db` 26 → **12**, `loc.quality.flag_sdm` 0.20 →
  **0** (off). Below 18.8 dB nothing near the course was measured: watch for
  a wrong-side or jumping needle, and revert to 26 / 0.20 if one is seen.
  Windows between 12 and 26 dB score q_snr 0 and so publish DEGRADED
  (`locstatus` 4).
- `dsp.fm_estimator` **harmonic** — the D7 gate. Its remaining condition,
  acquisition / retune / relock through the state machine on a live dongle,
  is what this flight tests.
- `bearing.phase_offset_deg` 1.72 → **0.368** (must match the estimator,
  `docs/calibration.md`); `quality.flag_am_threshold` 0.35 → **0.17**.
  O17 (re-derive the A11 thresholds for the harmonic estimator) is answered
  for `q_am` only, on one station; `q_sub` still uses `sub_level`.

`tests/test_config.py` pins the new shipped calibration and estimator.
Suite 1121 passed; ruff clean; self-test PASS (station offset −0.24°).
~~**Not run:** anything on the Pi or in the air with these settings.~~ **Flown
2026-12-06 — see F10:** the harmonic estimator and −1 / +0.368 decoded three
more stations live, through retunes.

### F10 — flight 2026-12-06: the decoder was right; the "inverted" needle was the RB-01 plate (recorded 2026-12-08)
Data: `../roastbeef/test-data/20261206/` (five flight logs, one per boot;
journal `20261206.txt`). Config: F9's flight-test settings (harmonic, −1 /
+0.368). The owner reported that some VORs worked "but the direction shall be
inverted". Every published `vorradial` (bridgefloat) was compared with the
magnetic radial computed from GPS (declinations from roastbeef `vor.js`):

| station | range / alt | GPS radial | published − GPS | sd | sd if mirrored |
|---|---|---|---|---|---|
| FOL 115.75 | 17–18 nm, 5300 ft | 155–158° | +0.1° | 0.4° | 2.0° |
| RIM 116.20 | 17 nm, 5300 ft | 256–261° | +0.2° | 1.9° | 3.7° |
| CHI 114.10 | 1.9–7.6 nm, 2000 ft | **168° → 14°** | +1.4° | 1.3° | **82°** |

CHI settles it: passing 2 nm from the station swept the radial by 154°, and
the published value followed it the whole way (167/167, 138/140, 101/103,
75/78, 14/14). A mirrored decoder moves the opposite way, and a TO/FROM
confusion would be 180° off. **rb-vor is not to be inverted.** The
calibration now holds on five stations (CMP, PRU, FOL, RIM, CHI), and the
harmonic estimator (D7) worked live through acquisition and retunes, which was
the remaining condition of its gate. CEV 113.60 never decoded (NO_SIGNAL). The
afternoon PRU leg has no `vor*` keys in its flight log, and the Pi clock was the
fake 04-13 one (A24).

**The cause was in roastbeef.** `web/RB-01/addons/js/vor.js` passed the
radial itself as the HSI course angle. That drew it mirrored left–right,
ignored the aircraft's track, and mixed a magnetic radial with the true-track
card. Before F8, rb-vor published the mirrored bearing, so the two errors
cancelled. That only worked because the 11-28 CMP leg was flown on a track of
4–8°. A simulation running RB-01's real `hsiUpdate` gave a worst error of 178.7°
across 3456 radial × track × FROM/TO cases for the old plate, and 0.000° for the
fix. Fixed in roastbeef **#212** (`8b97b76f`): course = radial + magvar
(FROM) or its reciprocal (TO), drawn as track − course; the localizer arrow
also gains the magvar (~4°). Worth knowing: the plate's `vorto` is named
backwards (1 = FROM).

Lesson, beyond F8's: **judge the published value, not the display.** Two
compensating errors in different repositories looked like a working system
for two weeks. Nothing changes in rb-vor. **Not run:** a flight with the fixed
plate tracking a radial both TO and FROM.

---

## Open questions to the owner ~~(block M7 only)~~

| Q | Question | Interim default in code |
|---|---|---|
| ~~Q1~~ | ~~`vorsignal` 0–100 or 0/1?~~ | ~~0–100 internally, `publish.signal_scale: "percent"`~~ **Moot since A20**: `vorsignal` is not on the wire; `signal_scale` is a dead key. |
| Q2 | `vorradial` = radial FROM or bearing TO? | radial FROM, magnetic, `publish.bearing_ref: "from"` — still open (O4) |
| ~~Q3~~ | ~~Publish periodic @1 Hz or on-change + keepalive?~~ | ~~`periodic`, 1.0 s~~ **Decided by A20**: always on-change, `keepalive_s` 5 s. |
| Q4 | Are the `loc*` field names and the `locdev` sense of RB-VOR-IF v2.3 (+ = 150 Hz = fly left, % of full scale) what RB-01 should consume? | as written in v2.3 (A33) |
| Q5 | Which ILS stations go in the plate's list, with which front courses? | none until read from the AIP |
| Q6 | Is a ground capture near an ILS runway possible before the aircraft receiver is fixed, and where? | L7 waits (O23) |
| Q7 | Licence for this repo (the `LICENSE` TODO)? | no GPL code ported; the localizer was written from Annex 10 and measurement |
| Q8 | Phase B hides the VOR plate's deviation bar in VOR mode too: it was always drawn centred there (a constant 0, never a deviation), which looks like "on course". Keep it hidden? | hidden; the bar is drawn only for a localizer with `locstatus >= 4` |
| ~~Q9~~ | ~~`2cb8d0f` commits `loc.enabled: true` while a test pins false, so HEAD fails it; the working tree reverts to false, uncommitted. Commit the revert?~~ | **Decided by A48**: enabled, tests follow the config. |
| Q10 | With two dongles listed and the GS one busy (the radio), should the glide slope fall back to sharing the nav dongle? | no: GS shows NO SDR, LOC continues (D10) |
| Q11 | How are NAV / GS / radio dongles kept from Stratux's automatic assignment: a reserved serial prefix skipped by `configDevices()`? Which prefix? | plain serials in `sdr.devices`; H3 waits (O38) |
| Q12 | Should the RB-01 settings page edit `sdr.devices`? | file only |
| Q13 | Should the LOC / GS switch also arbitrate VOR/ILS against the SDR radio, replacing A30's first-come rule? | LOC ↔ GS only; A30 unchanged |
| Q14 | Field names and senses of RB-VOR-IF v2.4 (`gsdev` + = fly up, `gsselect`, `gsshared`) as RB-01 should consume them? | as written |
| Q15 | Which dongle and antenna will serve the glide slope in the aircraft — a third dongle on the VOR antenna through a splitter, or its own antenna? | none assumed; plan 9 step 1 decides (O33) |

## Open technical items

See `docs/open-items.md`. Nothing there is to be filled with a plausible value.

## Known drift (2026-09-11) — verified against the tree, not yet corrected

Listed so the next session does not rediscover it. None of these change a
bearing; all of them mislead a reader.

- ~~`README.md`: "frozen at v1.0", v1.0 payload, `vordir`/`vorsignal`
  wording; `RUN.md`, `docs/bench-test.md`, `docs/install.md`,
  `docs/test-report-template.md` on v1.0 vocabulary; docstrings in
  `quality.py`, `publisher.py`, `bearing.py`, `sdr.py`, `bridge_client.py`
  predating their amendments; dead `publish` keys required by the schema.~~
  All corrected 2026-09-11. (`docs/RB-VOR-IF-v1.0.md` *did* already carry a
  superseded banner — the first draft of this list was wrong about that.)
  Test count at the time of the first review: 527 collected, 527 passed
  (Python 3.14 / numpy 2.5 / scipy 1.18 in a scratch venv; the dev machine has
  no project deps installed).
- Still on v1.0 vocabulary, deliberately left: doc A §10 and its header "not
  yet implemented" (doc A is the frozen design baseline; amendments live
  here), `docs/cloud-schema.md` (the *solution log* legitimately keeps
  `vordir`/`vorsignal` columns — they are the internal record, not the wire),
  the `TRACKING: vorsignal 87` log line (internal score, still true).
- `record.trigger: "manual"` / `"always"` are valid in the schema and in doc
  A §11 but implemented nowhere (D6). Either implement `always` as a rolling
  capture or drop the two values from the schema; do not leave a config that
  claims to record continuously and does not.
- **Deployment is file-by-file** (`.vscode/sftp.json`, `uploadOnSave`): only
  files saved in the editor reach the Pi. The first self-test on the Pi after
  the 2026-09-11/12 work (run 2026-09-13) showed a mixed tree — a new
  `config/rb-vor.json` against an old schema (`Additional properties are not
  allowed ('afc_tau_s' …)`), and a new generator against an old demodulator
  (synthetic AM depth 0.001, deviation 50 Hz: the two disagreed on the carrier
  side, D5). Not a code defect; every script-made edit had simply never been
  uploaded. The self-test now checks `CARRIER_CONVENTION` in `vor_gen` and
  `dsp` against each other and names a mixed tree explicitly, and a schema
  "additional properties" rejection says the same. **Deploy with the whole
  tree** (SFTP: Sync Local → Remote, or rsync), never by saving files.
- Loose files in the root that are neither code nor docs: `stdout.txt`,
  `stderr.txt`, `new_Antenna_test.txt`, `test_dongle.py`, `vor_capture.sh`,
  `vor_capture_filename.sh`, `config/rb-vor - Copy.json`, and 118 MB of
  `captures/*.cu8`. They are the only field evidence there is (see the M10
  section), so they are not to be deleted — but they need a home
  (`field/<gps-date>/…`) and a sidecar each.
- `.vscode/sftp.json` holds the Pi's SSH password in clear text. The tree is
  not a git repository today; before it becomes one, that file goes in
  `.gitignore` and the password changes.
- `tests/`: 233 test functions across 13 files, **539 after parametrisation,
  539 passed in 1 min 27 s** with `tests/conftest.py` capping BLAS threads —
  the same suite took ~10 min without the cap (A23 on the dev machine).
  `docs/open-items.md` gained O13–O16; O16 is closed (F3).
