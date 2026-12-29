---
icon: lucide/move-diagonal
---

# Horizontal Launch and Club Path

The horizontal plane: where the ball started and where the club was going. Both
come from the same pre-impact frames, and both depend on a correctly set
target-line reference.

The numbers on the shot are the board's: in the session log's `shot_detected`
entry, `experimental_club_path_deg` with `experimental_club_path_status` set
to `onboard`. The host estimates this page describes, TX2 horizontal launch
and the host club path with its `accepted` and `rejected_*` statuses, run only
on `--debug` readbacks and are logged for comparison. The separation test
below therefore needs `--debug` sessions.

## Horizontal Ball Launch

The shot's horizontal launch is the board's: the horizontal angle of its ball
fit, with `--iwr6843-azimuth-offset-deg` added. The board's own zero is
`azimuth_offset_rad` from the [azimuth calibration](azimuth-check.md). A
launch measured without a locked ball, or one the fit is not certain of, is
left off the shot ([launch angle](../how-it-works/launch-angle.md#when-the-shot-shows-an-estimate-instead)).

The rest of this section is the host's TX2 estimate, which is logged on
`--debug` readbacks and never put on the shot.

TX2 measures horizontal ball launch from phase relative to the TX1/TX3 phase
center. The IWR6843LEVM TX2 baseline is one-half wavelength; OpenFlight applies
that board geometry and uses the OPS ball speed when removing TDM motion phase.
This keeps multipath in the TI range slope from rotating the horizontal result.

Each physical board and enclosure can retain a static target-line phase. Pass
the phase measured by horizontal aim calibration when starting OpenFlight:

```bash
scripts/start-kiosk.sh --iwr6843 \
  --iwr6843-horizontal-phase-reference-rad -0.33434
```

`-0.33434 rad` is the measured reference for the OpenFlight prototype setup,
not a universal default. It was calibrated from 18 wide-IQ16 shots against
TrackMan using the eight-frame horizontal estimator, then frozen before a
separate 41-shot holdout. The holdout produced 0.948 degrees MAE at full
coverage and 0.797 degrees MAE on the 37 shots that passed the 0.90 phase-
coherence gate.

Recalibrate this value after changing the radar board, enclosure, antenna
orientation, or target-line alignment. To evaluate a TrackMan-aligned session
and calculate a setup-specific phase reference, run:

```bash
uv run python scripts/analysis/evaluate_iwr_horizontal_models.py \
  path/to/trackman_openflight_aligned.csv
```

The value is subtracted in phase space before conversion to degrees. Omitting
it leaves the host's estimate relative to the board's uncalibrated RF phase
zero, which can create a consistent left/right bias in the logged number even
when the enclosure is aimed correctly. It does not change the shot. This is
separate from `--iwr6843-azimuth-offset-deg`, the geometric target-line
correction added to the board's horizontal launch and club path.

## Club Path

Club path is the horizontal direction the club head travels through impact.
On the shot it is the board's fit of position against time over the newest
club-track points before the fire (up to 8). The host estimate on `--debug`
readbacks searches six pre-impact frames for the club and fits the path over
the four before the impact frame, plus that frame. Positive is in-to-out,
negative out-to-in, following TrackMan. **Right-handed only.**

The fixture figures below are the host estimate's.

Measured on a first-principles fixture across ±12°, absolute error grows with
angle rather than staying flat: 0.034° at 4°, 0.092° at 8°, and 0.297° at
12°, worst at the largest angle measured (0.303° at −12°). The ±12° pair
(0.297° vs. 0.303°) differs by only about 0.006°, so the residual is
symmetric rather than sign-dependent. It is not, however, a fixed percentage
of the angle — 0.034° at 4° is under 1%, while 0.297° at 12° is about
2.5% — so quote it as ±0.3° working precision across the measured ±12° range
rather than a percentage. Two explanations for the growth are on the table
and neither is settled: it may be discretisation (range-bin quantisation,
the tracker's 1.2-bin inlier tolerance, phase inversion at small angles), or
it may be structural — the club's range comes from a *linear* fit against a
genuinely nonlinear true range, which fits the observed growth pattern
better. A future improvement may reduce the residual either way. It ships
experimental.

Do not extrapolate ±0.3° beyond ±12°: an out-of-band check during
development read about 0.57° at ±16°, roughly double the 12° figure and
consistent with the growth trend. That figure is indicative only — it is not
covered by a test — but a strong out-to-in path can exceed 12°, and an
operator trusting ±0.3° there would be relying on a number nobody measured.

### Calibrate the azimuth first

Run the [azimuth calibration](azimuth-check.md) once per board and `--save`
it. It fits `azimuth_offset_rad`, the board's own zero, which the kiosk loads
on its own. The target-line reference below is the aim of the unit on top of
that zero.

### Set the target-line reference

Club path is relative to the target line, and the array calibration cannot
supply where the radar's boresight points. Measure the angle between boresight
and your target line, then pass it:

```bash
scripts/start-kiosk.sh --iwr6843 --iwr6843-azimuth-offset-deg 1.5
```

Positive means boresight points right of the target line. The value is added
to the measured path and to horizontal launch. Left at 0, club path is reported relative to boresight
rather than the target line, which is fine for separation testing but not for
absolute numbers.

This flag is not optional trim. The estimator fits `x(t)` and `y(t)` in
Cartesian coordinates and reports `path = atan2(v_y, v_x)`, so absolute
azimuth enters *additively* rather than cancelling out: a constant
per-element phase error from the shipped array calibration (measured on a
different board than the one it ships on) shifts the reported path by a
constant. The azimuth calibration's `azimuth_offset_rad` removes that shift on
the board; `--iwr6843-azimuth-offset-deg` then adds the unit's aim relative to
the target line.

### Why this can't be the ball

Two independent checks keep a mis-tracked ball from being reported as club
path, and both were verified. First, the pre-impact time window excludes the
ball's flight — the club and ball share overlapping radial speed ranges, so
without the window the tracker would lock onto the ball. Second, even inside
that window the OPS club-speed cross-check rejects a ball track: a ball's
radial speed against club-speed bounds produces a projection factor of about
1.26, which falls outside the accepted 0.70–1.20 window.

### Validate with a separation test

Record three sessions of about 10 shots each, then compare them:

```bash
uv run python scripts/iwr6843/club_path_report.py \
  --out-to-in session_A.jsonl \
  --square     session_B.jsonl \
  --in-to-out  session_C.jsonl
```

It passes when the group means are ordered correctly and each adjacent gap
exceeds the within-group spread. Exit status is non-zero when they do not
separate.

A session can fail for four distinct reasons, and the report names which one
fired because each needs a different fix from the operator:

- **Groups out of order** — the swings themselves may not have been distinct
  enough; swing more deliberately between blocks.
- **A group has fewer than 5 accepted shots** — below that, a group's own
  stdev is too noisy to support a separation claim; hit more shots.
- **A gap falls below the 0.3° measurement floor** — grounded in the 0.303°
  max residual measured on the fixture above; a gap this small is below
  instrument precision at any sample size, so more shots won't fix it —
  re-check the geometry (mount, tee range, azimuth offset) instead.
- **A gap does not exceed the within-group spread** — the two groups overlap;
  swing more consistently within each block, or hit more shots.

The 0.3° floor sits at the measured residual, not comfortably above it —
for the intended use (in-to-out vs. out-to-in, which typically differ by
8–15°) that's irrelevant, but an operator chasing a marginal ~0.4° group
separation should know the floor isn't a wide safety margin.

### Reading `club_path.status` in the session log

The `club_path` object in an `iwr6843_capture` entry is the host estimate from
a `--debug` readback, with one of the statuses below. The board's club path is
on the shot instead (`shot_detected`: `experimental_club_path_status` is
`onboard`).

| Status | What it means |
|---|---|
| `accepted` | Club path measured; `confidence` reflects fit quality |
| `rejected_requires_three_tx` | Capture wasn't a 3-TX dump; TX2 phase needs all three transmitters |
| `rejected_no_impact_time` | No impact time to place the pre-impact window on |
| `rejected_no_pre_impact_frames` | The capture contains no pre-impact window |
| `rejected_no_impact_frame` | The capture does not hold the frame impact falls in |
| `rejected_impact_contact_mismatch` | The tracked mover misses the tee by more than 0.20 m at impact |
| `rejected_no_club_track` | No mover near the tee passed the club gates — check the tee range and that the radar sees the hitting area |
| `rejected_club_speed_mismatch` | The tracked mover's speed does not match the OPS club speed, so it is probably hands or body, not the club |
| `rejected_insufficient_snapshots` | Too few usable pre-impact samples |
| `rejected_azimuth_fit` | The azimuth track was too noisy to fit |
| `rejected_phase_span` | Phase swing across the window far larger than physically possible; a broken track |
| `..._recovered_impact` suffix | The ball estimate gave no impact time, so it came from the rolling prior |
| `..._tdm_sign_fallback` suffix | The ball estimate was rejected, so the TDM sign came from the configured policy rather than measurement |

