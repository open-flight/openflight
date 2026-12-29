---
icon: lucide/network
---

# Measurement Pipeline

## Components

```mermaid
flowchart LR
    UI[React UI] <-->|WebSocket| S[Flask server]
    S --> RB[RollingBufferMonitor]
    RB --> OPS[OPS243Radar]
    RB --> ST[SoundTrigger<br/>SEN-14262 → HOST_INT]
    TI -.->|self-trigger: S!| OPS
    S --> TI[IWR6843Runtime]
    S --> KLD[KLD7Tracker<br/>deprecated]
    S --> BAL[Ballistics simulator]
    S --> SIM[Sim connectors]
    S --> CS[Cloud sync]
    S --> SL[SessionLogger]
```

| Module | Responsibility |
| --- | --- |
| `ops243.py` | OPS243 driver, rolling-buffer capture, I/Q transfer |
| `rolling_buffer/processor.py` | FFT, mode-based speed extraction, spin detection |
| `rolling_buffer/` | Trigger strategies |
| `iwr6843/` | TI driver and capture monitor, the firmware's result packet and L3 dump parsers, firmware replay, and the LCMF-v1 host estimator (a `--debug` comparison) |
| `clubs/` | Built-in club types and immutable physics defaults |
| `launch_monitor.py` | `Shot` dataclass and carry estimation |
| `ballistics.py` | RK4 trajectory with drag and Magnus |
| `inclinometer/` | LIS3DH tilt compensation |
| `sim/` | Simulator connectors and network transports |
| `cloud/` | Telemetry, config, session upload |
| `server.py` | Flask server, `AppState`, staged shot processing |
| `session_logger.py` | JSONL session logs |

## The sequence

There are two trigger paths. The sound trigger is still the default, and is
[deprecated](../build/sound-trigger.md#why-it-is-deprecated); the IWR6843
self-trigger (`--iwr6843-self-trigger`) replaces it and is the path that puts
measured launch angles on the shot.

1. **Impact.** With the sound trigger, the SEN-14262 detects the strike and
   drives its `GATE` output high. With the self-trigger, the IWR6843's
   firmware sees the club reach the ball's range, or the ball leave, and
   fires ([how it decides](iwr6843.md#how-the-self-trigger-works)).

2. **Trigger.** The sound edge goes to the OPS243's `HOST_INT` pin (hardware,
   ~10 µs) *and* to the Pi's BCM17. There is no software in the OPS path. On
   the self-trigger the board freezes its own frame ring and notifies the Pi
   over UART, and the Pi freezes the OPS243 with `S!`.

3. **OPS dump.** The radar freezes its rolling buffer and returns 4,096 I and
   4,096 Q samples — 40,556 bytes on the wire.

4. **IWR result.** After a self-trigger the board tracks the ball through its
   post-impact frames, fits the launch and builds a result packet, which the
   Pi reads (`triggerLog result`). The raw frame ring stays on the board
   unless the kiosk runs with `--debug`, which reads it back and saves it
   after every shot (about 7 s on the default profile). A sound edge gets no
   result packet: the board's shot machine only runs with the self-trigger.

5. **Speed extraction.** `RollingBufferProcessor` runs a 128-sample FFT
   zero-padded to 4,096 across the capture, building a timeline. Overlapping
   regions separate club, impact, and ball; the club region is the pre-impact
   window, the ball region is post-impact.

6. **Angles.** Vertical launch, horizontal launch, club path and angle of
   attack come from the board's result packet. A launch angle goes on the shot
   only when the ball was locked by the placement detector and the fit is
   certain enough; otherwise the shot carries an estimate
   ([launch angle](launch-angle.md#when-the-shot-shows-an-estimate-instead)).
   With `--debug` the host's LCMF-v1 estimate is logged beside the board's
   and never used.

7. **Correlation.** The IWR result is matched to the OPS shot on the OPS
   impact timestamp.

8. **Carry.** The [ballistic simulator](ballistics.md) integrates the
   trajectory.

9. **Emit.** The Flask server sends a `shot` WebSocket event to the UI, forwards
   to any connected [simulator](../using/simulator/index.md), and appends to the
   [session log](../reference/session-log.md).

## Why the trigger is hardware

A software trigger would have to poll or interrupt, then command the radar to
freeze — tens of milliseconds at best. At 150 mph a golf ball travels about
2.7 metres in 40 ms, which is well outside the useful capture window.

Wiring `GATE` directly to `HOST_INT` removes software from the decision. The
cost is the [one-time flash-persist step](../setup/rolling-buffer.md): the
OPS243 firmware changes `HOST_INT` behaviour when rolling-buffer mode is entered
at runtime, so the mode has to already be in flash at power-on.

The self-trigger does put software in the path: the board's notice travels
over UART to the Pi, which writes `S!`. The board fires at impact on most
shots, and the OPS243 keeps 68 ms from before the freeze
(`S#16`) against the ~34 ms its processing needs. The OPS243 freezes 0.17 ms
after `S!`; the step from the board's fire to `S!` is not measured yet
([#388](https://github.com/open-flight/openflight/issues/388)). See
[trigger paths](iwr6843.md#trigger-paths).

## Timing constraints

| Quantity | Value |
| --- | --- |
| Sample rate | 30,000 samples/s |
| Buffer | 4,096 I + 4,096 Q samples (~136 ms) |
| Dump size | 40,556 bytes |
| Dump time at 230,400 baud | ~1.8 s |
| Dump time at 19,200 baud (factory default) | ~21 s — every capture truncated |

The baud rate is why the [UART connection](../build/ops243-uart.md) negotiates up
to 230,400 rather than accepting the factory default.

## Related

- [Rolling buffer & spin detection](rolling-buffer.md)
- [Session log reference](../reference/session-log.md)
- [Constants](../reference/constants.md)
