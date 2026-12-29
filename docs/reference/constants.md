---
icon: lucide/sliders
---

# Constants

Values compiled into the code rather than passed as flags. Change them by
editing the module, not the command line.

## Capture and FFT

`src/openflight/rolling_buffer/processor.py`

| Constant | Value | Meaning |
| --- | --- | --- |
| `SAMPLE_RATE` | 30,000 | Samples per second |
| `WINDOW_SIZE` | 128 | Samples per FFT window |
| `FFT_SIZE` | 4,096 | Zero-padded FFT size |
| `STEP_SIZE_STANDARD` | 128 | Non-overlapping step |
| `STEP_SIZE_OVERLAP` | 32 | Overlapping step, high resolution |
| `DC_MASK_BINS` | 150 | ~15 mph exclusion zone around DC |
| `MAGNITUDE_THRESHOLD` | 3 | Minimum peak magnitude |
| `MIN_PEAK_SEPARATION_BINS` | 50 | ~5 mph; rejects sidelobe duplicates |
| `MAX_PEAKS_PER_DIRECTION` | 3 | |

`--sample-rate` overrides the rate at runtime. Lowering it lengthens the buffer
but reduces the maximum measurable speed: 25 ksps gives 174 mph over 164 ms,
27 ksps gives 187 mph over 152 ms.

## Radar physics

| Constant | Value | Meaning |
| --- | --- | --- |
| `WAVELENGTH_M` | 0.01243 | 24.125 GHz |
| `MPS_TO_MPH` | 2.23694 | |
| `ADC_RANGE` | 4,096 | 12-bit ADC |
| `VOLTAGE_REF` | 3.3 | Reference voltage |

At 24.125 GHz, 1 mph produces roughly a 71.7 Hz Doppler shift.

## Club extraction

| Constant | Value |
| --- | --- |
| `CLUB_BRANCH_HISTORY_MS` | 30.0 |
| `CLUB_BALL_ONSET_SEARCH_MS` | 10.0 |
| `CLUB_BALL_MATCH_MIN_MPH` | 4.0 |
| `CLUB_BALL_MATCH_FRACTION` | 0.06 |
| `CLUB_PLATEAU_LOOKBACK_MS` | 18.0 |
| `CLUB_PLATEAU_GUARD_MS` | 4.0 |
| `CLUB_PLATEAU_QUANTILE` | 0.70 |
| `CLUB_BALL_CONTAMINATION_RATIO` | 0.95 |
| `CLUB_TERMINAL_START_MS` | −2.5 |
| `CLUB_TERMINAL_END_MS` | 1.0 |
| `CLUB_MAX_PLAUSIBLE_SPEED_MPH` | 150.0 |

## Spin detection

Amplitude-envelope demodulation. See
[rolling buffer & spin detection](../how-it-works/rolling-buffer.md).

| Constant | Value | Meaning |
| --- | --- | --- |
| `SPIN_BANDPASS_BW_HZ` | 700 | ±700 Hz around ball Doppler |
| `SPIN_BANDPASS_ORDER` | 4 | Butterworth order |
| `SPIN_ENVELOPE_FFT_SIZE` | 8,192 | Zero-padded envelope FFT |
| `SPIN_MIN_SEAM_HZ` | 33.0 | ~2,000 RPM floor |
| `SPIN_MAX_SEAM_HZ` | 200.0 | 12,000 RPM ceiling |
| `SPIN_MIN_SAMPLES` | 600 | ~20 ms minimum ball signal |
| `SPIN_SNR_HIGH` | 8.0 | High-confidence threshold |
| `SPIN_SNR_MEDIUM` | 5.0 | Medium-confidence threshold |
| `SPIN_SNR_MIN` | 2.5 | Minimum to report at all |
| `SPIN_AUTOCORR_MIN` | 0.3 | Minimum normalised correlation |
| `SPIN_MIN_CYCLES` | 2 | Minimum seam cycles |
| `SPIN_DC_LEAKAGE_BINS` | 1 | Low bins zeroed |
| `SPIN_LOW_BAND_SUSPECT_MAX_RPM` | 3,100.0 | |
| `SPIN_DETREND_POLY_ORDER` | 3 | |
| `SPIN_SIGNAL_LOSS_SMOOTH_SAMPLES` | 90 | ~3 ms moving average |

`SPIN_CONFIDENCE_HIGH` (0.7, in `launch_monitor.py`) is the threshold above
which measured spin is trusted for physics.

## Ballistics

`src/openflight/ballistics.py` — see
[ballistics & carry](../how-it-works/ballistics.md) for the model and its
references.

| Constant | Value |
| --- | --- |
| `BALL_MASS_KG` | 0.04593 |
| `BALL_RADIUS_M` | 0.02135 |
| `AIR_DENSITY_STD` | 1.225 |
| `CD_POLY` | (0.1304, 0.9287, -0.8259) |
| `CL_POLY` | (0.0504, 1.2031, -1.1490) |
| `SP_FIT_MAX` | 0.75 |
| `SPIN_DECAY_RATE` | 0.04 |
| `GRAVITY` | 9.81 |
| `DT_SECONDS` | 0.002 |
| `MAX_FLIGHT_SECONDS` | 15.0 |
| `SAMPLE_INTERVAL_S` | 0.05 |

## Thresholds

| Value | Setting |
| --- | --- |
| Minimum ball speed | 15 mph (35 mph in speed-triggered mode) |
| Trigger latency, `sound` | ~10 µs |
| Trigger latency, `speed` | ~5–6 ms |
| Rolling-buffer dump | 40,556 bytes |
| K-LD7 OS-CFAR threshold factor | 8.0 *(deprecated hardware)* |

## IWR6843 firmware tunables

The firmware constants a replay may override, from
`src/openflight/iwr6843/tunables.py`. The defaults are read from the C
`*_cfg_defaults()` functions, which stay the one source; change one there and
rebuild the firmware image.

- **On the board** they are compiled in, with four exceptions: the two
  ball-fit heights (`trackCfg fitGeom`; the kiosk sends the calibration's
  heights), `impact.minPoints` (`trackCfg impact minPoints`, from
  `--iwr6843-club-min-points`), the leave rule's four `confirm` settings
  (`trackCfg leave`, from `--iwr6843-leave-confirm`; both firmware 1.1.0,
  [#491](https://github.com/open-flight/openflight/issues/491)) and the
  trigger window (`triggerCfg`). The tee band's width (`trackCfg impactFit`) and the ball
  threshold (`trackCfg ballSnr`) are runtime settings too, but not in this
  table: the dump viewer has fields for them.
- **In a replay** any of them can be overridden from Python with
  `firmware_replay.ReplayConfig(overrides={"ball.fit.gateK": 3.0})`, and
  `scripts/analysis/fit_constants.py` sweeps each one across its **Sweep**
  range against the labelled dumps. The dump viewer sets only the two
  heights (from the page, the session log or the calibration).

A test fails when this table and the firmware disagree. Regenerate it with
`uv run python -m openflight.iwr6843.tunables --docs`.

<!-- tunables:begin (uv run python -m openflight.iwr6843.tunables --docs) -->

### Self-trigger (`l3_trigger`)

| Constant | Default | Sweep | What it does |
| --- | --- | --- | --- |
| `trig.approachBins` | 12 | 4–24, step 2 | Bins short of the aim the self-trigger watches for the club coming in. |
| `trig.pastBins` | 3 | 1–8, step 1 | Bins past the aim it also watches. |

### Club track (`l3_club_track`)

| Constant | Default | Sweep | What it does |
| --- | --- | --- | --- |
| `club.gateBins` | 3 | 1–6, step 0.5 | Club track: association gate around the predicted bin. |
| `club.maxMisses` | 2 | 0–5, step 1 | Club track: frames coasted on the prediction before the track is dropped. |
| `club.minConfidence` | 0.2 | 0–0.8, step 0.1 | Club track: least confidence a target needs to start a track. |
| `club.minAcquireDopplerMps` | 1 | 0–4, step 0.5 | Acquisition prefers a target whose aliased Doppler reads at least this; a body standing in the lane reads under 1 m/s. 0: no preference. |
| `club.maxSameBinPoints` | 2 | 1–5, step 1 | After impact, one consecutive point more than this in one bin releases the track: a hand or body, not the club. 0: off. |
| `club.approachMaxSameBinPoints` | 1 | 1–5, step 1 | Before impact the same rule, stricter: the club never holds a bin for two points. 0: off. |
| `club.standingFrames` | 2 | 0–6, step 1 | A return that has stood in its bin this many frames is never a club candidate. 0: off. |
| `club.kf.accelSigmaMps2` | 1500 | 100–5000, step 100 | Club reconstruction (replay and viewer only, not run on the board): acceleration process noise. |
| `club.kf.rangeSigmaM` | 0.03 | 0.005–0.1, step 0.005 | Club reconstruction: one range measurement's error. |
| `club.kf.angleSigmaRad` | 0.2618 (15°) | 0.02–0.6, step 0.02 | Club reconstruction: one angle's error at full angle confidence. |
| `club.kf.chi2Gate` | 9.21 | 2–20, step 1 | Club reconstruction: gate on an angle pair's innovation (2 degrees of freedom). |
| `club.acquireMinStepBins` | 0.75 | 0.25–2, step 0.25 | Candidate acquisition: a track starts only when a later target steps on from a candidate by at least this many bins a frame ... |
| `club.acquireMaxStepBins` | 0 | 0–6, step 0.5 | ... and at most this many. 0 (off): take the best target of one frame. |
| `club.acquireDopplerTolMps` | 9 | 1–9, step 1 | ... with an aliased Doppler this close to the candidate's. 9, half the alias span: any. |
| `club.acquireMinConfidence` | 0 | 0–0.4, step 0.05 | ... from a candidate at least this confident. |
| `club.acquireExpectedStepBins` | 2 | 1–3.5, step 0.25 | Of several confirming pairs, the one whose step per frame is nearest this. |

### Ball track, hypotheses and fit (`l3_ball_track`, `l3_ball_hyp`, `l3_ball_fit`)

| Constant | Default | Sweep | What it does |
| --- | --- | --- | --- |
| `ball.minDepartureMps` | 10 | 5–25, step 2.5 | Ball track: range rate the second point must show, and the speed the stall rule expects. |
| `ball.originGateBins` | 8 | 2–16, step 2 | Ball track: acquire within this many bins beyond the ball's origin ... |
| `ball.minDepartureBins` | 1 | 0.5–3, step 0.5 | ... and at least this many beyond it: the impact echo and the resting club sit at the origin. |
| `ball.launchPoints` | 6 | 3–10, step 1 | Earliest ball points fitted for the launch speed. |
| `ball.stallFrames` | 2 | 0–4, step 1 | A confirmed ball track whose newest point is not a ball's distance beyond the point this many back is a still return and is dropped (#429). 0: off. |
| `ball.stallToleranceBins` | 0.5 | 0–1.5, step 0.25 | Slack on that distance. |
| `ball.launchHeadTolBins` | 0.5 | 0–3, step 0.25 | The launch speed skips the track's oldest points while each is more than this many bins off the line through the next launchPoints points, and the track drops such a point once all launchPoints follow it. 0: off. |
| `ball.core.gateBins` | 6 | 2–12, step 1 | Ball track: association gate around the predicted bin. |
| `ball.core.maxMisses` | 3 | 0–4, step 1 | Ball track: frames coasted before the track is lost. |
| `ball.hyps.spawnBehindM` | 0.04688 | 0–0.2, step 0.025 | Ball hypotheses: a hypothesis may start from the origin less this ... |
| `ball.hyps.spawnBeyondM` | 0.4688 | 0.2–0.75, step 0.05 | ... to the origin plus this (plus the top speed times the time since the gate). |
| `ball.hyps.gateM` | 0.07031 | 0.025–0.15, step 0.025 | Ball hypotheses: association half-width at zero elapsed time ... |
| `ball.hyps.gateMps` | 8 | 2–16, step 2 | ... growing by this speed uncertainty over the gap. |
| `ball.hyps.coastUs` | 6000 | 0–12000, step 3000 | Ball hypotheses: longest a hypothesis goes without a point ... |
| `ball.hyps.impactCoastUs` | 18000 | 6000–30000, step 3000 | ... or this long while its newest point is near the tee, where the club hides the ball. |
| `ball.hyps.classifyPoints` | 4 | 2–8, step 1 | Ball hypotheses: points before a hypothesis may be the ball. |
| `ball.hyps.maxResidualBins` | 1 | 0.25–2.5, step 0.25 | Ball hypotheses: largest RMS about the fitted line. |
| `ball.hyps.dopplerToleranceMps` | 2.5 | 1–6, step 0.5 | Ball hypotheses: a point agrees when its Doppler is this close to the line's rate. |
| `ball.hyps.fastSupportFraction` | 0.55 | 0.3–0.9, step 0.05 | Fastest-credible rule: a faster hypothesis with at least this fraction of the best one's points beats a slow winner. |
| `ball.fit.angleSigmaRad` | 0.2094 (12°) | 0.02–0.6, step 0.02 | Ball fit: one point's angle scatter. |
| `ball.fit.gateK` | 2.5 | 1–5, step 0.25 | Ball fit: a point further than gateK times angleSigmaRad from the fitted direction is rejected. |
| `ball.fit.minAccepted` | 4 | 3–8, step 1 | Ball fit: fewer kept angles gives no direction (the firmware clamps it to at least 3). |
| `ball.fit.maxAngleSigmaRad` | 0.06981 (4°) | 0.01–0.2, step 0.01 | Ball fit: a VLA 1-sigma beyond this is uncertain, no direction; the HLA is reported only when its own 1-sigma is inside it too. |
| `ball.fit.maxRmsRad` | 0.2618 (15°) | 0.05–0.6, step 0.05 | Ball fit: kept points' RMS beyond this is scatter, no direction. |
| `ball.fit.vlaMinRad` | -0.03491 (-2°) | -0.2–0, step 0.01 | Ball fit: the lowest vertical launch searched, just under level. A steeper dive puts the ball under the floor, where its mirror image fits a low launch better than the launch itself. |
| `ball.fit.radarHeightM` | 0.152 | 0.02–0.6, step 0.01 | Ball fit: antenna centre above the floor. The board takes it at runtime (`trackCfg fitGeom`). |
| `ball.fit.teeBallHeightM` | 0.04 | 0.02–0.6, step 0.01 | Ball fit: ball centre above the floor at rest (`trackCfg fitGeom`). |

### Impact fit (`l3_impact_fit`)

| Constant | Default | Sweep | What it does |
| --- | --- | --- | --- |
| `fit.fitPoints` | 4 | 3–8, step 1 | Impact fit: points nearest the tee band fitted per track. |
| `fit.minPoints` | 3 | 2–5, step 1 | Impact fit: fewer points and that track gives no estimate. |
| `fit.ballMinMps` | 15 | 5–30, step 2.5 | Impact fit: slowest ball-out line accepted. |
| `fit.clutterSigmas` | 0 | 0–8, step 0.5 | Before impact, drop a club target that does not beat its bin's clutter by this many spreads. 0: off. |

### Range rules (`l3_impact`)

| Constant | Default | Sweep | What it does |
| --- | --- | --- | --- |
| `impact.minPoints` | 4 | 3–6, step 1 | Range rules (crossing and end): club points the club-in line needs before either may fire. The board takes it at runtime (`trackCfg impact`). |

### Leave rule (`l3_leave`)

| Constant | Default | Sweep | What it does |
| --- | --- | --- | --- |
| `leave.confirmFrames` | 3 | 0–6, step 1 | Leave rule: frames after the ball's first step in which it must be seen again on its line. 0: fire on the step. |
| `leave.confirmHits` | 2 | 0–2, step 1 | ... in this many of them. |
| `leave.confirmBins` | 1.5 | 0.5–3, step 0.25 | ... within this many bins of the line. |
| `leave.confirmSnr` | 4 | 2–8, step 0.5 | Leave rule: on those frames a return counts at this many times the median beyond the band (6 for the first two). |

### Post-impact scan (`l3_scan`)

| Constant | Default | Sweep | What it does |
| --- | --- | --- | --- |
| `scan.postBins` | 12 | 4–48, step 2 | After impact, bins scored following the ball (each costs about 73 µs of R4F time). |
| `scan.postBehindBins` | 3 | 0–8, step 1 | The ball's window starts this many bins short of it. |
| `scan.postClubBins` | 4 | 0–16, step 2 | After impact, bins scored following the club. |

<!-- tunables:end -->

## Related

- [CLI flags](cli.md) — what can be changed at runtime
- [Configuration files](configuration.md) — settings held in files
