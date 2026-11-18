---
icon: lucide/map-pin
---

# Radar Positioning

The two radars have different placement requirements. They are not
interchangeable and they do not share a mount.

## OPS243-A

Place it **3–5 feet behind the tee**, pointing down the target line.

```
                Ball flight direction
                ======================>

  [Tee]  ←--- 3-5 ft ---→  [OPS243-A]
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

Where each value comes from:

| Value | Source |
| --- | --- |
| Antenna-centre to tee slant range | the unit's [setup record](../reference/configuration.md#configopenflightsetupjson) (a prior; each shot is ranged from its own capture) |
| Antenna-centre to net range | the setup record |
| Ball-centre height above the mat | `--iwr6843-ball-height-m` |
| Mount tilt | from the enclosure's rig file (`--rig-geometry`) |
| Antenna-centre height | from the enclosure's rig file (`--rig-geometry`) |

Full procedure: **[mounting, aiming, and measuring](../iwr6843/mounting.md)**.

!!! warning "Wrong geometry fails silently"

    A bad tee distance or tilt does not produce an error — it produces a
    plausible but wrong launch angle. Measure rather than estimate, and re-measure
    after moving or bumping the unit.

    Fitting the [LIS3DH inclinometer](../build/inclinometer.md) makes tilt
    self-correcting, which is the main reason to bother with it.

## One frame, at the lens

The ground is not a reference. The ball may sit on a mat, a tee or uneven turf,
and the next ball somewhere else. What the unit can measure is where things are
from its own sensors, so `openflight.unit_frame` gives every sensor and every
measured point one origin and one set of axes:

- **Origin:** the camera's lens front, the point the rig file measures every
  sensor from.
- **Axes:** right (target-right), forward (level, toward the target), up
  (against gravity), in metres.
- **Sensors:** fixed in the enclosure at the rig file's offsets, turned about
  the lens by the unit's measured pitch and roll.

Each shot's resting ball is a point in that frame (`ball_from_lens_m` on the
shot's record): its pixel's ray from the lens, where the ray meets the shot's
own range from the IWR. Nothing about the ground enters. On the 27 Oct 2026
session the four balls sat 44 to 56 mm below the lens whether the lens was taken
as 93 or 95 mm above the ground; the "surface above the ground" figure moved
2 mm with that number.

The ball's sideways position comes from that point too. Setup measures its own
ball's side offset once; the next ball may be put somewhere else. A shot that
placed its ball therefore gives its own side offset (right or left of the IWR's
range origin) to its IWR fit, its camera geometry and its full ball speed
(`shot_ball_point`). A shot that placed no ball point keeps the setup's value.
On the 27 Oct 2026 session the setup's value was 64 mm left and the four shots'
own balls sat 83 mm left, then 154, 213 and 150 mm right.

Older code still speaks heights above a floor. Those are conversions out of the
frame (`to_floor_frame`, `to_radar_surface_frame`), each a shift of the origin
and nothing else. Consumers move to the frame one at a time.

One input does need a surface: the IWR's floor bounce reflects off the ground in
front of the unit, so its fit takes the radar's height above that plane. That is
about where the unit stands, not where the ball is.

## Target line reference

Every horizontal angle (horizontal launch, club path, the D-plane face angle and
the spin-axis proxy, from the camera and the IWR alike) has one zero model, in two
layers:

1. **Each sensor's own boresight zero.** The IWR's is its board's horizontal phase
   reference, `--iwr6843-horizontal-phase-reference-rad`, measured per board. The
   camera's is its optical axis.
2. **One horizontal offset, added once to every angle.** It is −(target yaw):
   the target yaw is the target line's direction from the unit boresight,
   positive when the target line lies **right** of it, seen from behind the
   unit, so the offset is positive when the boresight points right of the target
   line. A ball hit straight down the target line reads +yaw from the boresight
   and reports 0; + still means right of the target line.

The offset comes from the aim in the unit's
[setup record](../reference/configuration.md#configopenflightsetupjson), and the
kiosk gives both sensors the same value (target line 3° right of the
boresight → `-3`); a new aim applies between two shots. Without an aim, every
horizontal angle is reported against the unit boresight and its record says
`unit_boresight`; with one (even at `0`), against the target line, `target_line`. A value built from two frames (a face angle or spin
axis from a target-line launch and a boresight path) says `mixed`.

Positions (the ball, the club head, each sensor) are never turned by the aim: they
stay in the unit's own frame, and only the reported angles take the offset. The
calibrated camera takes it exactly as the uncalibrated one does. A calibrated
lens does not put an angle on the target line; an aim does. The lens placement
file's `enclosure_to_target_lfu` describes how the camera sits in the housing,
not the session's target line.

See [horizontal launch and club path](../iwr6843/club-path.md#set-the-target-line-reference).

## Indoor considerations

Indoors, the floor produces a strong ground-bounce return that arrives just
after the direct path. The launch-angle estimator models this multipath
explicitly rather than trying to filter it out — which is why the net distance
matters as an input, not just as a safety consideration.

Nets beyond the roughly 11-foot FSK range wrap need de-aliasing; far-flight
frames are unwrapped and kept rather than dropped. Nets at or inside the wrap
are unaffected.

## Related

- [Mounting and geometry](../iwr6843/mounting.md)
- [Parts list](../get-started/parts.md) — mounting hardware
- [Enclosure & case](https://github.com/open-flight/openflight-enclosure) — the printed housing
