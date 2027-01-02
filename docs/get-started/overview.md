---
icon: lucide/help-circle
---

# Overview

How a swing becomes a row of numbers.

## What it measures

| Metric | Source | Trusted for carry? |
| --- | --- | --- |
| Ball speed | OPS243-A rolling-buffer I/Q, FFT mode extraction | Yes |
| Club speed | Pre-impact window of the same capture | Yes |
| Launch angle (vertical) | IWR6843 firmware, solved on the board and sent as a result packet | Yes, when measured; otherwise an estimate from the club and ball speed |
| Launch direction (horizontal) | IWR6843 firmware, the same fit | Yes, when measured |
| Club path | IWR6843 firmware, the club's track before impact | Reported, experimental |
| Spin rate | OPS243-A amplitude-envelope demodulation | **No** — experimental |
| Carry | RK4 ballistic simulation | Computed |

Smash factor and other derived values come from the measured pair.

## The chain

```mermaid
flowchart TD
    A[Club strikes ball] --> B[SEN-14262 sound detector]
    B -->|GATE, ~10 µs| C[OPS243-A HOST_INT]
    B -->|same edge, BCM17| D[Raspberry Pi]
    C --> E[Rolling buffer freezes<br/>4096 I + 4096 Q samples]
    D --> F[IWR6843 firmware<br/>tracks club and ball]
    E --> G[RollingBufferProcessor<br/>FFT + mode extraction]
    F --> H[Result packet<br/>solved on the board]
    G --> I[Ball speed, club speed,<br/>spin candidate]
    H --> J[Launch angle, direction,<br/>club path]
    I --> K[Shot]
    J --> K
    K --> L[Ballistic simulator<br/>drag + Magnus, RK4]
    L --> M[Carry distance]
    K --> N[Flask + WebSocket]
    M --> N
    N --> O[React UI]
    N --> P[Simulator connectors<br/>GSPro, OpenGolfSim, …]
    N --> Q[Session log<br/>JSONL]
```

With the sound detector (deprecated, see
[why](../build/sound-trigger.md#why-it-is-deprecated)), **one sound edge
reaches both sides**. The
SEN-14262's `GATE` output goes to the OPS243's `HOST_INT` pin in hardware — no
software in the path, roughly 10 µs of latency — and to the Pi's BCM17. On
this path the IWR6843 does not solve the shot: its firmware only builds a
result when its own trigger is armed, so the launch angle is an estimate. With
`--debug` the Pi reads the board's frame ring back and saves it.

The
[self-trigger](../iwr6843/wiring.md#without-a-sound-detector-self-trigger)
(`--iwr6843-self-trigger`) replaces it and needs no sound detector: the IWR6843 firmware sees
the club reach the ball and freezes its own ring, and the Pi sends `S!` to the
OPS243 over its serial link, which freezes the OPS buffer. The firmware then
tracks the ball, fits the launch and sends the Pi a result packet. This is the
path that puts measured launch angles and club path on the shot; the OPS
impact timestamp is what matches the two radars. See
[how launch angle is measured](../how-it-works/launch-angle.md).

## Why Doppler

The OPS243-A transmits at 24.125 GHz. A moving object reflects that signal back
with its frequency shifted in proportion to speed — the Doppler effect. At this
frequency, **1 mph produces about a 71.7 Hz shift**, which is what makes a
modest FFT sufficient to resolve golf-ball speeds precisely.

The radar does not stream a speed number for the shot. It holds a rolling buffer
of raw I/Q samples; the trigger freezes it, and OpenFlight does the signal
processing itself. That is what allows club speed and ball speed to be pulled
from a single capture — they are different regions of the same timeline.

See [rolling buffer and spin detection](../how-it-works/rolling-buffer.md) for
what happens inside that capture.

## Why a second radar

Doppler measures speed *along the beam*. It cannot tell you the angle the ball
left at. The IWR6843 is a 60 GHz mmWave radar with multiple TX and RX antennas,
so it can resolve angle as well as range and velocity — which is what launch
angle, launch direction, and club path require.

It needs OpenFlight's firmware, which tracks the club and the ball, triggers
itself and solves the shot on the chip; the stock TI demo does none of that.
A validated prebuilt image ships in the repository, so flashing does not require
the TI toolchain.

!!! note "Radio rules differ by country"
    The IWR6843 transmits at 60 GHz, and each country sets its own limits for
    that band. See [Radio rules by country](../iwr6843/radio-rules.md) for the
    countries checked so far.

## Accuracy

The July 2026 TrackMan baseline found ball speed and club speed are the strongest
numbers; launch angle is good within the estimator's stated limits; club path is
honest but coarse; spin is not yet trustworthy per-shot.

## Next

- **[Parts list](parts.md)** — what to buy
- **[Build order](build-order.md)** — the sequence
