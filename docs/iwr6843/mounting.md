---
icon: lucide/ruler
---

# Mount, Aim, and Measure

Where the radar sits and how it is angled determines every launch angle it
reports. The numbers you measure here go straight into the runtime.

## Mount And Aim The Radar

- Mount the radar behind the ball, antenna face pointing down the target line,
  with the TX antennas above the RX antennas.
- Start with about 10° of upward tilt, like the OPS243, then measure the actual
  tilt of the antenna face and enter that.
- Keep the antenna face unobstructed and the mount rigid: small shifts show up
  as angle bias.
- Re-measure after moving to a different floor, mat, bay or stand.

A corner reflector on the target line can check horizontal aim, but it does not
replace validation with real shots. Once the unit is mounted, run the
[azimuth calibration](azimuth-check.md) before trusting horizontal launch or
club path.

**Give the ball as much flight as you can.** The radar can only track the ball
until it hits the net or leaves the radar's range. The longer that flight, the
more frames the radar gets of the ball, and in theory the better the reading.
So place the unit and the tee to leave as much room to the net as the space
allows. For the same reason, an outdoor range should in theory read better than
a net indoors. Tell it which with `--iwr6843-flight range` or `net`.

## Standard Setup

The standard tee distance is **not decided yet**. Somewhere around 1.8 to
2.0 m is the candidate: closer, the OPS243 can saturate on woods and driver
([#393](https://github.com/open-flight/openflight/issues/393)); further, the
IWR6843's ball echo gets weaker and its launch angles may get noisier. A
noise and launch-angle benchmark at several distances
([#392](https://github.com/open-flight/openflight/issues/392)) will settle it
([#385](https://github.com/open-flight/openflight/issues/385)). Until then:

- **Tape the tee** from the enclosure front face (at antenna height) to the
  ball centre, along the target line.
- **Record the exact reading**, not a target value, and pass it as
  `--iwr6843-tee-m`.
- **Keep one distance per session**, and say which in anything you share.
- **Moved the unit? Tape again and restart** with the new `--iwr6843-tee-m`.
  The tee is read once at startup and nothing detects a move, so a stale
  value aims the self-trigger at the wrong range: it can miss every shot.

The code's defaults still assume 1.575 m, so pass your own tee. The ball
detector's setup banner judges the locked ball as a tape from the enclosure
front (the radar's range less the array depth, range bias and correction):
1.7-2.0 m reads ideal, 1.5-1.7 m and 2.0-2.3 m usable, anything closer or
further "move OpenFlight". Its advice points at 1.8 m, so a 1.575 m tee reads
"usable, move about 22 cm back".

## Measure The Geometry

!!! danger "Measure your own unit. The defaults are from the old enclosure."

    The defaults (`tee-m` 1.575, `net-m` 4.6, radar height 0.1524 m and tilt
    10.0° from the reference calibration, ball height 0.040 m) were measured on the validated rig, in the old
    enclosure on a stand. On the current case they are wrong: a unit on its
    feet has its antenna about 0.050 m up, not 0.1524. Wrong geometry does not
    raise an error, it just gives biased launch angles or no ball tracks at
    all. Put your values in your start script, and check them again whenever
    the unit, the mat or the bay changes.

![Side view: radar height from the floor to the IWR6843 antenna centre, ball height from the same floor to the ball centre, tee-m from the front face to the ball centre, net-m from the front face to the net (the software adds the array depth), and tilt of the antenna face from vertical. Top view: the antenna centre 46.4 mm from the case's left side seen from the front, on the target line through the ball to the net.](../assets/iwr6843-setup-measurements.svg)

Both heights go to the **antenna center** (the green crosshair) from the
floor the ball sits on. `tee-m` and `net-m` are taped from the front face in
front of it, and the software adds the array depth behind the face.

| Argument | Measure |
|---|---|
| `--iwr6843-tee-m` | Front face (at antenna height, in front of the IWR) → ball center, along the target line; the array depth is added for you |
| `--iwr6843-net-m` | Same point on the front face → net (not ball → net); the array depth is added for you |
| `--iwr6843-radar-height-m` | Floor → antenna center (not the board center or the case bottom) |
| `--iwr6843-ball-height-m` | Same floor → ball center: mat height + 0.021 m |
| `--iwr6843-tilt-deg` | Antenna-face tilt from vertical, with an inclinometer |

Then check the tape against the radar: record a short session and measure
where the radar sees the resting ball
([Check the tape against the radar](verify.md#check-the-tape-against-the-radar)).

### Which point to measure from

The antenna center is the middle of the virtual array: halfway between the
center of the four RX patches and the center of the three TX patches, in the
gap between the two groups (TI
[SWRU585](https://www.ti.com/lit/pdf/SWRU585), Figures 4-1 and 4-2). It is not
the middle of the board.

![IWR6843LEVM antennas as mounted, TX above RX: the RX row centre (blue), the TX group centre (orange) and the antenna centre to measure to (green crosshair)](../assets/iwr6843levm-antenna-centre.png)

*TI SWRU585 Figure 4-1 (© 2021 Texas Instruments), turned to the mounted
orientation. The green crosshair is the midpoint of the RX (blue) and TX
(orange) centers.*

- **`tee-m` and `net-m`:** tape horizontally from the radar front's face at
  antenna height, not from the bottom lip (about 8 mm further out). Do not add
  the array depth: the software adds it.
- **`radar-height-m`:** to the antenna center, from the floor the ball sits on.
  A unit on its feet on that floor reads about 0.050 m; one unit measured
  52.5 mm with a ruler ([#339](https://github.com/open-flight/openflight/issues/339)),
  so measure yours.
- **Target line and azimuth check:** through the antenna center, seen from
  above.

### Which radar front the defaults assume

The 27 mm default depth (`ARRAY_DEPTH_M`) is the CAD depth of the radar front in
[openflight-enclosure#12](https://github.com/open-flight/openflight-enclosure/pull/12),
still a draft and not on the enclosure repo's `main`. Other fronts hold the IWR
elsewhere:

| Radar front | Antenna behind the face | Antenna above the case base | From the case's left side |
|---|---|---|---|
| #12 (`feat/self-tapping`) | 27 mm | 45.3 mm (50.3 mm on its feet) | 46.4 mm |
| `main`, `stls/radar/v1/` | about 16 mm (CAD estimate) | not measured | about 19 mm less |
| `main`, `stls/radar/experimental/` | not measured | not measured | not measured |

The #12 numbers are CAD; a tape on one unit read about 30 mm. A depth 11 mm off,
as on the v1 front, can move the self-trigger's bins by one at some tee
distances.

Print the #12 front for a self-trigger build. On another front, tape the depth
from the front's face to the board's face and set it in metres:

- **Every run:** `"array_depth_m": 0.016` in
  `~/.config/openflight/iwr6843_calibration.json` (copy
  `config/iwr6843_calibration_reference.json` there first if it is missing).
- **One run:** `--iwr6843-array-depth-m` on the kiosk, `--array-depth-m` on
  `calibrate.py` and `test_iwr_firmware.py`. The flag wins over the file.

The kiosk logs the depth and its source at startup.

The tilt can also come from the phone app; see
[Calibrate TI radar tilt with the phone](../ios-ble.md#calibrate-ti-radar-tilt-with-the-phone).
`--iwr6843-tilt-deg` wins over the saved phone value, which wins over the
calibration JSON.

The checked-in reference calibration's array correction is a starting point
from the validated radar, not a factory calibration. A different board or
antenna orientation may need a new corner-reflector array calibration.
