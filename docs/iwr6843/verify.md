---
icon: lucide/play
---

# Start and Verify

Bring the system up with the geometry you measured, then confirm the first
capture looks right before hitting a full session.

## Start OpenFlight

For the first run, use `--debug`. This retains each TI dump for inspection and
offline replay. This example uses the Option A GPIO UART path. Replace the
example geometry with your measurements:

```bash
scripts/start-kiosk.sh --debug \
  --radar-port /dev/ttyAMA0 \
  --iwr6843 \
  --iwr6843-port /dev/ttyUSB0 \
  --iwr6843-config config/iwr6843_l3dump_wide_24f2ms_53bin_iq16_window_hann.cfg \
  --iwr6843-tee-m 1.575 \
  --iwr6843-net-m 4.6 \
  --iwr6843-tilt-deg 10.4 \
  --iwr6843-radar-height-m 0.1524 \
  --iwr6843-ball-height-m 0.040 \
  --session-location home
```

For Option B, replace `/dev/ttyAMA0` after `--radar-port` with the OPS USB serial
device, preferably its stable `/dev/serial/by-id/...` path.

### Without A Sound Detector

Add `--iwr6843-self-trigger`. The firmware fires on the club reaching the
tee, so the tee tape matters more here: the trigger's bin comes from it.

```bash
scripts/start-kiosk.sh --debug \
  --radar-port /dev/ttyAMA0 \
  --iwr6843 \
  --iwr6843-port /dev/ttyUSB0 \
  --iwr6843-config config/iwr6843_l3dump_wide_24f2ms_53bin_iq16_window_hann.cfg \
  --iwr6843-self-trigger \
  --iwr6843-tee-m 1.90 \
  --iwr6843-net-m 4.6 \
  --iwr6843-tilt-deg 10.4 \
  --iwr6843-radar-height-m 0.050 \
  --iwr6843-ball-height-m 0.061 \
  --session-location home
```

The startup log then arms on the firmware instead of BCM17:

```text
[IWR6843] Configured on BCM17 using /dev/ttyUSB0 (..., self-trigger '...')
[IWR6843] Armed on firmware self-trigger
```

`--iwr6843-self-trigger-offset-m` (default 0, the tape bin) and
`--iwr6843-self-trigger-snr` tune it; see the
[CLI reference](../reference/cli.md). Disconnect a fitted sound detector's
GATE from OPS `HOST_INT` first.

The example uses the default wide 2 ms Hann profile. If your firmware refuses
`captureCfg window`, use the wide 3 ms fallback:

```text
--iwr6843-config config/iwr6843_l3dump_wide_24f3ms_53bin_iq16.cfg
```

To test the dense profile with the 54 ms ball phase, change only the config
argument to:

```text
--iwr6843-config config/iwr6843_l3dump_dense_45f2ms_53bin_iq8.cfg
```

The experimental wide-late profile is a shorter dense movie (14 pre / 10
impact / 12 ball frames):

```text
--iwr6843-config config/iwr6843_l3dump_dense_36f2ms_53bin_iq8_wide_late.cfg
```

Its cfg keeps the wide profile's late-flight window, but the kiosk places
every profile's windows on the tee itself, so under the kiosk it does not.

Passing `--iwr6843-config` explicitly keeps the selected profile visible in the
launch command and session log.

The OPS port can also be supplied as `--ops-port /dev/ttyAMA0`. `--port` means
the web-server port, so do not use it for the OPS serial device.

The TI port can be omitted after the custom firmware is running; OpenFlight
probes available USB serial ports for the expected CLI. Supplying
`--iwr6843-port` is clearer during initial setup and avoids ambiguity when
multiple USB serial devices are connected.

### Keep `--debug` On While Testing { #keep-debug-on-while-testing }

Keep `--debug` on while you test or share sessions. Each shot then saves one
`.l3dump`, about 0.5-0.8 MB depending on the profile, under
`~/openflight_sessions/iwr6843/` (or `--iwr6843-output-dir`), and the session
JSONL points to it. Without `--debug` (or raw cloud uploads) the ring is not read
back at all: the shot carries only the firmware's result packet, and the
session cannot be replayed.

The cost is time. The IWR6843 needs about 7-9 seconds to offload each dump
before it rearms, so **wait 7-9 seconds between shots** with `--debug` on. A
shot hit sooner is missed.
Drop it only for play once you are no longer testing.

Nothing deletes old dumps. Copy what you want to keep off the Pi, then remove
dumps older than, for example, 30 days:

```bash
du -sh ~/openflight_sessions/iwr6843
find ~/openflight_sessions/iwr6843 -name '*.l3dump' -mtime +30 -print -delete
```

## Verify The First Capture

Healthy startup includes messages similar to:

```text
[IWR6843] Configured on BCM17 using /dev/ttyUSB0 (..., waiting for OPS)
[IWR6843] Armed on BCM17
[SERVER] IWR6843 initialized (... firmware boundary freeze)
```

Use one clap to verify the shared trigger and, with `--debug`, the dump
transfer. A clap is not a golf ball, so no usable result is expected. The
important result is a complete capture:

```text
[IWR6843] Trigger #1: reading track samples
[IWR6843] Capture #1 complete: 733... bytes in ...s
```

Without `--debug` the line is `Trigger #1: onboard result only, no readback`.

Firmware health should show an active sensor, increasing frame/wrap counters,
and no RF faults:

```text
active=1 ... rf_faults=0
```

Then hit a ball. With `--iwr6843-self-trigger` and the ball locked by
`--iwr6843-ball-detector follow`, a usable result shows on the shot with its
angle source `radar` (the board's result; the log's `IWR6843 onboard` line
names the verdict). The angle stays estimated when the board's fit gave none,
when no ball was locked (the trigger row says `vertical_launch fallback`), and
on a sound-trigger build, where the board builds no shot result at all.

In debug mode, verify that the session contains an `iwr6843_capture` entry, a
`temperature_report` object, and a `capture_path` pointing to the saved
`.l3dump` file.

## Firmware Feature Check

After flashing a firmware image, or after any firmware change, run the CLI
test suite. Stop the kiosk first; the suite owns the TI UART.

```bash
uv run python scripts/hardware-test/test_iwr_firmware.py
```

It exercises every OpenFlight command the firmware registers on its CLI (the
three HWA smoke-test commands, `hwastats`, `hwatest` and `hwareal`, are not
covered) and prints one
`PASS`, `FAIL`, or `SKIP` line per check, grouped into sections:

| Section | What it proves | Hands-off? |
|---|---|---|
| `lifecycle` | `sensorStart`/`sensorStop`/`stats` behave; config commands are refused while active; a restart resets counters | yes |
| `profiles` | `captureCfg`, `phaseCaptureCfg`, `captureFormat`, `iq8Scale` validate their arguments; every shipped `config/iwr6843_*.cfg` loads with the declared format and stride | yes |
| `readback` | `l3dump`, `l3sparse` (limit, oversized, late request), `trackCfg`, `l3track`, and `l3release` stream and rearm | yes |
| `trigger` | a fresh session is untriggered, `triggerCfg` arms and disarms, the detector goes live only once the pre-trigger ring is full, `debugCfg` streams parsable change-only lines, the floor measurement works, and reconfiguring clears a previous arm | yes |
| `trigger-swing` | with `--swing`: a ball on the tee reaches `watching`, a swing fires `Triggered` (the notice must survive a `stats` reply), the frozen ring reads back in under 1.0 s, the host club-track replay fires too, the ring rearms, and a latched session is cleared by reconfigure | no, prompts you |
| `solve` | always `SKIP`: the on-chip DSS solve is in the image but the MSS exposes no CLI entry point for it yet | yes |

The `l3track without trackCfg` check can only prove the refusal on the first run
after a power cycle; on later runs it reports `SKIP` (the firmware never clears
`gTrackConfigured`, so `l3track` streams instead of refusing).

Run only one section, or add the prompted checks:

```bash
uv run python scripts/hardware-test/test_iwr_firmware.py --only trigger
uv run python scripts/hardware-test/test_iwr_firmware.py --ball --tee-m 1.575
uv run python scripts/hardware-test/test_iwr_firmware.py --swing --tee-m 1.575 --shots 2
```

`--ball` runs `ball-detect`: it asks for an empty tee, starts the firmware's
ball detector and scans the static (non-MTI) power of the global bins around
the expected tee bin with `ball scan`, asks for the ball, scans again, reports
where the return grew most and how the range sits in the supported setup
envelope, then checks that the firmware's own detector locked on the same bin:

```text
PASS  ball-detect/stationary return: expected=1.575m expected_bin=34 detected_bin=35
      detected_range=1.64m baseline=328441 occupied=2841977 ratio=8.65x
      (searched bins 28-40) setup=close: Usable; move OpenFlight about 28 cm back for best results
PASS  ball-detect/firmware detector locks on the placed ball: firmware bin=35
      ratio=7.65x, scan bin=35 (offset +0), range=1.64m
```

The `setup=` advice is judged on the tape distance (the radar's range less
0.123 m: array depth, range bias and the typical correction): under 1.50 m is
`too-close`, to 1.70 m `close`, 1.70-2.00 m `ideal`, to 2.30 m `far`, beyond
that `too-far`. The advice points at 1.80 m.

Bins are global range-FFT bins (46.9 mm; bin 34 is 1.59 m). The self-trigger
works from the MTI residual, which removes a stationary ball, so this is the
check that proves the radar sees a ball at the tee at all, and where.
`--swing` runs it first and arms the swing checks on the detected bin. Repeat
it a few times: a detected bin that wanders by one is the hand-measured tee
range; one that is always off by the same amount is the range conversion. The
check exists because of ten captures with the club at 2.2-2.4 m and a tee
configured at 1.575 m.

To make the firmware aim the trigger at the detected ball rather than the
configured tee, arm the detector with follow on before `triggerCfg`:

```text
ball cfg 1 1
```

With no ball locked it falls back to the configured tee and counts the
frames in `stats` (`trig dest=... source=fallback locked=- lead=0 fallback=N`).
Firmware 1.0.6 takes a lead as the sixth value: `ball cfg 1 1 - - - 2` aims
2 bins short of the locked ball (the kiosk: `--iwr6843-follow-lead-bins 2`).

## Check the tape against the radar { #check-the-tape-against-the-radar }

The tape says where the ball is from the enclosure front. The radar sees it
further out: the array depth, the board's range bias (`range_bias_const_m`
in the calibration, 0.066 m on the reference) and a leftover for each rig.
On two rigs the resting ball sat about 0.10 m (2 bins) past tape + array
depth.

1. Run a session with `--debug` and a few shots with the ball placed and
   left still before each swing.
2. Measure where the radar saw the ball in each dump:

    ```bash
    uv run python scripts/analysis/tee_range_offset.py ~/openflight_sessions/iwr6843
    ```

    It reads the tape, the array depth and the calibration from the session
    log. `--no-angle-gate` drops the direction check on a board whose
    azimuth calibration is in doubt.

3. Read the conclusion line: the offset past tape + array depth. Subtract
   the calibration's `range_bias_const_m`; the rest is the range correction.
4. Put it in the board's calibration JSON as `range_correction_m`, or pass
   `--iwr6843-range-correction-m`.

| Result | Meaning |
| --- | --- |
| No `range_correction_m` | The trigger aims at tape + depth + bias + the typical 0.03 m; the log says so once at startup |
| `range_correction_m` set | The trigger aims at tape + depth + bias + correction, no offset |
| Banner: "Ball +3 bins off the tee tape: check the tape and range correction" | The ball detector locked more than a bin from that bin: check the tape, the depth and the correction |

Every shot's `iwr6843_capture` entry in the session log carries
`trigger_aim`: the trigger and tape bins, the locked bin, the leads, the
offset and the correction.

A swing that does not fire within `--swing-wait-s` (default 10 s) is not
silent: the check prints the detector's raw-input trace and frame log, then a
diagnosis that follows the same decision table you would apply by hand. The
sample below is from before the range gate was removed: today the detector
line reads `club track: acquired ... associated ... coasted ... dropped ...
points` and `range impact: fired= why=`, and the bins are global (34 or 35,
not 14 or 15):

```text
  diagnosis:
    Ball:
      expected bin: 14
      observed bin: 15 (stationary ratio 8.7x)
    Detector:
      statistic:  peak
      floor:      325611
      snr:        6
      threshold:  1953666
      candidates: 0  acquired: 0  jumped: 0  lost: 0  young: 0  slow: 0  short: 0  lowcoh: 0  slowdop: 0  fired: 0
    Swing observation:
      traced frames:       4
      strongest bin:       14
      max energy:          1124211  (3.44x floor)
      max peak:            12531121  (38.30x floor)
    Likely failure:
      swing visible but the configured energy statistic peaked at 3.44x floor, under snr 6; peak reached 38.30x and would have crossed
```

`--list` prints every check without opening a port. `--json path` writes the
results for a report. The suite exits 1 on any `FAIL`; `SKIP` lines (older
firmware, `--swing` not given, the solve placeholder) never fail the run.

The check logic is unit-tested without hardware in
`tests/test_iwr6843_firmware_checks.py` against a scripted serial port, and a
test pins the suite's command list to the CLI table in
`firmware/iwr6843/l3_dump.c`, so a new firmware command without a check fails
CI.

## Shot Evidence After A Fire

After `--swing` fires, the suite reads back what the onboard pipeline made of
the swing and prints it under `shot evidence (after the fire)`:

```text
clubtrack active=0 why=idle count=6 ... speed=22.34 fit=6 residual=0.11 ...
delivery points=5 az=5 el=5 speed=22.40 radial=22.20 path=2.70 attack=0.00 residualmm=0.80 conf=0.58 valid=spa
 angle az=-0.20 el=0.00 coh=1.00 peak=8.1 psi=3.50 conf=0.80 valid=ae estimates=5
impactfit verdict=... t=23216 spreadus=122 dtrigus=17 ...
shot state=result since=14 impact=23216 source=range origin=1.36,0.00,0.00 club=6 post=9 transitions=6
balltrack armed=1 confirmed=1 done=1 why=lost count=7 origin=29.00 bin=60.03 impact=20000 acq=1 slow=0 fast=0 lost=4 rec=0 post=9
launch points=5 speed=61.00 radial=60.40 doppler=7 hla=2.00 vla=12.10 residualmm=5.60 conf=0.71 angles=6 rms=3.10 why=ok valid=shv
ballangles held=7 settled=7 realiased=1 added=1 missing=0 doppler=60.52
result v2 shot=1 verdict=valid valid=0x1ff quality=0x3ff impact=23216 source=range club=6 ball=7 smash=1.50 ready=1
```

The sample is abbreviated (`...`), with the fields firmware 1.1.0 prints. The
`range impact` and `leave` lines of `triggerLog track` are not in the block:
the suite keeps the `impactfit` line instead.

Read it as a chain of evidence. `delivery valid=spa` means speed, path and
attack were all measured (angles came through); `valid=s` alone means the
club was seen in range only. `source=range` is the range-only impact, the
club track's line crossing the ball's range, which fires the self-trigger.
`gate`, `geometry` and `both` (and the `geometric_impact` quality bit) come
only from firmware before 2026-09-30, when those detectors were removed. `shot state=result` with
`launch valid=shv` is a complete post-impact measurement; `balltrack
confirmed=0` means nothing left the origin fast enough to be a ball (a
practice swing, or the ball was not where the destination bin said).
`result verdict=` is the firmware's own VALID / PARTIAL / INVALID call, and
`triggerLog result` also prints the packet `shot_result.py` parses.

The server asks for that packet itself after every capture. Only a
self-triggered capture has one: on a sound edge the board's shot machine has
not run. The shot's club path and attack angle are the packet's usable
values, and so are its launch angles when the ball was locked
(`--iwr6843-ball-detector follow`); measured from the configured tee they are
flagged `fallback` and left off the shot. The shot record carries the whole
packet as `iwr6843_onboard`, and the kiosk shows a "TI onboard" strip under
the Live tiles with MEASURED / ESTIMATED on each metric. For every shot with a
packet the log prints a block starting
`IWR6843 onboard shot <n> v2: <verdict>, impact <source>, club N pts / ball N pts`
with one row per metric. Only `--debug` (or raw cloud uploads) reads the ring
back; the rows then also show the host LCMF-v1's numbers, which are never
published.
While the ball detector is on (`--iwr6843-ball-detector on` or `follow`;
the kiosk's default is `off`), the kiosk's setup banner
shows the same `setup=` advice as the `ball status` line above, refreshed
every second.

`triggerLog perf` prints what each stage costs per frame in microseconds;
collect it on a soak before deciding what else moves to the HWA or DSP (bin
scoring already runs on the DSP).
`scripts/hardware-test/iwr6843_frame_budget.py` collects it for the ball
detector off, on and following.

## Cadence Acceptance Soak

This is the acceptance gate for any change to the capture-path DMA/CPU memory
layout (for example, moving a scratch buffer between L3 and `DATA_RAM`). It
runs the sensor for tens of thousands of frames and fails on any sign that
the firmware could not keep up with the inter-frame budget:

```bash
uv run python scripts/hardware-test/iwr6843_cadence_soak.py \
    --config config/iwr6843_l3dump_wide_24f2ms_53bin_iq16_window_hann.cfg --frames 50000
uv run python scripts/hardware-test/iwr6843_cadence_soak.py \
    --config config/iwr6843_l3dump_dense_51f2ms_53bin_iq8.cfg --frames 50000
```

Run it against **both** profile families — the wide IQ16 default and the
dense IQ8 profile — since they run the same firmware image with different
capture formats (the frame period is read automatically from each `.cfg`'s
`frameCfg` line). The 0.0089% baseline below was recorded at 3 ms; soak the
wide 3 ms fallback too if you use it.

The script reads the firmware's `stats` CLI response
(`firmware/iwr6843/l3_dump.c`, `l3_cli_stats`) and checks:

- `hwa_frames` reached at least 90% of the requested `--frames` (a low count
  means the sensor stalled or `sensorStop` cut the run short, not that the
  cadence held).
- `hwa_missed` / `hwa_frames` (the HWA frame-start miss rate) does not exceed
  twice the recorded baseline of 0.0089% for the shipped profile. Doubling
  the baseline is a materiality band: DMA/CPU contention from a bad
  relocation shows up as a large jump, not a rate that hovers just above the
  baseline.
- `iq8_overrun` (IQ8 pack overruns) is zero.
- `iq8_edma_err` (IQ8 EDMA errors) is zero.

**Pass criteria:** the script prints `PASS` and exits 0 for both profiles.
**A failure means the relocation broke the inter-frame budget on real
silicon — revert to the L3 fallback rather than tuning around it.**

The stats parser (`parse_stats` in the script) is unit-tested without
hardware in `tests/test_iwr6843_monitor.py`
(`test_cadence_soak_parses_firmware_stats` and related tests), against the
exact field names the firmware emits.

### Readback measurement (manual, alongside the soak)

While soaking the dense/iq8 profile, take at least 20 shots and record:

- `l3track` readback latency — must stay under 1.0 s per shot.
- Frequency of `l3sparse` truncation warnings (logged by `monitor.py`) — must be no
  more frequent than on the 45-frame profile.

Record both numbers alongside the soak's PASS/FAIL output when reporting
results for a DATA_RAM relocation change.
