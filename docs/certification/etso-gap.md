# ETSO gap check for the VOR and ILS receiver

Certification roadmap point **C7**, second half. Draft of 2026-12-31. Requirements: [`requirements.md`](requirements.md).
Written by an engineer's assistant; not the opinion of a DER (FAA) or CVE (EASA). **No application is planned** (roadmap point A7).

## Result

1. **rb-vor is far from an ETSO, and the distance cannot be measured yet.** The three ETSOs contain almost no numbers. The limits are in EUROCAE documents that must be bought. Everything below marked "unknown" waits for them.
2. **The only accuracy limit in the free texts is for the VOR:** ±2.7° (Europe) or ±3.0° (USA). In flight the average error of each of the three stations of F10 was at most 1.4°, but the spread was large enough to pass 2.7° at times.
3. **The largest gaps need no purchase to see:** the hardware, no environmental test, no development assurance, no localizer identifier, and Doppler stations of the kind used in Europe never tested.
4. **There is an easier European entry, not yet in the roadmap: CS-STAN CS-SC056c, "Installation of VOR equipment".** It still asks for ETSO-2C40c "or equivalent standards".

## 1. The standards

Read in full: the three ETSOs, CS-ETSO Amendment 18 Subpart A section 2, CS-SC056c. **Not read:** every document in the last column.

| Function | ETSO, in force | Frequency range | Performance standard, to buy |
|---|---|---|---|
| VOR | ETSO-2C40c, 24.10.2003 | 108–117.95 MHz | ED-22B (1988), or DO-196 with the additions of the ETSO |
| ILS localizer | ETSO-2C36f, 24.10.2003 | 108–112 MHz | ED-46B (1995) with amendment 1 (1997) |
| ILS glide slope | ETSO-2C34f, 24.10.2003 | 328.6–335.4 MHz | ED-47B (1995) with amendment 1 (1997) |

None of the three states a failure class. Our own hazard assessment decides, and CS-ETSO 2.4.1 asks the applicant to declare it.
For comparison, the FAA's guide table for IFR aeroplanes (AC 23.1309-1E, appendix 1) calls misleading information *Major* on a primary navigation display with Category I ILS, and *Minor* for navigation information on a multifunction display.
RB-01 rates FHA-NAV-1 Minor–Major, level D.

## 2. Gaps

| # | What is asked | Where | What we have | Gap |
|---|---|---|---|---|
| G1 | VOR bearing accuracy ±2.7° (ED-22B) or ±3.0° (DO-196) | ETSO-2C40c 3.2 | §3 and §4 below | **Open.** The test conditions are in the documents we do not have |
| G2 | Performance of the localizer and glide slope | ED-46B, ED-47B | our own limits | **Unknown** |
| G3 | Reception of alternating-sideband (ASB) Doppler VOR, common in Europe | ETSO-2C40c 3.2 | our generator makes one simple kind of Doppler signal | **Not tested.** Needs a generator for ASB, then a flight at a known Doppler station |
| G4 | Behaviour next to strong signals: selectivity, intermodulation, FM broadcast | expected in all three standards, not confirmed | an RTL-SDR with an 8-bit converter; FM broadcast overloaded it in flight (F7) | **Large, hardware.** Not solvable in software |
| G5 | Environmental tests, DO-160D change 3 to G change 1 | CS-ETSO 2.1 | none | **Nothing done.** Consumer USB dongle and Raspberry Pi |
| G6 | Software development assurance, AMC 20-115 (DO-178C) | CS-ETSO 2.2 | requirements, tests, and review by one person; no plans | **Large.** Also: Python, NumPy, SciPy and Linux have no assurance evidence |
| G7 | Hardware development assurance, AMC 20-152 | CS-ETSO 2.3 | none | At level D, no DO-254 is required (roadmap A2) |
| G8 | Multi-core processor, AMC 20-193 | CS-ETSO 2.2, 2.3 | Raspberry Pi, four cores | Not needed at level D (roadmap A2); needed at C |
| G9 | Identification of the station by ear | expected, not confirmed | VOR: built, never heard on a sound card. **Localizer: not built** | Decide if the localizer identifier is wanted |
| G10 | A display and controls that follow the standard | expected, not confirmed | the RB-01 pages, outside rb-vor | See roastbeef, ETSO-C113b |
| G11 | Marker beacons | ETSO-2C35d, not read | none | Not planned |
| G12 | Marking, quality system, approved organisation | CS-ETSO Subpart A 1.2; Part 21 Subpart O | none | Roadmap H2 |

"Expected, not confirmed" means: usual for such a receiver, but we have not seen the text.

## 3. What was tested on a computer

Generated signals, noise added, the shipped configuration, and the real controller: the error of what was on the bridge while the status said "usable".
Conditions: 3 values of the radial or deviation × 1 to 3 noise seeds, 20 to 30 s each. Noise alone: 18 runs of 40 s for each function.
This is too little for a statement about rare events.

| Signal to noise in the channel | VOR, degrees | Localizer, % of full scale | Glide slope, % of full scale |
|---|---|---|---|
| 30 dB | below 0.5 / below 0.5 | – | – |
| 6 dB | 0.6 / 1 | 4.9 / 14 | 4.5 / 12 |
| 3 dB | 1.0 / 2 | 8.1 / 20 | none |
| 0 dB | 1.7 / 4 | **14 / 40** | – |
| −3 dB | **3.1 / 8** | **26 / 67** | – |
| −6 dB | none | **70 / 115** (rare: 9 of 549 samples) | – |
| noise alone | none | none | none |

**Bold: outside our own limit** (SYS-010 to SYS-030); findings 1 and 2 in `requirements.md`.
*RMS / largest; "–" = not run; "none" = never reported as usable.* 100 % is full deflection. The published VOR radial is a whole degree.
These figures say nothing about antennas, interference, or errors that our generator and our decoder have in common.

## 4. What was tested in flight

Truth is the GPS track. All flights used one aircraft and one antenna installation.

| Function | Evidence | Result |
|---|---|---|
| VOR | 5 stations: CMP and PRU (F8, F9), FOL, RIM, CHI (F10) | mean error +0.1° to +1.4° on the three stations of F10, spread (1 sigma) 0.4° to 1.9°; CMP spread 0.86° (its average proves nothing: the calibration was set on it). Replayed weak windows of PRU reached 9.5° |
| VOR near a station, 2 to 8 nm | CHI, radial moving through 154° | followed in the right sense |
| Localizer | **one** crossing of LIRZ ILS 01, 17 windows inside the course sector (F9) | sense and scale right; 7 to 9 % of full scale RMS, 18 % at most |
| Glide slope | one recording (F7) and the same crossing (F9) | sense plausible; **scale and accuracy not measured** (O32) |

**Never tested, on the ground or in flight**
- a complete approach with localizer or glide slope;
- a full circle around a VOR, which shows the shadow of the airframe;
- a VOR known to be an ASB Doppler station;
- the receiver against a calibrated signal generator or a certified receiver;
- temperature, vibration, supply voltage, radio emissions;
- the effect of the aircraft's own transmitters;
- the processor load of the shipped version on the Raspberry Pi (O13, O28, O34);
- the identifier on a real sound card (O41).

## 5. The CS-STAN entry for VOR equipment

CS-SC056c (CS-STAN Issue 4) covers the installation of VOR equipment "including the localiser/glideslope indicator and converter", in aeroplanes that are not complex motor-powered and in any ELA2 aircraft.

| Condition | rb-vor |
|---|---|
| Authorised to ETSO-2C40c or later, "or equivalent standards" | no |
| Suitable for the environmental conditions, CS STAN.42 | not shown |
| Installation instructions and tests of the manufacturer | bench guide only |
| Antennas are not included | our antenna arrangement needs its own approval (O6) |
| Does not extend what the aircraft may do | fits: VFR, supplemental |
| Release by the pilot-owner | not allowed |

So it does not help today. "Equivalent standards" is worth one question to EASA or a CVE.

## 6. Decisions for the maintainer

| # | Question | Proposal |
|---|---|---|
| 1 | Localizer limits: keep the flight-test values of F9? | **Go back to 26 dB and 0.20**, see finding 1 in `requirements.md` |
| 2 | VOR limit `flag_am_threshold`: keep 0.17? | Decide with the next flights, see finding 2 |
| 3 | Buy ED-22B, ED-46B, ED-47B? | Not now. Only if an ETSO or CS-SC056c becomes a goal. ED-22B first |
| 4 | Add CS-SC056c to the certification roadmap? | Yes, as a question for the CVE |
| 5 | Localizer identifier by ear? | Yes, later. The parts exist since RBP-003 |
| 6 | A generator for ASB Doppler signals? | Yes. It costs no money and closes the first half of G3 |
