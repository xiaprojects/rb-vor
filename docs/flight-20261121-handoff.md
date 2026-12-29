# Flight 2026-11-21: hand-off from the roastbeef session

Analysis of the test aircraft logs from 2026-11-21 (2 flights, 2 ground runs). VOR decoding
itself was not analysed on the roastbeef side; this note lists what the stratux/journal
side shows that matters to rb-vor, plus pointers to the raw data.

## Where the data is

All under `~/roastbeef/test-data/20261121/`:

| What | Path |
|---|---|
| Journal (8 boots: 3 from Nov 20, 5 from Nov 21) | `20261121.txt` |
| rb-vor captures and CSVs | `rb-vor/` (`vor.csv` 232 rows, `loc.csv` 517, `gs.csv` 3, ~70 `.cu8` + `.json`) |
| rb-vor / rb-sdr-radio config as deployed | `rb/rb-sdr-radio.json`, `rb/navigation.json`, `rb/db.frequencies.json` |
| Flight DBs (GPS track for truth radials) | `flightlog-20261121104724.0447.sqlite` (flight 1), `flightlog-20261121114456.0767.sqlite` (flight 2) |

Timeline (UTC, journal and DB agree):

| Session | Boot line in journal | Stratux up | Airborne (GS > 50 kt) | Shutdown |
|---|---|---|---|---|
| Ground run 1 | 127871 | 10:25 | - | 10:29 halt |
| Flight 1 | 145659 | 10:47 | 10:52:22 - 11:08:08 | 11:10:32 |
| Flight 2 | 228461 | 11:44 | 11:46:20 - 11:59:57 | 12:01:55 reboot |
| Ground run 2 | 291354 | 15:22 | - | still running when the logs were pulled |

rb-vor is `bash[908]` in flights 1/2 (`bash[3625]` in ground run 1, `bash[904]` in ground run 2).
rb-sdr-radio is `python3[1301]`/`python3[1296]`.

## 1. The VOR dongle drops off USB in flight (hardware)

The NESDR SMArt v5 (serial `61935323`) sits on hub port `1-1.4.4`. The same VIA hub `1-1.4`
also carries the ADS-B dongle (`stx:1090:0`, port 1) and the FLARM CH9102 (port 2), and
those two never dropped. Only port 4 failed:

- Flight 1: 20+ disconnect/re-enumerate cycles between 10:57:31 and 11:01:52, with
  `error -71`, `device not accepting address`, `Cannot enable. Maybe the USB cable is bad?`.
  It recovered after 11:01:52.
- Flight 2: first disconnect at 11:45:03 (taxi). At 11:46:45, 25 s after the takeoff roll, the port gave
  up: `usb 1-1.4-port4: unable to enumerate USB device`. **No VOR dongle for the rest of
  flight 2.**
- Flight 1's dropout window (10:57:31 - 11:01:52) falls inside the aerobatic sequence
  (10:55 - 11:04, -1.1 to +3.0 g, vertical figures). Flight 2 had no aerobatics
  (0.76 - 1.32 g), but the port died just after the takeoff roll. Both point to a cable or connector moving
  under load or vibration.
- rb-vor was `IDLE` (`sdr blk 0`) and rb-sdr-radio idle at the moments it dropped, so
  software streaming did not trigger it.
- In both flights the OAT thermocouple (MAX31856, `ems[...]`) also failed **only while airborne**
  (105 and 86 `chip not responding` errors). So vibration/connector/power is the common suspect.

Suggested: reseat/replace the USB cable and port-4 connector, try a different hub port,
check the dongle temperature, and bench-test with the hub on the aircraft power source.

## 2. Unpinned dongle selection hit the ADS-B dongle

`sdr.device_serial` is still unset (the F6 warning appears at every rb-vor start) and
`rb-sdr-radio.json` has `"device_serial": ""`, `"device_index": 0`.

After the VOR dongle died in flight 2, index 0 became the ADS-B dongle:

- rb-vor: `usb_claim_interface error -6` every 5 s from 11:49:02 to 11:56:04 (journal
  `bash[908]`), i.e. it kept trying to open the ADS-B dongle.
- rb-sdr-radio at 11:54:22 (pilot tuned 125.600): `cannot open RTL-SDR index 0 (serial
  stx:1090:0) (error -6)`, then FAULT.

Only the fact that dump1090 held the device prevented rb-vor/radio from taking over the
ADS-B receiver. Both services should pin `61935323` by serial, and should refuse any
`stx:*` / `stratux:*` serial even as a fallback.

## 3. Stratux also grabbed the VOR dongle (roastbeef bug, FYI)

On every USB re-enumeration stratux re-scans dongles. Its second pass assigns **any
anonymous (non-`stx:`) dongle** to 1090ES. Three times it started dump1090 on the VOR dongle:

| Time | stratux.log |
|---|---|
| 10:57:45 - 10:57:46 | `ES Device Serial: 61935323 PPM 40` |
| 10:59:30 - 10:59:35 | same, then `ES: restarting crashed dump1090` |
| 11:46:09 - 11:46:11 | same |

During those seconds rb-vor would get `-6` on its own dongle. The fix is on the roastbeef side
(main/sdr.go `configDevices`: stop using untagged dongles / honour an ignore list, and pass the
serial to dump1090 instead of `--device-index`). So the roastbeef fix will stop this, not rb-vor.

## 4. rb-vor items seen in passing (not analysed)

- Capture metadata clock: e.g. `capture_20261121T110555Z_109400.json` has
  `"utc": "2026-04-13T19:38:16"` (pre-GPS clock) while the filename carries the real time.
  `lat`/`lon`/`gps_track_deg` are null. Same family as the capture-metadata bugs from the
  Nov 20 flight.
- `vor.csv` first row is also stamped `2026-04-13T19:38:16` (startup before the GPS clock).
- Channels tuned: 109.400 (LOC/ILS) and 110.950. Captures flagged with
  `30 Hz AM below threshold (0.02)`.
- Ground run 2 also produced `capture_20260413T1940xxZ_*` files, all named with the pre-GPS clock.

## Not for rb-vor (handled in roastbeef)

Shutdown taking 18-20 s (stratux), FLARM `ttyACM1` port shared between FLARM-in and NMEA-out,
stale `stratux.service` on the device, rc-local still failing.
