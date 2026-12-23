---
name: rb-vor-fingerprint
description: Prove that an rb-vor change did not move a bearing, DDM or decoded value, by hashing every observation of the real capture and of synthetic VOR / localizer / glide-slope signals before and after the edit. Use whenever an issue says the bearing, DDM, DSP or publish path must stay untouched, before refactors of dsp.py / loc.py / gs.py / record.py / the generators, or when the user asks to "prove nothing changed".
---

# Decode-path fingerprint (CLAUDE.md A33 / A39 method)

`docs/development-process.md` requires that "a change that must not move a bearing proves
it". Earlier sessions rewrote this script from scratch in the scratchpad each time. It now
lives here.

## Use

From the repository root, with the project venv (see the `rb-vor-dev-environment` memory;
on this machine `~/.cache/rbvor-venv/bin/python`, or `.venv/bin/python` if one exists):

```bash
PY=~/.cache/rbvor-venv/bin/python
S=.claude/skills/rb-vor-fingerprint/scripts/fingerprint.py
$PY $S > "$SCRATCH/fp-before.json"        # BEFORE the first edit
# ... make the change ...
$PY $S --compare "$SCRATCH/fp-before.json" # exit 0 = IDENTICAL, 1 = differs
```

The run takes about 20 s. It covers:

| case | what |
|---|---|
| `capture/default`, `pre-A25`, `2s`, `harmonic` | `captures/capture_20260413T195020Z_109400.cu8` through `VorDemod` under four DSP settings |
| `synthetic/vor` | radial 137°, 20 dB, seed 0 |
| `synthetic/loc` | DDM +0.0775, 20 dB |
| `synthetic/gs` | DDM +0.0875 at +16.75 kHz carrier offset (exercises the A41 search) |

## Rules

- Take the "before" **before any edit**, on the same machine and venv. Hashes are not
  portable across numpy/scipy builds; the issue records the *method* and the verdict, not
  the hashes.
- The capture is gitignored, so it is missing in a `git worktree` / `git archive`. The
  script then skips the capture cases with a warning. Run the fingerprint in the main
  tree.
- **Not covered: published payloads through `Controller`** (A39 had nine fingerprints;
  this script has seven). If the change touches `controller.py`, `publisher.py` or
  quality gating, also hash the payloads. Drive a `Controller` with a fake publisher that
  records every `publish(...)` call (see `tests/test_statemachine.py` /
  `tests/test_loc_controller.py` for how tests build one). Feed it the synthetic
  VOR / LOC observations above with loc on and off. Then hash `repr()` of the recorded
  payloads.
- Any `DIFFERS` is either a defect or a deliberate change. If it is deliberate, it needs
  its own measured justification in CLAUDE.md, never "close enough".
- Record on the issue: "fingerprint (A33 method, 7 cases) identical before/after".
