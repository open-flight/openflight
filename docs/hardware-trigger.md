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
   an unrelated command), treat the board as idle and re-arm it with `PA`. The
   session log records these as `orphaned_dump` trigger rejections.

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

The kiosk script forwards the same settings:

```bash
scripts/start-kiosk.sh --trigger hardware
```

Use `--trigger-threshold`, `--trigger-magnitude`, and `--pre-trigger-segments` to override the hardware path. `S#6` applies only to this new mode. The established sound path continues to use `--sound-pre-trigger` and keeps its existing default and behavior:

```bash
scripts/start-kiosk.sh --trigger sound --sound-pre-trigger 16
```

The internal trigger does not depend on the SEN-14262 sound edge. Existing sound-trigger wiring can remain installed, but selecting `hardware` is the software choice that activates the OPS243 internal trigger.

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

## Freezing the IWR6843 from this trigger (experimental)

```bash
scripts/start-kiosk.sh --trigger hardware --iwr6843 --iwr6843-ops-freeze --debug
```

With `--iwr6843-ops-freeze` the IWR6843 runs without its own trigger and the
Pi freezes it when the OPS243's data starts arriving
([#494](https://github.com/open-flight/openflight/issues/494)). Up to
firmware 1.3.2 the OPS243 sends nothing at the moment it triggers, so that
is the earliest the Pi can know. Firmware 1.3.3 sends a message when it
triggers (`{"trigger_velocity_detected"`,
[OmniPreSense's 1.3.3 note](https://github.com/omnipresense/OPS243-A_Firmware));
the mode does not act on it yet. Not run on a board.

- `--pre-trigger-segments` defaults to `25` on the wide 2 ms IWR profile and
  `20` on the 3 ms one, not `6`: the OPS243 sends its data 30 or 51 ms after
  its trigger, while impact is still in the IWR6843's ring. The OPS243 keeps
  less of the ball for it.
- The launch angle comes from the host pipeline, read back from the ring
  after every shot. `--debug` also saves the ring.
- At start the kiosk logs what the two buffers can hold between them, as a
  warning when the split is too low for the ring.
- Each shot logs `OPS trigger -> IWR freeze: <n> ms` and where impact sat in
  the IWR6843's ring, or `not found`.
- In any `--trigger hardware` run, whatever the OPS243 sends before its
  data is logged with how long before:
  `[OPS] Output before the capture, <n> ms before its first bytes`. On
  firmware 1.3.3 that is its trigger message, which the driver never
  takes for the data.

It does not run with `--iwr6843-self-trigger` or an adaptive16 or compact16
profile. [How the IWR6843 works](how-it-works/iwr6843.md#the-same-through-the-pi-without-the-wire)
has the reasoning.
