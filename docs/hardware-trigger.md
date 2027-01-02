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

## With the IWR6843 self-trigger

`--trigger hardware --iwr6843 --iwr6843-self-trigger` arms both radars' own
triggers ([#520](https://github.com/open-flight/openflight/issues/520)). The
Pi sends no `S!`. It pairs the OPS243 capture with the IWR6843 capture
nearest in time, within 0.75 s, and logs `OPS trigger -> IWR fire: <n> ms`
for each paired shot. A shot only the OPS243 catches is shown with ball and
club speed and without launch angle. Not run on a board yet.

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
Pi freezes it on the OPS243's
([#494](https://github.com/open-flight/openflight/issues/494)). The first studio
session (2027-01-02) fired on every shot but got few launch angles, because the
IWR6843 stopped recording too soon. The capture plan below is the fix, and it
has not been tried with shots yet. The flag takes what the Pi freezes on:

| | `message` (when no value is given) | `data` |
|---|---|---|
| OPS243 firmware | 1.3.3 or newer; older is refused at start | 1.3.2 or newer |
| The Pi freezes the IWR6843 | 8 ms (adjustable, see below) after the message the OPS243 sends when it triggers ([OmniPreSense's 1.3.3 note](https://github.com/omnipresense/OPS243-A_Firmware)) | when the OPS243's data starts arriving |
| `--pre-trigger-segments` default | `6`, as without the flag | `25` on the wide 2 ms profile, `20` on the 3 ms one, so the data comes 30 or 51 ms after the trigger |
| IWR6843 capture plan | turned to keep the frames after the freeze | turned to keep the frames before the freeze |
| OPS243 data after its trigger | 111 ms | 30 or 51 ms |

- The launch angle comes from the host pipeline, read back from the ring
  after every shot. `--debug` also saves what was read.
- The IWR6843 sees nothing while it is read back, about 1.5 s. Every fast
  swing fires the OPS243, a practice swing too, so `--debug` keeps that short
  readback here. It holds the cells the launch angle is measured from. Add
  `--iwr6843-full-capture` to save every sample instead: that takes 7 s, so
  wait for the ready tone between swings.
- In that session `--trigger-speed 50 --trigger-magnitude 50` worked, and a
  magnitude limit of 15 fired on noise every 3 s. One run at the default limits
  never triggered. Its set-up took longer than the others, so the OPS243
  probably triggered during set-up and then sat idle, as described above. That
  is not tested. If nothing triggers, restart the kiosk with the bay still.
- A shot that comes during a readback shows without a launch angle, and the
  kiosk says that the radar was still reading out the capture before it.
- At start the kiosk logs what the two buffers can hold between them
  (`[IWR6843] OPS freeze: ...`).
- Each shot logs `OPS trigger -> IWR freeze: <n> ms` and where impact sat in
  the IWR6843's ring, or `not found`.
- When the OPS243's data comes without a message ahead of it, `message`
  freezes nothing and logs a warning. The shot shows without a launch angle.
- In any `--trigger hardware` run, whatever the OPS243 sends before its
  data is logged with how long before:
  `[OPS] Output before the capture, <n> ms before its first bytes`.

### Fitting it to your swing

For `message` only. The IWR6843 records about 48 ms, and it has to hold both
impact and about the first 35 ms of ball flight. Two settings move it:

| | Setting | What it does |
|---|---|---|
| 1 | `--trigger-speed` (mph) | How fast something must move to trigger the OPS243. Set it well below your club speed, so the OPS243 triggers on the downswing |
| 2 | `--iwr6843-ops-freeze-wait-ms` (0-20, default 8) | How long the Pi waits before it freezes the IWR6843. Longer records more ball flight and less of the impact |

Set the trigger speed first. On 2 January 2027, at 50 mph:

| Club speed | Hits | The OPS243 triggered before impact |
|---|---|---|
| 52 mph or less | 4 | 4-9 ms: too late, impact came before the recording |
| 54 mph or more | 25 | 24-40 ms, but once 15 ms |

So for slow swings and short clubs, try a lower trigger speed. Below 50 mph
has not been tried with shots: watch for triggers without a swing.

Then hit a few shots and open **Debug > Tuning > IWR6843 freeze wait**. It says
when impact came on the last shot and how much ball flight that leaves:

- **Less than 35 ms of ball flight:** drag the slider to a longer wait.
- **Impact before the recording starts:** a shorter wait, or the lower trigger
  speed if the panel says so.

The slider counts from the next shot. Put the value you end up with in the start
command, because a restart goes back to it. The session log notes every change.
The times on the panel are worked out, good to a few ms.

It does not run with `--iwr6843-self-trigger` or an adaptive16 or compact16
profile. [How the IWR6843 works](how-it-works/iwr6843.md#the-same-through-the-pi-without-the-wire)
has the reasoning.
