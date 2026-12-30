# Listening to the VOR: the Morse identifier

Status: **option A built 2026-12-30, not yet heard on a sound card** (`CLAUDE.md` A52; the
bridge keys are in `RB-VOR-IF-v2.5.md`, which wins over this page). Requirement: `rb-platform`
`requirements/RBP-003-vor-ident-audio.md`. Purpose: the pilot hears the identifier and knows the
needle is on the right station.

## What exists

- `dsp.py` already computes `audio = (env - carrier) / carrier` at 32 kHz. The 1020 Hz identifier
  and the voice are in it, before the filters that keep only the bearing tones.
- `rb-sdr-radio` already plays a VOR's identifier and voice from 108 MHz, and has the audio
  output: an `aplay` child process, volume, non-blocking writes. But one dongle does one job at a
  time (its lease with rb-vor), so using it means losing the bearing while listening.
- `rbvor/ident.py` is a placeholder for automatic decoding. `tools/vor_gen.py --ident` makes a
  test signal.
- The RB-01 VOR list (roastbeef `web/RB-01/addons/js/vor.js`) already holds the letters of each
  station.

## Choice

| Option | Bearing while listening | Work | |
|---|---|---|---|
| A. Tap the envelope in rb-vor and play it | yes | small, new audio output here | **proposed** |
| B. Tune rb-sdr-radio to the VOR | no with one dongle; yes with two | none | works today as a workaround |
| C. Send the audio to the browser | yes | streaming, delay, browser rules on sound | later |

## Design of A

    envelope audio, 32 kHz ─▶ band-pass 300–3000 Hz (voice) or 1020 ± 100 Hz (ident)
                           ─▶ 16 kHz ─▶ limiter ─▶ volume ─▶ bounded queue ─▶ aplay

- The 9960 Hz subcarrier and the 30 Hz tone must be filtered out, or they cover the Morse.
- The bearing path is not touched: a copy of the block goes to the queue. If the queue is full
  the audio block is dropped, never the bearing.
- Copy `audio.py` from rb-sdr-radio with its header and tests rather than writing a new one. If a
  third repository needs it, make it a shared package.
- Bridge keys, in the next RB-VOR-IF version, numbers only: command `voraudio` (0 off, 1 ident,
  2 voice) and `vorvolume` (0–100); status `voraudioactive`. Off at start, off when the
  frequency changes to 0, off on a lost dongle.
- Localizers carry an identifier too. Same path from the LOC envelope, as a second step.
- One sound card can be in use by rbvoice, the radio and Chromium. Use the shared `default` device
  (`dmix`, see rbvoice `asoundrc`), not `plughw`. An open error is a state on the page, not a
  fault of the receiver.

## On the RB-01 page

A LISTEN button with the volume, and beside the needle the expected identifier in letters and
Morse (`CMP  -.-. -- .--.`). No "identified" lamp: the pilot compares. A station that transmits no
identifier may be under maintenance: say so in the manual.

## Tests

- `vor_gen.py --ident TST`: the audio contains 1020 Hz keyed at the right times, and the 30 Hz and
  9960 Hz tones are at least 40 dB down.
- The bearing output is bit-identical with audio on and off, on the synthetic files and on
  the recorded captures.
- `aplay` missing, busy or killed: bearing unaffected, status correct.
- Processor time on the Pi with audio on (open items O13 and O28).
- Bench or flight: hear a real station and compare with the published identifier.

## Later: automatic decoding

`decode_ident()` on the 1020 Hz envelope, published only when the same letters came twice in a row,
and shown as "heard", next to "expected". Not before the audio has been checked on real stations.
