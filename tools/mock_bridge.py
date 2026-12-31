#!/usr/bin/env python3
"""Mock RB-Avionics bridge: WebSocket state feed plus a REST sink.

Reference: implementation plan M7 (T5, T6).

Stands in for the real bridge so the daemon can be exercised end to end without
one, including the failure paths that are hard to produce on demand: dropped
connections, HTTP 500s, and a slow endpoint.

    ./mock_bridge.py --script "109.4@0,113.35@8,null@16" --port 8099
    ./mock_bridge.py --fail-rate 0.3 --slow 1.5
    ./mock_bridge.py --script "109.4@0,109.5@8,0@16"     # VOR, localizer, OFF

Validates RB-VOR-IF v2.2 payloads, v2.3 ones (the six loc* keys, sent when
the receiver has loc.enabled) and v2.4 ones (plus the seven gs* keys, with
gs.enabled). Like RB-01, OFF may be posted as 0.

The pilot's LOC / GS switch (v2.4, CLAUDE.md A44) is scripted as `gs=<0|1>`:

    ./mock_bridge.py --script "109.5@0,gs=1@10,gs=0@20"   # ILS, then GS, then LOC
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import random
import time
from pathlib import Path

from aiohttp import web

RECEIVED: list[dict] = []


def parse_script(text: str) -> list[tuple[float, float | None]]:
    """`"109.4@0,113.35@8,null@16"` -> [(0.0, 109.4), (8.0, 113.35), (16.0, None)].
    `gs=` items are the pilot's switch and are left to `parse_gs_script`."""
    out = []
    for item in filter(None, (x.strip() for x in text.split(","))):
        if item.lower().startswith("gs="):
            continue
        value, _, when = item.partition("@")
        freq = None if value.lower() in ("null", "none", "") else float(value)
        out.append((float(when or 0.0), freq))
    return sorted(out)


def parse_gs_script(text: str) -> list[tuple[float, int]]:
    """`"109.5@0,gs=1@10,gs=0@20"` -> [(10.0, 1), (20.0, 0)]."""
    out = []
    for item in filter(None, (x.strip() for x in text.split(","))):
        if item.lower().startswith("gs="):
            value, _, when = item[3:].partition("@")
            out.append((float(when or 0.0), int(value)))
    return sorted(out)


def _scripted(script, now, default):
    cur = default
    for when, v in script:
        if when <= now:
            cur = v
    return cur


async def ws_handler(request: web.Request) -> web.WebSocketResponse:
    ws = web.WebSocketResponse(heartbeat=10)
    await ws.prepare(request)
    script = request.app["script"]
    period = request.app["period"]
    print(f"  [ws] client connected; script has {len(script)} step(s)")
    t0 = time.monotonic()
    idx = 0
    current: float | None = None
    track = 0.0
    try:
        while not ws.closed:
            now = time.monotonic() - t0
            while idx < len(script) and script[idx][0] <= now:
                current = script[idx][1]
                print(f"  [ws] t={now:5.1f}s  vorfreq -> {current}")
                idx += 1
            track = (track + 3.0) % 360.0
            state = {"vorfreq": current, "gpsTrack": round(track, 1),
                     "vorradial": 0, "vorsnr": 0, "voram": 0, "vorstatus": 0,
                     "vorsub": 0, "vorfreqactive": 0}
            gs_script = request.app.get("gs_script") or []
            if gs_script:
                state["gsselect"] = _scripted(gs_script, now, 0)
            await ws.send_str(json.dumps(state))
            await asyncio.sleep(period)
    except (ConnectionResetError, asyncio.CancelledError):
        pass
    print("  [ws] client gone")
    return ws


async def state_handler(request: web.Request) -> web.Response:
    """Answers the read the daemon makes on connect (CLAUDE.md A31). Unlike
    RB-01 this socket re-asserts `vorfreq` every period anyway, so only the
    pilot's switch is reported, when one is scripted (v2.4)."""
    gs_script = request.app.get("gs_script") or []
    if not gs_script:
        return web.json_response({})
    now = time.monotonic() - request.app["t0"]
    return web.json_response({"gsselect": _scripted(gs_script, now, 0)})


async def update_handler(request: web.Request) -> web.Response:
    app = request.app
    if app["slow"]:
        await asyncio.sleep(app["slow"])
    if app["fail_rate"] and random.random() < app["fail_rate"]:
        print("  [rest] injected failure -> 500")
        return web.Response(status=500, text="injected failure")
    try:
        body = await request.json()
    except Exception:
        return web.Response(status=400, text="not JSON")

    problems = validate(body)
    RECEIVED.append(body)
    flag = "  <-- " + "; ".join(problems) if problems else ""
    print(f"  [rest] {json.dumps(body)}{flag}")
    return web.json_response({"ok": not problems})


VOR_KEYS = {"vorradial", "vorsnr", "voram", "vorstatus", "vorsub", "vorfreqactive"}
#: RB-VOR-IF v2.3 (CLAUDE.md A33): present, all six, exactly when the receiver
#: has loc.enabled; absent otherwise.
LOC_KEYS = {"locstatus", "locdev", "locddm", "locsdm", "locsnr", "locfreqactive"}
#: RB-VOR-IF v2.4 (CLAUDE.md A44): present, all seven, exactly when the receiver
#: has gs.enabled (which requires loc.enabled); absent otherwise.
GS_KEYS = {"gsstatus", "gsdev", "gsddm", "gssdm", "gssnr", "gsfreqactive", "gsshared"}
#: RB-VOR-IF v2.5 (RBP-003): never in the same POST as the keys above.
AUDIO_KEYS = {"voraudioactive", "voraudio"}
#: The 40 glide-path channels, kHz: 329150..335000 on a 150 kHz grid.
GS_CHANNELS = frozenset(range(329_150, 335_001, 150))


def validate(body: dict) -> list[str]:
    """Every deviation of one POST body from RB-VOR-IF v2.2 to v2.6 section 3."""
    problems = []
    keys = set(body)
    if "vorheartbeat" in keys:                  # v2.6: a POST of its own
        if keys != {"vorheartbeat"}:
            problems.append(f"vorheartbeat is not alone: {sorted(keys)}")
        v = body["vorheartbeat"]
        if type(v) is not int or not 0 <= v <= 999:
            problems.append(f"vorheartbeat {v!r} not an integer 0..999")
        return problems
    if keys and keys <= AUDIO_KEYS:             # v2.5: a POST of its own
        if body.get("voraudioactive", 0) not in range(5):
            problems.append(f"voraudioactive {body['voraudioactive']} not in 0..4")
        # a replay on the bench announces how it was started (IF v2.6 section 2.7)
        if body.get("voraudio", 0) != 0 and not body.get("voraudioactive"):
            problems.append("the receiver may only write 0 to voraudio")
        return problems
    if GS_KEYS & keys:
        expect = VOR_KEYS | LOC_KEYS | GS_KEYS
    elif LOC_KEYS & keys:
        expect = VOR_KEYS | LOC_KEYS
    else:
        expect = VOR_KEYS
    if keys != expect:
        problems.append(f"payload keys are {sorted(body)}, expected "
                        f"{sorted(expect)} exactly (v2.2 six, v2.3 twelve or v2.4 "
                        "nineteen)")
    for k in expect:
        if k in body and not isinstance(body[k], int):
            problems.append(f"{k} is {type(body[k]).__name__}, expected int")
    if isinstance(body.get("vorradial"), int) and not 0 <= body["vorradial"] <= 359:
        problems.append(f"vorradial {body['vorradial']} out of range 0..359")
    if isinstance(body.get("vorsnr"), int) and not 0 <= body["vorsnr"] <= 120:
        problems.append(f"vorsnr {body['vorsnr']} out of range 0..120 dB")
    if isinstance(body.get("voram"), int) and not 0 <= body["voram"] <= 100:
        problems.append(f"voram {body['voram']} out of range 0..100 (AM x100)")
    if isinstance(body.get("vorstatus"), int) and body["vorstatus"] not in range(6):
        problems.append(f"vorstatus {body['vorstatus']} not in 0..5")
    if isinstance(body.get("vorsub"), int) and not 0 <= body["vorsub"] <= 100:
        problems.append(f"vorsub {body['vorsub']} out of range 0..100 (SUB x100)")
    if isinstance(body.get("vorfreqactive"), int) and body["vorfreqactive"] != 0 \
            and not 108000 <= body["vorfreqactive"] <= 118000:
        problems.append(f"vorfreqactive {body['vorfreqactive']} not 0 or in "
                        "108000..118000 kHz (VOR airband)")
    for k in LOC_KEYS & set(body):
        if not isinstance(body[k], int) or isinstance(body[k], bool):
            problems.append(f"{k} is {type(body[k]).__name__}, expected int")
    if not problems and set(body) >= LOC_KEYS:
        ls, dev, lf = body["locstatus"], body["locdev"], body["locfreqactive"]
        if ls not in range(6):
            problems.append(f"locstatus {ls} not in 0..5")
        if not -100 <= dev <= 100:
            problems.append(f"locdev {dev} out of range -100..100")
        if dev != 0 and ls < 4:
            problems.append(f"locdev {dev} with locstatus {ls}: must be 0 unless usable")
        if not 0 <= body["locsdm"] <= 100:
            problems.append(f"locsdm {body['locsdm']} out of range 0..100")
        if not 0 <= body["locsnr"] <= 120:
            problems.append(f"locsnr {body['locsnr']} out of range 0..120 dB")
        if lf != 0 and not (108100 <= lf <= 111950 and (lf // 100) % 2 == 1):
            problems.append(f"locfreqactive {lf} not 0 or a localizer channel")
        if lf and body["vorfreqactive"]:
            problems.append("vorfreqactive and locfreqactive both non-zero: one mode at a time")
        if lf and any(body[k] for k in VOR_KEYS):
            problems.append("on a localizer channel every vor* field must be 0 (v2.3 3.8)")
        if not lf and ls:
            problems.append(f"locstatus {ls} with locfreqactive 0")
    for k in GS_KEYS & set(body):
        if not isinstance(body[k], int) or isinstance(body[k], bool):
            problems.append(f"{k} is {type(body[k]).__name__}, expected int")
    if not problems and set(body) >= GS_KEYS:
        problems += _validate_gs(body)
    return problems


def _validate_gs(body: dict) -> list[str]:
    """The v2.4 cross-field rules (CLAUDE.md A44)."""
    problems = []
    gs, dev, gf, sh = body["gsstatus"], body["gsdev"], body["gsfreqactive"], body["gsshared"]
    lf = body["locfreqactive"]
    if gs not in range(6):
        problems.append(f"gsstatus {gs} not in 0..5")
    if not -100 <= dev <= 100:
        problems.append(f"gsdev {dev} out of range -100..100")
    if dev != 0 and gs < 4:
        problems.append(f"gsdev {dev} with gsstatus {gs}: must be 0 unless usable")
    if not 0 <= body["gssdm"] <= 100:
        problems.append(f"gssdm {body['gssdm']} out of range 0..100")
    if not 0 <= body["gssnr"] <= 120:
        problems.append(f"gssnr {body['gssnr']} out of range 0..120 dB")
    if sh not in (0, 1):
        problems.append(f"gsshared {sh} not 0 or 1")
    if gf != 0 and gf not in GS_CHANNELS:
        problems.append(f"gsfreqactive {gf} not 0 or a glide-path channel")
    if not gf and gs:
        problems.append(f"gsstatus {gs} with gsfreqactive 0")
    if gf and body["vorfreqactive"]:
        problems.append("vorfreqactive and gsfreqactive both non-zero")
    if gf and any(body[k] for k in VOR_KEYS):
        problems.append("with a glide path tuned every vor* field must be 0")
    if sh and gf and lf:
        problems.append("gsshared 1 with locfreqactive and gsfreqactive both non-zero: "
                        "one receiver hears one of them")
    if sh and body["vorfreqactive"]:
        problems.append("gsshared 1 on a VOR channel")
    return problems


async def dump_handler(request: web.Request) -> web.Response:
    return web.json_response(RECEIVED)


def build(args) -> web.Application:
    app = web.Application()
    app["script"] = parse_script(args.script)
    app["period"] = args.period
    app["fail_rate"] = args.fail_rate
    app["slow"] = args.slow
    app["gs_script"] = parse_gs_script(args.script)
    app["t0"] = time.monotonic()
    app.router.add_get("/bridge", ws_handler)
    app.router.add_get("/bridgeUpdate", state_handler)
    app.router.add_post("/bridgeUpdate", update_handler)
    app.router.add_get("/received", dump_handler)
    return app


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=8099)
    ap.add_argument("--script", default="109.4@0",
                    help='e.g. "109.4@0,109.5@5,113.35@10,null@20"')
    ap.add_argument("--period", type=float, default=0.5,
                    help="seconds between state frames")
    ap.add_argument("--fail-rate", type=float, default=0.0)
    ap.add_argument("--slow", type=float, default=0.0)
    ap.add_argument("--out", type=Path, default=None)
    a = ap.parse_args(argv)

    print(f"mock bridge on http://localhost:{a.port}")
    print(f"  ws   ws://localhost:{a.port}/bridge")
    print(f"  rest http://localhost:{a.port}/bridgeUpdate")
    with contextlib.suppress(KeyboardInterrupt):
        web.run_app(build(a), port=a.port, print=None)
    if a.out:
        a.out.write_text(json.dumps(RECEIVED, indent=2) + "\n")
        print(f"wrote {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
