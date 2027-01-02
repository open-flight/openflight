---
icon: lucide/terminal
---

# Running & Modes

`scripts/start-kiosk.sh` is the supported entry point. It handles virtualenv
activation, the UI build, and the server launch — assume it unless a guide says
otherwise.

```bash
scripts/start-kiosk.sh
```

For the complete flag list, see the [CLI reference](../reference/cli.md).

## Run modes

| Mode | Command | What it needs |
| --- | --- | --- |
| **Standard** | `scripts/start-kiosk.sh` | OPS243 + sound trigger (deprecated) |
| **With angle radar** | `… --iwr6843 --radar-port /dev/ttyAMA0` | + IWR6843 on USB, OPS243 on UART |
| **Self-trigger** (experimental) | `… --iwr6843 --iwr6843-self-trigger` | IWR6843 + OPS243, no sound detector |
| **Swing speed** | `… --swing-speed` | OPS243 only — no ball, no trigger |
| **Mock** | `… --mock` | Nothing |
| **Mock swing speed** | `… --mock-swing-speed` | Nothing |
| **Legacy K-LD7** | `… --kld7 --kld7-mount-tilt <deg>` | Deprecated hardware |

### Standard

Rolling buffer plus hardware sound trigger. Ball speed, club speed, an
experimental spin candidate, and carry. The sound trigger is
[deprecated](../build/sound-trigger.md#why-it-is-deprecated): a build with the
IWR6843 uses the self-trigger instead.

```bash
scripts/start-kiosk.sh
```

### With the angle radar

Adds the IWR6843. Measured launch angle, launch direction and club path come
from the board's own shot result, which it builds only with its self-trigger
armed (`--iwr6843-self-trigger`, experimental); launch angles also need the
ball locked (`--iwr6843-ball-detector follow`). With the sound detector alone
the board sends no result and the launch angle stays an estimate. See
[launch angle](../how-it-works/launch-angle.md#when-the-shot-shows-an-estimate-instead).
The OPS243 must already be on the Pi GPIO UART — the IWR6843 needs the USB
bus.

```bash
scripts/start-kiosk.sh \
  --iwr6843 \
  --radar-port /dev/ttyAMA0 \
  --iwr6843-tee-m 1.575 \
  --iwr6843-net-m 4.6 \
  --iwr6843-ball-height-m 0.040
```

!!! warning "Measure your own geometry"

    The distances above are examples from one rig. Wrong geometry silently
    corrupts the launch angle rather than failing loudly. See
    [mounting and geometry](../iwr6843/mounting.md#measure-the-geometry).

Add `--inclinometer` if you have fitted the LIS3DH, so enclosure tilt is
compensated rather than assumed.

### Swing speed training

Uses the OPS243 fast speed stream directly — no impact audio, no ball.

```bash
scripts/start-kiosk.sh --swing-speed
```

Tuning flags are documented in
[swing speed training](swing-speed.md) and the
[CLI reference](../reference/cli.md#swing-speed).

### Mock

No hardware at all. Simulated shots for UI work and software checks.

```bash
scripts/start-kiosk.sh --mock
```

`--mock-enrichment-ms MS` makes mock shots behave as if IWR6843/camera
hardware took `MS` milliseconds: each shot arrives provisional, then final
with horizontal launch, club path and spin axis. `--battery mock` adds a
simulated battery. See
[simulating hardware](../ios-ble.md#simulating-hardware-on-a-pi-without-it).

## Frequently used flags

| Flag | Effect |
| --- | --- |
| `--web-port <n>` | Web server port (default `8080`) |
| `--host <addr>` | Bind address (default `0.0.0.0`) |
| `--session-location <name>` | Tags the session log — `range`, `home`, … |
| `--log-dir <path>` | Session log directory (default `~/openflight_sessions`) |
| `--no-logging` | Disable session logging entirely |
| `--sim` | Enable simulator connectors from `config/sim.json` |
| `--battery <provider>` | Show battery and external-power status |
| `--debug` | Verbose FFT/CFAR output; with `--iwr6843` also saves each shot's radar dump, so wait 7-9 s between shots while it offloads ([keep it on while testing](../iwr6843/verify.md#keep-debug-on-while-testing)) |
| `--no-ballistics` | Use the legacy carry table instead of the RK4 simulator |
| `--dry-run` | Print the command the script would run, then exit |

`--dry-run` is the quickest way to see exactly what `start-kiosk.sh` will
execute with your flags — useful when a wrapper flag and a server flag share a
name.

## Trigger strategies

`--trigger` selects how a capture is initiated.

| Strategy | Latency | Notes |
| --- | --- | --- |
| `sound` | ~10 µs | Hardware: SEN-14262 `GATE` → `HOST_INT`. Deprecated, and still the default. |
| `speed` | ~5–6 ms | Radar speed detection initiates the capture. Min ball speed rises to 35 mph. |
| `hardware` | — | Opt-in: the OPS243's internal speed trigger starts the capture. Needs firmware v1.3.2+; see the [internal hardware trigger guide](../hardware-trigger.md). |

With `--iwr6843-self-trigger` (on top of `--trigger sound`, the default) the
IWR6843 firmware decides when the shot happened and the Pi sends `S!` to the
OPS243, so no sound detector is needed. It replaces the deprecated sound
trigger and is still being tested; see
[Builds without a sound detector](../iwr6843/wiring.md#without-a-sound-detector-self-trigger).

`--trigger hardware --iwr6843-self-trigger` runs both radars' own triggers
side by side: the Pi sends no `S!` and pairs the two captures by time. A
shot the IWR6843's rules miss still shows, with ball and club speed and
without launch angle. A practice swing over 35 mph shows as a shot too. Not
run on a board yet
([#520](https://github.com/open-flight/openflight/issues/520)).

## Running as a service

For auto-start on boot, kiosk fullscreen, and the over-SSH variant, see
**[auto-start & kiosk mode](../setup/auto-start.md)**.

## Stopping

`Ctrl+C` in the foreground. Under systemd:

```bash
sudo systemctl stop openflight
```
