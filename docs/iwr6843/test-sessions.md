---
icon: lucide/share-2
---

# Share Your Test Data

Shared sessions are how the launch angles and the club path get better: each
one is replayed offline and compared with the others. A session is only useful
when it can be replayed and compared, so check these first.

## Before The Session

- Run with `--debug`. Without it no `.l3dump` is saved, so nothing from the
  session can be replayed or shared.
- Measure the setup and pass it: the tee distance from the enclosure front
  (`--iwr6843-tee-m`), the net distance, the radar height and the tilt (see
  [Measure The Geometry](mounting.md#measure-the-geometry)). The
  [setup manifest](#the-setup-manifest) lists anything left at its default
  under `not_measured`.
- Keep one tee distance and one setup for the whole session.

## During The Session

- Keep a notes file, one line per shot, in order: the club, and what happened
  (good shot, mishit, a trigger with no swing). Without it the dumps cannot be
  labelled.
- Wait for each shot to show on the screen before the next one, so every
  capture is read from the radar and saved.

## The Setup Manifest

A `.l3dump` holds raw I/Q, not the setup it was recorded on, and the dump
folder is shared by every session. Each session that saves dumps also writes
`manifest_<session id>.json` into the dump folder, so the setup travels with
the captures. It holds:

- the tee and net tapes, the array depth, the radar and ball heights, and the
  tilt with where it came from;
- the OPS243 firmware, the kiosk's command line and the OpenFlight commit;
- copies of the calibration JSON and the cfg, as they were for this session;
- `not_measured`: the values that were defaults, not measured on this setup.
  The kiosk also warns about them at startup.

`not_measured` covers the array depth (neither `--iwr6843-array-depth-m` nor
the calibration's `array_depth_m` was set) and the tilt (neither
`--iwr6843-tilt-deg` nor a saved phone calibration). It cannot tell a measured
tee, net or height from one left at its default, so check those yourself.

Share the manifest with the dumps: two sessions are only comparable when their
manifests match.

## What To Share

One zip per session, named with the date and the tee distance
(`2026-12-05_tee-1.8m.zip`):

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
