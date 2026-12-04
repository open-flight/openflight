# OPS243 Internal Hardware Trigger

OpenFlight’s `hardware` trigger mode lets the OPS243-A decide when a rolling-buffer capture starts. It is opt-in; the kiosk default remains the existing SEN-14262 sound trigger.

## OPS243 firmware prerequisite

Hardware-trigger mode requires **OPS243-A firmware v1.3.2 or newer in the 1.3
release train**. Firmware v1.3.1 has a vendor data-sequence bug and is rejected.
The driver queries `?V` before sending the internal trigger setup commands and
fails fast if the reported version is from an older or different release train,
malformed, or unavailable. Update the physical OPS243 using the manufacturer’s
firmware procedure before running `--trigger hardware`; this application does
not flash the radar.

## OPS-only scope

This is an **OPS-only** capture mode: the OPS trigger has no low-latency GPIO
edge to share, and the first UART dump byte arrives too late for the short
IWR6843 history. OpenFlight rejects `--trigger hardware` when `--iwr6843` or
`--camera-capture` is enabled. Use `--trigger sound` for OPS/IWR/camera capture.

## Methodology

The host configures the radar once and then waits for the radar’s completed rolling-buffer dump. The host does not poll speed reports or send `S!` for each shot:

1. Put the radar in idle mode with `PI`.
2. Set a temporary outbound `ST-90` guard before entering rolling-buffer mode.
   `GC` can restore the detector units to m/s before `US` is sent; 90 is below
   the 30 ksps ceiling of 93.2 m/s and is still above ordinary startup motion
   if the board retained mph units.
3. Enter rolling-buffer mode with `GC`, then resend the guard because `GC`
   resets detector settings.
4. Restore the detector settings that `GC` resets: 30 ksps and MPH units first,
   then raise the temporary guard to `ST-200` while the remaining settings are
   written: 128 samples, `X=2`, outbound filtering, JSON plus magnitude output,
   and the configured `S#n` split.
5. Restore the magnitude gate `SMn`, then restore the requested `ST-n` last and allow the 4,096-sample history to fill.
6. Wait for the board-triggered dump, parse the I/Q payload, and reject it if it has no outbound ball-speed reading at or above 35 mph.
7. Re-arm with `PA`. After a dump the board drops to idle power mode with every
   detector setting intact, so `PA` alone resumes sampling. Re-arming with `GC`
   would reset those settings, and motion during the rebuild can fire an
   unguarded trigger whose dump is lost, leaving the board idle with nothing to
   re-arm it. Serial input is never cleared once the board is live: a dump can
   start immediately, and output before its capture marker is skipped. A serial
   write timeout keeps the capture and reports a retryable re-arm failure
   instead of discarding the shot.
8. If the tail of a dump arrives without its start (its head was discarded by
   an unrelated command), treat the board as idle and re-arm it with `PA`. One
   lost-dump detector serves both trigger paths: a `Q` array before any capture
   marker, or at least 1,024 unmarked bytes, ends the wait once the line is
   quiet for 0.5 s. The session log records these as `dump_discarded` trigger
   rejections.

The implementation is intentionally limited to the OPS243 trigger path; the
experimental analysis and UI work remain outside this focused change.

## Defaults and command

| Setting | Hardware-mode default |
|---|---:|
| Trigger threshold | 25 mph |
| Trigger magnitude | 25 (`SM25`) |
| Pre-trigger split | 6 segments (`S#6`) |
| Sample rate | 30 ksps (required) |
| Minimum accepted outbound ball speed | 35 mph |

These defaults are the settings that proved reliable in field testing, so
`--trigger hardware` alone is a good starting point; tweak from there. On a
UART port, `--ops-baud` already defaults to 230400.

Run the mode directly with:

```bash
openflight-server \
  --trigger hardware \
  --trigger-threshold 25 \
  --trigger-magnitude 25 \
  --pre-trigger-segments 6 \
  --sample-rate 30
```

Hardware mode requires 30 ksps, accepts `S#0` through `S#32`, and accepts
`SM1` through `SM2000`. The outbound speed threshold is sent to the OPS as a
negative `ST` value because outbound motion has negative radar velocity.

The kiosk script forwards the same settings:

```bash
scripts/start-kiosk.sh --trigger hardware
```

Use `--trigger-threshold`, `--trigger-magnitude`, and `--pre-trigger-segments` to override the hardware path. `S#6` applies only to this new mode. The established sound path continues to use `--sound-pre-trigger` and keeps its existing default and behavior:

```bash
scripts/start-kiosk.sh --trigger sound --sound-pre-trigger 16
```

The internal trigger does not depend on the SEN-14262 sound edge. Existing sound-trigger wiring can remain installed, but selecting `hardware` is the software choice that activates the OPS243 internal trigger.

## Diagnostics and provenance

Captures without an outbound reading of at least 35 mph are retained in trigger
diagnostics but rejected as shots. Session provenance records the trigger mode,
OPS model and firmware, threshold, magnitude, `S#` split, sample rate, and the
auxiliary fanout status. Nothing is written to OPS flash.

## Raspberry Pi retest checklist

Before treating a change to this mode as ready for merge, run the hardware path
on the target Pi and record the observations in the PR body:

```bash
scripts/start-kiosk.sh --trigger hardware
```

- Representative ball strikes: how many triggered, parsed, and re-armed.
- Practice swings without a ball, and ambient motion with no swing, for false
  triggers.
- Rapid repeated motion past the radar for 15–20 seconds. The board must keep
  re-arming; a blue LED that stays lit means it is idle and was never re-armed.

Also run the unchanged sound path with the same representative shots:

```bash
scripts/start-kiosk.sh --trigger sound
```
