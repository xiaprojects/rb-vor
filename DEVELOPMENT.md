# rb-vor: VOR, localizer and glide slope receiver

Python 3.11 with numpy, on an RTL-SDR dongle. Guides: `CLAUDE.md` (decisions and measurements),
`docs/development-process.md`, `docs/bench-test.md`.

This repository owns this page: update it in the same pull request as the change that makes it wrong. The steps and rules
common to all projects are in the [RB-Avionics tutorial](https://github.com/xiaprojects/rb-platform/blob/main/docs/tutorial/README.md).

## Development box

**Needs:** Python 3.11 or later. No dongle.

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/ruff check .
.venv/bin/pytest                          # some minutes
.venv/bin/python -m rbvor --self-test
```

**Try it without a station:** a synthetic signal through the real code.

```bash
.venv/bin/python tools/vor_gen.py --radial 137 --seconds 30 --snr-db 25 -o /tmp/bench
.venv/bin/python tools/vor_replay.py /tmp/bench.cu8
```

A fresh clone has no calibration, so the residual it prints is not near zero. It must be the same before and after your change.
To see true radials, calibrate first: stage 2 of `docs/bench-test.md`.

**A change that must not move a bearing proves it.** Take the fingerprint of the published values before and after, as in
`docs/development-process.md`, and put the result in the pull request.

## Bench

**Needs:** a Raspberry Pi 5, a dongle, an FM band-stop filter (88 to 108 MHz), a horizontal V-dipole, and a VOR within range or
the synthetic signal.

`docs/bench-test.md` is the procedure, in ten stages, about an hour. The stages that decide:

| Stage | Passes when |
|---|---|
| 1 self-test on the Pi | every line `PASS`; only the calibration may be `WARN` |
| 3 dongle | `sudo -u rb-vor rtl_test -t` names the tuner |
| 6 live decode, ten minutes | `TRACKING`, `overruns` 0, `read_errors` 0 |
| 7 calibration | the radial agrees with the one computed from the chart for your position |
| 9 service | ten minutes without a watchdog restart |

Then your own change, and always: pull the dongle while it tracks. The status must leave the valid values
(`vorstatus` 4 and 5), RB-01 shows the flag, and it comes back when the dongle does.

Fill in `docs/test-report-template.md`, and leave out the registration and the operator.

## Flight

1. First the car (stage 8): a loop around the station gives the antenna's error against direction.
2. In flight: a radial inbound, one outbound, and a full slow turn at one place. Note the GPS track in UTC. For the
   localizer and glide slope, fly the approach visually, in good weather, on the aircraft's own instruments.
3. Record IQ with `tools/vor_capture.py`, so that a fault can be repeated on a desk.
4. Compute the residual against GPS and the charted station position. Date the record by GPS, not by the clock of the Pi.

It is supplemental equipment for day VFR: never use it to navigate during the test.

## Watch out

- On any failure it publishes nothing usable. A plausible wrong needle is the worst result.
- A threshold or a calibration value changes only from a measurement, named in `CLAUDE.md`.
- A new version of the wire format is a new file `docs/RB-VOR-IF-v<x.y>.md`.
- It may share its dongle with `rb-sdr-radio`: test both together in `roastbeef/test/integration`.
