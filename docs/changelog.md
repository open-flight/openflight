# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- **Every screen shows the same tab and the same club picker.** With the UI
  open on the kiosk and a laptop, changing the tab or opening or closing the
  club picker on one now does the same on the other. The server holds both, so
  a screen that connects or reloads shows what the others show. The picker
  therefore opens when OpenFlight starts and no longer on every reload. In
  swing-speed mode the chosen implement is shared the same way. `/display` is
  left alone.
- **The IWR6843 self-trigger runs beside the OPS243's own speed trigger
  (#520).** `--iwr6843-self-trigger` was refused with anything but
  `--trigger sound`, so a ball the IWR's rules missed was not shown at all.
  With `--trigger hardware` each radar now triggers itself, the kiosk sends
  no `S!` and pairs the two captures by time (0.75 s), and logs
  `OPS trigger -> IWR fire` for each paired shot. A shot only the OPS
  catches shows with speeds and no launch angle. `--trigger speed` is still
  refused. Not run on a board yet.
- **IWR6843 firmware 1.1.0: the trigger rules' strictness can be set on a
  running board (#491).** Firmware 1.0.7 made both fire rules stricter; a
  rig where that loses real shots could only go back by flashing 1.0.6. Now
  `trackCfg leave <confirmFrames> [confirmHits [confirmBins [confirmSnr]]]`
  sets how the ball-leave rule confirms a ball (`trackCfg leave default`
  restores the firmware's values), and `trackCfg impact minPoints <0|3..8>`
  sets the club points the range rules need without restating the other
  four values. The kiosk sends both at every start from
  `--iwr6843-club-min-points` and `--iwr6843-leave-confirm` (without the
  flags it asks for the firmware's defaults), logs what `triggerLog track`
  says is in force, and writes it to the session log as `trigger_rules`.
  `--iwr6843-club-min-points 3 --iwr6843-leave-confirm 0` are the rules
  before 1.0.7. The rules themselves are unchanged, and so is the free
  DATA_RAM (418 B): the leave rule's settings are kept in the rule's own
  state. The board test suite checks both commands. Image 534,212 bytes,
  SHA-256 `64cd48bcc1cfa109436c07b8202c3eacad614d5f328ce8b2531f56d02625dbaa`.
  A minor version by the versioning rules: it adds CLI commands. Not yet run
  on a board.
- **Experimental: the OPS243's own trigger can freeze the IWR6843 through
  the Pi (#494).** `--trigger hardware --iwr6843 --iwr6843-ops-freeze`
  runs the IWR6843 without its own trigger. The Pi freezes it on the
  message OPS243 firmware 1.3.3 sends when its speed trigger trips
  (`{"trigger_velocity_detected"`), 8 ms after it, with a capture plan that
  keeps the frames after the freeze (44 of 48 ms on the wide 2 ms profile)
  and the OPS243's `S#6`. `--iwr6843-ops-freeze data` is for firmware 1.3.2,
  which sends nothing before its data: the Pi freezes when that starts
  arriving, the capture plan is rewritten to keep the frames before the
  freeze (44 ms on the wide 2 ms profile, 66 ms on the 3 ms one), and
  `--pre-trigger-segments` defaults to the split that ring can still follow
  (`S#25` and `S#20`), which costs the OPS243 some of the ball. The ring is
  read back after every shot: the launch angle is the host pipeline's,
  since the board builds a result only with its own trigger. The driver
  never takes the message for the data, and logs whatever arrives before
  the data (`[OPS] Output before the capture`). Each shot logs
  `OPS trigger -> IWR freeze: <n> ms` and where impact sat in the ring,
  and `iwr6843_capture` gains `freeze_timestamp` and `freeze_delta_ms`.
  `--debug` keeps the 1.5 s readback in this mode, because a trigger during
  a readback freezes nothing; `--iwr6843-full-capture` asks for the 7 s one.
  A shot that lost its capture that way says so on the kiosk and in the
  session log, in every trigger mode.
  `--iwr6843-ops-freeze-wait-ms` (0-20) and a slider on the debug panel's
  Tuning tab change the 8 ms, and the panel says where the last shot's impact
  fell in the recording.
  The estimator's single-channel last resort is not shown in this mode: it
  also gave practice swings an angle.
  No IWR6843 firmware change. In the first studio session (26 hits) the
  OPS243 fired 6-37 ms before impact and the profile's own plan stopped too
  soon, with the ball in 2 frames at the median. The plan was changed for
  that and has not been tried with shots since.
- **IWR6843 docs: what each trigger path keeps.** The trigger paths section of
  `docs/how-it-works/iwr6843.md` has a redrawn figure of the paths (what
  starts each, what it freezes, what it saves, its limits) and two new ones:
  what each buffer keeps around impact, with the 34 ms of the OPS buffer that
  `S#16` holds spare because the freeze time is not known, and how far the
  ball is when each buffer stops. It also describes the path that is not
  built, the OPS's speed trigger freezing the IWR, and what is not known
  about it (#494).
- **IWR6843 docs: the page uses all nine shared datasets.**
  `docs/how-it-works/iwr6843.md` now carries the replay of firmware 1.0.7's
  fire rules on all 715 shared captures, set by set, with what that replay
  cannot show; the findings of the 25 December session beside a TrackMan
  (early fires, launch angles, the SNR an empty bay needs); and a redrawn
  coverage figure with every shared set (#383) and what is still missing.
- **IWR6843: one command times the frame with the ball detector off, on and
  following (#488).** `scripts/hardware-test/iwr6843_frame_budget.py` runs the
  three modes with the self-trigger armed while you swing, reads `triggerLog
  perf`, `triggerLog timing` and `stats` after each, and prints them side by
  side: what the stages take of the frame, both deadlines, the frames lost
  and which core scored the bins. Its last line answers #428: whether frames
  are late or lost only with the ball detector running. The table also names
  the stage to move to the DSP next (#489). Not run on a board.
- **IWR6843 firmware 1.0.7: a near-miss log for the swings the trigger did
  not fire on (#427).** A missed shot used to leave nothing: no capture and
  no fire record. The board now keeps, for the last three swings it did not
  fire on, how far each rule got (`l3_nearmiss.c`, `triggerLog nearmiss`):
  for the range rules a club track with no approach line, a line the fit
  refused, a line of too few points, or a crossing that stayed outside the
  horizon; for the ball-leave fallback a candidate that was not seen again.
  Each comes with the points, the last bin, its SNR against what was needed
  and the speed. When the OPS or sound trigger gives the kiosk a shot the IWR
  did not capture, the kiosk reads the log and writes an `iwr6843_near_miss`
  entry to the session log. The replay keeps the same log and the dump viewer
  shows it next to the board's fire. Replaying the 698 shared captures, 79 of
  the 331 with a ball do not fire; 70 of them leave a near miss (29 a club
  track with no approach line, 28 a line that was refused or too short, 13 a
  crossing outside the horizon; 24 also a ball candidate not seen again) and 9
  never had a club track of two points. The log is 224 B of HS-RAM (3.4 KB
  left); DATA_RAM is unchanged. Not run on a board.
- **The kiosk reads the IWR6843's near-miss log after every capture and when
  it stops (#492).** The log was read only when the OPS or sound trigger gave
  the kiosk a shot the IWR did not capture. On a build without a sound
  detector the OPS243 is frozen only by the IWR's own fire, so a missed shot
  reached the kiosk no other way and its record had to be read by hand on
  the board's CLI port. The capture monitor now asks the board after every
  self-trigger capture, before it rearms, and once more when the kiosk
  stops. The swings recorded since the read before go to the kiosk log
  (`Swing without a fire`) and to the session log as an `iwr6843_near_miss`
  entry with `source: capture` and the `capture_sequence` of the capture
  that followed them, or `source: stop`. An entry for a shot without a
  capture has `source: shot` and is not written a second time. The board
  holds three swings, so more than three misses between two fires leave the
  newest three. Firmware before 1.0.7 is asked once and left alone. Kiosk
  only: no firmware change. Not run on a board.
- **Debug panel: the last shot's diagnostics and each radar's settings.** With
  debug recording on, the Status tab lists for the last shot whether the
  trigger was on time or early against the OPS243-A's impact, which rule
  fired the IWR6843, whether the IWR6843 saw the ball, where the launch angle
  came from, the board's verdict, the share of clipped OPS243-A samples and a
  warning when the smash is not believable. A second block lists the settings
  in force per radar (OPS243-A TX power, min magnitude and buffer split;
  IWR6843 firmware, self-trigger SNR, range bin and tee distance), read-only.
  Radar labels in the debug panel, the status menu and the capture overlay
  now name the radar they belong to. Each row and each radar has an "i"
  button: it opens how to read it and what the documentation says about it,
  with the documentation's own diagrams (bundled from `docs/assets`; a UI
  test fails when a quoted sentence or figure leaves the docs).
- **Debug panel: the last shot as the dump viewer draws it.** With `--debug`
  the Status tab draws the IWR6843's range × time map of the last shot, built
  from the dump the readback saved: the moving energy, and over it the
  targets, the club track and the ball track from the firmware's C code
  replayed on the Pi, with where it fired and where it put impact. The club
  points the board itself kept when it fired (the dump's fire record) are
  drawn as their own marks, and the firmware's status lines are listed under
  the map. Because the replay starts cold on the few frames the dump kept, a
  check line says for each shot how many of the board's own club points the
  replay's club track goes through, and each acquisition of the club track
  is drawn as its own line. The server sends the picture on a new `debug_shot_view` socket
  event once the shot is out, so the shot is not held up. The replay needs a
  C compiler and the `firmware/` folder; without them the map and the
  board's record are still drawn. `--mock-iwr6843-dump PATH` draws a recorded
  dump for every mock shot.
- **A tone when the radar is ready for the next shot (#474).** With `--debug`
  the IWR6843 reads each capture back for 7-9 seconds and sees no swing until
  it is armed again. The UI now plays two low pips at that moment, after a
  shot and after a trigger rejected as not a shot, next to the unchanged
  rising chirp for a shot. The server sends a new `radar_ready` socket event
  when the board is armed again after a readback. Menu → Sounds turns both
  tones off for that device, and a browser that holds audio back until the
  page is tapped says so.
- **Per-profile club visibility.** Each profile can now hide clubs it doesn't
  carry from the club picker, via a new clubs button (🏌) on its card in the
  Profiles panel. Pick which clubs show and save; the picker filters down to
  just those clubs for that profile, and empty club-family tabs are hidden.
  Existing profiles are unaffected until customized (all clubs remain
  visible by default). Backed by a new `enabled_clubs` key in the profile's
  existing open `settings` dict and a new `set_profile_clubs` socket event.
- **The OPS243 idles while OpenFlight is not running.** OpenFlight sends
  `PI` when it shuts down, so the radar stops sampling and powers its RF down
  (about 0.6 W instead of 1.5 W) instead of running until power is removed.
  `scripts/setup/install_ops_idle_service.sh` adds an optional boot service
  that idles it from power-up until OpenFlight first starts, and
  `scripts/setup/setup.sh` offers to install it. See
  [Idle While OpenFlight Is Not Running](setup/rolling-buffer.md#idle-while-openflight-is-not-running).
- **Session log keeps the OPS I/Q of rejected triggers.** A sound or OPS
  hardware trigger rejected as not a shot (no outbound speed) used to leave
  only its `trigger_event`; its samples now go to a `rejected_capture` entry,
  at most 200 per session (~10 MB), so false triggers and missed shots can be
  replayed. Cloud sync uploads them only in raw mode.
- **Docs: the IWR6843 firmware tunables table.** Constants → IWR6843
  firmware tunables lists all 52 constants a replay may override, with the
  firmware's default, the sweep range and what each does, generated from the
  registry (`uv run python -m openflight.iwr6843.tunables --docs`). A test
  fails when it falls behind the C defaults.
- No-ball verdict prototype (#425): `openflight.iwr6843.outward_line` looks for anything leaving the tee outward at ball speed in a dump's MTI map, and `scripts/analysis/no_ball_replay.py` scores it. Clean on labelled swings (0 of 71 real shots lost, 5 of 5 no-ball swings caught).
- **The board's no-ball verdict (#425).** The firmware runs the search in C
  (`l3_outward.c`, `triggerLog outward`) on the frozen ring once a shot has
  its result. The kiosk logs the verdict beside the OPS fallback
  (`iwr6843_capture.no_ball`), which keeps a ball too slow for the radar
  to see (under 15 m/s) or faster than its club (smash 1.0-2.4).
  `--iwr6843-no-ball-practice`, off by default, labels the rest a practice
  swing on the Live screen and sends it to no simulator.
- **IWR6843 firmware: ball search at RESULT (#389).** The line the no-ball
  verdict finds leaving the tee becomes the shot's ball track when its points
  share one Doppler and the live tracker's launch is not already on it
  (`l3_ball_line.c`, in `triggerLog outward`): the board builds the launch
  and the result again from the line's points, the impact fit included,
  and the kiosk reads the result again. Replaying the 590 shared captures, launches go from 188 to
  204 of 327 real shots, ball speeds more than 10 mph off a monitor or the
  OPS from 35 to 20, launches on the hand-labelled ball from 93 of 119 to
  119 of 132; launches on the 299 captures without a ball stay at 18. Not
  run on a board yet.
- **IWR6843 firmware 1.0.6: ball speed from the Doppler (#453).** At RESULT
  the board's ball speed is the median of the settled points' Doppler speeds
  (`l3_ball_track_doppler_speed`), each divided by the cosine between the
  fitted flight line and its line of sight. The range rate still names the
  alias and stays beside it as `radial`. A ball launched upward is seen from
  below its line, so the Doppler alone read 3 mph under the monitors. The
  correction uses the fitted VLA and takes the HLA as 0: the fitted HLA moved
  the speed 4.8 mph on a session whose azimuth is off. Without a VLA the speed
  is the line-of-sight Doppler, flagged `radial` as before; under three
  settled points the range walk's speed stays.
  Replayed over the 590 shared captures: beside a launch monitor (28 launches
  within 20 mph of it) the median error went from 4.3 to 1.3 mph and 23 are
  within 2 mph (7 before). Against the OPS on meiguopiwang's 2026-12-11 set,
  which nothing was tuned on, 43 of 44 are within 5 mph (32 before) and none
  is over 10 (4 before); it reads 2.3 mph under the OPS there. A track that
  is not the ball still gives a wrong speed. `triggerLog shot`'s `launch`
  line gains `doppler=N`, the points the speed is from.
- **IWR6843 firmware 1.0.6: the board reports a launch angle on about twice
  as many shots (#452).** Four changes to the ball's angles. A ball faster than
  62.7 m/s (140 mph) no longer takes a wrong TDM alias on every point. Every
  ball point's channels are kept and its angles estimated again at RESULT
  with the launch's speed naming the alias (`l3_ball_angles.c`): a track's
  first points had too rough a range rate for it, and 16 of 38 such angles
  on the TrackMan sessions were tens of degrees off. The direction fit
  judges the VLA on the elevations' scatter and the HLA on the azimuths'
  instead of pooling them, so noisy azimuths cost the HLA, not the VLA. And
  it searches no lower than -2 degrees (`ball.fit.vlaMinRad`, was -10): a
  dive puts the ball under the floor, and that ball's mirror image climbs
  like a real low launch, so 11 launches of 4 to 9 degrees came out at -9
  degrees or stopped on the limit. A `vla_min` fit now means elevations
  under a level launch's: the tilt, the mount heights or returns off the
  floor.
  Replayed over all 590 shared captures, the angles the kiosk would show
  went from 59 to 126. Beside a monitor (TrackMan, TopTracer; 112 reference
  shots) from 12 to 25, 17 of them within 2 degrees and 1 over 5, as before.
  On the 2026-11-01 studio set 4 of the 5 shown are on tracks that the hand
  labels say are not the ball. The HLA is reported on slightly fewer shots
  (64 to 61): only where the azimuths pin it. `triggerLog shot` prints a
  `ballangles` line.
- **IWR6843 firmware 1.0.6: `Triggered` goes out first (#386).** The
  notice jumps ahead of debug lines already queued and is never dropped for
  them (`l3_notice.c`), and the `ball status` and `stats` replies yield before
  each line, so a notice waits for at most one line instead of a whole reply
  (a `stats` reply took ~7.9 ms). The kiosk warns at
  startup when the self-trigger runs with `--sound-pre-trigger` below 16.
- **The dump viewer shows the board's fire record (#386):** why it fired,
  the floor and threshold, where it aimed and the locked ball, the fire on
  the timeline and the board's club points on the range map; and the
  shot's `trigger_aim` from the session log.
- **The dump viewer replays a dump as the board ran it (#386).** Its replay
  no longer assumes a ball locked at bin 32: with no lock it aims at the
  tee, like the kiosk's default `--iwr6843-ball-detector off`. A dump with a
  fire record fills the tee bin, SNR, locked ball and follow lead from it
  (a folder manifest still wins), and the form has a follow lead input.
- **The dump viewer replays with the rig's mount heights (#431).** The ball
  fit used the firmware defaults (radar 0.152 m, ball 0.04 m) whatever the
  rig. It now takes the radar and ball heights from the page, then the
  session log, then the board calibration; heights outside 0.02-0.6 m keep
  the firmware's default, as the board does. The fit and the swing zone use
  the same values, and a "mount" chip shows them and where each came from.
- **The dump viewer shows more of what a dump carries.** A "Static scene"
  card draws the board's clutter map (dump v10+: what stands still in each
  bin), with the fire record's strongest return per bin since arming. From
  the fire record: the board's predicted impact on the range map, its tee
  band and trigger region, how many frames the floor was built over, and the
  end and ball-leave rules.
- **`trigger_dest_matrix.py --settings snr`** replays SNR 1, 2, 3, 5 and 7 at
  the kiosk's bin, with and without club minimum confidence 0.4.
- **A range correction for the self-trigger's aim (#386).** The calibration
  JSON's `range_correction_m` (or `--iwr6843-range-correction-m`) aims the
  trigger at tape + array depth + the board's range bias + the correction,
  with no lead or offset. Without one the correction is the typical 0.03 m
  (the leftover on Max's and Mathijs's rigs) and the startup log says so.
  The old 2-bin lead and 0.2 m default offset are gone: they stood in for the
  bias and the correction, and the new aim lands on the same bin on 190 of
  201 tapes from 1.4 to 2.4 m (one bin further out on the rest). Each shot's `iwr6843_capture` entry
  and the dump manifest record the aim (`trigger_aim`); the setup banner and
  the log warn when the locked ball sits more than a bin off the tape bin.
  `scripts/analysis/tee_range_offset.py` measures the correction and
  `scripts/analysis/trigger_dest_matrix.py` replays dumps at each aim.
- **IWR6843 firmware source 1.0.6: a follow lead and the aim in the fire record
  (#386).** `ball cfg` takes an eighth value, `followLeadBins` (0-8, default
  0): following the ball detector, the self-trigger aims that many bins short
  of the locked ball, while the ball itself stays where it was locked. The
  fire record gains where the trigger aimed (`tee`, `ball` or `fallback`),
  the locked bin, the lead and how long after its frame `Triggered` was
  queued; `triggerLog fire` prints them as a `fireaim` line and dumps become
  version 12. The host reads versions 11 and 12, the replay takes
  `ReplayConfig.follow_lead_bins`, and the kiosk takes
  `--iwr6843-follow-lead-bins` (default 0, which sends the same `ball cfg`
  as before).
- **IWR6843 firmware 1.0.6 ships in `firmware/releases/`.**
  `openflight_iwr6843_v1.0.6.bin` (530,244 bytes, SHA-256 `5322614f...75b2`)
  carries the follow lead and the aim in the fire record (dump version 12),
  the ball tracker that drops still returns (#429), `Triggered` first, the
  ball tracker's post-impact floor, ball snr 2.5, the launch that starts on
  the ball's line and the track that holds the ball alone (#441), and the
  ball fit's
  corrected sigmas with the 4 deg limit (#443), the ball angles settled
  at RESULT with a sigma per launch angle (#452), the ball speed from
  the Doppler (#453), the no-ball verdict, `triggerLog outward` (#425),
  and the ball search at RESULT (#389).
  The kiosk now asks for 1.0.6; `flash_iwr6843.py` flashes it by default.
- **Labels in the dump viewer's down-the-line view.** With **Annotate tracks**
  on, the labelled ball and club are drawn beside the firmware's tracks, each
  point placed with the angles the firmware measures at its frame and range bin.
- **Dump viewer hover help and a labelling guide.** Every control, view, chip and
  session row in the dump viewer explains itself on hover, and
  `docs/iwr6843/dump-viewer.md` covers what each view shows, how to label a
  capture and which shared datasets to label first.
- **The flashing guide shows which button is RESET:** the lower of the IWR6843LEVM's
  two push buttons, with a drawing.
- **IWR6843 firmware 1.0.5 ships in `firmware/releases/`.**
  `openflight_iwr6843_v1.0.5.bin` (520,452 bytes, SHA-256 `0a2c9157...7d1d`)
  carries the fire record, `trackCfg fitGeom` and the `grid_edge` limit report.
  `flash_iwr6843.py` without an image now flashes the release
  `firmware/VERSION` names, so it flashes 1.0.5 by default.
- **IWR6843 firmware 1.0.5: a fire record with each self-trigger (#387).** At
  the fire the board copies what it fired from: the rule (`range` or `leave`,
  `crossing` or `end`), the frame, the destination and tee bins, the running
  floor and threshold and the frames behind them, the trigger and impact
  settings, the band, the detector's per-bin maximum and the club track's
  points. Dumps become version 11 and carry it after the clutter map;
  `triggerLog fire` prints it. The replay starts its trigger floor from it
  instead of cold, so false triggers can be replayed. The host reads versions
  up to 11; older dumps are unchanged. The session log's `iwr6843_capture`
  entry keeps the record as `fire_record`, and the kiosk warns at startup when
  the board runs firmware older than 1.0.5.
- **A setup manifest next to the IWR6843 dumps (#383).** Each session that
  saves dumps writes `manifest_<session id>.json` into the dump folder: the
  tee and net ranges, the array depth, the radar and ball heights, the tilt
  and its source, the IWR6843 and OPS243 firmware, the trigger settings, the
  command line and the OpenFlight commit, plus copies of the calibration JSON
  and the cfg. `not_measured` lists the values that were defaults, and the
  kiosk warns about them at startup. The IWR6843 firmware version is now in
  `session_start` too.
- **IWR6843 firmware 1.0.5: the ball fit uses the measured mount heights.**
  The board's ball-direction fit anchored the tee and mirrored the floor
  reflection at a fixed 0.152 m antenna and 0.04 m ball, whatever the mount.
  A new `trackCfg fitGeom <radarHeightM> <teeBallHeightM>` sets both (0 keeps
  a value's default; 0.02-0.6 m otherwise). The kiosk sends the calibration's
  radar height (or `--iwr6843-radar-height-m`) and `--iwr6843-ball-height-m`
  at every start next to `trackCfg cal`, and logs them. Firmware before 1.0.5
  refuses it; the kiosk then warns that the board keeps the defaults. The
  replay's height tunables now start at 0.02 m, so a recessed 0.0525 m mount
  is no longer skipped.
- **IWR6843 firmware 1.0.5: which search limit a `grid_edge` ball fit hit.**
  `triggerLog shot` now prints `why=grid_edge edge=vla_max` (or `vla_min`,
  `hla_max`, `hla_min`, two at a corner). The limit points at the cause:
  `vla_max` floor or net reflections, `vla_min` the tilt or mount heights,
  `hla_*` walls, the azimuth calibration or the aim. The host replay's launch
  summary and `evaluate_trajectory_reconstruction.py` report it too, so old
  dumps can be sorted by limit. The result packet is unchanged.
- **The IWR6843 antenna depth for another radar front.** The tee and net tapes
  were turned into range with a fixed 30 mm array depth, measured on the
  openflight-enclosure#12 radar front. On the enclosure repo's v1 front the
  array sits about 16 mm deep, which on a 1.55 m tape moves the ball, the
  self-trigger's watch bin, the tee band and the ball search one bin. Set
  `array_depth_m` in this board's calibration JSON, or pass
  `--iwr6843-array-depth-m` (kiosk) or `--array-depth-m` (`calibrate.py`,
  `test_iwr_firmware.py`). The kiosk logs the depth and its source at startup
  and in the session log, and the dump viewer reads it back.
- **Calibration sessions without a sound detector.** `calibrate.py
  --self-trigger` triggers on the IWR6843 firmware's club track and sends
  `S!` to the OPS, as the kiosk's `--iwr6843-self-trigger` does, with the
  kiosk's `--self-trigger-offset-m`, `--self-trigger-bin` and
  `--self-trigger-snr` tuning, its 16-segment OPS pre-trigger and this
  board's calibration on the board. It arms the board only once the OPS can
  take `S!`. `--ops-baud` is new too, for an OPS243 wired to the Pi's UART.
  Self-trigger builds can now run the calibration session.
- **IWR6843 swing zone, in replay only.** `firmware/iwr6843/l3_zone.c`
  judges a club point against a corridor around the tee (along the target
  line, either side of it, between two heights) and names every limit it
  breaks. The dump viewer draws the zone and marks points outside it, and
  `scripts/iwr6843/zone_report.py` reports how many labelled impact points it
  keeps against stray points. The board's trigger does not use it yet; the
  limits come from the bench azimuth check first. The viewer now replays with
  this board's calibration by default, as the kiosk runs.
- **IWR6843 azimuth bench check** (`scripts/iwr6843/azimuth_check.py`,
  [procedure](iwr6843/azimuth-check.md)). A reflector at taped lateral
  offsets and heights, with an empty capture subtracted, is run through the
  firmware's own angle code. The check reports the lateral and height error
  at each position, fits the azimuth zero offset (never calibrated before)
  and reports how a swept reflector's track points land. `--save` stores the
  offset as `azimuth_offset_rad` in this board's calibration,
  `~/.config/openflight/iwr6843_calibration.json`, which the board now
  receives in `trackCfg cal`.
- **This board's IWR6843 calibration loads by default.** The kiosk,
  `calibrate.py` and the azimuth check use
  `~/.config/openflight/iwr6843_calibration.json` when it exists, else the
  shipped reference; `--iwr6843-cal` / `--cal` still override. The kiosk logs
  which one it loaded.

### Deprecated
- **The sound trigger (SEN-14262).** A build with the IWR6843 triggers itself
  (`--iwr6843-self-trigger`), so the detector, its R17 resistor and its
  wiring are no longer part of a new IWR6843 build. It stays supported for
  existing builds and for a build without the IWR6843, and `--trigger sound`
  is still the default. The reasons are on the sound trigger page
  (`docs/build/sound-trigger.md`, "Why it is deprecated"): any loud sound
  fires it, its sensitivity is soldered in, it fires late by the speed of
  sound, it is the one solder joint in the build, and the board builds no
  shot result on a sound edge. Docs only: no code changes, and nothing warns
  at startup.

### Fixed
- **IWR6843 firmware 1.1.1: the board's launch angle, club path and angle of
  attack are computed from the right channels (#537).** TI's armcl 20.2.7
  compiled one loop of the angle estimate wrong: it stepped the output pointer
  twice per antenna channel, so half of the phase-corrected values were never
  written and most of the others landed on the wrong channel. Every image in
  `firmware/releases/` up to 1.1.0 has it. The board's club speed is wrong too
  when it is worked out along the club's path: on 2027-01-02 it read 130 to
  257 mph on four shots the OPS243 put at 60 to 66 mph. In replays its ball
  speed moves by under 2 mph. Range, the trigger and the OPS243's speeds are
  not affected. The PC build of the same source was right, so no replay
  showed it. The loop is now written so the compiler gets it right, and
  `tests/test_iwr6843_release_image.py` looks for the bad code in the shipped
  image. Checked by running the builds' machine code on a PC: 1.1.0's ball
  angles are off by degrees on 15 captures of 2027-01-02, 1.1.1's equal the
  PC build's on all 15, and so do its club path, attack and speed on all 26
  captures of that session. Image 534,212 bytes, SHA-256
  `99a35a5fd1e164183d296e1a28a3bf57340dc5941501983d0e6540b06394bbc1`; free
  DATA_RAM is unchanged (418 B). Not yet run on a board. The kiosk still
  withholds the board's angle while the ball detector is off.
- **Stopping the kiosk waits for the server again (#540).** The wait counted
  its polls in `_`, which bash overwrites, so it gave up after 0.25 s in
  place of 20 s and force-killed a server that was still shutting the radars
  down.
- **IWR6843 docs brought up to date with firmware 1.1.0.** The pages still
  said the Pi's LCMF-v1 estimate produces the launch angle. The board's
  result packet is the shot's only IWR source; the board builds one only with
  its self-trigger armed, and launch angles reach the shot only with a locked
  ball (`--iwr6843-ball-detector follow`). `launch-angle.md` describes the
  on-chip solve and keeps the July 2026 field report as history; the
  developer pages gain the modules and CLI lines added since 1.0.5; the
  reference pages gain the missing session-log entries, calibration keys and
  radar configs. Checked against the code, not on a board.
- **IWR6843 docs brought up to date with firmware 1.0.7.** The pages said
  things the code no longer does: the leave rule firing on the first step,
  the detect work running on the R4F only, the Pi's LCMF estimate as the
  shot's launch angle, a readback on every shot, firmware 1.0.5 as enough
  for a test session, dump version 7, and both new fire rules as settable on
  a running board (only the club-point count is, #491). The debug panel's
  fire-rule text quotes the new leave rule, and three figures are redrawn
  from the figure script (`self-trigger-rules`, `ball-tracker-vs-line`,
  `roadmap`).
- **The club picker closes on every screen once the club is chosen (#473).**
  With the UI open on the kiosk and in a browser, choosing the club on one
  left the opening picker over the Live view on the other until it was tapped
  there. A club chosen on a screen, a phone or the simulator now closes it on
  all of them.
- **Dump viewer: each capture replays at its own settings.** Opening a
  capture saved its session's settings as the user's, so every later capture
  replayed at the first one's tee, trigger snr, tilt and heights (a Studio
  shot opened after a Swisscanuck one lost its ball track). Only fields the
  user changes are kept now. A capture whose log names no `triggerCfg` replays
  at the kiosk's tape bin (tape + array depth + range bias + correction), not
  two bins short of it.
- **IWR6843 setup banner: the tee distance is judged as taped (#385).** The
  banner compared the radar's range to the ball against a 1.45-1.75 m band
  aimed at 1.60 m. The radar puts the ball the array depth + range bias +
  correction (~0.12 m) past the tape, so a 1.8 m tee read "far, move about
  32 cm closer" and 2.0 m "too far", pushing rigs toward where the OPS
  saturates (#393). The bands are now tape distances (1.7-2.0 m ideal, advice
  toward 1.8 m; 1.5-1.7 and 2.0-2.3 m usable), from the same offset the
  self-trigger aims with (`trigger_aim.radar_minus_tape_m`), and the banner
  shows the tape distance (`tape_m`).
- **IWR6843 ball launch angle: honest sigmas, and replays at the board's
  tilt (#443).** The ball fit's uncertainty used `rms^2 * a / (a - 2)`, one residual
  per angle and unit weights; each angle is two residuals (azimuth,
  elevation) and the weights are confidences, so it is now
  `sum(w r^2) / (2a - 2)`. The old sigma was ~1.5x too wide (its 1-sigma band
  held 86% of the errors, now ~68%), so the `uncertain` gate refused shots it
  could take; `maxAngleSigmaRad` goes 3 -> 4 deg with it. The dump viewer
  replayed at the configured `tilt_deg`; it now uses the session's
  `board_tilt_deg` (configured plus the enclosure's inclinometer pitch), the
  tilt the board's fit ran. On meiguopiwang's 12-11 set: angles accepted 7 ->
  14 of 59, VLA minus the host LCMF median -11.5 -> +0.2 deg, rmse 11.3 -> 3.9,
  10 of 14 within 3 deg.
- **IWR6843 ball tracker finds the ball with the tee band on (#441).** After
  impact the board extracted the ball against a floor frozen from the bins just
  past the band, where the resting club, feet or mat stand: on Max's 2026-12-03
  range swings it read ~28x the trigger's, and the departing ball was never
  extracted. The frozen floor is now the lower of that median and the
  trigger's floor from before the club came through (`l3_scan_post_floor`,
  `l3_swing_floor`), the ball tracker's snr default is 2.5 (was 1: at 1 the
  lower floor let clutter in), and a ball track coasts 3 missed frames instead
  of 1 (its scan span goes back beyond the band once it is predicted out of
  the window). Replayed band-on against #421 at each board's own ball snr:
  Max's 29 labelled balls 4 -> 13 covered (>=80% of frames), 15 -> 7 never
  found; Cormac's 2 -> 7 covered (false points 43 -> 51); meiguopiwang's
  2026-12-11 set launches on 5 -> 2 of 37 OPS-rejected fires, launch speed
  unchanged (25 of 47 within 5 mph of the OPS). Swisscanuck's and the studio's
  launch speeds stay wrong (>10 mph off TrackMan) either way.
- **Replays use the ball snr the session ran.** The dump viewer's session
  context reads `ball_snr` from the session start and any menu change before
  the capture; replays of recordings scored at the old recordings' 3 hid what
  the board did.
- **IWR6843 ball tracker drops still returns (#429, firmware 1.0.6).** A track
  that stops moving away (the golfer beside the tee) is dropped and the search
  restarts beyond it, and a launch faster than any ball is refused. Replayed on
  Max's and Mathijs's range sessions, 7 wrong ball speeds (0.4-18.6 m/s against
  OPS 24-59 m/s) are gone and 2 shots now match OPS (47.1 vs 45.9, 21.1 vs
  20.3 m/s); one labelled home swing gains its launch angles. One studio shot
  moved away from OPS (34.0 to 20.6 m/s against 35.4).
- **The UI gets the current state when it connects, with python-socketio
  5.19.1 too.** The server broadcast that state from its connect handler, and
  that release no longer delivers a broadcast to a client whose connect handler
  is still running. On a fresh install the UI then got no simulator or battery
  status until the next update of each, and was not told that the server runs
  in mock or debug mode. The state is now addressed to the connecting client.
- **IWR6843 board tilt with an inclinometer.** The board was given only the
  configured tilt at startup. With an inclinometer, the phone calibration
  saves that tilt relative to the enclosure, so the board's own ball fit
  placed the tee and the floor reflection with the enclosure's pitch missing.
  The inclinometer now starts before the IWR6843, and the board is given the
  effective tilt (configured tilt plus the inclinometer's stable startup
  pitch). It is set once, like every board setting: restart the kiosk after
  moving the rig. Each shot is corrected by what the enclosure moved since.
- **The IWR6843 mount tilt from the phone or the calibration file is used
  again (#397).** `--iwr6843-tilt-deg` defaulted to 10°, and a value on the
  flag always wins, so the saved phone tilt and the calibration JSON's
  `tilt_deg` were never applied. Tilt moves the launch angle 1:1: a unit
  mounted at 12° read 2° off. The flag now has no default; unset, the kiosk
  uses the phone's saved tilt, else the calibration file's.
- **The self-trigger latency line measures what it says.** It logged
  `Self-trigger impact -> S!` as the S! time minus the shot's
  `impact_timestamp`, but that timestamp is the OPS capture's freeze, not
  impact, so the line was S! -> OPS freeze with its sign flipped (about
  -2 ms on every shot) and its late-trigger warning could never fire. It now
  logs `[SERVER] S! -> OPS freeze: X ms` (positive: the OPS froze after S!)
  and warns when the freeze lands past the OPS pre-trigger window. The value
  is timestamp noise (0.3 +/- 3.6 ms, n=44, against 0.17 +/- 0.01 ms on the
  OPS pin in the 2026-11-01 studio session), so it catches gross failures,
  not latency.
- **The calibration session keeps the kiosk's OPS pre-trigger.** With the
  sound detector `calibrate.py` kept 12 of the OPS buffer's 32 segments before
  the trigger while the kiosk keeps 16, so a calibration captured the ball
  differently from the shots it calibrated. Both now take the split (16 for
  the sound gate, 24 for the self-trigger) and the self-trigger flags from the
  same code.
- **The calibration session uses the kiosk's geometry.** `calibrate.py` took
  `--tee-m` and `--net-m` as range from the array, while the kiosk takes the
  same numbers as tapes from the enclosure front and adds the array's 30 mm
  depth, so a calibration with the kiosk's numbers sat 30 mm short. It now
  takes them as the kiosk does, and places the capture windows on the tee as
  the kiosk does instead of using the cfg's fixed ones.
- **Self-triggered shots get the board's launch angles and club path.** The
  host read `triggerLog result` within milliseconds of the `Triggered`
  notice, while the post-impact tail was still landing, so the board answered
  `ready=0` and the shot had no onboard result: vertical launch fell back to
  the estimate and horizontal launch and club path never showed. After a
  self-trigger the host now reads the result again until it is ready, for at
  most twice the cfg's post tail plus 100 ms from the notice (160 ms on the
  default profile), and logs how long it took or, when it never came, the
  shot machine's state. A sound-gate edge still reads once. The OPS `S!` is
  sent before the wait and is not delayed. No firmware change.
- **The IWR6843 guides flash the current firmware.** The flashing guide, the
  operator guide and the firmware developer guide pointed at
  `l3_dump_configurable_capture_20260818.bin`, an unversioned image whose
  documented SHA-256 no longer matched the file. They now flash
  `openflight_iwr6843_v1.0.4.bin` with its size and SHA-256, and the flashing
  guide ends by checking the version with `openflight-firmware query`.
- **IWR6843 `l3dump` now takes a self-trigger's own freeze.** It used to
  request a second freeze, restarting the post-impact tail, and left the
  trigger latched. The next `l3release` then timed out on a board that was
  already running, and the host restarted the radar after almost every
  `--debug` capture (240 of 244 at the range on 2026-10-29). Needs a firmware
  image built from this source.
- **IWR6843 azimuth no longer flips at the ball's elevation.** The firmware
  read azimuth as TX1 against the plain average of the vertical TX pair, which
  sits 2 wavelengths apart: that average cancels at 14.5 degrees of elevation
  and flips sign beyond, throwing the azimuth to the other side of boresight.
  The radar's pitch puts a club or ball on the ground at 2 m right there. The
  pair is now brought to its midpoint with the measured elevation first. On
  the labelled swings, club points near impact within 0.3 m of the club's
  centre line went from 7% to 70%. Needs a firmware rebuild; the azimuth zero
  offset is still uncalibrated.

### Changed
- **IWR6843 firmware 1.0.7: the self-trigger asks for more before it fires
  (#426).** On the 2026-12-25 TrackMan session 38 captures fired on time and
  23 fired early or in the backswing. Two rules change. The range rules (crossing and
  approach end) now need a club-in line from four points, not three
  (`trackCfg impact`'s new fifth value, `impact.minPoints`). The ball-leave
  fallback no longer fires on one step outward at a ball's speed: the step
  starts a candidate, and it fires once the candidate is seen again going on
  in 2 of the next 3 frames, read at 4x the median beside its line, in a
  stretch that follows the line (`leave.confirmFrames`, `confirmHits`,
  `confirmBins`, `confirmSnr`; `confirmFrames` 0 is the old rule). The points
  it was confirmed on, up to four, start the ball's flight. Replaying the 698
  shared captures with the old rules and the new: captures without a ball that
  fire go from 121 to 40, and captures with a ball from 280 to 246; of the
  board's 43 wrong or rejected ball-leave fires, 35 fire again under the old
  rule and none under the new. On the session's captures that fire again in
  replay, early fires go from 6 to 0, the backswing fire from 1 to 0, rejected
  triggers from 24 to 12 and on-time fires from 35 to 31. On the 71
  sound-frozen swings with a ball, which run past the fire, 53 fire against
  54, a median of 4 frames after launch against 3, and the ball track's points
  on the hand label go from 485 to 527. The cost shows at 3 ms frames with the
  band short of the ball: of the twenty 2026-08-24 kiosk recordings at that
  day's tee bin, the two that only the ball's step fired no longer fire (the
  ball shows past the band on one frame). A live capture ends on the board's own
  fire, so what a later frame would have fired is not in it: the live
  captures' lost fires are an upper bound; on the four labelled live captures
  traced frame by frame, the fallback's old fire was on a return that was not
  the ball. `openflight_iwr6843_v1.0.7.bin` (533,124 bytes, SHA-256
  `87b5c9e9...d81d`) is in `firmware/releases/`; it links with 418 B of
  DATA_RAM left. Not run on a board.
- **IWR6843 ball track holds the ball alone.** Three changes, from four
  TrackMan shots read frame by frame. The post-impact scan now follows the
  ball search: after the tracker dropped a still return it searched beyond
  it, but the scan stayed at the tee band, so a ball past that return was
  never scored (a topped 5-wood: no launch, now 121.7 mph against TrackMan's
  119.7). A track's oldest points are dropped once six points follow them and
  they lie more than 0.5 bins off those points' line (`ball.launchHeadTolBins`,
  which until now only kept them out of the launch speed): the club's
  follow-through at acquisition no longer reaches the impact fit's ball out
  or the direction fit. And the dump viewer draws points the tracker took and
  dropped as "ball dropped" crosses, apart from the track; they were drawn as
  the ball. On the labelled sets, false points on the final track fall
  75 → 51 (Max 2026-12-03) and 33 → 26 (Cormac), and the impact fit's ball-out
  time error against the labelled ball line falls from a 3.0 ms median to
  1.5 ms on Max (consistent verdicts 13 → 20 of 28). Launches: Max 25 → 26 of
  29, Cormac 28 → 30 of 71, Swisscanuck 18 → 20 of 26, Mathijs 25 → 31 of
  115; meiguopiwang's held-out 2026-12-11 set is unchanged (47 of 59, 32 of 47
  within 5 mph). Needs a firmware rebuild.
- **IWR6843 ball launch speed starts on the ball's line.** A ball track's
  first points are often a stray beyond the ball or a return taken at
  acquisition, and the launch speed was fitted from them. The launch now
  skips the oldest points while each is more than 0.5 bins off the line
  through the next six (`ball.launchHeadTolBins`; the points stay on the
  track). Launches within 5 mph of the reference: Max's 2026-12-03 TrackMan
  9 → 12 of 23, Swisscanuck's 2026-12-10 OPS 2 → 5 of 17, and
  meiguopiwang's held-out 2026-12-11 OPS 25 → 32 of 47. Needs a firmware
  rebuild.
- **IWR6843 array depth default 27 mm (was 30 mm).** `ARRAY_DEPTH_M` is now
  the openflight-enclosure#12 radar front's CAD depth, as the setup drawing
  shows; one taped unit read about 30 mm. Tee and net ranges come out 3 mm
  shorter, which moves a bin only for tapes within 3 mm of a bin edge. A
  board's `array_depth_m` or `--iwr6843-array-depth-m` still wins.
- **Self-trigger OPS pre-trigger default is S#16 (was 24).** S#24 (102 ms
  before `S!`, 34 ms after) dates from the old range gate and a 50 ms notice
  poll. The OPS needs ~34 ms before the ball, and the latest fire chain (the
  ball-leave fallback up to ~15 ms after launch, ~1 ms notice, and a measured
  0.17 ms S! -> OPS freeze) is ~16 ms, so S#16 (68/68 ms) keeps ~18 ms of
  margin and doubles the post-impact data for ball speed and spin; S#12 would
  leave about none. Its 68 ms post window also covers more of the triggers
  that fire 60-70 ms early, which S#24's 34 ms window missed. A lower
  split is a later tuning step, once more test sessions are in.
  The kiosk and the calibration session take it from one constant.
- **The kiosk's IWR6843 launch angles come from the firmware.** Vertical and
  horizontal launch, club path and attack angle are the board's result packet,
  read after every capture whether it was self-triggered or sound-triggered.
  - **Withheld values.** A metric that is missing, implausible or a tee
    fallback stays empty, and an invalid verdict applies nothing.
  - **Corrections.** The host adds the aim offset (horizontal launch, club
    path) and the inclinometer tilt correction (vertical launch, attack angle).
  - **Readback.** Without `--debug` the ring is no longer read back or saved,
    so a shot no longer waits on the l3track/l3sparse transfer. With
    `--debug` the readback still runs, and the host LCMF-v1 and club-path
    results are logged beside the board's but never published.
  - **`--debug` reads back the full capture.** Every sample and TX channel is
    read back, about 7 s per shot on the default profile. The firmware tracker
    stays configured, so the onboard result matches a kiosk run.
    `--iwr6843-full-capture` on its own is now refused, because without
    `--debug` nothing is read back.

- **`--iwr6843-tee-m` must be at least 1.4 m.** A closer tee put the
  self-trigger's watch region under a metre from the radar, where the
  golfer's hands and body stand. A smaller value (or NaN) is now a usage
  error, and the README and setup examples that used 1.372 m now use the
  1.575 m default. `--iwr6843-net-m` must still be positive.

### Removed
- **`--iwr6843-onboard-metrics`.** The firmware's metrics always apply now.

### Fixed
- **IWR6843 enclosure depth is 30 mm, not 0.30 m.** `ARRAY_DEPTH_M` is added to a tape reading from the enclosure front. 0.30 m put the tee about six bins too far: a 1.7 m setting watched 2.0 m. The stock self-trigger bin is now 32 (was 38).

### Added
- **IWR6843 speed cross-check on every shot.** `shot.iwr6843_ops_check` saves
  the board's ball and club speeds beside the OPS ones in the `shot_detected`
  entry, as the same record as the `iwr_ops_comparison` log entry. Each speed
  gets an `agree`, `disagree` or `unchecked` verdict.
  - **Tolerance.** It scales with the board's confidence: the base percent
    divided by the confidence, up to a cap (ball 3% to 9%, club 5% to 15%).
    These are placeholders, to be retuned from `ops_validation.py`.
  - **Unchecked.** Below confidence 0.3, with an invalid or missing result,
    or with either speed missing, the verdict is `unchecked`.
  - **Saved only.** A disagreement never changes the OPS numbers.
- **Board club speed fills an OPS gap.** When the OPS finds no club peak, the
  board's usable club speed is used, and smash follows from it. The new
  `club_speed_source` (`ops` / `iwr6843`) says where a club speed came from;
  an OPS club speed is never replaced.
- **IWR6843 trajectory reconstruction.** The ball's direction is now fitted
  on the board at RESULT from the departing track, anchored at the tee, and
  reported with a reason; an uncertainty gate withholds HLA/VLA when the
  per-point angle scatter leaves the direction ill-determined (with real
  scatter of about 12 deg elevation and 27 deg azimuth most recorded ball
  angles read "uncertain"; the published LCMF launch angle is unaffected).
  A host-only club EKF and smoother reconstructs the club's points for the
  dump viewer, which draws the raw angle points and the reconstruction
  together; the club's frozen delivery stays unfiltered. A baseline of
  scatter and angle reasons over the recordings is in
  `docs/superpowers/specs/2026-10-01-trajectory-reconstruction-baseline.json`
  (`scripts/analysis/evaluate_trajectory_reconstruction.py`). Needs a
  firmware rebuild and reflash; the board image was not built on this host.
- **Spin feasibility: the rotation-rate scan and label-tracked spin probe.**
  `scripts/analysis/spin_probe.py --labels` follows the ball along the
  dump's reviewed label file (it recedes 2-3 bins a frame, so the fixed-bin
  probe lost it), reports the micro-Doppler spread at the ball in every
  frame, and scans the ball's detrended echo power over every loop for a
  once-per-revolution line, with `--reference-rpm` for a launch monitor's
  number. The scan states its window, revolutions, resolution and floor: a
  spin is reported only when the window holds 1.5 revolutions (about
  2000-2500 rpm for the 35-47 ms the ball is in view), and a best fit on
  the floor is never a reading. On the 34 recorded swings (plain balls, no
  reference) it claims no line, and the ball is only 3-9 dB over its
  window's median, so a marked-ball recording with a reference spin is the
  next step. Detection thresholds are placeholders and say so.
  `L3_RETAIN_SPIN` now also tags the confirmed flight frames, and
  `spinFrames` defaults to 16 (was 4) and is capped at 32. The tag only
  labels frames; nothing retained changes. Needs a firmware rebuild for the
  new tag.
- **IWR6843 detect pipeline made cheaper per frame, with the same answers.**
  The ball detector scans every eighth frame instead of every second, its
  counts and learning rates rescaled to the same times, and estimates the
  locked ball's angle only on a new or moved lock and every ~0.5 s. The
  club's angle left the decision path: the detect task queues the point's
  channel snapshot and a low-priority angle task estimates it; a fire frame
  drains the queue after the freeze request so the shot freezes every
  angle. The angle scan's 161 steering rotors are a table filled once
  (483 transcendentals an estimate before), and bin scoring reads each
  sample from the frame once. The per-channel loops moved into a host-tested
  module (`l3_channels.c`). Every committed recording replays with identical
  fire frames, club points and angles, delivery, launch and shot. The ball
  detector's host tests, which had been skipping on machines without cc or
  gcc, now build with the bundled compiler. `iwr6843_dsp_probe.py
  --acceptance` runs `verify` then `dss` while you swing and judges them.
  Needs a firmware rebuild and reflash.
- **IWR6843 DSS: frames gathered into L2 before scoring.** Scoring in place
  the DSS read L3 one scattered sample at a time through a 16 KB L1D: 48 us
  a bin, 2.1x the R4F. It now copies just the window of bins a request
  reads, row by row, from L3 into L2 in one EDMA transfer on its own
  instance, and scores from the copy with the same code, bit for bit the
  in-place answer (host-tested over the recordings). A gather that fails
  falls back to scoring in place. `trackCfg dsp probe` reports the gather's
  cost (`dss_prep_us`) and `gathered`, and the probe script's speedup
  counts it. Needs a firmware rebuild and reflash.
- **IWR6843 detect timing, and the detector's bin scoring on the DSS.**
  `triggerLog perf` and the new `triggerLog timing` report when each frame
  was acquired, taken, scored and decided, and keep two deadlines apart:
  whether the detect task keeps up with the 3 ms frames (service against
  the frame interval) and whether any frame outlived its ring slot (the
  reuse margin). A slot is now checked again after it has been read, and a
  read the writer overtook is discarded (`stale_read`). `trackCfg
  detectCore mss|dss|verify` moves only the bin scoring to the DSS (SCORE,
  results in HS-RAM), or runs both cores at once and compares them bit for
  bit (`verify`); tracker and trigger stay on the MSS. A DSS that fails a
  frame has the MSS score it, and three failures in a row latch the MSS.
  The default stays `mss`. `IWR6843Radar.detect_core()` and
  `detect_timing()` read them. Needs a firmware rebuild and reflash;
  unproven on the board until `trackCfg dsp probe` shows `match=1` there.
- **IWR6843 detect task moving to the DSP: the link, phase 0.** The trigger
  runs on the R4F and the DSS image has only slept since it first booted.
  The DSS now answers the MSS over the mailbox, and the IQ16 per-bin scoring
  is one module (`l3_bin_score.c`) both cores build. `trackCfg dsp ping` and
  `trackCfg dsp probe [bins]` check on the board that the DSS answers and
  scores the live ring frame exactly as the MSS does, and time both;
  `scripts/hardware-test/iwr6843_dsp_probe.py` runs them. Nothing about the
  trigger changes yet. Needs a firmware rebuild and reflash
  (`releases/l3_dump_dsp_link_test.bin`).
- **IWR6843 self-trigger: the ball leaving fires it when the club rules miss.**
  In the early 2026-08-09 captures the club is invisible for the 3-5 frames
  before launch, so neither club rule fired on four swings. `l3_leave.c` fires
  on the first return beyond the tee band's far edge that steps outward at a
  ball's speed on the next frame, read against the median of the bins beyond
  the band (the trigger's floor sits above the leaving ball), armed only just
  after the club reached the band, and only from a return that did not stand
  there the frame before. Replayed at the kiosk's settings every one of the 34
  labelled swings now fires, none more than three frames after launch (30
  within two, from 27); the fallback decides 7, never ahead of a club rule
  that would have fired first. `triggerLog track` gains a `leave` line. Needs
  a firmware rebuild and reflash.

### Changed
- **IWR6843 detector bins are scored on the DSS by default; `mss` is no
  longer a `detectCore` choice.** `trackCfg detectCore` now takes `dss`
  (the boot default) or `verify`. The MSS still scores the frames the DSS
  cannot take (IQ8, `compact16` and `adaptive16` captures, or the link busy
  or down, counted as `ineligible`), a frame the DSS fails (a `fallback`),
  and every frame once three failures in a row latch it; choosing `dss`
  again clears the latch. `dss` is accepted on any capture; `verify` still
  needs an IQ16 ring and the link. Needs a firmware rebuild and reflash,
  and the board acceptance (`iwr6843_dsp_probe.py --acceptance`) before it
  is relied on.
- **The IWR6843 DSS boots: it keeps the platform's caches.** The DSS image
  had never run: it died in its BIOS module startups, where the Cache
  module applied this image's 32 KB L2 cache override (TI's mmw demo keeps
  the platform's all-SRAM L2). The DSS now reports its boot stage in HS-RAM
  and in DSSGPREG0 (`trackCfg dsp status`, `trackCfg dsp hw`), which is
  how this was found. On the board it answers in 22 us and scores the live
  ring bit for bit as the MSS does (40/40); 27 bins took 1,303 us.
- **IWR6843 MSS diagnostics moved to HS-RAM.** The detect timing overflowed
  DATA_RAM; MSS-only diagnostics and CLI scratch now live in HS-RAM's
  unused lower 29 KB, with the DSS's words reserved in the link. DATA_RAM
  free: 4,623 B (was 1,475 B).
- **Self-trigger mode no longer logs sound-trigger lines.** With
  `--iwr6843-self-trigger` the OPS log lines name the IWR6843 self-trigger,
  and the idle wait and its 30 s timeout, which said nothing, are debug only.
  The OPS driver's own copy of that timeout is debug in both modes.

### Fixed
- **A failed IWR6843 dump left the board frozen, so no later swing fired.**
  After an `l3dump` that answered 18 bytes nothing released or restarted the
  board. After every capture, good or failed, the kiosk now reads `stats`
  and, when the board is not running (or sits latched on a self-trigger),
  sends `l3release`, else restarts the radar as start-up configured it, and
  sends the ball detector's `ball cfg` again. It retries until the board
  runs; edges meanwhile are refused as busy.
- **IWR6843 board went silent the moment the self-trigger was armed.** With
  the tee band on (the default since 2026-09-29) every armed frame scored the
  trigger region and then the whole 53-bin window: at ~73 us a bin
  (`triggerLog perf`) that is ~5.1 ms of a 3 ms frame, and the detect task
  outranks the CLI and the trigger notices, so the board answered nothing and
  fired nothing. The old range gate hid it by firing (falsely) within half a
  second; with it gone (4959d379) nothing ever fired on the board, which is
  why the trigger changes made no real-world difference. Bisected on the
  board: band off it runs 1,550 armed frames; band on it stops within one.
  - `l3_scan.c`, the scan plan: before impact the club's approach 16 bins
    short of the band, 10 beyond it for the ball-leave fallback, the trigger
    region clipped to short of the band, and on idle frames 2 bins of the
    band's interior for its noise map (27 bins a swing frame, 29 idle); after
    impact 12 bins following the ball (from just beyond the band until it is
    tracked) and 4 following the club (16). Each bin is scored once
  - the band's noise map is fed span by span (`l3_band_noise_update_span`,
    per-bin history; placement needs 8 updates on every bin it might cover)
  - the post window's floor is frozen at impact: the fallback's median beyond
    the band, else the trigger's floor (a 16-bin window's own median is the
    ball, the club and the ridge: it kept 14/34 launches)
  - when the detect task is behind (a newer frame already landed) it sheds
    the ball detector, the map chunk and the pre-impact angle estimate
    (~1.6 ms each); `stats` reports `shed=`
  - the replay mirrors the plan and records `scored_bins`; a labelled test
    holds every armed frame to 29 bins before impact and 16 after
  Cost on the labelled swings at the kiosk's settings, against the
  whole-window replay (which the board could never run): 32/34 fire (was 34),
  one 4 frames late, 25 good launches (was 34), one wrong; consistent impact
  fits 7 (unchanged). The labelled bars are re-baselined to these numbers.
  A 16-bin pre-impact scan was measured and rejected (21/34 fire). Worst-case
  detect stack 2,264 of 3,072 bytes; DATA_RAM free 1,491 bytes (16 KB floor
  already breached). The residual itself (~73 us a bin) is the next target.
  Needs a firmware rebuild and reflash.
- **IWR6843 ball tracker took the club's follow-through as the ball.** A
  departing ball smears within a frame: after a fire its first points read
  confidence 0.04-0.17, under the 0.2 the core needs to start a track, so a
  few frames later the club's follow-through (0.9) was acquired and confirmed
  (17-22 m/s reported for 42-47 m/s swings, on the four ball-leave rescues and
  two club-fired swings; two more got no launch). Two changes:
  - `l3_ball_track_seed`: a ball-leave fire starts the flight from the
    fallback's own two points (it saw the ball step out at a ball's speed),
    whichever rule dated impact; the pair still passes the departure checks
  - the ball tracker's first point needs confidence 0.05 (the club tracker
    keeps 0.2); the second point's range rate still refuses slow returns
  Replayed at the kiosk's settings every labelled swing now reports a radial
  launch speed within 25% of the labelled one (was 28 of 34, 4 wrong, 2
  none), and with impact placed at launch 34 of 34 (was 33, 1 none). A speed floor was tried first and
  dropped: good first steps read as low as 16 m/s and the follow-through as
  high as 34, and it would refuse chips. On 20260824_111428 the 3D speed is
  still inflated by a three-point angle fit (60 m/s, radial 50 for 47
  labelled). Needs a firmware rebuild and reflash.

- **IWR6843 self-trigger still missed swings on the kiosk: it now also fires
  when the club's approach ends near the ball.** The club track's crossing of
  the ball's range was checked with the manifest's hand-set tee bins (about 5
  bins short of the ball), but the kiosk aims 2 bins short of the ball, and
  the hand labels show the club's radar range at launch is 3-12 bins (median
  7.4) short of the ball's. Replayed at the kiosk's settings it fired within
  two frames of the labelled launch on 19 of 34 swings, no better than the
  range gate it replaced (17). The range impact now also fires on the first
  frame an approaching club track takes no point after one within `endM`
  (0.40 m) of the ball, dated to that last point: 27 of 34 within two frames,
  29 from four frames early (the launch still lands in the 16 post frames) to
  two late. `tests/test_iwr6843_labelled_replay.py` now replays every labelled
  swing at the kiosk's own settings. `trackCfg impact
  <horizonS> [endM]`; the `range impact` line gains `cause=` and `armed=`.
  Needs a firmware rebuild and reflash.
- **IWR6843 self-trigger recognised no swings: the club track fires it now.**
  The range gate in `l3_trigger.c` fired from its own short track entering a
  gate around the tee. It held the tee's standing clutter (hands, body, a mat
  edge) until the club had passed: replayed at the kiosk's settings (tee bin
  38, snr 1, 6-bin band) it fired on 10 of the 20 2026-08-24 swings, and its
  standing/stall limits going from 3/4 to 8/8 frames on 2026-09-30 made it
  worse. The club track's range-only impact (`l3_impact_update_range`, the
  club-in line crossing the tee's range within 4 ms) fires on 19 of those 20,
  18 within three frames of the recorded freeze. It already ran on every
  frame, recording only; it is now what freezes the capture.

### Removed
- **The IWR6843 range gate.** Its tracker, state machine, flight recorder and
  thresholds are gone from `l3_trigger.c`, which keeps the watch region, the
  noise floor the club targets are extracted against, and the raw-input trace.
  `triggerCfg` is now `<bin> <snr> <on> [approach past stat]` (the old
  `<frames>` is read as on/off, so existing arming lines still work; a line
  with the gate's `minCoh minStep minSpeed minApproach` is refused). Plain
  `triggerLog` prints the floor and configuration; `triggerLog track` is the
  place to look after a missed swing. `--iwr6843-self-trigger-frames` and the
  `--hits` options of `swing_trigger.py`, `watch_trigger.py` and
  `test_iwr_firmware.py` went with it; those tools now report the club track
  that fired. Bit 0 (`gate`) of the shot's impact source is reserved so older
  result packets still decode. Needs a firmware rebuild and reflash.
- **The IWR6843 geometric impact detector.** It judged the club's fitted 3D
  line against the ball's position and only fired once armed
  (`trackCfg impact ... armed 1`), which the kiosk never did; it never fired
  on the recorded swings. `trackCfg impact` is now `<horizonS>` for the
  range-only impact (the old five-value line is refused), `triggerLog track`
  prints only the `range impact` line, and the replay loses
  `geometry_armed` and `geometric_frame` (the viewer its checkbox, the A/B
  compare its row). The `geometry` source bit and the `geometric_impact`
  quality bit stay reserved for older result packets.
- **The host ball-leave detector** (`BallLeaveDetector` and its replay in
  `self_trigger.py`). It replayed a firmware trigger that no longer exists and
  only fed the dump viewer's "host trigger" panel, which is gone with it
  (`py_level` and `py_hits` options too). `self_trigger.py` keeps the shared
  self-trigger defaults and the empty-lane floor sample the monitor arms with.
  The old C leave-detector harness, `tests/test_iwr6843_trigger_firmware.py`,
  had skipped every case since `l3_trigger.c` replaced it; its two
  `l3_dump.c` checks moved to `test_iwr6843_firmware_sparse.py`.

### Changed
- **IWR6843 tee and net distances are measured from the enclosure front; the
  software adds the array depth.** `--iwr6843-net-m` is measured from the front
  too (the ball-track clamp at the net is 0.25 m short of it, in `net` flight).
  `--iwr6843-tee-m` is now the tape reading from the front of
  the enclosure to the centre of the ball (not the golfer's feet). The antenna
  array sits 0.30 m behind the front (`ARRAY_DEPTH_M`, `iwr6843/calibration.py`)
  and that is added internally wherever the distance becomes a range or a bin:
  the calibration (shot geometry, club gate), the monitor (capture windows,
  trigger) and the dump viewer. Before, the tape reading was used as if it were
  from the antenna and put the tee about 6.4 bins short of the ball: on the
  2026-08-24 session `--iwr6843-tee-m` was 1.524 m and the ball rested at bins
  39-41 (1.83-1.92 m). The session log's `tee_slant_range_m` and `net_range_m` keep
  the tape readings (a new `array_depth_m` records the depth), so logs from before this
  change mean the same thing and the viewer converts them the same way.
- **IWR6843 self-trigger bin follows the tee again: two bins short of the ball.**
  `--iwr6843-self-trigger-bin` defaults to the bin of the tee (the tape reading
  plus the array depth) minus 2, not a fixed 42. Bin 42
  had replaced a tee-derived default that landed 6 bins short for want of the
  array depth. On 38 labelled swings the range gate fired on 37 of 38 at a
  tee 1.88 m from the array and 29 of 38 at 42, and the ball search, which only
  accepts a return within its origin gate of where it is armed, tracked 470 of
  552 labelled ball points 2 bins short of the ball and lost the ball from 4-5
  bins short.
- **IWR6843 defaults: trigger bin 42, trigger and ball snr 1, tee band 6.**
  `--iwr6843-self-trigger-bin` defaulted to 42 (1.97 m, superseded above) and is checked against the cfg's first capture window;
  `--iwr6843-self-trigger-snr` defaults to 1 (was 6);
  `--iwr6843-tee-band-bins` defaults to 6 (was off) and the firmware's own
  default band is 6; the firmware ball tracker's snr defaults to 1 (was 3).
  The dump viewer starts from the same values (served from `/api/defaults`).
  Replays of recorded captures (`firmware_replay`, `evaluate_iwr_tracking`)
  keep the settings the recordings were made with: trigger snr 6, ball snr 3,
  no band, the tee bin from the slant range. Rebuild and flash the firmware.
- **IWR6843 onboard ball angles.** The firmware picks the TDM branch for
  ball angles with the ball track's fitted range rate (the lag-1 phase
  stays the loop rotor), and fits launch angles only from ball points at
  least 0.6 m past the ball (`lateRangeM`); the launch speed keeps the early
  points. The late fit is not reliable: on most recordings the residual
  check rejects it, but on some it passes with angles that disagree with
  LCMF-v1 (recording 20260916_190937: onboard HLA +22 to +24 deg against
  -0.9 deg from the early fit). The Pi therefore never uses onboard launch
  angles, with or without `--iwr6843-onboard-metrics`; the host's LCMF-v1
  is the only launch-angle source.
- **The Pi sends the board its calibration.** At every start the monitor
  sends `trackCfg cal` (tilt, range bias, horizontal phase reference) and
  `trackCfg elem` (8 element phases and gains) from the same calibration
  file the host uses, identity included so a restart clears stale values.
  A calibrated board now shifts its onboard geometry: club positions, club
  path and attack include the tilt, and the range bias is applied. Replays
  (`firmware_replay`, `evaluate_iwr_tracking`) default to identity, as older
  recordings were made, so a replay of a new capture differs from what the
  board reported unless the session's recorded `board_calibration` is
  applied. The inclinometer's live tilt is not sent to the board. The
  azimuth phase offset is sent as 0. Firmware without these commands logs a
  warning, and its onboard angles (launch, club path, attack) are not used
  that session. Update the Pi and the firmware together; rebuild
  `l3_dump.bin` before flashing.

### Fixed
- **IWR6843 self-trigger stuck on a return standing near the tee.** The
  trigger kept tracking whatever it saw first, so a static ridge or a hand at
  the tee held it while the club approached, and the gate never fired (or
  fired late). A track that has not approached at `minStepBins` per step
  for `L3_TRIG_STALL_FRAMES` (4) sightings now gives way to the strongest
  return short of it. Recording 20260927 now takes the club at frame 5 and its
  impact fit is consistent.
- **Dump viewer "post = freeze frame" on captures without a retention
  report** uses the frame where the capture plan switches windows.

### Added
- **IWR6843 track labels.** The dump viewer gains an annotate mode: click the
  ball or club onto the range-time map, seed from the firmware's points, mark
  the object reviewed and save `<dump>.l3dump.labels.json` (tied to the dump
  by SHA-256). Labelled dumps are replayed by a new test that scores the
  firmware's tracks against the labels and fails below the committed
  `label_baseline.json` (`fit_constants.py --update-baseline` accepts a
  deliberate change). `ReplayConfig.overrides` lets a replay change firmware
  config constants, and `scripts/analysis/fit_constants.py` sweeps the
  runtime constants in `iwr6843/tunables.py` against the labels and prints a
  report without editing anything.
- **`ball_slower_than_club` quality bit (4096).** The firmware flags a ball
  whose launch speed is under the club's approach range rate; the Pi then
  treats the onboard ball speed and launch angles as implausible (the club's
  measurements stay trusted) and the shot is never `valid`. On the 51
  ball-visible captures it flags 14 of 32 wrong ball tracks and none of the
  18 good ones.
- **Separate ball-tracker snr.** `--iwr6843-ball-snr` / `trackCfg ballSnr
  <snr>` set the firmware ball tracker's threshold apart from the trigger's;
  the viewer has a "ball snr" box.
- **IWR6843 impact from the tracks either side of the tee band.** The
  firmware fits the club approaching, the club carrying on and the ball
  leaving as straight lines in range and fuses where they cross the ball
  (`l3_impact_fit.c`, `l3_band.c`). A verdict other than `none` replaces the
  shot's impact time with the refined one on the board and in the replay. A
  range-only impact prediction (impact source `range`) fires from the club's
  approach alone. `--iwr6843-tee-band-bins` (experimental, off by default)
  sets the band the trackers ignore via `trackCfg impactFit <bins>`; the Pi
  sends it at every start, 0 included. ±6 bins failed acceptance on the
  recorded sessions.
- **Result packet version 2 (164 bytes)** carries the impact fit. The Pi
  still reads version 1; older Pi code refuses version 2, so update the Pi
  before flashing the new firmware.
- **`impact_uncertain` quality bit** on the onboard result when the impact
  fit's tracks disagree (verdict `inconsistent`).
- **Spin probe A/B and the IQ16 roadmap status.** `scripts/analysis/spin_probe.py
  --iq8` runs the micro-Doppler probe on the firmware-exact IQ8 of the same
  capture and prints the frame-by-frame spread, off-bulk and spectrum
  correlation differences. The firmware guide gains a phase-by-phase status
  table and the rig protocols (compact formats on hardware, HWA rounding,
  angles, shots, cadence, HWA/DSP, spin and face) the remaining phases wait on.
- **OPS-versus-IWR validation and confidence calibration.** Every shot with an
  onboard result logs an `iwr_ops_comparison` entry (OPS and IWR speeds side by
  side, never averaged); `scripts/analysis/ops_validation.py` and
  `scripts/analysis/reference_validation.py` give bias, MAE, RMSE and P95 over
  sessions and labelled datasets (with the thin cells of the club x speed x
  shape matrix named), and `openflight.iwr6843.confidence_calibration` turns
  confidence-versus-error pairs into per-band bounds and rejection thresholds.
  The host packet reports a per-domain confidence.
- **Angle confidence, readable calibration and angular validation tooling.**
  Angle estimates carry a 0..1 confidence from the beam's sharpness and the
  azimuth coherence; `triggerLog cal` prints the calibration in force and the
  host parses the ball detector's measured direction. A static reflector
  protocol (`scripts/hardware-test/iwr6843_angle_static.py`) and a moving
  reflector replay (`scripts/analysis/iwr6843_angle_moving.py`, with an IQ16
  versus IQ8 comparison) produce per-position bias, spread, repeatability and
  error against speed through `openflight.iwr6843.angle_validation`.
- **Exact IQ16 observation statistics and a log-parabolic sub-bin range.**
  `firmware/iwr6843/l3_iq16_stats.c` accumulates the residual energy, per-loop
  power and lag-1 autocorrelation in integers with one float conversion at the
  end, and targets read their sub-bin range from the log parabola through the
  peak and its neighbours (`trackCfg subbin`). The estimator's bias on the
  unwindowed range lobe is measured and pinned.
- **Compact IQ16 capture formats in the firmware.** `captureFormat compact16`
  and `adaptive16` process every frame at full IQ16 precision from the
  accelerator's scratch and store only the retained window in L3 (16/24/16
  bins by default, `captureCfg retain`), placed per frame by the retention
  policy in adaptive16. A stale-scratch guard drops a frame the HWA reused
  before the detect task finished, `stats` and `triggerLog frames` report the
  compaction and the stored frames, and
  `config/iwr6843_l3dump_adaptive_47f3ms_53bin_a16.cfg` fits a 141 ms movie
  into the memory that held 72 ms of wide IQ16. Firmware built and flashed
  from this source is needed; nothing here has run on a board yet.
- **Retention policy for adaptive IQ16 capture.** `firmware/iwr6843/l3_retain.c`
  separates the processing region (what the detect task reads) from the
  retention region (what L3 stores) and chooses each frame's stored window
  from the shot state, the predicted club and the predicted ball, with a
  priority and reason per frame, a priority-ordered L3 budget and a stored
  frame descriptor. The replay harness mirrors it (`--retain`) and on the
  recorded swings keeps every tracked point in about 40% of the bins.
- **Exact IQ8 emulation and an IQ16-vs-IQ8 A/B tool.** The firmware's three
  IQ8 quantisers now live in `firmware/iwr6843/l3_iq8.c`, compiled into the
  board and the host library, so `scripts/analysis/ab_iq16_iq8.py` can turn
  an IQ16 recording into the exact IQ8 the board would store and replay both
  through the onboard pipeline with a measurement-by-measurement delta table
  and a corpus summary. `scripts/analysis/baseline_dataset.py` freezes the
  current per-shot numbers from session logs as the reference dataset, and
  `scripts/hardware-test/iwr6843_iq8_hwa_probe.py` settles the HWA's shift
  rounding on a board.
- **The IWR6843 firmware's shot result reaches the shot and the kiosk.** After
  a self-triggered capture the server reads `triggerLog result`, keeps the
  100-byte packet on the shot as `iwr6843_onboard`, logs it beside the OPS and
  host numbers, and the Live view shows a "TI onboard" strip with MEASURED /
  ESTIMATED and confidence on each metric. `--iwr6843-onboard-metrics` lets
  the firmware's usable launch angles, club path and attack angle replace the
  host pipeline's; ball speed stays the OPS measurement.
- **Setup banner from the ball-placement detector.** `--iwr6843-ball-detector`
  (default `on`) turns the firmware detector on at startup and the server
  polls `ball status` every `--iwr6843-setup-poll-s` seconds, emitting
  `iwr_setup`. The kiosk shows the ball range and how far to move OpenFlight
  (`too-close` to `too-far`), or asks for a ball on the tee.
- **IQ8 profiles get the onboard detect path.** The trigger, club track and
  ball track read int8 rings with the frame scale, so the dense IQ8 profiles
  can self-trigger; the monitor no longer refuses them.
- **The IWR6843 can pick its own track cells (`l3track`).** The firmware now
  runs the ball tracker and cell selection the Pi ran for `l3sparse`
  (`firmware/iwr6843/track_select.c`). It streams only the chosen cells, so
  the ~61 KB residual-power map and the host round trip are gone. At startup
  the server sends the rig limits with `trackCfg`. Older firmware answers
  "not recognized", and the Pi keeps planning cells as before.
  `--no-iwr6843-onboard-track` forces host planning. Launch-angle maths still
  runs on the Pi. `tests/test_iwr6843_track_select.py` builds the C file with
  the host compiler and checks it names the same cells as the Python planner.
  The prebuilt image in `firmware/releases/` has not been rebuilt yet.

### Changed
- **IWR6843 tee band: the value is now a width and the band is placed
  automatically.** `--iwr6843-tee-band-bins N` (and `trackCfg impactFit N`)
  is the band's total width in bins, no longer a half width, so an old `6`
  (13 bins) is now roughly `13`. The firmware keeps a noise map of the MTI
  residual over idle pre-impact frames and places the band on the noisiest
  contiguous run within 10 bins of the ball (centred until 8 idle frames are
  seen); it freezes while a club track is active and is released at the
  rearm. The replay (`firmware_replay`) does the same and reports the map.
- **IWR6843 club after impact.** After impact the ball tracker runs first
  and the club follows the scene it leaves: it coasts across the band,
  slower than the ball, and is re-acquired beyond it when lost.
- **Dump viewer ball colour.** The ball track, ball points and the fitted
  `ball_out` line are blue; the host approach-peak markers are grey, so blue
  only means the ball.
- **IWR6843 club path and attack need three angled points.** A delivery with
  fewer than three angled points used to mix boresight and angled positions
  and skip the residual guard; it now falls back to the radial-only delivery,
  so path and attack are reported invalid rather than wrong.
- **`scripts/setup/setup.sh` offers the low-battery shutdown.** Answering yes
  to the Geekworm X1202/X1206 question now also asks whether to install
  `openflight-battery-guard.service` (default yes). A failed Geekworm step,
  such as the taskbar package, warns instead of ending the setup run.
- **Optional low-battery shutdown for UPS builds.**
  `scripts/battery/install_battery_guard.sh` installs a systemd service that,
  when external power is offline and the battery is at or below 10% or 3.40 V
  for three readings 20 seconds apart, stops OpenFlight and powers the Pi off.
  It never acts on external power or when the battery or charger state is
  unreadable. Limits live in `/etc/default/openflight-battery-guard`; see
  [Low-Battery Shutdown](build/battery.md#low-battery-shutdown).
- **Phone-assisted IWR6843 tilt calibration.** A phone can send a stable
  accelerometer measurement with the BLE command
  `iwr6843_orientation_calibration` or `POST /api/calibration/iwr6843/orientation`
  (`GET` reads the current tilt). The Pi recomputes tilt and roll from the
  gravity vector, rejects unstable or inconsistent measurements, subtracts the
  enclosure LIS3DH pitch when it is enabled, applies the tilt immediately and
  saves it to `~/.config/openflight/iwr6843_phone_orientation.json`. At startup
  `--iwr6843-tilt-deg` wins over the saved phone calibration, which wins over
  the calibration JSON. This is the first BLE command that writes persisted
  configuration; see
  [Security and scope](ios-ble.md#security-and-scope).
- **Help Needed page** listing the testing and development work that would help
  most: the IWR6843 self-trigger, TrackMan 4 comparison sessions, cheaper
  OPS243 firmware updates, newer OPS firmware features, the new radar front,
  radome tests, automatic setup measurement, camera sensor fusion, the mobile
  app, the software (SQLite storage and the open profile, club and history
  PRs), and azimuth calibration; see
  [Help Needed](development/help-needed.md).
- **Current OmniPreSense notes checked into `docs/radar/`:** AN-010-AF (API,
  September 2026), AN-013-H (code update, November 2026, which adds a UART
  update for firmware older than 1.3.3) and AN-027-C (rolling buffer,
  September 2026). The older AN-010-AD and AN-027-A stay, since the code cites
  their page numbers. Plus a history page on the OPS243 internal trigger and
  firmware updates; see
  [OPS243 internal trigger and firmware updates](reference/ops243-firmware-history.md).

### Changed
- **OpenFlight requires Python 3.13 and the latest Raspberry Pi OS (Trixie).**
  Keep your OS updated. Setup and the kiosk's camera start stop on an older one.
- **Camera capture runs in its own process.** At high frame rates its per-frame
  callbacks no longer compete with the radar math for the Python GIL. The process
  is pinned with `--camera-cpu-core` (default `2,3`), restarts automatically after
  a crash, hang or failed start, and `--camera-in-process` keeps the old behavior.
- **Geekworm X120x setup uses Raspberry Pi's own overlay and taskbar.** On
  kernel 6.18.65 or later, `scripts/battery/geekworm/setup.sh` writes
  `dtoverlay=geekworm-x120x`, which also reports Charging/Discharging, and
  replaces the two generic overlays earlier versions wrote. On an older kernel
  it warns to `apt full-upgrade`; only the taskbar needs it. The stock `wfplug-batt` reads the
  battery from 1.12, so OpenFlight's patched taskbar package and its patch are
  removed.
- **OPS243 shots are handed over sooner.** The sound trigger returns an accepted
  capture at once and runs the post-dump clock sync and re-arm on a helper thread,
  about 1.35 s of serial work that no longer delays the shot.
- **Per-shot compute is faster with unchanged results.** Ballistics, OPS243 FFT
  windows and the multitaper fade search are batched or unrolled, and
  `scripts/analysis/bench_compute.py` times the compute path on the current
  machine.
- **The interactive setup can configure an OPS243 on the Pi GPIO UART.**
  Pass `--ops-port /dev/ttyAMA0` to `scripts/setup/setup.sh`; the selected
  device is used for both rolling-buffer setup and post-power-cycle verification.
- **Parts list: tools and a resistor kit.** A new "Tools You Need" section
  names the soldering iron (heat-set inserts and the one `R17` joint) and the
  long driver the case screws need. The `R17` row links a resistor kit, the
  OPS243 row gives its order code, and the battery note says to decide before
  assembling.
- **Parts list: the Raspberry Pi Touch Display 2 is the core display.** Its
  200 mm DSI ribbon and the female/male header jumpers are listed with it. The
  cheaper Hosyond 7" DSI panel is the alternative, with the screen front to print
  for each. The micro-USB cable row is gone (the IWR6843LEVM
  kit includes one), as are the internal-trigger programmer and the filament
  estimate. The IWR6843LEVM is now $172.
- **IWR6843 measuring guide:** the antenna center is shown on TI's antenna
  figure, a side and top diagram shows what each geometry argument measures,
  and a warning says the defaults come from the old enclosure and must be
  measured on your own unit; see
  [Mount, aim, and measure](iwr6843/mounting.md#measure-the-geometry)
  ([#339](https://github.com/open-flight/openflight/issues/339)).
- **"Moving the OPS243 from USB to the Pi GPIO UART" is now "Connecting the
  OPS243 to the Pi"**, with a note at the top for builds still on USB.
- **The OPS sound-trigger hardware test defaults to the Pi GPIO UART.**
  `scripts/hardware-test/test_sound_trigger.py` now uses `/dev/ttyAMA0`
  when `--port` is omitted. For USB, pass the device explicitly, for example
  `--port /dev/ttyACM0`.
- **Chromium fallback is reachable during Electron upgrades.** If `ui/dist`
  already exists, a missing Electron install no longer requires Node 22.12 and
  a successful `npm install` before the kiosk can start. Old Node or a failed
  install warns and continues to system Chromium. A missing UI still requires
  Node 22.12+ and a successful build.
- **First switch from Chromium to Electron resets browser-local UI state.**
  Electron persists its own session under `~/.config/openflight-ui` (Linux),
  not the system Chromium profile. Units, language, theme, pinned Live metric,
  and validation annotations in `localStorage` do not carry over. Export the
  Shots CSV on Chromium before switching. Profiles and shot logs are
  server-owned and unaffected. See
  [Electron Kiosk Shell](electron-kiosk-shell.md#browser-local-state-breaking-on-first-electron-launch).

### Fixed
- **Self-trigger fired on a hand placing the ball.** The impact gate judged
  the approach rate from the track's nearest point to the radar, and a return
  standing in the gate moved that point to the current frame every frame, so
  zero elapsed frames skipped the rate test and it fired (`triggerLog` on the
  rig: bin 40 twice, then `fired`). Zero elapsed now reads as no approach
  (`slow`), and a new `minApproach` (`triggerCfg`'s tenth optional value,
  default 3 bins) requires a gate's width of approach before firing, which
  catches an arm whose strongest scatterer wanders two bins in two frames
  (`short`). The counters, `triggerLog` summary and diagnosis name the new
  reason.
- **Ball detector stayed `waiting` with a ball on the tee.** The hand placing
  it was a wide rise, and while that was rejected the background learned the
  ball underneath at the quiet-lane rate, leaving nothing to lock on. Bins
  that have clearly risen now learn at a rate of minutes, and a rise too wide
  to be a ball is set aside so the compact rise beside it (the ball next to a
  standing player) is still found.
- **`host replay agrees` disagreed with every real swing.** The hardware suite
  replayed an older host detector on the computed tee bin while the board ran
  the firmware detector on the bin ball-detect observed. It now runs the same
  C detector, armed as the board was, over the frozen ring.
- **Calculated spin is labeled estimated in simulator output.** Spin produced by
  `--calculated-spin` keeps its RPM value but no longer appears measured in the
  simulator badges or session-log provenance, including derived backspin and sidespin.
- **Camera analysis handles flickering lights.** Club analysis removes frame-to-frame
  lighting flicker first, by frame or by row, and the startup lighting check uses
  the brightest phase across several frames instead of one random frame.
- **The UI gets the current state when it connects, with python-socketio
  5.19.1 too.** The server broadcast that state from its connect handler, and
  that release no longer delivers a broadcast to a client whose connect handler
  is still running. On a fresh install the UI then got no simulator or battery
  status until the next update of each, and was not told that the server runs
  in mock or debug mode. The state is now addressed to the connecting client.
- **GSPro no longer shows unmeasured club fields as zero.** Shots send club speed,
  plus club path only when it was measured, instead of the full club schema with
  zero defaults.
- **Simulator output tags estimated launch angles as estimated.** When the
  server fills in a launch angle before the sim fan-out, the resolver tagged
  it, and the carry built on it, as measured. It now reads the angle's source,
  so the simulator badges, `sim_shot` event and `sim_send` log entries match
  the data.
- **Doc paths named from the Python package resolve again.** The K-LD7
  OPS-bin penalty warning, the cloud client and session-logger comments,
  and the two-ray module docstring pointed at flat `docs/*.md` files that
  moved in the docs restructure. A new test scans `src/openflight`,
  `scripts/`, `.github/`, and the top-level guides for `docs/…​.md`
  references and fails on any that do not exist.
- **`openflight-cloud` honors `--config`/`--log-dir` before the subcommand.**
  The subcommand's defaults overwrote options given before it, so
  `openflight-cloud --log-dir X push` scanned the default session directory.
  The server's session-end push uses that form, so with a custom `--log-dir`
  it looked in the wrong place.
- **Stale doc paths from the docs restructure.** The hardware-help issue
  template and the user-facing messages in `scripts/setup/setup.sh`,
  `setup_kld7_devices.sh`, `capture_kld7_radc.py`, `replay_spin_dechirp.py`,
  and `test_yolo_detection.py` still pointed at flat `docs/*.md` files
  (`raspberry-pi-setup`, `sound-trigger-wiring`, `kld7-troubleshooting`,
  `cloud-sync`, `spin-dechirp-replay`, `yolo-performance-tuning`) that
  moved into `docs/setup/`, `docs/build/`, `docs/legacy/`, `docs/using/`,
  and `docs/development/`.
- **Repository links point at the `open-flight` GitHub org.** The clone
  commands in README and CONTRIBUTING, the package metadata in
  `pyproject.toml`, the docs site config, the issue templates, and
  cross-links throughout `docs/` still used the pre-move
  `jewbetcha/openflight` URL and relied on GitHub's redirect.
- **The "no OPS243 radar found" error no longer suggests a flag the
  hardware-test scripts do not accept.** The hint named `--radar-port`,
  which only `start-kiosk.sh` understands; `test_rolling_buffer_persist.py`
  and friends take `--port`. The message is now tool-neutral. (#270)
- **A crash-looping boot service no longer kills the desktop kiosk.** Every
  launcher exit ran a `pkill` that matched the Electron binary path, so an
  `openflight.service` that failed at startup (for example because systemd's
  PATH hides `~/.local/bin/uv`) restarted every 5 s and killed whichever
  kiosk was on screen; Chromium then died with "GPU process isn't usable.
  Goodbye." `start-kiosk.sh` now launches the browser in its own process
  group and stops only that group (`scripts/kiosk-browser.sh`), refuses to
  start while another instance holds `/tmp/openflight-kiosk-<port>.lock`
  (exit 3, `OPENFLIGHT_KIOSK_LOCK_FILE` overrides the path), finds `uv` in
  `~/.local/bin` / `~/.cargo/bin` when PATH omits them, and prints the
  recovery hint to the terminal and journal. The unit file stops retrying
  after five failures in five minutes and never retries exit 3. Re-copy
  `scripts/setup/openflight.service` (or rerun `scripts/setup/setup.sh`) on
  existing Pis to pick up the unit changes.
- **Kiosk startup no longer rebuilds the UI after Electron has already launched.**
  `ensure_kiosk_ui` now runs before the splash browser. The helper is also
  stored with Unix line endings so a Windows checkout cannot make `ui/dist`
  look missing (a CR in the path) and run `npm install` over a live Electron
  GPU process.
- **On-screen keyboard for profile names.** Adding or renaming a profile on the
  Pi kiosk now shows a full-screen keyboard. Chromium in `--kiosk` mode does not
  surface a system keyboard, so the native text field was unusable on the
  touchscreen.
- **Clear-session confirmation is a modal again.** The overlay, scrim, and
  centered dialog styles were missing after the class-name rename, so at the
  800×480 kiosk size the prompt rendered as inline page content.
- **Attack angle no longer inflated by 1/cos(club path).** The camera club
  delivery divided vertical speed by the forward component alone instead of the
  full horizontal speed, overstating attack angle on any shot with club path.

### Added
- **Mock mode simulates the optional hardware phones react to.** So a Pi
  with no radar, UPS or camera can exercise every phone event: mock shots
  now report `shot_processing` `capturing` then `calculating` like the radar,
  `simulate_shot` with `{"fail": true}` reports `failed` without a shot,
  `--mock-enrichment-ms MS` sends mock shots provisional then final through the
  real enrichment pipeline (above the 20 s deadline they finalize as skipped),
  and `--battery mock` cycles `power_status` through every state. See
  [simulating hardware](ios-ble.md#simulating-hardware-on-a-pi-without-it).
- **Network shot stream and club API for phone apps, and catch-up after a
  reconnect.** `GET /api/shots/stream` sends the same schema 2 messages as BLE
  as Server-Sent Events: a stream opens with the current club, profiles and
  (with `--battery`) power status, then the session's shots, then live shots
  and events, with a heartbeat every 15 s. It needs no flag and accepts up to
  eight clients (`503` beyond that). `GET`/`POST /api/club` reads and sets the
  club through the same server operation as the kiosk and BLE, and club
  changes are broadcast on the stream too. A reconnecting phone names the
  newest shot it has (`last_event_id` in BLE `hello`, or `Last-Event-ID` on the
  stream) and is sent that shot again plus every later current-session shot,
  oldest first, up to 100; replays are the exact bytes sent live, and cleared
  or deleted shots are never replayed. Shots deleted on the kiosk while the
  phone was away are sent first, as `shot_deleted` events, and a shot taken
  during a BLE catch-up no longer pushes a missed shot out of the delivery
  queue. `hello` advertises the `shot_catch_up` and `deletion_catch_up`
  features, and the stream names the same list in an `OpenFlight-Features`
  header, so phone apps can tell an older Pi apart. See
  [phone app connection](ios-ble.md#catch-up-after-a-reconnect).
- **Bluetooth LE connection for phone apps.** `--ble` (with the optional `ble`
  extra, `bless==0.3.0` on Linux) advertises one GATT service with a shot and a
  control characteristic, speaking schema version 2; without BlueZ or the
  extra, `--ble` logs that Bluetooth is unavailable and the server carries on.
  Shots carry `event_id`, `shot_number`, profile, `carry_range`,
  `spin_source`, `launch_angle_confidence`, `final` and `enrichment`;
  hardware-enriched shots arrive twice, provisional then final, with one
  `event_id`. Phones also get `club_changed`, `profiles`, `power_status`,
  `shot_processing`, `session_cleared` and `shot_deleted` events, and can
  `get_club`, `set_club`, `get_profiles`, `set_active_profile` and
  `get_power_status` through the same server functions Socket.IO uses. BLE is
  unauthenticated, so it is read-and-select only: clearing sessions, deleting
  shots and editing profiles stay on the kiosk. Every club change (kiosk,
  phone, simulator) is broadcast over Socket.IO and BLE. `hello` reports the
  schema, features and characteristics. New
  `scripts/setup/configure_bluetooth.sh` (offered by `setup.sh`) sets
  `Client = false` under `[GATT]` in `/etc/bluetooth/main.conf`, which stops
  iPhones being asked to pair every 30 s. `start-kiosk.sh --ble` syncs the
  `ble` extra and `setup.sh` installs it. Tests run the real publisher against
  a loopback fake of Bless/BlueZ, and `tests/fixtures/ble_goldens/` holds
  framed hex goldens for client test suites
  (`scripts/ble/generate_goldens.py`). See
  [phone app connection](ios-ble.md). Behaviour changes: Socket.IO `set_club`
  now ignores `unknown` and a missing club (it used to fall back to driver),
  and a failed Socket.IO shot emit no longer stops BLE and simulator delivery.
- **Electron kiosk shell.** `scripts/start-kiosk.sh` now opens the UI in a pinned
  Electron window (`electron@44`) instead of whichever system browser happens to
  be installed. Chromium remains a fallback if Electron is not installed (including
  when Node is older than 22.12 or `npm install` fails and `ui/dist` already
  exists). Installing Electron needs **Node.js 22.12 or newer**. See
  [Electron Kiosk Shell](electron-kiosk-shell.md).
- **PAR-TEE connector.** `"type": "partee"` in `config/sim.json` streams shots
  to the [PAR-TEE](https://playpartee.com) iPhone app over OpenConnect V1 on the
  phone's Wi-Fi address (port 921 by default). Same shared codec as GSPro and
  OpenGolfSim; the header pill and "Sent to" panel read PAR-TEE.
- **Profiles replace players.** Shots are now attributed to a server-owned profile
  (a person *or* a place) with a stable id, persisted to
  `~/.config/openflight/profiles.json` (override with `OPENFLIGHT_PROFILES_PATH`
  or `--profiles-path`). Profiles can be renamed without orphaning their shots.
  Removing a profile is refused while it still has session rows. The socket
  exposes a single authoritative `profiles` snapshot plus
  `set_active_profile` / `add_profile` / `rename_profile` / `remove_profile`.
  Breaking: `set_player` / `player_changed` are gone, `Shot.player_name` is replaced
  by `profile_id` + `profile_name`, and existing browser-local player rosters are
  discarded.
- **Automatic OV9281 exposure control.** High-speed camera capture now measures
  the impact area every five seconds, restores the last known-good setting at
  startup, and selects a shutter/gain combination that preserves club contrast
  without excessive clipping or motion blur. Large lighting changes re-enter
  fast convergence while smaller changes require confirmation. Camera-derived
  shot analysis is withheld when lighting is unsuitable, but radar processing
  and shot display continue normally with an operator-facing lighting warning.
- **Instrument-panel kiosk UI.** The dashboard is a tabbed shell (Live, Stats,
  Shots, Camera, Profiles, Debug) instead of the previous stacked shot and stats
  views. Tap a Live metric to pin it top-left while keeping all ten metrics
  visible. The footer logo opens units, dark/light theme, language, simulator,
  and ball-detection status; a persistent footer power button opens the shutdown
  confirmation. Club (or training implement) selection is a Live header action.
  See the [UI README](https://github.com/open-flight/openflight/blob/main/ui/README.md).
- **Kiosk languages.** English, Spanish, French, and Portuguese. Choice is
  stored in `localStorage` (`openflight.locale:v1`).
- **Dark and light themes.** Toggle in the footer menu; stored as
  `openflight.theme` (default dark).
- **Synchronized OV9281 high-speed camera capture.** OpenFlight can now retain
  pre- and post-impact camera frames from the shared sound trigger, align them
  with OPS243 and IWR6843 captures, and use camera-assisted or camera-only
  fallbacks for horizontal launch, club path, and angle of attack. The Camera
  tab adds live alignment, crop, orientation, and lighting controls while the
  rolling buffer remains armed. See [OV9281 Camera](camera/README.md).
- **On-demand camera shot replay.** Camera-backed shots can open a 60 FPS
  slow-motion impact player from Live or Shots, with touch controls, scrubbing,
  and a trigger-frame impact marker. MP4 conversion starts only after a manual
  Replay selection, caches the result beside the raw capture, and reports
  retryable preparation or playback failures without affecting shot results.
- **Opt-in OPS243 internal hardware trigger.** `--trigger hardware` configures
  the radar's internal speed trigger with 25 mph, magnitude 25, and the tested
  `S#6` split at 30 ksps. Captures are parsed and the radar is re-armed with
  `PA` after each dump. The existing sound-trigger default and
  `--sound-pre-trigger` behavior are unchanged. Hardware mode requires and
  validates OPS243-A firmware v1.3.2 or newer in the 1.3 release train;
  firmware v1.3.1 is rejected because of a vendor data-sequence bug. See
  [OPS243 Internal Hardware Trigger](hardware-trigger.md).
- **Battery and external-power status for Raspberry Pi UPS boards.** OpenFlight
  can now display charging state and battery percentage, issue dismissible 20%
  and 10% warnings while discharging, and record throttled power telemetry in
  session logs. Enable the initial Geekworm X1202/X1206 provider with
  `--battery geekworm`; monitoring remains disabled when no provider is
  selected. The accompanying Pi setup installs native Linux power-supply
  telemetry and optional taskbar capacity support without enabling automatic
  shutdown or charging control. See [Battery Monitoring](using/battery.md).
- **System Prerequisites:** Documented missing binary dependencies (`swig`, `liblgpio-dev`, `python3-dev`) required prior to executing `./scripts/setup/setup.sh`.
- **Environment Reload Guidance:** Added instructions for reloading terminal environment variables (`source ~/.bashrc`) when installed dependencies or scripts (`setup.sh`, `start-kiosk.sh`) are not recognized in the current terminal session.
- **Configurable IWR6843 capture compression.** One firmware image can now
  switch at runtime between the recommended 24-frame, 3 ms, 53-bin IQ16
  profile and an advanced 36-frame, 2 ms, 32-bin IQ8 profile. Both retain the
  same 72 ms shot movie and all 3 TX x 4 RX channels. Per-frame range windows,
  timing, and IQ8 scales are carried in the dump so offline and live processing
  use the actual capture geometry. The dense profile uses a sparse scale
  preview to sustain the 2 ms HWA rearm budget and exposes missed frames,
  overruns, and clipped components through firmware `stats`.
- **OPS243 over the Raspberry Pi GPIO UART.** The radar can now run on the J3
  header instead of USB, which frees the Pi's USB power budget for the TI angle
  radar. Baud is the real wire rate on that transport and the factory default of
  19,200 would stretch a 40.6KB dump to 21 seconds, so the driver probes for the
  rate the board is actually using and raises it to 230,400 (`I5`), bringing a
  dump down to ~1.8 seconds. Every dump timeout now scales with the negotiated
  rate, so a link that settles low runs slowly instead of truncating captures.
  Pass `--radar-port /dev/ttyAMA0` (and optionally `--ops-baud`); USB behaviour
  is unchanged. `diagnose.py --ops-port` adds a preflight for the three
  UART-only failures that all look like an unresponsive radar — missing device
  node, a login console holding the port, and the OPS USB cable still plugged in
  (which silences the UART). See
  [Moving the OPS243 from USB to the Pi GPIO UART](build/ops243-uart.md).
- **Flash IWR6843 firmware directly from a Raspberry Pi.** Contributors no
  longer need an Intel Mac, UniFlash, or TI Cloud Agent for routine firmware
  updates. The guided terminal workflow verifies the image hash, offers a
  non-destructive bootloader probe, erases the existing image, transfers the
  replacement in acknowledged chunks, and requires the radar's ROM bootloader
  to verify the completed image. The current IWR6843LEVM still requires its
  physical flash-mode switch and reset button.
- **Experimental three-transmitter capture for horizontal launch direction.**
  The TX2 firmware variant captures all three transmitters while retaining the
  TX1/TX3 vertical array, giving the offline and live pipelines the antenna
  diversity needed to begin measuring left/right start direction.
- **On-chip range snapshots for smaller IWR6843 shot captures.** The radar uses
  its hardware accelerator and EDMA to retain 53 selected complex range-FFT
  bins in moving early, middle, and late windows instead of every raw ADC
  sample. The production ring keeps 18 frames at 4 ms spacing in a 549,542-byte
  dump while preserving vertical and horizontal processing inputs.
- **`--kld7` now delivers the full launch-angle pipeline by default.** Enabling
  the K-LD7 radars turns on the **two-ray multipath vertical launch-angle
  estimator** (per-frame demodulation that separates the ball from its floor
  reflection to recover true elevation instead of averaging across the
  multipath) plus the **ball-speed cosine correction** (OPS radial → true
  speed). Each shot is graded into a tour-derived Tier-1/Tier-2 confidence with
  a tour-average boost for suppressed reads; measurements that clear the
  physics guard but trip a soft consistency guard are shown as **marginal
  (one-dot) confidence** rather than silently replaced by the club estimate.
  Far-net flights are de-aliased past the FSK range wrap (`--net-distance`).
- `--kld7-mount-tilt` is **required** with `--kld7` (measure with a phone
  inclinometer — no safe default). `--kld7-angle-offset` defaults to the
  calibrated `1.5`.
- `--calculated-spin` (opt-in, off by default): replaces radar spin with the
  kinematic estimate `170·v·sin(LA)^1.2`; the measured value is retained in
  `spin_rpm_measured` for scoring.
- `--kld7-vertical-raw` test mode surfaces the raw radar angle for every shot
  (all display guards bypassed).
- **Club path from the IWR6843's pre-impact frames.** `Shot.club_path_deg` has
  been wired end to end since the K-LD7 era but unpopulated since that radar
  was deprecated. It now comes from the six pre-impact frames the L3-dump
  firmware already retains. The estimator fits `x(t)` and `y(t)` in Cartesian
  coordinates and reports `path = atan2(v_y, v_x)`; absolute azimuth enters
  additively rather than cancelling out, so a constant per-element phase error
  from the shipped array calibration (measured on a different board) shifts
  the reported path by a constant rather than the estimator itself — which is
  what `--iwr6843-azimuth-offset-deg` is for. Measured on a first-principles
  fixture across ±12°, absolute error grows with angle (0.034° at 4° to
  0.303° at −12°, roughly symmetric), so it separates deliberate in-to-out
  from out-to-in swings but does not support degree-level claims. Ships
  experimental; validate with `scripts/iwr6843/club_path_report.py` before
  trusting it.

### Changed
- Club physics and simulation defaults now lives in one immutable registry
- Core server, session logging, kiosk startup, and UI code now share canonical
  shot/session helpers and omit redundant compatibility paths.
- Session JSONL format version is now 2 after consolidating trigger and shot
  entries and removing obsolete entry types.
- Display mode (`/display`) now uses the same metric cards and theme tokens as
  the kiosk Live view.
- The vertical estimator is now a fixed cascade (two_ray → geometry →
  single-frame geometry → naive); it is no longer user-selectable. Launch-angle
  source and confidence semantics changed accordingly.

### Removed
- Deprecated integrated-camera detection, obsolete K-LD7 experiment/replay
  tooling, unused session-log writers, and their redundant tests and controls.
- `--kld7-vertical-estimator` (estimator is a fixed cascade), `--kld7-geometry`
  (kiosk preset), and `--ball-speed-cosine-correction` (folded into `--kld7`).
  `--kld7-bypass-vertical-gate` renamed to `--kld7-vertical-raw`.

### Fixed
- Kiosk startup no longer exits when the optional Alloy service is unavailable,
  and it rebuilds the UI bundle before launching the server.
- **Graceful IWR6843 shutdown.** Kiosk shutdown now asks the server to finish
  hardware cleanup before escalating to process signals. An active TI dump is
  allowed to complete, capture firmware is stopped and verified inactive, and
  the serial port is then closed. This prevents an interrupted L3 transfer or
  failed GPIO setup from leaving the radar unresponsive on the next startup.
- **Raspberry Pi 5 & OS Compatibility:** Updated UART configuration documentation to support Debian Bookworm and Raspberry Pi 5 hardware using `dtparam=uart0=on` alongside legacy `enable_uart=1`.
- **UART Diagnostic Commands:** Simplified UART verification instructions in `docs/iwr6843/README.md` and `docs/ops243-uart-migration.md` using `grep -E` to check for both legacy and modern device-tree parameters simultaneously across config paths.
- Session logging: serialize all access to the session JSONL file with a
  lock. The `log_*` methods are called concurrently from the OPS243
  capture thread, the K-LD7 stream thread, and Flask-SocketIO handlers;
  without synchronization, large entries (e.g. `rolling_buffer_capture`
  with 2×4096 samples) could interleave and corrupt JSONL lines, and a
  write could race `end_session()` closing the file (`AttributeError` /
  `ValueError: I/O operation on closed file`). Corrupt lines break the
  offline replay tooling that depends on these logs.
- IWR6843 runtime: the ball-estimate call passed a hardcoded
  `tdm_sign_policy="positive"` instead of the runtime's configurable field
  (the club-path fallback already honored the field, and offline replay
  plumbs a caller-supplied policy end to end). Any non-default policy
  silently produced different live-vs-replay answers for the same capture.
  Live behavior with the default is unchanged.
- **GPIO startup on a Raspberry Pi 5.** Anything using the sound-trigger GPIO —
  the IWR6843 capture monitor and the GPIO sound trigger — died with
  `BadPinFactory: Unable to load any default pin factory!`. The cause is
  upstream: gpiozero 2.0.1.post2 (the latest release) calls `os.path.exists`
  in its lgpio chip auto-detection without importing `os`, and that code path
  only runs on a Pi 5, so gpiozero swallows the `NameError` and every remaining
  backend then fails for its own reason. OpenFlight now selects the lgpio
  factory itself with an explicit gpiochip, which skips the broken branch.
  `OPENFLIGHT_GPIO_CHIP` overrides the chip if a kernel update renumbers the
  header. Note that `GPIOZERO_PIN_FACTORY=lgpio` was never a workaround — it
  forces the same failing call.
- IWR6843 range-snapshot capture now freezes only at a completed ring boundary
  and correctly rearms the HWA/EDMA chain, preventing partial or one-shot-only
  captures during repeated shots.
- K-LD7 tracker: shots could silently lose their launch angle when the
  stream thread appended a frame while the shot path iterated the ring
  buffer (`snapshot_buffer` / `_radc_frames_for_extraction`). CPython
  raises `RuntimeError: deque mutated during iteration` for this, and
  the server's broad K-LD7 exception handler swallowed it, so the shot
  was reported without an angle and no error was visible. Buffer reads
  now copy under a lock; appends and resets take the same lock.
- **One collapsed channel no longer drags the launch angle down.** The vertical
  estimator averaged its two channel estimates unweighted. On a 0.229 m, 5.5°
  mount the `two8` channel collapsed to about 0° on five of six shots while
  `four4_path_tdm` read 15.3–22.0°, so five 7-irons that actually launched near
  17° were reported at 7–9°, each stamped with 0.95 confidence while
  `component_std_deg` sat at 8–10° in the log. Across a seven-shot session the
  plain mean read 10.9° with one channel collapsed; channel selection recovers
  18.3°. Channels that disagree beyond 8° now resolve to the better-supported
  one with reduced confidence; channels that agree are still averaged.
- **Launch-angle confidence is derived instead of hardcoded.** Both the vertical
  and horizontal angles reported a constant 0.95. The horizontal case computed
  HLCMF-v0 coherence, logged it, and then discarded it in favour of the
  constant, so five estimates whose own channels disagreed by 8–10° were
  presented as high confidence. Vertical confidence now follows channel
  agreement and corroboration, horizontal follows coherence, and `spin_axis_deg`
  gates on the horizontal leg rather than appearing the moment club path exists.
- **Track-span floor relaxed from 18 ms to 15 ms, and the span is now logged.**
  Recovers usable captures — one range session went from 6/7 accepted at a
  10.9° mean to 7/7 at 18.3°, and the 18 ms → 15 ms change is what recovered
  the seventh shot. The span is now recorded, since it was the gate rejecting
  most shots and was invisible without an offline replay.
- **A channel that measured nothing can no longer win the channel selection.**
  Objective curvature scored 0 both when a channel's minimum was genuinely
  flat and when its minimum sat on the edge of the −5° to 45° search grid —
  two different things, since an edge minimum means the true angle lies
  outside the searched range and a real launch above 45° pins a perfectly
  healthy channel there. Curvature now returns "no measurement" for an edge
  minimum, and such a channel takes no part in selection, in the spread
  comparison, or in the reported `component_std_deg`. When the channels
  disagree and none has positive curvature — all flat, all off-grid, or
  unscored — the shot is rejected as `rejected_no_conditioned_channel`
  instead of returning whichever channel came first in the dictionary, which
  was `two8`, the one that collapses.
- **The `fast_*` estimates no longer veto corroboration they cannot win.** All
  five components fed the agreement comparison while only the two channel
  models could be selected, so one `fast_*` outlier pushed the spread past
  the 8° gate and cut two channels agreeing to 0.4° down to a single channel
  flagged as uncorroborated and derated. They are diagnostic-only: still
  logged in `components_deg`, now excluded from the selection decision and
  from `component_std_deg`. Affects raw-ADC captures only — range-snapshot
  captures never computed the fast-time models.

### Known Limitations

Deferred pending a session paired with a reference instrument. See
[the IWR6843 operator guide](iwr6843/test-sessions.md#launch-angle-estimator-limitations).

- **The calibration tilt sweep cannot recommend a tilt.** It minimises
  `component_std_deg`, which is monotonic in tilt across the swept window, so
  its minimum lands on a window edge instead of the mount angle: on the
  2026-07-25 session, with the mount measured at 5.5°, a ±3° sweep returned
  2.5° on two shots and 8.5° on two others. Set tilt by physical measurement.
- **The curvature criterion is not scale-normalised.** `four4_path_tdm`'s
  objective range is 2–4× larger than `two8`'s, so most of the "3.7–10.7×
  sharper" margin is model scale — on one shot the true margin is 1.14×. It is
  validated as a degeneracy detector, not an accuracy ranker, and it is
  one-sided: a collapsed `four4_path_tdm` would likely still win.
- **Selecting is worse than averaging when both channels are healthy but
  disagree.** Monte Carlo at 6° of noise: 4.26° RMS averaging against 5.79°
  selecting, 7.93° on the disagreeing subset. The 8° gate's justification is a
  gap between one shot at 4.59° and six at 15.9–20.2°, from a single session,
  club, geometry and tilt.

### Changed
- Spin detection: drop the autocorrelation override branch. The autocorr
  peak inside the envelope search region often lands at minimum lag
  (~12000 RPM / upper rail) by spectral coincidence, which previously
  flipped legitimate mid-range FFT seam picks to the upper rail and got
  them rejected as bandpass-shoulder noise. The autocorr fallback still
  *confirms* the FFT pick when the two agree within 10%; disagreements
  are now logged for diagnostics but never replace the FFT result.
- Spin detection: lower `SPIN_SNR_MIN` from 3.0 → 2.5 so marginal but
  real seam tones are reported at low confidence instead of dropped.

### Added
- `scripts/analysis/replay_club_speed.py`: offline replay of a proposed
  MEDIAN club-speed picker against any session log. Builds the same
  candidate set the production picker uses, applies a 30 % magnitude
  floor, and reports the median speed for each `rolling_buffer_capture`
  alongside the originally logged (magnitude-pick) value, with smash
  factors as a physical sanity check. The script is exploratory and
  does not change production behaviour — it lets us inspect what a
  median-based picker would have produced before committing to a code
  change.
- `scripts/analysis/plot_spin_debug.py`: 4-panel diagnostic for a single
  `rolling_buffer_capture` (speed timeline, raw I/Q, bandpass envelope,
  envelope FFT spectrum) to inspect what the spin algorithm saw and why
  it accepted or rejected a shot.
- K-LD7 shot-correlation analysis workflow and theory writeup
  - `scripts/analyze_kld7.py --pair-shots` for offline club-to-ball pairing on `.pkl` captures
  - `docs/kld7-ball-detection-theory.md` with capture findings and detection rationale
- Persistent rolling buffer mode workaround for OPS243-A HOST_INT pin bug (per OmniPreSense)
  - `persist_rolling_buffer_mode()` method saves settings to flash memory
  - `test_rolling_buffer_persist.py` script for one-time radar setup and verification
  - Rolling buffer + sound trigger is now the default operating mode
- Grafana Alloy integration for shipping session logs to Grafana Cloud Loki
  - Setup script (`scripts/setup_alloy.sh`) and config (`config/alloy.alloy`)
  - Auto-starts with `start-kiosk.sh` when credentials are configured
  - Observability documentation with LogQL query examples
- Launch angle estimation from club type and ball speed (fallback when camera unavailable)
- Tunable Hough circle detection with all 5 parameters as CLI args (`--hough-param1`, `--hough-param2`, `--hough-min-radius`, `--hough-max-radius`, `--hough-min-dist`)
- Interactive `--tune` mode in `test_launch_angle.py` with live OpenCV trackbar sliders
- Mock mode now simulates realistic spin and launch angle data (TrackMan-based per-club averages)
- Sound trigger wiring guide with MOSFET circuit design (`docs/sound-trigger-wiring.md`)
- Camera integration with real-time ball detection in UI
- Ball detection indicator in header (shows detection status)
- Camera tab with live MJPEG stream and detection overlay
- Hough circle transform as default ball detector (replaces YOLO dependency)
- ByteTrack object tracking for persistent ball identification
- Club speed detection and smash factor calculation
- Rolling buffer mode for experimental spin rate detection
- Session logging to JSONL files (`~/openflight_sessions/`)
- I/Q streaming mode with FFT and 2D CFAR noise rejection
- `--mode rolling-buffer` flag for spin detection
- `--session-location` and `--log-dir` flags for session logging
- Roboflow API integration as optional detection backend
- YOLO performance tuning documentation for Raspberry Pi
- ONNX model export support for faster inference
- Threaded camera capture for improved FPS
- Rolling buffer spin detection documentation

### Changed
- K-LD7 launch-angle processing now uses OPS243 impact timestamps for live correlation
- K-LD7 ball-burst selection now prefers coherent far-target paths instead of averaging all far PDAT detections
- Live K-LD7 vertical launch angles now fall back to the existing club-and-speed estimate when the radar result is an obvious false positive
- Spin detection improved: Hann windowing, zero-padding to 256 points, band-limited search
- All shot metrics (spin, launch angle, club speed, carry) always shown in UI
- Shot logging unified — all metrics in single `shot_detected` entry
- Shot `mode` and `readings_data` are now proper dataclass fields (no more monkey-patching)
- Session logging enabled in mock mode for testing Alloy integration
- Default ball detection uses Hough circles instead of YOLO (no ML model required)
- Camera enabled by default in kiosk mode (use `--no-camera` to disable)
- Dropped Python 3.9 support (requires >=3.10)
- Updated Raspberry Pi setup guide with camera UI and observability instructions

## [0.2.0] - 2024-12-01

### Added
- Web UI with React frontend and Flask-SocketIO backend
- Real-time shot display with ball speed, carry distance, smash factor
- Session statistics view with per-club filtering
- Shot history with pagination
- Debug panel for radar tuning and raw readings
- Mock mode for development without hardware
- Kiosk mode script for Raspberry Pi deployment
- Systemd service for auto-start on boot
- Camera module for launch angle detection (experimental)
- Camera-based ball tracking for launch angle
- Club type selection (Driver through PW)

### Changed
- Migrated from CDM324/HB100 radar to OPS243-A
- Improved carry distance estimation model

## [0.1.0] - 2024-10-01

### Added
- Initial OPS243-A radar driver
- Basic launch monitor with shot detection
- CLI interface for monitoring shots
- Python API for integration
- Carry distance estimation based on ball speed

[Unreleased]: https://github.com/open-flight/openflight/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/open-flight/openflight/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/open-flight/openflight/releases/tag/v0.1.0
