---
icon: lucide/brain
---

# How It Works

The measurement chain, from a strike to a carry number, and the honest limits of
each stage.

<div class="grid cards" markdown>

- :material-sitemap-outline: **[Measurement pipeline](pipeline.md)**

    Components, the shared trigger edge, and how the two radars are correlated.

- :material-waveform: **[Rolling buffer & spin](rolling-buffer.md)**

    What is inside a capture, how ball and club speed are separated, and why
    spin is still experimental.

- :material-radar: **[How the IWR6843 works](iwr6843.md)**

    The signal chain, what calibration changes, the capture modes, and how
    the self-trigger decides to fire, in diagrams.

- :material-angle-acute: **[Launch angle](launch-angle.md)**

    How the IWR6843's own ball fit puts a launch angle on the shot, and the
    July 2026 LCMF-v1 field report.

- :material-chart-bell-curve: **[Ballistics & carry](ballistics.md)**

    Drag, Magnus, and the RK4 integration that produces carry distance.

- :material-map-marker-radius-outline: **[Radar positioning](positioning.md)**

    Where each radar goes and why the geometry matters.

</div>

## In one paragraph

A sound detector (deprecated) hears the strike and sends one electrical edge to the
OPS243's `HOST_INT` pin, which freezes its rolling buffer of raw I/Q samples.
With `--iwr6843-self-trigger` the IWR6843 takes the detector's place: its
firmware watches the club reach the ball, freezes its own frame ring and has
the Pi freeze the OPS243 with `S!`. OpenFlight runs an FFT over short windows
of the OPS capture for speed. The IWR6843's firmware works out launch angles
and club delivery on the board and sends them as one result packet. The two are
merged on the OPS impact timestamp and run through a ballistic simulation to
get carry.

## What is trusted

Not every number the system produces is used for physics.

| Measurement | Status |
| --- | --- |
| Ball speed, club speed | Trusted |
| Launch angle, launch direction | Measured when the IWR6843 self-triggers on a locked ball and its fit is certain enough; otherwise an estimate from the club and ball speed, labelled as one. See [Launch angle](launch-angle.md#when-the-shot-shows-an-estimate-instead) |
| Club path | Reported, experimental |
| Spin rate | **Experimental** — recorded, not used for carry by default |

Carry uses trusted measurements and fills anything missing with documented
fallbacks rather than guessing silently. When spin is absent, the simulator uses
a kinematic estimate derived from ball speed and launch angle; `--calculated-spin`
makes that substitution explicit even when a measured value exists.
