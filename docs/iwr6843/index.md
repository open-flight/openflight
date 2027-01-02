# IWR6843 Operator Guide

This guide covers the supported OpenFlight setup for the TI IWR6843LEVM. It
starts with an OpenFlight-ready Raspberry Pi and an unconfigured radar, then
walks through wiring, firmware flashing, mounting, measurement, startup,
verification, calibration, and offline replay.

The production system uses two radars:

| Device | Responsibility |
|---|---|
| OPS243 | Ball speed and club speed from its frozen rolling buffer |
| IWR6843 | Short-window radar capture, vertical launch angle, and experimental horizontal direction |

Two ways to trigger a shot:

- **Sound detector (deprecated; see
  [why](../build/sound-trigger.md#why-it-is-deprecated)).** The detector sends
  the same impact edge to both
  systems. The OPS243 freezes its rolling buffer directly. The Raspberry Pi
  receives that edge on BCM17 and reads the firmware's result. The frame ring
  is read back only with `--debug`. The board's own shot result (launch
  angles, club path) needs the self-trigger armed.
- **Self-trigger, no sound detector** (`--iwr6843-self-trigger`,
  experimental). The IWR6843 firmware sees the club reach the ball and freezes
  its own ring; the Pi then sends `S!` to the OPS243 over the OPS serial link,
  which freezes the OPS buffer. See
  [Help needed](../development/help-needed.md#test-the-iwr6843-self-trigger).
  With `--trigger hardware` the OPS243 fires on its own speed trigger as
  well and no `S!` is sent; see
  [trigger paths](../how-it-works/iwr6843.md#trigger-paths).

!!! note "Radio rules differ by country"
    The IWR6843 is a 60 GHz radio transmitter, and each country sets its own
    limits for that band. Check [Radio rules by country](radio-rules.md)
    before you power the board: it lists the countries checked so far and the
    country setting planned for firmware 1.2.0. Nothing has been measured.

For firmware development, architecture, and build instructions, see
[firmware developer guide](../development/firmware.md).
For a plain-language explanation and the July 2026 TrackMan baseline, see the
[IWR6843 launch-angle field report](../how-it-works/launch-angle.md). For
diagrams of the signal chain and how the self-trigger decides to fire, see
[How the IWR6843 works](../how-it-works/iwr6843.md).

## Current Configuration

Flash one configurable firmware image, then select a runtime profile:

| Component | Current file or value |
|---|---|
| Firmware | `firmware/releases/openflight_iwr6843_v1.1.0.bin` (version 1.1.0, `firmware/VERSION`) |
| Default config | `config/iwr6843_l3dump_wide_24f2ms_53bin_iq16_window_hann.cfg` (wide IQ16, 2 ms frames, Hann range window; the self-trigger was proven on it at the rig, 2026-10-01) |
| Wide 3 ms config (fallback) | `config/iwr6843_l3dump_wide_24f3ms_53bin_iq16.cfg` |
| Dense/advanced config | `config/iwr6843_l3dump_dense_45f2ms_53bin_iq8.cfg` |
| Dense/wide-late experimental config | `config/iwr6843_l3dump_dense_36f2ms_53bin_iq8_wide_late.cfg` |
| Reference array calibration | `config/iwr6843_calibration_reference.json` |
| Firmware size | 534,212 bytes |
| Firmware SHA-256 | `64cd48bcc1cfa109436c07b8202c3eacad614d5f328ce8b2531f56d02625dbaa` |
| Transmitters / receivers | 3 TX / 4 RX |
| Loops | 12 per frame |
| Movie duration | 48 ms wide 2 ms (default); 72 ms wide 3 ms; 90 ms dense |

### Choose A Profile

| Profile | Wide 2 ms Hann (default) | Wide 3 ms (fallback) | Adaptive 2 ms Hann (experimental, needs the compact-format firmware) | Dense/advanced | Dense/wide-late experimental | Dense/51-frame experimental | Dense/54-frame narrowed-pre experimental |
|---|---:|---:|---:|---:|---:|---:|---:|
| Frames and spacing | 24 at 2 ms | 24 at 3 ms | 64 at 2 ms: 24 pre, 7 impact, 33 ball | 45 at 2 ms | 36 at 2 ms | 51 at 2 ms | 54 at 2 ms |
| Saved window | 53 bins, Hann range window | 53 bins | 53 bins processed; 16 (pre) / 24 (impact) / 16 (ball) bins stored where the trackers say | 53 bins | 53 bins | 53 bins | 32 bins (pre) / 53 bins (impact, ball) |
| Storage | IQ16 | IQ16 | Retained IQ16 | Fixed-scale IQ8 | Fixed-scale IQ8 | Fixed-scale IQ8 | Fixed-scale IQ8 |
| Complete dump | about 733,000 bytes | about 733,000 bytes | 622,080 bytes of retained bins in L3 | about 688,000 bytes | about 551,000 bytes | about 780,000 bytes | about 777,000 bytes |
| Choose it for | Start here: the self-trigger was proven on it | Boards whose firmware lacks `captureCfg window`, or a longer 72 ms movie | Full-precision onboard processing with a 128 ms movie (66 ms of ball); the onboard result is the product, the dump is diagnostic | 54 ms ball phase at 2 ms | Testing slower-shot late-flight coverage | 66 ms ball phase at 2 ms | 72 ms ball phase at 2 ms, if trigger reliability is separately validated |

The **adaptive 2 ms Hann** profile
(`config/iwr6843_l3dump_adaptive_64f2ms_53bin_a16_window_hann.cfg`,
`captureFormat adaptive16`) is the default's RF with a compact store. The
onboard trigger, trackers and angle estimator still read the 53-bin windows at
full IQ16 precision; L3 keeps only the bins the retention policy places around
the club, the impact and the ball (16, 24 and 16 per frame). That buys the
firmware's 64-frame maximum: 24 pre, 7 impact and 33 ball frames, 128 ms in
all, using 622,080 of the 786,432 bytes of L3. It is **experimental**: before
relying on it, run the [cadence soak](verify.md#cadence-acceptance-soak) until
`hwa_missed` matches the wide profile's rate, and read `scratch_stale` in
`stats` by hand (it must stay 0; the soak does not judge it). It
needs firmware built with the compact formats (older firmware answers "Error"
to `captureFormat adaptive16` and the config is refused before `sensorStart`).

`adaptive_47f3ms_53bin_a16` is the same idea at 3 ms (24 pre, 7 impact, 16
ball frames, 141 ms). `adaptive_36f2ms_iq16` is superseded: its +2-bin window
shift is one board's range-bias correction, not a general setting.

Start with the **wide 2 ms Hann default**. Its wide range window is tolerant
of tee placement, ball speed, and setup geometry, while IQ16 retains full
signal fidelity. Keep **wide 3 ms** as the fallback: the same capture at 3 ms
frames, without the Hann window. The host's inclinometer-adjusted LCMF-v1
estimate, which the shot no longer carries (the shot's angles are the
board's), measured 0.86 degree MAE across all 59 matched 9-iron and 7-iron shots in an
August 9 TrackMan session, with 0.70 degree P50 and 1.75 degree P90 absolute
error. No reference session has compared 2 ms with 3 ms yet
([#390](https://github.com/open-flight/openflight/issues/390)). Select
**dense/advanced** when the ball echo needs a longer post-impact record. It
keeps 2 ms frames and the 53-bin range span, leaves 16 ms of club approach, and
uses the remaining IQ8 capacity for a 54 ms ball phase. The 2 ms IQ8 transport
has passed hardware cadence testing with a 0.0089% HWA miss rate and no EDMA
errors, but the 53-bin dense profile still needs source-of-truth TrackMan MAE
validation; its horizontal and club metrics remain experimental.

The **dense/wide-late experimental** profile keeps the earlier 36-frame dense
movie. As written, its cfg leaves every ball frame in bins 47-99, where the
standard dense cfg moves its last 14 ball frames out to bins 64-116. The kiosk
does not send those starts: for every profile it places the impact and ball
windows 4 bins short of the tee and the second half of the ball frames 26 bins
further out. Under the kiosk the wide-late profile therefore differs from the
dense one only in its frame counts (14 pre / 10 impact / 12 ball), and it
cannot test the outward shift on its own. It has not been validated against
TrackMan.

The **dense/51-frame experimental** profile
(`config/iwr6843_l3dump_dense_51f2ms_53bin_iq8.cfg`) extends the same 2 ms, 8
pre / 10 impact frame timing to a 33-frame, 66 ms ball phase — a 102 ms total
movie fitting the freed 786,432-byte L3 arena with 7,968 bytes to spare. It is
not the default and has not been validated against TrackMan; treat its
horizontal, club, and spin metrics as experimental until a source-of-truth
session confirms accuracy at this longer ball-phase length.

The **dense/54-frame narrowed-pre experimental** profile
(`config/iwr6843_l3dump_dense_54f2ms_32prebin_iq8.cfg`) narrows the pre-impact
range window from 53 bins to 32 bins to free enough L3 for a 54-frame, 108 ms
movie (8 pre, 10 impact, 36 ball at 2 ms) — a 72 ms ball phase fitting the
786,432-byte L3 arena with 10,560 bytes to spare. Unlike every other profile
in this table, this one can change more than measurement accuracy: the
pre-impact frames feed the on-chip self-trigger (the club track, and the
ball-leave fallback), so narrowing that window reduces its range coverage and
can degrade trigger reliability.
It is **not the default and must not be promoted to default** until a range
session of at least 40 shots confirms its trigger rate is comparable to the
51-frame profile over a comparable session; that validation has not been
run. Treat all of its metrics, including trigger reliability itself, as
experimental and not TrackMan-validated.

Changing profiles does not require reflashing. It changes only the config
passed to `--iwr6843-config`. All profiles use the same host-side mount-tilt
path, including live inclinometer correction when `--inclinometer` is enabled.
They also use the measured positive TDM sign for normal TX order. Automatic
sign selection is reserved for offline diagnostics because multipath can select
the mirrored sign and collapse the vertical two8 channel.

On the Pi, verify the checked-in image with:

```bash
sha256sum firmware/releases/openflight_iwr6843_v1.1.0.bin
```

## What Calibration Does

The self-trigger's fire decision uses none of the calibration; the bin it
watches comes from the range bias, the range correction and the array depth.
It fires on a range-only fit
of the club's impact (raw range, `l3_impact_fit.c`), with the ball leaving the
tee as a fallback. Calibration changes only the numbers measured after the
fire:

| Calibration value | What it changes |
|---|---|
| `elem_phase_rad`, `elem_gain` | Vertical launch angle (the 8 elevation elements) |
| `azimuth_offset_rad` | Horizontal launch and club path |
| `tilt_deg` | Launch angle, 1:1 (`--iwr6843-tilt-deg` and the phone app override it) |
| `range_bias_const_m` | The positions the board reports |
| `radar_height_m` | The ball fit's tee anchor |
| `range_scale`, `range_offset_m` | Nothing: never read |

`array_depth_m`, when the file has one, is geometry rather than calibration:
it moves the tee, and with it the trigger bin (see
[Which radar front the defaults assume](mounting.md#which-radar-front-the-defaults-assume)).

The kiosk, `calibrate.py`, `azimuth_check.py`, `zone_report.py`,
`test_iwr_firmware.py` and the dump viewer load the first of these
(`replay.py` uses only `--cal`, which defaults to the reference):

1. `--iwr6843-cal` (kiosk) or `--cal` (scripts). `test_iwr_firmware.py` and
   the dump viewer take no `--cal` and start at step 2.
2. `~/.config/openflight/iwr6843_calibration.json`, this board's own file,
   written by the [azimuth calibration](azimuth-check.md).
3. `config/iwr6843_calibration_reference.json`, the shipped reference. It is
   enough to start.

The kiosk logs which file it loaded at startup.

## Before You Start

You need:

- A Raspberry Pi running OpenFlight.
- A TI IWR6843LEVM and a data-capable USB cable.
- An OPS243 radar connected through either the Pi GPIO UART or a separately
  powered USB hub.
- A trigger, one of:
    - nothing extra, for the self-trigger: the OPS243's serial link (UART or
      USB) carries `S!`. If a sound detector is fitted, disconnect its GATE
      from OPS `HOST_INT`, or both will trigger the OPS; or
    - the deprecated sound trigger, on an existing build: a configured
      SparkFun SEN-14262 sound detector or the equivalent supported trigger,
      wired per the [sound-trigger wiring guide](../build/sound-trigger.md).
- A stable Pi power supply and stable power for every USB-connected radar.
- Access to the IWR6843 boot-mode switch and RESET button.
- Measurements for radar-to-ball distance, radar-to-net distance, radar height,
  ball height, and radar tilt.
- The IWR held by the radar front from
  [openflight-enclosure#12](https://github.com/open-flight/openflight-enclosure/pull/12)
  (still a draft, not on the enclosure repo's `main`). The software's 27 mm
  antenna depth is that front's CAD; on another front, tape your own
  and set it as `array_depth_m` (see
  [Which radar front the defaults assume](mounting.md#which-radar-front-the-defaults-assume)).

Run all commands from the OpenFlight repository root unless a section says
otherwise.


## The setup path

Work these in order — each depends on the one before it.

<div class="grid cards" markdown>

- :material-numeric-1-circle-outline: **[Wiring](wiring.md)**

    Power and data layout, Pi UART, serial and GPIO permissions, sound-trigger
    line, and identifying the TI serial port.

- :material-numeric-2-circle-outline: **[Flash the firmware](flashing.md)**

    Boot mode, ROM bootloader, flashing the configurable image, and returning
    to functional mode.

- :material-numeric-3-circle-outline: **[Mount, aim, and measure](mounting.md)**

    Physical placement and the geometry measurements the runtime needs.
    **Measure your own unit:** the defaults come from the old enclosure, and
    wrong geometry costs the IWR its launch angles.

- :material-numeric-4-circle-outline: **[Start and verify](verify.md)**

    Launch with your geometry and confirm the first capture is sane.

- :material-numeric-5-circle-outline: **[Azimuth calibration](azimuth-check.md)**

    A can or corner reflector on a non-metal stick at taped positions. The
    trigger runs without it; club path needs it. Writes this board's
    calibration file.

- :material-numeric-6-circle-outline: **[Horizontal launch and club path](club-path.md)**

    Target-line reference, separation test, and reading club path.

- :material-numeric-7-circle-outline: **[Test sessions and replay](test-sessions.md)** (optional)

    Diagnostic sessions, estimator limits, and offline capture replay.

- :material-tag-outline: **[Dump viewer and labelling](dump-viewer.md)** (optional)

    What the viewer shows, how to label a capture, and which datasets to label first.

- :material-wrench: **[Troubleshooting](troubleshooting.md)**

    When the radar does not enumerate, dump, or report sane angles.

</div>

## Related

- [Low-confidence vertical recovery](low-confidence-recovery.md) — the
  OPS-guided fallback policy and its validation.
- [Firmware developer guide](../development/firmware.md) — build the image
  from source.
