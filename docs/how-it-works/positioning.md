---
icon: lucide/map-pin
---

# Radar Positioning

The two radars have different placement requirements. They are not
interchangeable and they do not share a mount.

## OPS243-A

Place the unit so the ball sits **about 1.8-2.0 m (6-6.5 ft) in front of the
enclosure front**, pointing down the target line. The exact standard is still
being benchmarked; see [standard setup](../iwr6843/mounting.md#standard-setup).
Closer, the OPS can saturate on woods and driver (seen at 1.5 m and at
6 ft / 1.83 m; [#393](https://github.com/open-flight/openflight/issues/393)).

```
                Ball flight direction
                ======================>

  [Tee]  ←--- ~1.8-2.0 m ---→  [OPS243-A]
```

Doppler measures the velocity component **along the beam**. Pointing down the
target line means the ball's flight is nearly parallel to the beam, so the
cosine error is small. Off-axis placement under-reads speed by $\cos\theta$.

The tolerance here is forgiving — a few degrees of misalignment costs a fraction
of a percent. That is why the OPS243 has no calibration step while the IWR6843
has several.

## IWR6843

**Do not assume it shares the OPS243 position.** It has stricter mounting and
measurement requirements, and its geometry values are runtime inputs rather than
approximations.

You must measure and supply:

| Value | Flag |
| --- | --- |
| Enclosure face to the centre of the ball (the array depth is added) | `--iwr6843-tee-m` |
| Enclosure front to the net (the array depth is added) | `--iwr6843-net-m` |
| Ball-centre height above the mat | `--iwr6843-ball-height-m` |
| Mount tilt | `--iwr6843-tilt-deg`, else a [saved phone calibration](../ios-ble.md#calibrate-ti-radar-tilt-with-the-phone), else the calibration JSON |
| Antenna-centre height | from the calibration JSON, or `--iwr6843-radar-height-m` |

Full procedure: **[mounting, aiming, and measuring](../iwr6843/mounting.md)**.

!!! warning "Wrong geometry fails silently"

    A bad tee distance or tilt does not produce an error — it produces a
    plausible but wrong launch angle. Measure rather than estimate, and re-measure
    after moving or bumping the unit.

    Fitting the [LIS3DH inclinometer](../build/inclinometer.md) makes tilt
    self-correcting, which is the main reason to bother with it.

## Target line reference

Club path and launch direction are reported relative to a target line, which the
system cannot infer. One flag sets the reference:

- `--iwr6843-azimuth-offset-deg` — azimuth of the radar boresight relative to
  the target line. Positive means boresight points right of the target line.
  It is added to the board's horizontal launch and club path; with `0` both
  are reported relative to boresight rather than the target.

`--iwr6843-horizontal-phase-reference-rad` only moves the host's TX2
horizontal proxy, which is logged with `--debug` and never put on the shot.

See [horizontal launch and club path](../iwr6843/club-path.md#set-the-target-line-reference).

## Indoor considerations

Indoors, the floor produces a strong ground-bounce return that arrives just
after the direct path. The IWR6843's ball fit does not filter it out: it
scores every ball point against the direct return and against its floor
reflection. That is why the antenna height and the ball height are inputs.

The net distance is an input too, not just a safety consideration: when
hitting into a net (`--iwr6843-flight net`) ball tracks are kept 0.25 m short
of it.

On the deprecated K-LD7 (`--net-distance`), nets beyond the roughly 11-foot
FSK range wrap need de-aliasing; far-flight frames are unwrapped and kept
rather than dropped. Nets at or inside the wrap are unaffected.

## Related

- [Mounting and geometry](../iwr6843/mounting.md)
- [Parts list](../get-started/parts.md) — mounting hardware
- [Enclosure & case](https://github.com/open-flight/openflight-enclosure) — the printed housing
