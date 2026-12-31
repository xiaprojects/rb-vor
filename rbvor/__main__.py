"""RB-VOR daemon entry point.

Wires the pieces together and does nothing else: all behaviour lives in
`controller`, `publisher`, `bridge_client` and `sdr`, so the parts that matter
stay testable without a network or a radio.

    python3 -m rbvor --config /etc/rb-vor/rb-vor.json
    python3 -m rbvor --config ... --replay capture.cu8 --dry-run
    python3 -m rbvor --config ... --freq 109.4 --dry-run   # no bridge needed
    python3 -m rbvor --self-test                           # no hardware needed
    python3 -m rbvor --devices                             # dongles and allocation
"""

from __future__ import annotations

# isort: off
# MUST be first: caps BLAS/OpenMP thread pools before numpy is imported, or the
# DSP pegs every core busy-waiting. See rbvor/_threadcaps.py.
from rbvor import _threadcaps  # noqa: E402,F401

import argparse
import asyncio
import logging
import signal
import sys
from pathlib import Path

import numpy as np
# isort: on

from rbvor import __version__
from rbvor.bridge_client import BridgeClient
from rbvor.config import ConfigError, load
from rbvor.controller import Controller
from rbvor.publisher import HttpTransport, Publisher, RecordingTransport
from rbvor.record import IQMeta, RingRecorder
from rbvor.sdnotify import SdNotify
from rbvor.sdr import (
    GAIN_STEP,
    SdrError,
    SdrReader,
    allocate,
    device_cfg,
    format_allocation,
    rtl_serials,
)
from rbvor.solutionlog import SolutionLogger

log = logging.getLogger("rbvor")


class _ReplaySdr:
    """Stand-in for --replay, where the file supplies the samples."""

    def __init__(self) -> None:
        self.tuned: list[int] = []

    def set_frequency(self, nav_hz: int) -> None:
        self.tuned.append(nav_hz)
        log.info("tune %.3f MHz (replay)", nav_hz / 1e6)

    def close(self) -> None:
        pass


async def _run(cfg, args) -> int:
    transport = RecordingTransport(echo=True) if args.dry_run else HttpTransport(
        cfg.bridge["rest_url"], cfg.bridge["http_timeout_s"])
    if isinstance(transport, HttpTransport):
        await transport.start()

    publisher = Publisher(cfg.publish, transport)

    # A49: alerts to RB-01 (POST /alert) when a dongle stops delivering
    # samples. Only when the channel comes from the bridge: in bench mode a
    # dead dongle is exit 3, and replay has no dongle.
    alerts = None
    if args.freq is None and args.replay is None:
        from rbvor.alerts import RecordingAlerts, RestAlerts, alert_url_for
        alert_url = cfg.bridge.get("alert_url", alert_url_for(cfg.bridge["rest_url"]))
        if args.dry_run:
            alerts = RecordingAlerts(echo=True)
        elif alert_url:
            alerts = RestAlerts(alert_url, cfg.bridge.get("alert_type", 5),
                                timeout_s=max(2.0, cfg.bridge["http_timeout_s"]))
            await alerts.start()
    sd = SdNotify()
    live = args.replay is None
    gs_on = cfg.gs.enabled
    listed = bool(cfg.sdr.get("devices"))
    sdr = SdrReader(cfg.sdr) if live else _ReplaySdr()

    # A40: with `sdr.devices` the readers follow the allocation, re-read at
    # every tune attempt from a released dongle (and by the controller when it
    # decides an ILS's arrangement), so a dongle plugged in, unplugged, or
    # freed by the radio is found without a restart. Without the list there is
    # one dongle, chosen exactly as A27, and the glide slope shares it.
    gs_reader = None
    allocate_fn = None
    if live and listed:
        gs_reader = SdrReader(cfg.sdr, name="rbvor-sdr-gs") if gs_on else None
        last_alloc: list = [None]

        def _allocate() -> bool:
            serials = rtl_serials()
            a = allocate(cfg.sdr, serials)
            key = (a.nav, a.gs, a.shared)
            if key != last_alloc[0]:
                for line in format_allocation(a, serials):
                    log.info("%s", line)
                last_alloc[0] = key
            sdr.bind(device_cfg(cfg.sdr, a.nav) if a.nav else None,
                     "no dongle listed in sdr.devices that may serve nav is present")
            if gs_reader is None:
                return False
            if a.gs is not None:
                gs_reader.bind(device_cfg(cfg.sdr, a.gs))
                return True
            gs_reader.bind(None, "no dongle listed in sdr.devices that may serve the "
                                 "glide slope is present")
            return not a.shared        # True with no dongle at all: GS is NO_SDR

        sdr.before_open = _allocate
        if gs_reader is not None:
            gs_reader.before_open = _allocate
        allocate_fn = _allocate
        try:
            _allocate()
        except SdrError as e:
            log.error("%s", e)
            raise

    # M9: forensic logging. Both optional; the controller is identical without
    # them. The solution CSV path comes from config; the IQ recorder is built
    # only when record.enabled is set.
    sol_logger = SolutionLogger(cfg.log["solution_csv"])
    recorder = None
    if cfg.record["enabled"]:
        iq_meta = IQMeta(format=cfg.record["format"],
                         sample_rate_hz=cfg.sdr["sample_rate_hz"],
                         center_freq_hz=0, nav_freq_hz=0,
                         tuner_offset_hz=cfg.sdr["tuner_offset_hz"])
        recorder = RingRecorder(iq_meta, cfg.record["dir"],
                                max_seconds=cfg.record["max_seconds"],
                                fmt=cfg.record["format"])
    # A46: the glide slope gets its own ring, fed from whichever dongle serves
    # it (its own, or the nav dongle lent on GS select), so a glide-slope flag
    # writes the glide-path IQ and the file name carries the glide-path kHz.
    gs_recorder = None
    if recorder is not None and getattr(cfg, "gs", None) is not None and cfg.gs.enabled:
        gs_recorder = RingRecorder(iq_meta, cfg.record["dir"],
                                   max_seconds=cfg.record["max_seconds"],
                                   fmt=cfg.record["format"])
    # A47: sidecars record the gain the samples were really taken at, which
    # moves under automatic gain (and was simply absent before).
    if recorder is not None:
        recorder.gain_source = lambda: getattr(sdr, "gain_db", None)
    if gs_recorder is not None:
        gs_recorder.gain_source = lambda: (
            gs_reader.gain_db if gs_reader is not None and gs_reader.device is not None
            else getattr(sdr, "gain_db", None))

    # 1.0.0: raw per-window decode dump (--csv), the live counterpart of what
    # vor_replay.py writes off a capture, with the tuned channel per row.
    obs_sink = None
    loc_obs_sink = None
    loc_on = cfg.loc.enabled
    if args.csv:
        from rbvor.obscsv import LocObsCsvSink, ObsCsvSink, loc_path_for
        obs_sink = ObsCsvSink(args.csv)
        print(f"  dumping per-window decode to {args.csv}", flush=True)
        if loc_on:
            loc_obs_sink = LocObsCsvSink(loc_path_for(args.csv))
            print(f"  localizer windows to {loc_obs_sink.path}", flush=True)

    # A33: the localizer has its own solution log (a different schema; see
    # rbvor/solutionlog.py for why it cannot share the VOR file).
    loc_logger = None
    if loc_on:
        from rbvor.solutionlog import LOC_FIELDS
        loc_logger = SolutionLogger(cfg.loc.solution_csv, fields=LOC_FIELDS)
    # A44: and the glide slope its own, for the same reason
    gs_logger = None
    gs_obs_sink = None
    if gs_on:
        from rbvor.solutionlog import GS_FIELDS
        gs_logger = SolutionLogger(cfg.gs.solution_csv, fields=GS_FIELDS)
        if args.csv:
            from rbvor.obscsv import GsObsCsvSink, gs_path_for
            gs_obs_sink = GsObsCsvSink(gs_path_for(args.csv))
            print(f"  glide-slope windows to {gs_obs_sink.path}", flush=True)

    # The bridge client is only started when the channel actually comes from the
    # bridge. Bench mode (--freq) and replay both supply the channel themselves,
    # so starting the client would only flood the log with connection-refused
    # warnings against a bridge that need not exist. The same test decides what a
    # dongle that cannot be had means: under a bridge another program may hold it
    # and the pilot may free it (A30); on a bench nothing will, so it is exit 3 (F3).
    channel_from_bridge = args.freq is None and args.replay is None

    # RBP-003: listening to the tuned VOR. Off until asked for: by the pilot through
    # the bridge, or by --listen on a bench. A replay is silent, and faster than
    # sound, unless --listen asks for it; then it runs at normal speed.
    audio = None
    audio_reporter = None
    listen = getattr(args, "listen", None)
    repeat = getattr(args, "repeat", False)
    if cfg.audio["device"] and (live or listen):
        from rbvor.identaudio import AudioReporter, IdentAudio
        audio = IdentAudio(cfg.audio)
        audio.bench = not live
        if (channel_from_bridge or not live) and not args.dry_run:
            audio_reporter = AudioReporter(audio, cfg.bridge["rest_url"])

    controller = Controller(cfg, sdr, publisher, notify=sd.watchdog,
                            recorder=recorder,
                            solution_sink=sol_logger.write,
                            obs_sink=obs_sink,
                            sdr_retry_s=(cfg.sdr.get("retry_s", 5.0)
                                         if channel_from_bridge else None),
                            loc_solution_sink=loc_logger.write if loc_logger else None,
                            loc_obs_sink=loc_obs_sink,
                            gs_sdr=gs_reader, allocate=allocate_fn,
                            gs_solution_sink=gs_logger.write if gs_logger else None,
                            gs_obs_sink=gs_obs_sink,
                            gs_recorder=gs_recorder,
                            sdr_dead_s=(cfg.sdr.get("dead_s", 5.0) or None) if live else None,
                            alerts=alerts, audio=audio)

    if not cfg.calibrated:
        log.warning("bearing calibration is not set: NO bearing will be published. "
                    "Run tools/vor_calibrate.py (amendment A2, open item O1).")
    if cfg.sdr["tuner_offset_hz"] == 0:
        log.warning("sdr.tuner_offset_hz is 0: the carrier sits on the tuner's DC "
                    "spur. Expect diluted AM depth and low SNR (CLAUDE.md F2); "
                    "use -fs/4 (amendment A1).")
    if cfg.sdr.get("swap_iq"):
        log.warning("sdr.swap_iq is set: a standard RTL-SDR does not need it since "
                    "amendment A22 (the old 'mirror' was our own sign convention). "
                    "Confirm with `vor_replay.py --survey` on a capture from this "
                    "dongle, or the band will now be mirrored the other way.")

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)

    # A task that dies takes the daemon down with it. Found in the field (F3):
    # with no openable SDR, `tick()` raised SdrError inside the ticker task, the
    # exception was never awaited, and the process idled headless for ten
    # minutes reporting `blocks_read: 0`. Under systemd the watchdog would have
    # masked it; on a bench nothing recovers. So every task is watched, the
    # first failure stops the loop, and it is re-raised after cleanup so
    # `main()` can turn it into an exit code.
    tasks: list[asyncio.Task] = []
    failures: list[BaseException] = []

    def _watch(t: asyncio.Task) -> None:
        if t.cancelled():
            return
        e = t.exception()
        if e is not None:
            log.error("%s task failed: %s", t.get_name(), e)
            failures.append(e)
            stop.set()

    def spawn(coro, name: str) -> None:
        t = asyncio.create_task(coro, name=name)
        t.add_done_callback(_watch)
        tasks.append(t)
    if args.freq is not None:
        log.info("bench mode: fixed frequency %.3f MHz, bridge input ignored",
                 args.freq)
        controller.set_channel(args.freq)
        if audio is not None and listen:       # after the channel, which turns it off
            from rbvor.identaudio import IDENT, VOICE
            controller.set_audio(VOICE if listen == "voice" else IDENT)
    elif channel_from_bridge:
        def _set_track(track):
            controller._gps_track = track      # logged only; never in the bearing path
        def _connected():
            controller.on_bridge_connected()
            if audio_reporter is not None:
                audio_reporter.bridge_connected()
        client = BridgeClient(cfg.bridge, controller.set_channel,
                              on_connect=_connected,
                              on_disconnect=controller.on_bridge_disconnected,
                              on_gps_track=_set_track,
                              fetch_state=(transport.fetch if isinstance(
                                  transport, HttpTransport) else None),
                              on_gs_select=controller.set_gs_select if gs_on else None,
                              on_audio=controller.set_audio if audio else None,
                              on_volume=audio.set_volume if audio else None)
        spawn(client.run(), "bridge")
        if audio_reporter is not None:
            spawn(audio_reporter.run(), "audio state")

    elif audio_reporter is not None:
        # A replay with --listen: the page's switch works, and nothing else on the
        # bridge does. The channel is the file's.
        client = BridgeClient(cfg.bridge, lambda mhz: None,
                              on_connect=audio_reporter.bridge_connected,
                              fetch_state=transport.fetch,
                              on_audio=controller.set_audio,
                              on_volume=audio.set_volume)
        spawn(client.run(), "bridge")
        spawn(audio_reporter.run(), "audio state")

    if isinstance(transport, HttpTransport):
        from rbvor.heartbeat import Heartbeat
        spawn(Heartbeat(lambda: controller.channel_khz is not None,
                        cfg.bridge["rest_url"]).run(), "heartbeat")

    sd.ready(f"config {cfg.source}")

    # Startup banner: the facts that determine whether anything can work.
    print("-" * 64, flush=True)
    print(f"  rb-vor {__version__}", flush=True)
    print(f"  config      {cfg.source}", flush=True)
    print(f"  sample rate {cfg.sdr['sample_rate_hz']} Hz, "
          f"offset {cfg.sdr['tuner_offset_hz']:+d} Hz", flush=True)
    print(f"  calibrated  {'YES' if cfg.calibrated else 'NO -- will publish flags only'}",
          flush=True)
    loc_txt = "ENABLED (supplemental, not approach guidance)" if loc_on else "disabled"
    print(f"  localizer   {loc_txt}", flush=True)
    if gs_on:
        how = ("dedicated dongle when one is listed and present, else shared"
               if listed else "shares the one dongle: pilot selects LOC / GS")
        print(f"  glide slope ENABLED (supplemental, not approach guidance); {how}",
              flush=True)
    else:
        print("  glide slope disabled", flush=True)
    if audio is not None:
        print(f"  listening   {'on' if listen else 'off until asked for'}, sound device "
              f"{cfg.audio['device']}", flush=True)
    print(f"  mode        {'replay' if args.replay else ('bench' if args.freq else 'bridge')}"
          f"{'  (dry-run)' if args.dry_run else ''}", flush=True)
    if _threadcaps._CHANGED:
        print(f"  threads     BLAS/OpenMP capped to 1 "
              f"({len(_threadcaps._CHANGED)} vars)", flush=True)
    print("-" * 64, flush=True)

    def _gs_bit(rx) -> str:
        if rx is None or rx.channel_khz is None:
            return ""
        dev = (f"{rx.ddm:+.4f}" if rx.ddm is not None
               and rx.state in ("TRACKING", "DEGRADED") else "  ---  ")
        lo = rx.last_obs
        meas = (f"sdm {lo.sdm:.3f} snr {lo.snr_db:4.1f} dB"
                if lo is not None else "sdm -- snr --")
        return f"GS {rx.channel_khz/1000:.2f} [{rx.state}] ddm {dev} {meas}"

    def _status_line() -> str:
        c = controller
        if c.mode == "gs":
            return f"[{c.state:11s}] {c.channel_khz/1000:.3f} MHz  (shared)  {_gs_bit(c.gs_rx)}"
        if c.mode == "loc":
            lq, lo = c._last_loc_q, c._last_loc_obs
            ch = f"{c.channel_khz/1000:.3f}" if c.channel_khz else "-----"
            dev = (f"{c._loc_ddm:+.4f}" if c._loc_ddm is not None
                   and c.state in ("TRACKING", "DEGRADED") else "  ---  ")
            meas = (f"sdm {lo.sdm:.3f} snr {lo.snr_db:4.1f} dB eps {100*lo.tone_offset:+.2f}%"
                    if lo is not None else "sdm -- snr -- eps --")
            gsb = _gs_bit(c.gs_rx) if c.gs_enabled and c._gs_dedicated else ""
            return (f"[{c.state:11s}] {ch} MHz  LOC ddm {dev}  sig "
                    f"{lq.value if lq else 0:3d}  {meas}" + (f"  | {gsb}" if gsb else ""))
        q = c._last_q
        bearing = ("---" if c._last_good is None or c.state in
                   ("IDLE", "TUNING", "INVALID_FREQ") else f"{c._last_good:3d}\u00b0")
        qterms = (f"am {q.q_am:.2f} sub {q.q_sub:.2f} snr {q.q_snr:.2f} "
                  f"stab {q.q_stab:.2f}" if q else "am -- sub -- snr -- stab --")
        vs = q.value if q else 0
        ch = f"{c.channel_khz/1000:.3f}" if c.channel_khz else "-----"
        sdr_bit = ""
        if live:
            s = sdr.stats
            sdr_bit = (f" | sdr blk {s['blocks_read']} ovr {s['overruns']} "
                       f"err {s['read_errors']} q {s['queued']}")
            if s.get("gain_db") is not None:
                sdr_bit += f" gain {s['gain_db']:g} dB"
        o = getattr(c, "_last_obs", None)
        afc = (f"  afc {o.carrier_offset_hz:+.0f} Hz"
               if o is not None and abs(o.carrier_offset_hz) >= 50 else "")
        return (f"[{c.state:11s}] {ch} MHz  brg {bearing}  sig {vs:3d}  "
                f"{qterms}{afc}{sdr_bit}")

    async def ticker() -> None:
        last = ""
        last_status_print = 0.0
        last_line = ""
        while not stop.is_set():
            controller.tick()
            status = f"{controller.state}: {controller.last_reason}"
            if status != last:
                log.info("%s", status)
                sd.status(status)
                last = status
            # one-line dashboard, on by default; --quiet turns it off. At most
            # once per --status-every, and only when the line has changed: an
            # idle receiver prints one line, not one every 2 s (A50).
            now = loop.time()
            if not args.quiet and now - last_status_print >= args.status_every:
                line = _status_line()
                if line != last_line:
                    print(line, flush=True)
                    last_line = line
                last_status_print = now
            await asyncio.sleep(0.1)

    spawn(ticker(), "ticker")

    if live:
        async def pump() -> None:
            last_report = loop.time()
            last_stats = None
            while not stop.is_set():
                got = False
                for block, gap in sdr.blocks():
                    controller.push(block, gap=gap)
                    got = True
                if gs_reader is not None:
                    # F5's bound holds per reader: each yields at most what was
                    # queued on entry, so neither starves the other or the loop
                    for block, gap in gs_reader.blocks():
                        controller.push_gs(block, gap=gap)
                        got = True
                if loop.time() - last_report >= 30.0:
                    # A50: only on change; an idle reader's counters do not move
                    stats = (sdr.stats, gs_reader.stats if gs_reader is not None else None)
                    if stats != last_stats:
                        log.info("sdr %s", stats[0])
                        if stats[1] is not None:
                            log.info("sdr gs %s", stats[1])
                        last_stats = stats
                    last_report = loop.time()
                await asyncio.sleep(0.0 if got else 0.02)
        spawn(pump(), "pump")
    else:
        async def replay() -> None:
            from rbvor.record import iq_blocks, read_sidecar
            meta = read_sidecar(args.replay)
            swap = bool(cfg.sdr.get("swap_iq", False))
            if (meta.synthetic is not None and "carrier_at" not in meta.synthetic
                    and not swap):
                log.warning("%s was generated before amendment A22 and has the "
                            "carrier on the wrong side of centre; set sdr.swap_iq "
                            "for this file or regenerate it", args.replay)
            if args.freq is None:
                from rbvor.freqrules import GS_PAIRING_KHZ
                gs_khz = int(round(meta.nav_freq_hz / 1000))
                loc_khz = {g: k for k, g in GS_PAIRING_KHZ.items()}.get(gs_khz)
                if loc_khz is not None and gs_on:
                    # A44: a glide-path capture replays as its ILS with the
                    # glide slope selected on the one (replay) receiver
                    log.info("replay: glide path %.2f MHz = ILS %.2f MHz, GS selected",
                             gs_khz / 1000, loc_khz / 1000)
                    controller.set_channel(loc_khz / 1000)
                    controller.set_gs_select(1)
                else:
                    controller.set_channel(meta.nav_freq_hz / 1e6)
                if listen:                     # after the channel, which turns it off
                    from rbvor.identaudio import IDENT, VOICE
                    controller.set_audio(VOICE if listen == "voice" else IDENT)
            for _ in range(12):
                controller.tick()
                await asyncio.sleep(0.1)
            due = loop.time()
            seam = False
            while True:
                for blk in iq_blocks(args.replay,
                                     block_samples=cfg.sdr["block_samples"], meta=meta):
                    # where the file starts again, the window that spans the jump is
                    # dropped, as for a gain step (A47)
                    controller.push(np.conj(blk) if swap else blk, gap=seam)
                    seam = False
                    if listen:                 # at the speed it was recorded
                        due += blk.size / meta.sample_rate_hz
                    await asyncio.sleep(max(0.0, due - loop.time()) if listen else 0)
                if not repeat:
                    break
                seam = GAIN_STEP
            await asyncio.sleep(1.0 if listen else 0.5)     # let the sound card finish
            stop.set()
        spawn(replay(), "replay")

    try:
        await stop.wait()
    finally:
        sd.stopping()
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        # A33: with the localizer enabled the last payload is idle (locstatus
        # 0), so a clean stop never leaves a usable status and a centred needle
        # on a bridge that has no staleness timeout.
        try:
            controller.shutdown()
        except Exception as e:                       # noqa: BLE001
            log.warning("idle publish at shutdown failed: %s", e)
        if isinstance(transport, HttpTransport):
            await transport.drain(1.0)
        if live:
            sdr.close()
            log.info("sdr final %s", sdr.stats)
        if audio is not None:
            audio.close()
        if gs_reader is not None:
            gs_reader.close()
            log.info("sdr gs final %s", gs_reader.stats)
        if gs_logger is not None:
            gs_logger.close()
        if gs_obs_sink is not None:
            gs_obs_sink.close()
        sol_logger.close()
        if loc_logger is not None:
            loc_logger.close()
        if loc_obs_sink is not None:
            loc_obs_sink.close()
        if obs_sink is not None:
            obs_sink.close()
            log.info("wrote %d rows to %s", obs_sink.rows, args.csv)
        if gs_recorder is not None:
            gs_recorder.flush(timeout=10.0)
        if recorder is not None:
            recorder.flush(timeout=10.0)     # let a capture in flight finish its sidecar
        if isinstance(transport, HttpTransport):
            await transport.close()
        if alerts is not None and hasattr(alerts, "close"):
            await alerts.close(1.0)
        if isinstance(transport, RecordingTransport):
            log.info("dry run: %d payloads, last %s",
                     len(transport.sent), transport.sent[-1] if transport.sent else None)
    if failures:
        raise failures[0]
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="rbvor", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", type=Path, default=None)
    ap.add_argument("--replay", type=Path, default=None,
                    help="decode a capture file instead of the SDR")
    ap.add_argument("--freq", type=float, default=None,
                    help="fix the channel in MHz and ignore the bridge (bench mode)")
    ap.add_argument("--listen", choices=("ident", "voice"), default=None,
                    help="with --freq or --replay: play the station's Morse identifier, or "
                         "the whole voice band, on the sound device of the config's audio "
                         "block. A replay then runs at normal speed")
    ap.add_argument("--repeat", action="store_true",
                    help="with --replay and --listen: start the file again at its end, "
                         "until stopped")
    ap.add_argument("--dry-run", action="store_true",
                    help="log payloads instead of POSTing them")
    ap.add_argument("--devices", action="store_true",
                    help="list the RTL-SDRs present and the allocation this config "
                         "would make (nav / glide slope), then exit")
    ap.add_argument("--self-test", action="store_true",
                    help="run the full chain on a synthetic signal and exit")
    ap.add_argument("--csv", type=Path, default=None,
                    help="dump every decoded window to this CSV file "
                         "(t,frequency,delta_phi_deg,phi_a_deg,phi_b_deg,amp_a,"
                         "amp_b,sub_level,carrier,noise_est,snr_db,overrun)")
    ap.add_argument("--log-level", default=None)
    ap.add_argument("--status-every", type=float, default=2.0,
                    help="seconds between the one-line status dashboard (default 2)")
    ap.add_argument("--quiet", action="store_true",
                    help="suppress the periodic status dashboard")
    ap.add_argument("--version", action="version", version=f"rb-vor {__version__}")
    args = ap.parse_args(argv)
    if args.listen and args.freq is None and args.replay is None:
        ap.error("--listen needs --freq or --replay; under a bridge the pilot asks with voraudio")

    if args.self_test:
        from rbvor.selftest import run_self_test
        logging.basicConfig(level=args.log_level or "WARNING",
                            format="%(levelname)-7s %(name)s: %(message)s")
        return run_self_test(args.config)

    try:
        cfg = load(args.config)
    except ConfigError as e:
        print(f"configuration error: {e}", file=sys.stderr)
        return 2

    if args.repeat and not (args.replay and args.listen):
        ap.error("--repeat needs --replay and --listen")
    if args.listen and not cfg.audio["device"]:
        print("--listen: audio.device is empty in the config, so there is no sound card",
              file=sys.stderr)
        return 2

    if args.devices:
        serials = rtl_serials()
        try:
            a = allocate(cfg.sdr, serials)
        except SdrError as e:
            print(f"allocation error: {e}", file=sys.stderr)
            return 3
        print("\n".join(format_allocation(a, serials)))
        print("glide slope " + ("enabled" if cfg.gs.enabled else "disabled (gs.enabled)"))
        print("(tuner type is logged when a dongle is opened; opening one here could "
              "take it from Stratux or rb-sdr-radio)")
        return 0

    logging.basicConfig(
        level=args.log_level or cfg.log["level"],
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    log.info("rb-vor %s, config %s", __version__, cfg.source)

    try:
        return asyncio.run(_run(cfg, args))
    except SdrError as e:
        log.error("%s", e)
        return 3
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
