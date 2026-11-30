# Development process

Every change goes through the same steps, in order:

**Requirement → Architecture → Implementation → Automation test → Field check → Deploy**

GitHub records each step: the requirement is an issue, and each later step is a commit
that refers to it. `CLAUDE.md` records *why* (amendments A*n*, decisions D*n*, field
findings F*n*), the issue records *that* each step was done and where. Together they
are the traceability record the certification will ask for: from a requirement to the
code that meets it, the test that proves it, and the evidence from the aircraft.

Issue #5 (automatic gain) is the worked example of the first steps.

## 0. Before anything: know what tree you are on

The repository is the only source of truth (`CLAUDE.md` D8).

```bash
git status
git log --oneline -5
git fetch && git status -sb      # behind origin? pull before editing
```

Nothing is edited on a tree whose relation to `HEAD` is unknown. A tree that shows files
*deleted* relative to `HEAD` is not clean, it is stale.

## 1. Requirement: open an issue first

Open the issue before any commit, even when the code already exists in the working tree.

```bash
gh issue create --label enhancement --title "<what the receiver must do>" --body-file issue.md
```

Labels: `enhancement` for new behaviour, `bug` for a fault, `documentation` for docs only.

The body has four sections:

```markdown
## Requirement
What must happen and who needs it (the pilot, RB-01, the builder). No solution here.

## Acceptance criteria
- Testable statements: thresholds, timings, what must NOT happen.
- Always include:
  - the safety property: on any failure the receiver publishes nothing usable rather
    than a plausible wrong needle (`vorstatus` / `locstatus` / `gsstatus` < 4);
  - whether the wire changes (RB-VOR-IF version, new or changed keys);
  - whether the bearing / DDM path is touched. If it must not be, say how that is
    proved (fingerprint, below).

## Architecture
Which modules own what (pure policy in `controller.py` / `sdr.allocate` / `freqrules`,
I/O in `__main__.py`, `sdr.py`, `bridge_client.py`, `publisher.py`), which documents
change, and what stays out of scope (an open item O*n* in `docs/open-items.md`).

## Process
- [x] Requirement (this issue)
- [ ] Architecture
- [ ] Implementation
- [ ] Automation test
- [ ] Field check: <the concrete test on a real dongle, bench or flight, and the truth it is judged against>
- [ ] Deploy
```

Use the issue number (`#N`) in every commit that follows.

## 2–4. One commit per step, straight to main

| Step | Files | Message |
|---|---|---|
| Architecture | `docs/RB-VOR-IF-v<x.y>.md` (a **new file** per wire version; older versions are kept), `rbvor/__init__.py` `IF_VERSION`, `CLAUDE.md` (amendment or decision), `docs/open-items.md`, the plan document if there is one (`docs/*-plan.md`) | `<Feature>: interface and decision #N` |
| Implementation | `rbvor/`, `schema/`, `config/`, `tools/` (except the mock bridge), `README.md`, `RUN.md`, `CHANGELOG.md` (an `Unreleased` entry) | `<Feature>: implementation #N` |
| Automation test | `tests/`, `tools/mock_bridge.py`, sweep results in `docs/*sweep*.md` | `<Feature>: tests #N` |

`docs/rb-vor-architecture.md` (doc A) and `docs/rb-vor-implementation-plan.md` (plan A)
are the frozen baseline: they are not edited, they are amended in `CLAUDE.md`.

Rules:

- **Each commit must pass on its own.** After the implementation commit, run the checks
  in a throwaway worktree of that commit before the tests are committed:

  ```bash
  git worktree add /tmp/wt HEAD
  (cd /tmp/wt && ../rb-vor/.venv/bin/ruff check . && ../rb-vor/.venv/bin/pytest -p no:cacheprovider)
  git worktree remove --force /tmp/wt
  ```

  A worktree has none of the gitignored `captures/*.cu8`, which is the point: CI does not
  have them either. If the implementation fails without its tests (for example
  `tests/test_packaging.py` or `tests/test_gs_docs.py` sees the schema, config or
  interface document differ from the code), merge the implementation and tests commits
  into one, and say so on the issue.
- Before pushing, run all three locally:

  ```bash
  .venv/bin/ruff check .
  .venv/bin/pytest                  # -q is in pyproject.toml: judge by the exit code
  .venv/bin/python -m rbvor --self-test
  ```

  `.venv` is created with `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`.
  CI runs Python 3.11; test on 3.11 when a change depends on the language version.
- **A change that must not move a bearing proves it.** When the issue says the bearing,
  DDM or publish path is untouched, take a fingerprint before the first edit and again
  at the end: SHA-256 over every observation field of the real capture under the DSP
  settings in use, plus a synthetic VOR, localizer and glide slope, and over every
  published payload through the controller (the method of `CLAUDE.md` A33 and A39).
  Record on the issue that they are identical. The hashes are not portable across numpy
  builds; the method is what is recorded.
- **A calibration constant, threshold or weight is changed only from measurement**, and
  the measurement is named in `CLAUDE.md` (sweep, capture, flight). A value that is a
  judgement is written down as a judgement.
- Commit only the files of this change. Anything unrelated gets its own issue. Never
  commit `.vscode/sftp.json`, captures or flight logs.
- A step with nothing to change (a bug fix with no interface change, for example) is
  skipped, and the issue says so.
- Superseded statements in `CLAUDE.md` are struck through, never deleted.

## After pushing

```bash
git push origin main
gh run watch <run id> --exit-status      # CI: ruff + pytest on Python 3.11, no hardware
```

Then update the issue:

1. Edit the body to tick Architecture, Implementation and Automation test.
2. Comment with the commit hashes, the test count, and the link to the green CI run.
3. **Leave the issue open** until the field check and deploy are done.

## Field check

Run the test written in the checklist on real hardware: on the bench (`--freq … --dry-run`,
`docs/bench-test.md`), on the ground, or in flight. Record on the issue:

- the dongle (tuner type and serial), the antenna, the config commit, where and when
  — **dated by GPS, never by the Pi's clock** (`CLAUDE.md` A24);
- what was observed, **against an independent truth**: a GPS track and the charted
  station position for a radial or a localizer deviation, a known signal for a level.
  "Working well" is not evidence; a residual against GPS is (`CLAUDE.md` F8);
- where the data is (`../roastbeef/test-data/<date>/`).

Write the finding into `CLAUDE.md` as an F*n* entry, close or update the open items it
answers in `docs/open-items.md`, and update the "not run" caveats of the amendment that
introduced the change.

## 5. Deploy

Only when it has been decided, usually after the field check:

1. Bump the version in `pyproject.toml` and `rbvor/__init__.py`, and the OTA counter in
   `ota/rbvor.version`, and turn the `Unreleased` entries of `CHANGELOG.md` into the
   version, in one commit: `Release <version> #N`.
2. Tag `v<version>` and create a GitHub release that links the issue.
3. Deploy **from that tag**, the whole tree: `git checkout v<version>` on the Pi, or a
   `git archive` of it. Never by saving files over SFTP (`CLAUDE.md`, known drift).
   Run `python3 -m rbvor --self-test` on the Pi and keep its output on the issue.
4. Build the OTA package on the Pi with `ota/create_ota_package.sh`.
5. Tick Deploy and close the issue.

A config change for a flight test (thresholds lowered, an estimator switched, as `CLAUDE.md`
F9) is a change like any other: its own issue, its commit, its field check, and the
revert condition written on the issue before the flight.

## Pull requests

The default is direct commits to main. When a change is to be reviewed first, use a branch
`feature/<N>-<slug>` and a pull request whose description says `Closes #N`; the same
commits and checks apply.
