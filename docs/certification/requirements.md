# Requirements for the VOR and ILS receiver

Certification roadmap point **C7**, first half. Draft of 2026-12-31, written from the code and its tests. **Not reviewed by a second person.**
The second half is [`etso-gap.md`](etso-gap.md).

rb-vor is a **supplemental, non-required** receiver for day VFR. Nothing here says that it is certified or approved.

**How to read it**
- `SYS`: what the pilot gets. `HLR`: what the software must do for it. "Derived": a design choice with no parent, to be given to the hazard table.
- *Tests* are test functions under `tests/`. `tests/test_requirements.py` fails if an identifier is repeated, a parent does not exist, or a named test is gone.
- **A test here means a generated signal on a computer.** What was seen in flight is in [`etso-gap.md`](etso-gap.md) §4.
- A*n*, D*n*, F*n* are entries in `CLAUDE.md`; O*n* in `docs/open-items.md`; IF is `docs/RB-VOR-IF-v2.6.md`.
- The form follows roastbeef `docs/certification/standards/requirements.md`. The prefix `RB-VOR-` keeps the numbers apart from RB-01's.

**46 requirements:** 8 system, 38 software. 43 name tests; the other 3 are shown by analysis.

## Findings

Written as the receiver *should* behave. Where it does not, the requirement stays and the fault is listed here.

| # | Requirement | Finding | What to do |
|---|---|---|---|
| 1 | SYS-020 | **The shipped localizer settings can show a badly wrong needle on a very weak signal.** On generated signals, values reported as usable were wrong by up to 40 % of full scale at 0 dB, 67 % at −3 dB and 115 % at −6 dB (the needle on the wrong side, or off by a full deflection). The cause is the flight-test values of F9: 12 dB and no depth check, instead of 26 dB and 0.20. With 26 / 0.20 nothing was usable at 0 or −3 dB, and the largest error was 21 %. The price: at 6 dB the needle is shown for about two thirds of the time instead of all of it. Noise alone was never usable with either | Maintainer's decision: go back to 26 / 0.20 (proposed). Then add a test on the shipped values |
| 2 | SYS-010, QLT-010 | At −3 dB the shipped VOR settings report a radial as usable with errors up to 8°, above the 5° limit. At 0 dB and better the largest error was 4°. The cause is `flag_am_threshold` 0.17 (F9) instead of 0.35. With 0.35 nothing was usable at 0 dB either | Maintainer's decision, with the next flights: a value between the two |
| 3 | SYS-060 | A dead receiver can be told only when the page reads `vorheartbeat` | roastbeef, when the page is free |
| 4 | all | Tests of the quality checks use the thresholds of A11 and A37, not the ones shipped since F9 | Follows from 1 and 2 |

## 1. System requirements

What the receiver must do for the pilot. Hazard: FHA-NAV-1 in roastbeef `docs/certification/fha.md`, wrong course guidance.

### RB-VOR-SYS-010 — VOR radial

**The receiver shall give the magnetic radial from the selected VOR station with an error of at most 5° whenever it reports the radial as usable.**

- **Parent:** none
- **Source:** doc A §13 T11; FHA-NAV-1
- **Verification:** analysis
- **Derived:** no

The 5° is our own limit, not a standard. Shown by the tests of BRG-010 and QLT-010 and by the flights in `etso-gap.md` §4.

### RB-VOR-SYS-020 — Localizer deviation

**The receiver shall give the deviation from the selected localizer course with an error of at most 25 % of full scale whenever it reports the deviation as usable.**

- **Parent:** none
- **Source:** A37, FHA-NAV-1
- **Verification:** analysis
- **Derived:** no

25 % is the "about one dot" of A37, a judgement. **Not met by the shipped settings: finding 1.**

### RB-VOR-SYS-030 — Glide-slope deviation

**The receiver shall give the deviation from the glide path paired with the selected localizer with an error of at most 25 % of full scale whenever it reports the deviation as usable.**

- **Parent:** none
- **Source:** A43, FHA-NAV-1
- **Verification:** analysis
- **Derived:** no

### RB-VOR-SYS-040 — No guidance without a signal

**The receiver shall not report a radial or a deviation as usable when no station is received.**

- **Parent:** none
- **Source:** A2, A11, A37; FHA-NAV-1
- **Verification:** test
- **Tests:** `test_noise_only_never_reaches_a_usable_status`, `test_noise_on_both_receivers_is_never_a_usable_ils`, `test_flagged_solution_gives_no_signal_and_zero`
- **Derived:** no

### RB-VOR-SYS-050 — No value of another station

**The receiver shall not report a value measured on one station as a value of another station.**

- **Parent:** none
- **Source:** F3, A16; FHA-NAV-1
- **Verification:** test
- **Tests:** `test_no_bearing_from_the_old_station_survives_a_retune`, `test_switching_vor_and_loc_is_atomic_and_flushes_everything`
- **Derived:** no

### RB-VOR-SYS-060 — A dead receiver can be told

**The receiver shall let the display find out within 6 s that it has stopped.**

- **Parent:** none
- **Source:** A54, O25, O37
- **Verification:** test
- **Tests:** `test_a_dead_daemon_stops_beating_and_leaves_its_values`
- **Derived:** no

The display part is roastbeef RB-HLR-DSP-200. The page does not read the key yet.

### RB-VOR-SYS-070 — The pilot can identify a VOR

**The receiver shall let the pilot hear the Morse identifier of the selected VOR.**

- **Parent:** none
- **Source:** RBP-003; ETSO gap G9
- **Verification:** test
- **Tests:** `test_the_morse_is_keyed_at_the_transmitted_times`, `test_through_the_daemon_and_a_bridge`
- **Derived:** no

Off as shipped: no sound device is configured. Never heard on a sound card (O41). **No requirement covers a localizer identifier: gap G9.**

### RB-VOR-SYS-080 — Losing the dongle

**The receiver shall report a radial or deviation as not usable within 6 s of losing the samples of the dongle that serves it.**

- **Parent:** none
- **Source:** A45, A49
- **Verification:** test
- **Tests:** `test_a_dongle_pulled_mid_reception_is_released_retried_and_alerted`, `test_a_glide_slope_dongle_that_goes_silent_never_leaves_a_usable_marker`
- **Derived:** no

## 2. Channel selection (`CHN`)

### RB-VOR-HLR-CHN-010 — VOR channels

**The receiver shall accept as VOR channels exactly the 160 VOR channels of the 200 channels at 50 kHz spacing from 108.00 to 117.95 MHz.**

- **Parent:** RB-VOR-SYS-010
- **Source:** `rbvor/freqrules.py`; A5
- **Verification:** test
- **Tests:** `test_band_has_200_channels`, `test_vor_loc_split_counts`, `test_every_channel_is_exactly_one_of_vor_or_loc`
- **Derived:** no

### RB-VOR-HLR-CHN-020 — Localizer channels

**The receiver shall accept as localizer channels exactly the 40 channels from 108.10 to 111.95 MHz whose tenths of a megahertz are odd.**

- **Parent:** RB-VOR-SYS-020
- **Source:** `rbvor/freqrules.py` `loc_channels()`; A33, O26
- **Verification:** test
- **Tests:** `test_forty_localizer_channels_exactly_as_the_plan_lists_them`
- **Derived:** no

### RB-VOR-HLR-CHN-030 — Glide path of a localizer

**The receiver shall tune, for each localizer channel, the glide-path channel paired with it in the ICAO table.**

- **Parent:** RB-VOR-SYS-030
- **Source:** `rbvor/freqrules.py` `GS_PAIRING_KHZ`; A39
- **Verification:** test
- **Tests:** `test_the_table_matches_the_independent_copy_row_by_row`, `test_forty_distinct_glide_paths_on_the_150_khz_grid`
- **Derived:** no

The table agrees with two secondary copies. It was not checked against Annex 10 itself (O31).

### RB-VOR-HLR-CHN-040 — Anything else is refused

**The receiver shall refuse a frequency that is out of band, more than 1 kHz off a channel, denied by the configuration, or not a number.**

- **Parent:** RB-VOR-SYS-040
- **Source:** `rbvor/freqrules.py` `classify()`; A5, A33
- **Verification:** test
- **Tests:** `test_out_of_band`, `test_off_grid`, `test_malformed_input_is_invalid_not_an_exception`, `test_denied_vor_channel_is_not_decoded_as_a_localizer`
- **Derived:** no

### RB-VOR-HLR-CHN-050 — The old value goes before the tuner moves

**The receiver shall publish a status below 4 for the old station before it moves the tuner to a new one.**

- **Parent:** RB-VOR-SYS-050
- **Source:** `rbvor/controller.py` `_retune()`; IF §5
- **Verification:** test
- **Tests:** `test_zero_is_published_before_the_tuner_moves`, `test_retune_never_carries_the_previous_stations_measurements`
- **Derived:** no

### RB-VOR-HLR-CHN-060 — A repeated selection changes nothing

**The receiver shall not restart reception when the selected frequency is received again unchanged.**

- **Parent:** RB-VOR-SYS-010
- **Source:** `rbvor/controller.py` `set_channel()`; A16
- **Verification:** test
- **Tests:** `test_repeated_identical_frequency_does_not_restart_the_retune`, `test_a_repeated_localizer_frequency_is_a_no_op_at_every_stage`
- **Derived:** no

### RB-VOR-HLR-CHN-070 — Selection off

**The receiver shall release the dongle when no valid channel is selected.**

- **Parent:** none
- **Source:** `rbvor/controller.py` `_enter()`; A21, A50
- **Verification:** test
- **Tests:** `test_no_frequency_releases_the_sdr`, `test_invalid_frequency_releases_the_sdr`, `test_no_frequency_releases_both_dongles`
- **Derived:** yes

Derived. The dongle is shared with the radio.

## 3. VOR bearing (`BRG`)

### RB-VOR-HLR-BRG-010 — Accuracy on a clean signal

**The receiver shall measure the radial of a generated VOR signal at 30 dB channel signal-to-noise ratio with an error of at most 0.5° RMS and 1.0° peak.**

- **Parent:** RB-VOR-SYS-010
- **Source:** `rbvor/dsp.py`, `rbvor/bearing.py`; doc A §13 T2
- **Verification:** test
- **Tests:** `test_T2_accuracy_at_30_db`
- **Derived:** no

### RB-VOR-HLR-BRG-020 — Accuracy at 10 dB

**The receiver shall measure the radial of a generated VOR signal at 10 dB channel signal-to-noise ratio with an error of at most 2° RMS.**

- **Parent:** RB-VOR-SYS-010
- **Source:** doc A §13 T3
- **Verification:** test
- **Tests:** `test_T3_accuracy_at_10_db`
- **Derived:** no

### RB-VOR-HLR-BRG-030 — Doppler VOR

**The receiver shall give the same radial for a conventional and a Doppler VOR signal of the same radial, within 0.5°.**

- **Parent:** RB-VOR-SYS-010
- **Source:** A6
- **Verification:** test
- **Tests:** `test_cvor_and_dvor_agree_through_the_production_chain`, `test_harmonic_cvor_dvor_equivalence_and_its_own_calibration`, `test_reversed_dvor_is_detected_as_the_negation`
- **Derived:** no

Double-sideband Doppler only as generated. The alternating-sideband type that ED-22B tests is not generated: gap G3.

### RB-VOR-HLR-BRG-040 — Subcarrier deviation tolerance

**The receiver shall decode a VOR whose 9960 Hz subcarrier deviation is 450 to 510 Hz.**

- **Parent:** RB-VOR-SYS-010
- **Source:** A9; ICAO Annex 10 ratio 16 ± 1
- **Verification:** test
- **Tests:** `test_harmonic_bearing_holds_across_the_full_icao_tolerance`, `test_a9_ordering_is_clean_across_the_full_icao_tolerance`
- **Derived:** no

### RB-VOR-HLR-BRG-050 — Carrier offset

**The receiver shall decode a VOR whose carrier is up to 4 kHz from nominal at the receiver.**

- **Parent:** RB-VOR-SYS-010
- **Source:** A25
- **Verification:** test
- **Tests:** `test_afc_pulls_a_displaced_carrier_back_into_the_passband`
- **Derived:** no

### RB-VOR-HLR-BRG-060 — North

**The receiver shall average radials as angles, so that 359° and 1° average to 0°.**

- **Parent:** RB-VOR-SYS-010
- **Source:** A12, `rbvor/bearing.py`
- **Verification:** test
- **Tests:** `test_circular_mean_crosses_north`, `test_tracker_smoothing_crosses_north_correctly`, `test_wrap360_never_returns_360`
- **Derived:** no

### RB-VOR-HLR-BRG-070 — No calibration, no bearing

**The receiver shall not publish a radial when its calibration sign or offset is missing.**

- **Parent:** RB-VOR-SYS-040
- **Source:** A2, `rbvor/bearing.py`
- **Verification:** test
- **Tests:** `test_uncalibrated_never_publishes_a_bearing`, `test_uncalibrated_raises_rather_than_guessing`
- **Derived:** no

### RB-VOR-HLR-BRG-080 — Position is not used

**The receiver shall not use GPS data to compute a radial or a deviation.**

- **Parent:** none
- **Source:** M9, `rbvor/bridge_client.py`
- **Verification:** test
- **Tests:** `test_gps_track_is_not_referenced_anywhere_in_the_bearing_path`
- **Derived:** yes

Derived. It keeps the VOR an independent source.

## 4. Localizer (`LOC`) and glide slope (`GSL`)

### RB-VOR-HLR-LOC-010 — Localizer accuracy

**The receiver shall measure the DDM of a generated localizer with an error of at most 0.002 without noise.**

- **Parent:** RB-VOR-SYS-020
- **Source:** `rbvor/loc.py`; A34
- **Verification:** test
- **Tests:** `test_ddm_and_sdm_read_as_transmitted`
- **Derived:** no

### RB-VOR-HLR-LOC-020 — Localizer sense

**The receiver shall publish a positive deviation, fly left, when the 150 Hz tone predominates.**

- **Parent:** RB-VOR-SYS-020
- **Source:** IF §3.11; Annex 10 Vol I 3.1.3.1.2
- **Verification:** test
- **Tests:** `test_sign_150_predominating_is_positive_and_swapped_tones_negate`
- **Derived:** no

Confirmed in one flight (F9).

### RB-VOR-HLR-LOC-030 — Localizer full scale

**The receiver shall publish a DDM of 0.155 as 100 % deviation.**

- **Parent:** RB-VOR-SYS-020
- **Source:** `rbvor/loc.py` `ddm_to_dev_pct()`; O26
- **Verification:** test
- **Tests:** `test_locdev_is_percent_of_full_scale_symmetric_and_clamped`
- **Derived:** no

### RB-VOR-HLR-LOC-040 — Tone frequency tolerance

**The receiver shall hold the accuracy of LOC-010 when both tones are up to 2.5 % off frequency.**

- **Parent:** RB-VOR-SYS-020
- **Source:** A34; Annex 10 Vol I 3.1.3.5.3
- **Verification:** test
- **Tests:** `test_ddm_holds_across_the_whole_legal_tone_tolerance`
- **Derived:** no

### RB-VOR-HLR-LOC-050 — Weak signal does not shrink the deviation

**The receiver shall correct the deviation for the loss of measured modulation depth caused by noise.**

- **Parent:** RB-VOR-SYS-020
- **Source:** D9
- **Verification:** test
- **Tests:** `test_a_weak_signal_does_not_shrink_the_published_deviation`
- **Derived:** no

Without it a weak signal reads nearer to the centre, the unsafe direction.

### RB-VOR-HLR-GSL-010 — Glide-slope accuracy

**The receiver shall measure the DDM of a generated glide path with an error of at most 0.001 without noise.**

- **Parent:** RB-VOR-SYS-030
- **Source:** `rbvor/gs.py`; A39
- **Verification:** test
- **Tests:** `test_ddm_noiseless`
- **Derived:** no

### RB-VOR-HLR-GSL-020 — Glide-slope sense

**The receiver shall publish a positive deviation, fly up, when the aircraft is below the glide path.**

- **Parent:** RB-VOR-SYS-030
- **Source:** IF §3.14
- **Verification:** test
- **Tests:** `test_gs_sense_negative_ddm_is_fly_down`, `test_swapped_tones_negate`
- **Derived:** no

Consistent with one flight (F7) and one ILS crossing (F9). Not measured against a known path (O32).

### RB-VOR-HLR-GSL-030 — Carrier tolerance

**The receiver shall decode a glide path whose carrier is up to 16.75 kHz from nominal.**

- **Parent:** RB-VOR-SYS-030
- **Source:** A41; Annex 10 tolerance 0.005 %
- **Verification:** test
- **Tests:** `test_a_lawful_carrier_at_the_limit_decodes_with_the_search`, `test_and_without_the_search_the_same_carrier_is_lost`
- **Derived:** no

### RB-VOR-HLR-GSL-040 — Each axis fails alone

**The receiver shall judge the localizer and the glide slope each from its own signal only.**

- **Parent:** RB-VOR-SYS-030
- **Source:** A44
- **Verification:** test
- **Tests:** `test_each_axis_fails_alone_good_loc_noise_gs`, `test_each_axis_fails_alone_noise_loc_good_gs`
- **Derived:** no

### RB-VOR-HLR-GSL-050 — One dongle, one axis at a time

**The receiver shall publish as not usable the axis that a shared dongle does not receive.**

- **Parent:** RB-VOR-SYS-050
- **Source:** A44, D10
- **Verification:** test
- **Tests:** `test_switch_to_gs_darkens_the_localizer_in_the_same_post`, `test_switch_back_to_loc_darkens_the_glide_slope_in_the_same_post`
- **Derived:** no

## 5. Validity (`QLT`)

### RB-VOR-HLR-QLT-010 — Flag before the VOR error is large

**The receiver shall report the radial as not usable before the measured error on a generated signal reaches 5°.**

- **Parent:** RB-VOR-SYS-010
- **Source:** A11
- **Verification:** test
- **Tests:** `test_T3_flag_asserts_before_the_error_becomes_misleading`
- **Derived:** no

The test uses the thresholds of A11. The shipped ones are lower (F9): finding 2.

### RB-VOR-HLR-QLT-020 — Judge the raw bearing

**The receiver shall judge the steadiness of the radial before smoothing it.**

- **Parent:** RB-VOR-SYS-040
- **Source:** A15
- **Verification:** test
- **Tests:** `test_flag_on_unstable_bearing`
- **Derived:** no

The test is on the estimator. That the controller passes the raw value is by reading the code (`controller.py` `_handle`).

### RB-VOR-HLR-QLT-030 — Weak localizer

**The receiver shall publish a deviation of 0 with a status below 4 for a localizer that fails any validity check.**

- **Parent:** RB-VOR-SYS-020
- **Source:** A37
- **Verification:** test
- **Tests:** `test_a_weak_localizer_is_flagged_and_never_shows_a_deviation`, `test_signal_lost_drops_the_deviation_at_once_never_holds_it`
- **Derived:** no

### RB-VOR-HLR-QLT-040 — Lost samples

**The receiver shall not use a measurement window in which samples were lost.**

- **Parent:** RB-VOR-SYS-040
- **Source:** F9, `rbvor/sdr.py`
- **Verification:** test
- **Tests:** `test_overrun_window_is_never_published_as_valid`, `test_overrun_window_is_not_used`, `test_gap_marks_exactly_one_window_as_overrun`
- **Derived:** no

### RB-VOR-HLR-QLT-050 — Two agreeing windows

**The receiver shall not report a value as usable after a selection before two consecutive valid windows.**

- **Parent:** RB-VOR-SYS-050
- **Source:** `rbvor/controller.py`; A14
- **Verification:** test
- **Tests:** `test_acquiring_needs_two_consecutive_valid_solutions`, `test_warming_up_is_acquiring_not_no_signal`
- **Derived:** no

## 6. Equipment and output (`EQP`)

### RB-VOR-HLR-EQP-010 — The dongle named in the configuration

**The receiver shall open only a dongle that the configuration names, and report an error naming those present when a single configured serial is absent.**

- **Parent:** RB-VOR-SYS-040
- **Source:** A27, A40
- **Verification:** test
- **Tests:** `test_unknown_serial_is_an_error_and_never_falls_back_to_index_zero`, `test_two_dongles_sharing_a_listed_serial_is_an_error`
- **Derived:** no

### RB-VOR-HLR-EQP-020 — Dongle busy or missing

**The receiver shall try again every 5 s, with a status below 4, while the dongle cannot be opened.**

- **Parent:** RB-VOR-SYS-080
- **Source:** A30, A49
- **Verification:** test
- **Tests:** `test_a_refused_dongle_is_a_state_and_keeps_the_channel`, `test_a_refused_dongle_is_tried_again_every_retry_s`
- **Derived:** no

### RB-VOR-HLR-EQP-030 — Alert for a dead dongle

**The receiver shall raise an alert on RB-01 when a dongle in use has given no samples for 5 s.**

- **Parent:** RB-VOR-SYS-080
- **Source:** A49
- **Verification:** test
- **Tests:** `test_a_dongle_pulled_mid_reception_is_released_retried_and_alerted`, `test_rest_alerts_raise_once_and_clear_by_id`
- **Derived:** no

### RB-VOR-HLR-EQP-040 — One status decides

**The receiver shall state the usability of each value only by its status code, 4 or 5 meaning usable.**

- **Parent:** RB-VOR-SYS-040
- **Source:** IF §3.5, §4 item 1; A26
- **Verification:** test
- **Tests:** `test_vorstatus_is_the_only_difference_between_valid_and_not`, `test_degraded_is_4_tracking_is_5`
- **Derived:** no

### RB-VOR-HLR-EQP-050 — A change is sent at once

**The receiver shall send a changed status to the bridge without waiting for the keep-alive.**

- **Parent:** RB-VOR-SYS-060
- **Source:** IF §3.4
- **Verification:** test
- **Tests:** `test_going_invalid_is_a_change_and_sends`
- **Derived:** no

### RB-VOR-HLR-EQP-060 — Selection survives a restart

**The receiver shall read the selected frequency from the bridge at each connection.**

- **Parent:** RB-VOR-SYS-010
- **Source:** A31
- **Verification:** test
- **Tests:** `test_a_channel_set_before_we_connected_is_picked_up`, `test_under_a_bridge_a_refused_dongle_waits_and_the_channel_is_restored`
- **Derived:** no

### RB-VOR-HLR-EQP-070 — Listening does not touch the bearing

**The receiver shall send the same payloads at the same times with listening on, off, or with a sound card that fails.**

- **Parent:** none
- **Source:** A52, RBP-003-20, -30
- **Verification:** test
- **Tests:** `test_every_payload_and_its_time_are_the_same_with_any_sound_card`
- **Derived:** yes

Derived.

### RB-VOR-HLR-EQP-080 — A bad configuration stops the start

**The receiver shall not start with a configuration that has an unknown key, a missing section or half a calibration.**

- **Parent:** RB-VOR-SYS-040
- **Source:** `rbvor/config.py`; A2, A9
- **Verification:** test
- **Tests:** `test_unknown_key_is_rejected_not_ignored`, `test_missing_section_is_rejected`, `test_half_a_calibration_is_rejected`
- **Derived:** no
