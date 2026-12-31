# 4. Inclinometer And Camera

Both are optional. On the bench, you only check that each one works. They are
mounted in the case at [stage 6](case.md), and the inclinometer is calibrated
at [stage 7](first-shot.md).

Shut the Pi down and unplug its supply before wiring either of them.

## Inclinometer

The LIS3DH needs the IWR6843. Wire it to the Pi's header:

--8<-- "build/inclinometer.md:lis3dh-wiring"

Enable I2C, which reboots the Pi:

--8<-- "build/inclinometer.md:i2c-enable"

**Check:** it prints readings:

--8<-- "build/inclinometer.md:lis3dh-read"

Loose on the bench, that only proves the wiring. Lying flat it should read
about +1 g on Z, and the numbers should change when you tilt it.

## Camera

The OV9281 is experimental. With the Pi off, connect its ribbon to the Pi's
`CAM/DISP 1` connector, as described in the
[camera guide](../../camera/README.md#supported-hardware), then install its
packages:

--8<-- "camera/README.md:camera-packages"

--8<-- "camera/README.md:camera-extra"

A camera on `CAM/DISP 1` also needs this line in `/boot/firmware/config.txt`:

```bash
echo 'dtoverlay=ov9281,cam1' | sudo tee -a /boot/firmware/config.txt
```

Reboot, then **check** that it is detected:

--8<-- "camera/README.md:camera-detect"

!!! abstract "Where things stand"

    - **Power:** the 27 W supply.
    - **Connected:** as before, plus the inclinometer on Pi pins 3, 5, 17 and
      20, and the camera ribbon on `CAM/DISP 1`, if you have them. Everything is
      still loose on the bench.
    - **Software:** I2C enabled and the camera packages installed.
    - **Works:** the inclinometer's raw readings and the camera's detection.
      Neither is mounted or calibrated.

**Next: [5. Final power](final-power.md)**
