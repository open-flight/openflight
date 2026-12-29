---
icon: lucide/scan-search
---

# Dump Viewer and Labelling

The dump viewer opens an IWR6843 capture (`.l3dump`), replays it through the
firmware's own C code and shows what the radar saw and what the firmware made
of it. You also use it to **label** captures: you mark where the club and the
ball really were, and the tests score the firmware against your marks.

Every control, view, chip and session row in the viewer explains itself when
you hover over it. This page covers what you need before you start.

## Start It

```bash
uv run python scripts/iwr6843/dump_viewer.py --dir "path/to/the/dumps"
```

It opens in your browser at `http://127.0.0.1:5057` (`--port` to change it,
`--no-browser` to open it yourself). No hardware is needed; it runs on any
computer with the repo.

To show each capture's OPS ball and club speed, the viewer needs the session
log. It looks for `session_*.jsonl` in the dump folder, the folder above it,
and that folder's `session_logs/`. Unzip a shared session as it was zipped and
it finds the log.

## What It Shows

| View | What it is | What to look for |
| --- | --- | --- |
| **Range × time** (MTI) | Moving returns, range across and time up; still things cancel | The club comes in towards the tee, the ball leaves outward as a long, flat diagonal. **You label here** |
| Range × time (Static) | The still scene | The resting ball and tee as bright vertical stripes |
| Range × time (Lag-1 velocity) | Radial speed per bin, aliased as the firmware reads it | Fast balls wrap around; don't read speed off it directly |
| **Trigger timeline** | Per frame: the watched bins' score, the noise floor and the threshold | The trigger fires where the score crosses the threshold |
| Static scene | The board's clutter map (dump v10+) | What stood still in each bin: the golfer, the tee |
| State lanes | What each firmware state machine did per frame | Why the club or ball track stopped ([read them](#read-the-state-lanes)) |
| Down the line | The shot from behind the radar, with your labels when annotating | Side against downrange; whether a labelled ball the firmware missed flew where you expect |
| Frame inspector | One frame's range profile and range-Doppler map | Step with ◀ ▶ or play |
| 3D | The range × time map as a surface, or the fitted trajectory | Drag to rotate |

**What a good replay looks like.** A labelled 7-iron from the home sessions
(`golfer_2026-09/iwr6843_20260916_184937_318_004`) with **Annotate tracks** on.
The diamonds are the saved labels, the lines the firmware's tracks:

![A good replay with its labels on the range × time map](../assets/dump-viewer-label-good.png)

- The club (green) comes in to the tee (dashed line), then follows through
  past it, slower: a steeper line.
- The ball (blue) leaves as a long, flat diagonal, out to 4 m in 70 ms. The
  firmware's ball track lies on every labelled point: that is what "good"
  means.
- The red stripe at 2.2 m stands still while time passes: clutter, never a
  track.
- Red horizontal line: where the replay fired. Yellow: where the board froze
  its ring.

The chips across the top summarise the replay: where the board fired
(`board fire`, firmware 1.0.5+), where the board froze (`freeze`), where the
replay fires (`C trigger`), the club and ball points, and the launch.

The settings on the left replay the capture with different firmware settings
(trigger SNR, tee bin, band, heights). They start from what the board ran,
taken from the fire record or the session log; **Reset** goes back to those.
A field you change stays changed for the next capture you open; every other
field follows that capture's own session, so a folder that mixes rigs replays
each capture at its own tee, tilt and heights. Changing them never changes the dump. For which source wins, see
[the CLI reference](../reference/cli.md#what-the-dump-viewer-replays-and-shows).

### Read the State Lanes

The **State lanes** card replays the capture through the firmware C and
draws one row per state machine. A bar is a run of frames in the same state;
hover it for the state and frames, click it to move the frame cursor there.
Each state name always has the same colour. The lanes follow the settings on
the left, so a different tee bin or SNR can change them.

**C trigger**: `fired` on the one frame the replayed self-trigger fires,
`idle` otherwise. The replay starts with an empty club track at the first
frame, so it can fire on a different frame from the board. Its noise floor
starts from the board's when the dump has a fire record.

**Club track** (`l3_club_track`):

| State | Means |
| --- | --- |
| `acquired` | A new club track started on a target |
| `associated` | This frame's target matched where the club was predicted to be (range, then Doppler and signal), not just the strongest return |
| `coasted` | Nothing in the prediction gate: carried forward on its prediction |
| `dropped` | Coasted too long: the track ended |
| `idle` | No track, and nothing confident enough to start one |
| `released` | Sat in one bin too long, as a standing return does: dropped so the club can be reacquired |

**Shot** (`l3_shot`), one sequence per shot:
`waiting_for_ball` → `ready` → `club_acquire` → `club_track` → `impact` →
`ball_track` → `solve` → `result`.

| State | Means |
| --- | --- |
| `waiting_for_ball` | Needs a locked ball; only with a ball destination set, otherwise the tee stands in |
| `ready` | Ball or tee in place, no club. A dropped club track returns here |
| `club_acquire` / `club_track` | The first club point / a club track with a range rate |
| `impact` | The trigger fired: ball origin, club delivery and impact time are frozen |
| `ball_track` | Post-impact frames: the ball tracker runs |
| `solve` / `result` | The ball tracker finished or the frames ran out / the launch is reported |

**Ball track** (`l3_ball_track`):

| State | Means |
| --- | --- |
| `none` / `unarmed` | Before impact |
| `nocandidate` | Nothing beyond the search origin |
| `acquired` / `confirmed` | A first point / the second point departs fast enough to be a ball |
| `tooslow` / `toofast` | Dropped: departs too slowly, or faster than any ball |
| `tracked` / `coasted` | Followed this frame / missed it and carried on its prediction |
| `lost` | The flight left the window or the track dropped |
| `stalled` | Dropped: a confirmed track stopped moving away, as a still return does (#429). The search starts again beyond it |
| `searching` | Hypotheses kept, none is the ball yet (ball search: hypotheses) |

The blue line is the ball track as it stands at the end. Points the tracker
took and then dropped (too slow, too fast, stalled, or a head off the ball's
line) are drawn as blue "ball dropped" crosses without a line, and the chips
count them apart ("ball pts 9 · 5 dropped"): they show what the tracker tried,
not what the board reports.

A fifth row, **retain**, is drawn only for a replay that carries the retention
mirror: why each frame keeps the range bins it does. The viewer has no control
that turns the mirror on, so the row does not appear today.

## Label a Capture

A label file says, frame by frame, where the club and the ball were. The
labelled-replay test (`tests/test_iwr6843_labelled_replay.py`) replays every
labelled capture through the firmware and checks that its tracks land on your
points. Every trigger or tracker change is measured this way, so labels are
the most useful thing you can add.

1. Pick a capture from the list (annotating does not work on a dropped file).
2. Read its notes line and the OPS speeds in **Session**: is it a real shot, an
   air swing, a waggle, someone walking past?
3. Tick **Annotate tracks**. It folds the replay settings so the labelling
   panel fits the screen; click **Firmware replay** to open them again.
4. Choose **club**. Click **Seed from firmware** to start from the firmware's
   points, then fix them on the **Range × time (MTI)** map:
    - click a frame to place the point, or move it if there is one;
    - shift-click to remove it.
5. Choose **ball** and do the same.
6. Write a short note (club, what happened), then tick **reviewed** and click
   **Save labels** (or press Ctrl+S). Both sit in the bar pinned to the bottom
   of the sidebar. Saving as reviewed while the ball or the club has no
   points asks first: that says "must not be tracked", which is right for
   an air swing's ball but not for a shot whose club you have not marked yet.

It writes `<dump>.l3dump.labels.json` next to the dump, tied to it by its
SHA-256. Until you save, your changes are kept in the browser as a draft:
reload the page or move to another capture, and they come back when you
return to it. Unticking **Annotate tracks** discards them.

While you annotate, the **Down the line** view shows your labels too:
dotted lines with diamonds, in the object's colour. Each point gets the
angles the firmware measures at its frame and range bin and is placed as the
board places a tracked point, so a ball the firmware missed can still be
compared with the tracks. A grey diamond is a point with no measurable
angle, drawn on boresight.

**An example from Max's range session** (`7iron_1_6m_tee_stance_exp/
iwr6843_20261203_131829_252_001`, a 7-iron at 102.6 mph OPS), right after
**Seed from firmware** for both objects. Checking the seeded points is the
job:

![Seeded points on one of Max's captures, and what to fix](../assets/dump-viewer-label-fix.png)

- **Club approach:** the seeded points lie on the line. Keep them.
- **The ball's start:** the first two blue points sit in the tee band, where
  club, ball and hands merge. If you cannot tell they are the ball, remove
  them.
- **The ball's end:** the firmware stopped at 38 ms, but the line carries on
  in the upper window to about 3.1 m. Click those frames to add the points
  the firmware missed.
- The slope should match the **OPS ball** speed in **Session**.

### What to mark

| The capture | Club | Ball |
| --- | --- | --- |
| A real shot | The approach, frame by frame, up to where it reaches the tee; the follow-through beyond it where you can see it | The fast line leaving the tee outward, every frame you can see it |
| An air swing, practice swing or waggle | The club, as for a shot | **No points**, with reviewed ticked: "there is no ball, the firmware must not track one" |
| Someone walking past, a false fire with no swing | No points | No points |
| A real shot whose ball you cannot see | The club, as for a shot | No points, and leave **reviewed** unticked. Say why in the note |

- **Only mark what you can see.** Skip frames where the club, ball and hands
  merge at the tee, and frames where you are unsure. The test asks the
  firmware to match 80% of your points within one bin, not every frame.
- **But mark every frame you can see.** A firmware point on a frame you left
  empty counts as a false point, even when it sits on the line. Follow the
  ball's line back toward the tee for as long as it stays separate, and mark
  the club's follow-through on every capture where it shows.
- **The ball is the faint line.** On 265 hand-labelled captures the ball's
  cells sit about 8 times (9 dB) over the trigger floor and the club's about
  45 times (17 dB). The ball also fades as it flies out, from about 15 times
  in its first frames to 5 times a dozen frames later. A pale line that keeps
  its slope is the ball; a dark red one is the club or the golfer.
- **The ball is faster than the club.** It leaves at 1.5-3.6 bins a frame and
  the club follows at 0.3-1.7. Two lines leaving the tee: the flatter one (more
  range per frame) is the ball.
- **Check the ball against OPS.** A line whose slope gives a speed far from the
  OPS ball speed is probably the club or the golfer.
- **Reviewed means both objects.** With it ticked, an object without points
  means "must not be tracked". Leave it unticked until you have checked both.
  A file that is not reviewed is saved but not scored.

### More examples

Diamonds are the labels. The thin lines with dots are the firmware's tracks.

**Two lines past the tee** (a driver on Mathijs's range session). The trigger
fired late, so the club is at the tee in the first frames and both lines
leave it together.

![A ball line and the club's follow-through past the tee](../assets/dump-viewer-label-follow-through.png)

- The faster line is the ball: 142 mph against 144.6 mph on the OPS.
- The slower line is the club's follow-through. Mark it as club.
- When only one line shows past the tee, check its speed before calling it
  the ball. A driver capture from the same session has just the slow line,
  at 59 mph against 143 mph on the OPS. That is the club.

**"Is it the ball or a reflection of the club?"** (the studio session beside
the TrackMan). The firmware tracked it, and the doubt is whether to keep it.

![A ball line that leaves the golfer's bright return](../assets/dump-viewer-label-ball-or-club.png)

- It is the ball. The club and the golfer stay near the tee after impact; only
  the ball keeps a straight line out to 3 m.
- The speed settles it: the line moves at about 100 mph and TrackMan measured
  109 mph.

**A shot with no ball to see** (a 67 mph pitch on the OPS).

![A pitch whose ball never leaves the golfer's return](../assets/dump-viewer-label-no-visible-ball.png)

- The ball leaves about as fast as the club, so it never separates from the
  bright return beside the tee.
- Mark the club approach, leave the ball empty and leave **reviewed**
  unticked. Ticking it would tell the test that tracking a ball here is
  wrong, and there was a ball.

## Which Captures to Label

Shared datasets are listed in
[#383](https://github.com/open-flight/openflight/issues/383#issuecomment-7405905850).
Labelled so far: the older home and rig recordings (76 dumps in
`tests/radar/recordings/`), Max's range session of 2026-12-03, and the
Studio 2026-11-01, Mathijs 2026-12-04 and Swisscanuck 2026-12-10 sets
([labels](https://github.com/HuggeK/OpenFlight-Radar-Workbench/releases/tag/labels-2026-12-12)).
Still without labels:

| Dataset | Why | How many |
| --- | --- | --- |
| **Robinante's TopTracer range session, 2026-11-27** | 9-iron to driver beside a TopTracer export, with the OPS I/Q kept for rejected triggers too | 93 dumps |
| **meiguopiwang's range sessions, 2026-12-11** | Firmware 1.0.5 with fire records at a taped 1.80 m, with a notes line per trigger | 97 dumps |

A capture takes one to two minutes. Label whole sessions rather than the
clear shots only: the false fires and air swings are what the trigger and the
no-ball check (#425) are judged on.

## Share Your Labels

Labels are small JSON files and the dumps stay where they are. Zip the
`.labels.json` files of one dataset and post them in
[#383](https://github.com/open-flight/openflight/issues/383), with the
dataset's name. Each file carries its dump's SHA-256, so they only apply to
the exact captures they were drawn on.

Don't run `fit_constants.py --update-baseline` on new labels. The baseline
only moves once there is enough labelled data to trust it.
