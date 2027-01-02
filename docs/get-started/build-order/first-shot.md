# 7. Measure And First Shot

Measure the finished unit and hit a ball. For an IWR6843 build, this is the
radar's first real test.

## Speed-only build

Start OpenFlight and hit a ball. With a UPS, add `--battery geekworm`, and
with the camera, `--camera-capture`:

```bash
./scripts/start-kiosk.sh
```

## IWR6843 build

[Mount, aim, and measure](../../iwr6843/mounting.md) your own unit: the
radar-to-ball distance, radar-to-net distance, radar height, ball height and
radar tilt. The defaults come from the old enclosure, and wrong geometry costs
the radar its launch angles. Come back here once you have the measurements.

With an inclinometer, check that it faces the right way, then calibrate its zero
offset with the case on a level surface, passing the surface's measured pitch
as described in
[Calibrate The Zero Offset](../../build/inclinometer.md#calibrate-the-zero-offset):

--8<-- "build/inclinometer.md:lis3dh-orientation"

--8<-- "build/inclinometer.md:lis3dh-calibrate"

Then start OpenFlight with your measurements, replacing the example values as
[Start and verify](../../iwr6843/verify.md#start-openflight) describes. Add `--inclinometer` and your zero offset if you have one,
`--battery geekworm` with a UPS, and `--camera-capture` with the camera:

--8<-- "iwr6843/verify.md:iwr-start"

You can also leave out `--iwr6843-port`: OpenFlight then finds the radar by
checking each USB serial port for its firmware.

**Check:** [the first capture](../../iwr6843/verify.md#verify-the-first-capture)
returns a sane launch angle, or, for a speed-only build, shots show ball speed
and club speed. Keep the command that worked: stage 8 needs it.

!!! abstract "Where things stand"

    - **Built:** the finished unit, in its case.
    - **Software:** a launch command that works, with your measured geometry
      and the inclinometer's zero offset on an IWR6843 build. It is not saved
      anywhere yet.
    - **Works:** full shots, started by hand with that command.

**Next: [8. Finish the software](software.md)**
