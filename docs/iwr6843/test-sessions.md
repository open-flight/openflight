---
icon: lucide/sliders-horizontal
---

# Test Sessions and Replay

Optional. Log diagnostic sessions against known shots, understand where the
estimator stops being trustworthy, and replay saved captures offline to test
changes without swinging a club.

To calibrate this board, run the [azimuth calibration](azimuth-check.md)
instead: it is the only step that writes the board's calibration file.

!!! tip "Testing? Run with `--debug`"

    Without it no `.l3dump` is saved, so nothing from the session can be
    replayed or shared. With it, wait 7-9 seconds between shots while the
    IWR6843 offloads each dump. See [Keep `--debug` on while testing](verify.md#keep-debug-on-while-testing).

## What Calibration Does

Nothing on this page writes a calibration. The fire decision uses none (the
bin it watches does come from the range bias and the array depth); after the
fire, the array elements set the vertical launch, `azimuth_offset_rad` the
horizontal launch and club path, tilt the launch angle 1:1, the range bias the
board's positions and the radar height the ball fit's tee anchor. The
[azimuth calibration](azimuth-check.md) is the only step that writes this
board's file. The full table and load order are in
[What Calibration Does](index.md#what-calibration-does).

![What each calibration value changes](../assets/calibration-effects.svg)

## Run A Test Session

`calibrate.py` logs a diagnostic session and writes no calibration (the name
predates the [azimuth calibration](azimuth-check.md)). Stop the kiosk first so
it releases BCM17 and both serial ports. The command uses the same OPS
trigger, OPS processing and TI capture as the server. Unlike the kiosk it
reads every capture back and reports the host's LCMF-v1 angle (with the
[OPS-guided second pass](low-confidence-recovery.md)); the board's own result,
which is what a kiosk shot carries, is not written to
`calibration_session.jsonl`. It triggers on the sound detector
unless you pass `--self-trigger` (see
[Builds Without A Sound Detector](#builds-without-a-sound-detector)).

Test sessions need IWR6843 firmware 1.1.1. Older firmware still runs, but
everything up to 1.1.0 computes the board's own launch angle, club path and
angle of attack wrong
([#537](https://github.com/open-flight/openflight/issues/537)),
1.0.7 cannot be sent back to the old fire rules from the kiosk, 1.0.5 and
1.0.6 fire on the old rules (three club points, and a ball not seen again),
and anything before 1.0.5 has no fire record in its dumps and keeps the
default mount heights. The kiosk warns at startup below 1.1.1, with the file
to flash.

A test session is the first step of the loop every change goes through:
record with `--debug`, label the swings in the [dump viewer](dump-viewer.md), replay them
through the firmware, change one thing, then soak and test in the field.

![The improvement loop](../assets/improvement-loop.svg)

Record what the shared sets are short of: the 2 ms default beside a reference
monitor, and non-shots on purpose (waggles, practice swings at the tee,
someone walking past), with notes saying which they were. To compare two settings, plan on about 50 shots of each (same club,
same setup) to trust a 0.25° difference.

![What the data we have covers](../assets/data-coverage.svg)

![Shots needed to compare two profiles](../assets/shots-needed.svg)

```bash
uv run \
  --with gpiozero \
  --with lgpio \
  python scripts/iwr6843/calibrate.py \
  --shots 20 \
  --club 7i \
  --ops-port /dev/ttyAMA0 \
  --iwr6843-port /dev/ttyUSB0 \
  --cfg config/iwr6843_l3dump_wide_24f2ms_53bin_iq16_window_hann.cfg \
  --tee-m 1.575 \
  --net-m 4.6 \
  --tilt-deg 10.4 \
  --radar-height-m 0.1524 \
  --ball-height-m 0.040
```

`--tee-m` and `--net-m` are the same tape readings from the enclosure front
that the kiosk takes as `--iwr6843-tee-m` and `--iwr6843-net-m`; the array's
depth is added as the kiosk adds it (`--array-depth-m`, else the calibration's
`array_depth_m`, else 27 mm; see
[Which radar front the defaults assume](mounting.md#which-radar-front-the-defaults-assume)),
and the capture windows are placed on the tee as the kiosk places them.

### Builds Without A Sound Detector

The self-trigger watches a few bins around the tee. The trigger bin is the
tee tape plus the array depth, the board's range bias and the range
correction (0.03 m until measured): where the radar sees the ball. Inside the 6-bin tee band the club,
ball and hands merge, so targets there are dropped.

![Where the self-trigger looks, in range](../assets/self-trigger-range-layout.svg)

It fires on the first of three rules: the club's line crosses the trigger
range (`crossing`), the club's approach ends just short of it (`end`), or,
when the club was not seen, the ball leaves the tee (`leave`).

![The three fire rules](../assets/self-trigger-rules.svg)

With `--self-trigger` the session triggers the way the kiosk's
`--iwr6843-self-trigger` does: the IWR6843 firmware's club track freezes its
ring and the Pi sends `S!` to the OPS over its UART, so no sound detector or
trigger GPIO is needed. Pass the same tee tape, cfg and self-trigger tuning as
your kiosk command, and `--ops-baud` if your OPS243 is wired to the Pi's UART.
The trigger needs no angle calibration, but club path does: run the
[azimuth calibration](azimuth-check.md) once before trusting it. A
self-triggered session:

```bash
uv run python scripts/iwr6843/calibrate.py \
  --self-trigger \
  --shots 20 \
  --club 7i \
  --ops-port /dev/ttyAMA0 \
  --ops-baud 230400 \
  --iwr6843-port /dev/ttyUSB0 \
  --cfg config/iwr6843_l3dump_wide_24f2ms_53bin_iq16_window_hann.cfg \
  --tee-m 1.9 \
  --tilt-deg 10.4
```

`--self-trigger-offset-m`, `--self-trigger-bin` and `--self-trigger-snr` tune
it as their `--iwr6843-` counterparts tune the kiosk, and the OPS pre-trigger
defaults to the kiosk's 16 segments, as with the sound detector. If a sound detector is still fitted,
disconnect its GATE from OPS HOST_INT, or both will trigger the OPS.

Add `--debug` when you want raw dumps for offline replay. Calibration output is
written under `~/openflight_sessions/iwr6843_calibration/<timestamp>/` unless
`--outdir` is supplied.

The terminal reports:

- OPS ball speed.
- TI launch angle or rejection reason.
- Track RMS.
- Estimated ball-start range.
- A radar-consistency tilt candidate.

Club speed and the inlier count are in `calibration_session.jsonl`.

The tilt candidate is not source-of-truth launch-angle calibration, and on
current data it cannot recommend a tilt at all. It reports the tilt where the
LCMF component models agree best — it minimises `component_std_deg` — but that
score is monotonic in tilt across the swept window, so the minimum lands on
whichever end of the window the trend runs toward rather than on the real
mount angle. On the 2026-07-25 range session, with the mount physically set
and measured at 5.5°, a ±3° sweep recommended 2.5° on shots 1 and 4 and 8.5°
on shots 2 and 3: both edges of the window, never the truth, disagreeing with
itself by the full 6° width across four shots of one session.

**Set tilt by physical measurement.** Treat a candidate sitting on the edge of
the sweep as no answer rather than a recommendation — which, on every shot
checked so far, is what it returns.

Use `--no-tilt-sweep` when you only need capture diagnostics and faster shot
turnaround.

## Launch-Angle Estimator Limitations

This section is about the host's LCMF-v1 estimate, which `calibrate.py`
reports and the kiosk logs on `--debug` readbacks. It is not what the shot
carries; the board's own fit is covered in the last paragraph.

The host's vertical launch angle comes from two channel models, `two8` and
`four4_path_tdm`. When they agree within 8° the estimate is their mean; when
they disagree the estimator selects the one whose objective has the sharper
minimum (its curvature) and reports the result at reduced confidence. Three
limits of that scheme are known and unresolved. They are deferred pending a
session paired with a reference instrument, which this repo does not have.

**The curvature criterion is not scale-normalised.** `four4_path_tdm`'s
objective spans a range 2–4× larger than `two8`'s, so most of the reported
"3.7–10.7× sharper" margin is model scale, not evidence quality — on one shot
the true margin is 1.14×. It is validated as a *degeneracy detector*: it
reliably catches the collapsed `two8` channel seen on the 2026-07-25 mount. It
is not validated as an accuracy ranker, and it is one-sided — a collapsed
`four4_path_tdm` would likely win the comparison anyway.

**Selecting is worse than averaging when both channels are healthy but
disagree.** Monte Carlo at 6° of noise: 4.26° RMS averaging against 5.79°
selecting, and 7.93° on the disagreeing subset alone. Selection pays off only
when one channel is genuinely broken, which is the case the 8° gate was cut
for.

**The 8° gate rests on one session.** Its justification is a gap between one
shot whose channels agreed to 4.59° and six that spread 15.9–20.2°, all from a
single session, club, geometry and mount tilt. Nothing establishes that the
gap sits in the same place at another tilt, with another club, or on another
board.

**The board's own ball fit often gives no angle.** It needs at least 4 ball
points with valid angles and marks the result `uncertain` above 4°. With about
12° of noise per point, it needs about 9 clean points to get under 4°; wide
2 ms gives at most about 11 ball frames. Since the 1.0.6 image of 2026-12-12
the limit judges the VLA on the elevations alone, which scatter 1 to 2° a
point on a clean ball track, and the points' angles are estimated again at
RESULT, and the fit no longer takes a dive's mirror image for a low launch:
over the 590 shared captures the board's VLA went from 59 shots to 126. The
HLA needs the azimuths to agree and is reported on fewer.

![Angled ball points needed](../assets/angle-points-needed.svg)

## Replay Saved Captures

Offline replay reruns LCMF without hardware and is the safest way to compare
estimator changes against identical radar data.

A replayed swing, through the firmware's own C code: the club approaches the
ball, the trigger fires when the club's line meets the ball's range, and the
ball leaves the tee.

![A labelled swing: range over time](../assets/real-swing-range-time.svg)

Replays also test trigger settings, one change at a time. On 159 live
self-trigger dumps, the kiosk's bin (then set by a +0.2 m offset, now by the
tape bin) kept the most real shots; moving the
bin onto the tee fired early, and moving it out lost shots
([trigger replay 2026-11-30](https://github.com/HuggeK/OpenFlight-Radar-Workbench/blob/main/docs/reports/trigger-replay-2026-11-30/README.md)).

![Trigger settings replayed on live dumps](../assets/self-trigger-settings-replay.svg)

Replay a debug session JSONL:

```bash
uv run python scripts/iwr6843/replay.py \
  --input ~/openflight_sessions/session_YYYYMMDD_HHMMSS_home.jsonl \
  --cfg config/iwr6843_l3dump_wide_24f2ms_53bin_iq16_window_hann.cfg \
  --tee-m 1.575 \
  --net-m 4.6 \
  --tilt-deg 10.4 \
  --radar-height-m 0.1524 \
  --ball-height-m 0.040 \
  --club 9i \
  --out replay.csv
```

Replay one dump:

```bash
uv run python scripts/iwr6843/replay.py \
  --input ~/openflight_sessions/iwr6843/shot.l3dump \
  --ball-speed-mph 105.9 \
  --cfg config/iwr6843_l3dump_wide_24f2ms_53bin_iq16_window_hann.cfg \
  --club 9i \
  --tee-m 1.575 \
  --net-m 4.6 \
  --tilt-deg 10.4 \
  --radar-height-m 0.1524 \
  --ball-height-m 0.040
```

A session JSONL can only replay TI captures saved while `--debug` was active. A
standalone dump needs `--ball-speed-mph` because OPS speed is not stored in the
TI binary dump.

`replay.py` takes its ranges from the antenna, not from the enclosure front:
pass the tape plus the array depth (a 1.575 m tape is `--tee-m 1.602` with the
27 mm default), and the same for `--net-m`. Its `--cal` defaults to the
reference calibration, so pass
`--cal ~/.config/openflight/iwr6843_calibration.json` when the session ran on
this board's. It runs plain LCMF-v1, without the OPS-guided second pass.

Each session that saves dumps also writes `manifest_<session id>.json` into the
dump folder, so the setup travels with the captures. It holds:

- the tee and net ranges, the array depth, the radar and ball heights, and the
  tilt with where it came from;
- the IWR6843 and OPS243 firmware, the trigger settings and the kiosk's command line;
- copies of the calibration JSON and the cfg, as they were for this session;
- `not_measured`: the array depth, the tilt and the range correction when
  they were defaults, not measured on this setup. The kiosk also warns about
  them at startup. The tee and net distances and a defaulted radar height are
  not checked.

Share the manifest with the dumps: two sessions are only comparable when their
manifests match.

### Why Did It Fire?

On firmware 1.0.5 every dump carries the board's fire record: what the
self-trigger fired from. The rule (`source` range or leave, `cause` crossing
or end), the frame, the destination and tee bins, the noise floor and
threshold at the fire, the band, and the club points. The session log's
`iwr6843_capture` entry repeats it as `fire_record` (null when the board did
not fire since its rearm, on older firmware, or when the kiosk ran without
`--debug` and read no dump back), and `triggerLog fire` prints
it on the board. The replay starts its trigger noise floor from it, so a false
trigger replays as it fired.

### Why Did It Not Fire?

On firmware 1.0.7 the board keeps what its trigger came closest to on the
last three swings it did not fire on. The kiosk asks the board and writes
an `iwr6843_near_miss` entry to the session log at three moments; `source`
in the entry says which:

| `source` | When | What the entry holds |
|----------|------|----------------------|
| `shot` | The OPS243 or the sound trigger gives the kiosk a shot the IWR did not capture | Every swing the board holds, the one going on first, under `shot_number` |
| `capture` | After every capture of the self-trigger | The swings recorded since the read before, under the `capture_sequence` of the capture that followed them |
| `stop` | The kiosk stops | The swings recorded since the last capture |

A `capture` or `stop` entry is written only when there is such a swing, and
the kiosk log has a `Swing without a fire` line for each.

What a record says:

| In the entry | It means |
|--------------|----------|
| `range_why: no_approach` | The club was tracked for two points or more, but never as a line coming in |
| `range_why: no_line` or `few_points` | The club came in, on too few points or a line the fit refused |
| `range_why: pending` or `passed` | The club's line was good; its crossing of the ball was `offset_ms` away when the track ended |
| `leave_why: unconfirmed` or `confirming` | Something stepped off the tee at a ball's speed and was not seen again (`ball_hits` of the frames after) |
| no records | The radar tracked nothing: check the tee distance and the aim |

`age_ms` is how long before the read each swing was, in time the radar was
armed. `triggerLog nearmiss` prints the same on the board.

On a build without a sound detector the OPS243 is frozen only by the IWR's
own fire, so no shot reaches the kiosk when the IWR misses. The missed
shot's record then arrives with the next capture, or when the kiosk stops
([#492](https://github.com/open-flight/openflight/issues/492)). The board
holds three swings: after more than three misses in a row without a fire,
the entry has the newest three and `recorded` (swings since the board
started) shows how many came before. In your notes, write down each missed
shot and the trigger number that followed it, so the record can be matched
to the shot.

### If Real Shots Do Not Fire { #if-real-shots-do-not-fire }

Firmware 1.0.7 made both fire rules stricter, to stop the fires in the
backswing and before impact. If real shots stop firing on your rig, start
the kiosk with the rules as they were before 1.0.7 instead of flashing an
older image (firmware 1.1.0). Add these to the kiosk flags you already use
with `--iwr6843-self-trigger`:

```bash
--iwr6843-club-min-points 3 --iwr6843-leave-confirm 0
```

| Flag | Firmware default | Before 1.0.7 | What it relaxes |
|------|------------------|--------------|-----------------|
| `--iwr6843-club-min-points` | 4 | 3 | The club points the range rules need before they fire |
| `--iwr6843-leave-confirm` | 3 2 1.5 4 | 0 | The ball-leave rule: frames after the ball's first step, how many must hold the ball, bins beside its line, level over the noise. 0 fires on the first step |

Try one at a time, so the session shows which rule lost the shots. The
kiosk logs `[IWR6843] Trigger rules in force` at startup, as a warning when a
flag changed them, and the session log's `iwr6843` configuration carries the
same as `trigger_rules`. A restart without the flags puts the firmware's
rules back, and so does `scripts/iwr6843/calibrate.py`, which does not take
the flags. Say which rules a shared session ran on.

## Share Your Test Data { #share-your-test-data }

Shared sessions are how the trigger and the launch angles get better: each
one is replayed through the firmware and labelled. A session is only useful
when it can be replayed and compared, so check these first.

**Before the session**

- Flash firmware 1.1.1 (see [Flashing](flashing.md)). Each dump carries its
  fire record from 1.0.5 on; 1.0.7 brought the current fire rules and the
  near-miss log, 1.1.0 the flags that relax the rules
  ([If Real Shots Do Not Fire](#if-real-shots-do-not-fire)), and 1.1.1 the
  fix for the board's own angles. The kiosk warns at startup when it is older.
- Run with `--debug` (dumps are saved) and with the trigger you are testing
  (`--iwr6843-self-trigger`, or the sound trigger).
- Measure the setup and pass it: the tee distance from the enclosure face
  (`--iwr6843-tee-m`), the net distance, the radar height and the tilt. The
  manifest's `not_measured` names a defaulted array depth, tilt or range
  correction; it does not check the tee, the net or the radar height.
- Keep one tee distance and one setup for the whole session.

**During the session**

- Keep a notes file, one line per trigger, in order: the club, and what
  happened (good shot, fired on the backswing, missed the shot, waggle,
  someone walking past). Without it the dumps cannot be labelled.
- Wait 7-9 seconds between shots, so every dump is saved.

**What to share**, one zip per session, named with the date and the tee
distance (`2026-12-05_tee-1.8m.zip`):

| File | Where on the Pi |
|---|---|
| The dumps | `~/openflight_sessions/iwr6843/*.l3dump` |
| The setup manifest | `~/openflight_sessions/iwr6843/manifest_<session id>.json` |
| The session log | `~/openflight_sessions/session_*.jsonl` |
| The kiosk's terminal log | `~/openflight_sessions/terminal_logs/` |
| Your notes | the file you kept |
| A reference monitor's export, if you had one | e.g. the TrackMan export ([Compare against TrackMan 4](../development/help-needed.md#compare-against-trackman-4)) |

Upload the zip as a release on your own fork (a GitHub release takes files up
to 2 GB; do not commit dumps to the repository), then post the link in
[#383](https://github.com/open-flight/openflight/issues/383) or on Discord
with one line on the setup and what you tested.

