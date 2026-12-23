---
name: rb-vor-change
description: Take an rb-vor change from request to GitHub following the certification development process — issue first, then "interface and decision", "implementation" and "tests" commits referencing #N, checks run per commit, push, CI watch, issue updated and left open for the field check. Use whenever the user asks to fix, add or change something in rb-vor and then "open the issue, commit and push", or approves a proposed change with "yes"/"proceed", and for config changes before a flight test.
---

# rb-vor change workflow

The normative text is `docs/development-process.md`. Read it if this is the first change
of the session. This skill is the short operational form, with the traps found in
practice. Issues #8, #9 and #10 are the worked examples (`git log --oneline`).

## 0. Ground truth first (CLAUDE.md D8)

```bash
git status && git log --oneline -5 && git fetch -q && git status -sb
```

Do not edit a tree whose relation to HEAD is unknown. Files *deleted* relative to HEAD
mean the tree is stale.

## 1. Understand, then propose; act when approved

- Reproduce or measure before changing anything. In this project the first hypothesis has
  often been wrong (A22, A28, F8, the A50 "not the cause" section). Write down what was
  checked and ruled out.
- The user usually describes the symptom as numbered steps (e.g. "1) SDR free 2) VOR
  engage 3) VOR OFF 4) SDR not free"). Turn exactly that into a regression test that
  fails on the old code.
- If the change touches the bearing / DDM / publish path and must not move it, take the
  fingerprint **now**, before the first edit (skill `rb-vor-fingerprint`).
- When the user says "yes, open the issue, commit and push", that authorises the whole
  flow below for that change only.

## 2. Issue (before any commit)

`gh` is installed and authenticated as `xiaprojects`. Write the body to the scratchpad and
create the issue:

```bash
gh issue create --label <enhancement|bug|documentation> --title "<what the receiver must do>" --body-file "$SCRATCH/issue.md"
```

The body has four sections: Requirement / Acceptance criteria (always: the safety property
`*status < 4` on failure, whether the wire changes, whether the bearing path is touched
and how that is proved) / Architecture / Process checklist (the field-check line is
concrete: dongle, place, and the truth it is judged against).

## 3. Commits, straight to main, one per step

| Step | Files | Message |
|---|---|---|
| Architecture | `CLAUDE.md` (next free A*n*/D*n*/F*n*), `docs/open-items.md`, a new `docs/RB-VOR-IF-v<x.y>.md` if the wire changes, plus `IF_VERSION` | `<Feature>: interface and decision #N` |
| Implementation | `rbvor/`, `schema/`, `config/`, `tools/`, `README.md`, `RUN.md`, `CHANGELOG.md` (`Unreleased`) | `<Feature>: implementation #N` |
| Tests | `tests/`, `tools/mock_bridge.py`, `docs/*sweep*.md` | `<Feature>: tests #N` |

- The commit body is a few lines on *what* and *why*, ending with the attribution line from
  the system reminder (currently `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`).
- `git add` named files only. Never add `.vscode/sftp.json`, captures, flight logs or
  loose root evidence files.
- Find the next amendment number with `grep -n '^### A[0-9]' CLAUDE.md | tail -3`.
  Numbers are not in file order (A26 sits after A28), so check them all. Superseded text
  is struck through (`~~…~~`) with a pointer to what replaced it, never deleted.
- Every CLAUDE.md entry ends with what was **not run** (Pi, real dongle, flight).

## 4. Checks

```bash
PY=~/.cache/rbvor-venv/bin    # or .venv/bin if it exists
$PY/ruff check .              # CI lints the WHOLE repo, including .claude/
$PY/pytest -p no:cacheprovider > "$SCRATCH/pytest.txt" 2>&1; echo rc=$?   # -q is in pyproject: judge by rc
$PY/python -m rbvor --self-test
```

- Each commit must pass alone. Check the implementation commit in a worktree **outside
  /tmp** (/tmp has a quota), e.g. `git worktree add ~/.cache/rbvor-wt HEAD`. If it
  cannot pass without its tests (`test_packaging.py` / `test_gs_docs.py` pin docs against
  code), merge the two commits and say so on the issue.
- Suite takes about 2 min. Run it in the background and report the count (1139 at #9).
- CI is Python 3.11 (`~/.local/bin/python3.11`). Test there when the language version
  matters.

## 5. Push and close the loop

```bash
git push origin main
gh run list -L 1 && gh run watch <id> --exit-status
gh issue edit N --body-file "$SCRATCH/issue.md"     # tick Architecture/Implementation/Tests
gh issue comment N --body "<commits, test count, CI link, fingerprint verdict>"
```

**Leave the issue open**: the field check and deploy are the user's (on the bench or in
the aircraft). Tell them the concrete field check, and which journal line decides it.

## Do not

- Change a threshold, weight or calibration constant without a named measurement. A
  flight-test value the user asks for is allowed, recorded as such with its revert
  condition (F9).
- Deploy by saving files over SFTP. Deployment is from a tag, the whole tree.
- Fix roastbeef / RB-01 from here. Send the finding to the roastbeef session or the user.
  Roastbeef agents do not commit or open issues unless their own user asks.
