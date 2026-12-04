# LIS3DH Inclinometer Setup

OpenFlight can use an LIS3DH accelerometer mounted to the enclosure base to
measure whether the rig is level. For each shot, the enclosure's pitch departure
corrects the camera's pose and the fixed IWR6843 antenna mounting angle; its roll
is applied too once the unit's tilt check has verified and zeroed the roll.

This is an optional feature. It is disabled unless `--inclinometer` is passed.
It works with the camera alone, the IWR6843 alone, or both; the shot record
names the sensors a reading corrected (`applied_to`).

If the sensor is missing, unsteady, stale, or temporarily unreadable, or the unit
moved, OpenFlight keeps the shot without an enclosure correction.

## What To Buy

The hardware used for the validated OpenFlight build is:

| Part | Product |
|------|---------|
| LIS3DH breakout | [Adafruit LIS3DH Triple-Axis Accelerometer, product 2809](https://www.adafruit.com/product/2809) |
| Solderless cable kit | [4-pin JST SH 1.0 mm STEMMA QT/Qwiic cable kit on Amazon](https://www.amazon.com/Connector-Compatible-Development-Sensors-Drivers/dp/B0GJPRX4YT) |
| Mounting | 2 (or 4) M2.5 heat-set inserts and M2.5 screws, 6 mm long, for a floor bay of the [openflight-enclosure](https://github.com/open-flight/openflight-enclosure) shell |

The Amazon cable kit is the exact cable product used in this build. It includes
JST-SH-to-female-Dupont cables, so the breakout can connect directly to the
Raspberry Pi GPIO header without soldering pins onto the LIS3DH.

Do not buy a bare LIS3DH chip. Use a breakout board with the regulator, I2C
pull-ups, and STEMMA QT/Qwiic connectors already installed.

## How Compensation Works

The LIS3DH is mounted flat on the enclosure base, not on the tilted TI radar
board. OpenFlight keeps the three quantities separate:

```text
calibrated enclosure pitch = raw LIS3DH pitch + inclinometer zero offset
effective IWR tilt = configured IWR tilt + calibrated enclosure pitch
```

For the prototype installation:

- The IWR6843 antenna was measured at `11.5` degrees relative to the enclosure.
- A calibration surface measured `+0.1` degrees in the radar tilt direction.
- The resulting LIS3DH zero offset was approximately `+1.5` degrees.

Treat those as examples, not universal defaults. Measure each physical build.

## Power Down Before Wiring

Shut down the Pi and remove power before connecting or moving GPIO wires. A
misplaced 3.3 V lead can short the Pi, cause reboot loops or a black screen, and
potentially damage the Pi or sensor.

## Wiring

The two STEMMA QT connectors on the Adafruit LIS3DH are electrically identical.
Use whichever port gives the cable the cleanest route through the enclosure.

The purchased cable kit uses these colors:

| Cable color | Signal | Raspberry Pi physical pin | Pi signal |
|-------------|--------|---------------------------|-----------|
| Red | `VIN` / `3.3V` | **17** | 3.3 V power |
| Black | `GND` | **20** | Ground |
| Blue | `SDA` | **3** | GPIO2 / I2C SDA |
| Yellow | `SCL` | **5** | GPIO3 / I2C SCL |

```text
LIS3DH STEMMA QT                         Raspberry Pi GPIO header

Red     VIN / 3.3V  ------------------>  physical pin 17 (3.3V)
Black   GND         ------------------>  physical pin 20 (GND)
Blue    SDA         ------------------>  physical pin 3  (GPIO2/SDA)
Yellow  SCL         ------------------>  physical pin 5  (GPIO3/SCL)
```

> [!WARNING]
> Use physical pin numbers exactly as shown. GPIO/BCM numbers are a different
> numbering system. Do not connect the LIS3DH to a 5 V GPIO-header pin.

Cable colors are not a universal standard. If using a different cable, verify
each conductor against the breakout labels before powering the Pi.

The I2C bus can share Pi power and ground pins with other devices. It does not
need a dedicated 3.3 V or ground pin as long as the shared connection is secure.

## Mounting And Axis Direction

**Point the Y arrow on the board at the ball.** Then positive Y means the
enclosure is tilting back, which is the sign OpenFlight uses. Nothing needs to
be flipped in software.

![LIS3DH mounting: top view of the enclosure floor with downrange at the top. The LIS3DH sits in the left floor bay on M2.5 inserts, with its Y arrow and the I2, A1 to A3, SDO and CS pin row pointing at the ball. The IWR6843 on the new radar front overhangs the front pockets of the right bay and one pocket of the middle bay. A side view shows that lifting the front makes pitch go positive.](../assets/lis3dh-mounting.svg)

### Where

Use the **left floor bay**, as seen from behind the rig looking downrange. The
shell has three Adafruit bays. On the new radar front, the IWR6843 sits closer
to the middle and leans back over the front pockets of the right bay and one
pocket of the middle bay. The left bay is fully clear.

Each bay has four Ø3.4 × 6 mm pockets on a 20.32 × 12.7 mm pattern, which
matches the Adafruit board's holes. Press M2.5 heat-set inserts in flush with
the floor. Two diagonal inserts hold the board; fill all four if you want.
Screw the board down with M2.5 screws, 6 mm long.

Screw it flat against the floor. Avoid thick foam tape that lets the board flex
independently from the enclosure.

### Which way round

The Adafruit board has an axis mark printed next to the chip:

- **Y** points at the long edge with the **I2 / A3 / A2 / A1 / SDO / CS** pins.
  That edge faces the ball.
- **X** points along the board, between the two STEMMA QT connectors. In the
  left bay it points at the middle of the case.
- **Z** points up, out of the component side.

The **VIN / 3Vo / GND / SCL / SDA / INT** edge faces you. Plug the cable into
the STEMMA QT port on the right-hand side, which is nearer the Pi. Both ports
are identical.

Roll is `atan2(X, hypot(Y, Z))`, positive when the target-right side is up.
It is applied after the unit has verified and zeroed the roll. See
[Current Limitations](#current-limitations).

![The prototype LIS3DH screwed to the enclosure floor, with its cable in a STEMMA QT port.](../assets/lis3dh-mounted-photo.jpg)

### Check it

`scripts/setup/setup.sh` asks about the LIS3DH, enables I2C and runs this check.
To run it on its own:

```bash
uv run python scripts/hardware-test/check_lis3dh_orientation.py
```

It reads the sensor with the rig level, asks you to lift the front about
2-3 cm, and reads it again. With +Y toward the ball, pitch rises:

```text
OK: +Y points at the ball (pitch rose +9.8 deg when the front was lifted). No sign flip is needed.
```

If the board is reversed, turned sideways, upside down or not flat, the script
says so and how far to turn it.

## Enable I2C On The Pi

Enable the Pi header I2C interface and reboot:

```bash
sudo raspi-config nonint do_i2c 0
sudo reboot
```

After reconnecting over SSH, verify that bus 1 exists:

```bash
ls -l /dev/i2c-1
```

To scan the bus, install `i2c-tools` if needed and run:

```bash
sudo apt-get install -y i2c-tools
i2cdetect -y 1
```

The default LIS3DH address is `0x18`, so the scan should contain `18`:

```text
     0  1  2  3  4  5  6  7  8  9  a  b  c  d  e  f
10: -- -- -- -- -- -- -- -- 18 -- -- -- -- -- -- --
```

## Install Software

From the OpenFlight checkout:

```bash
uv sync
```

The Linux installation includes `smbus2`, which the LIS3DH driver uses to talk
to `/dev/i2c-1`.

## Verify Raw Readings

Run the standalone hardware readout before starting the full application:

```bash
uv run python scripts/hardware-test/read_lis3dh.py
```

Example output:

```text
LIS3DH detected on I2C-1 at 0x18
X=+0.001g  Y=-0.024g  Z=+0.974g  Raw=-1.41deg  Enclosure=-1.41deg
```

Useful options:

```bash
# Print 10 samples and exit
uv run python scripts/hardware-test/read_lis3dh.py --count 10

# Preview the calibrated enclosure and effective TI angles
uv run python scripts/hardware-test/read_lis3dh.py \
  --zero-offset-deg 1.5 \
  --iwr6843-tilt-deg 11.5

# Probe a non-default address while troubleshooting
uv run python scripts/hardware-test/read_lis3dh.py --address 0x19
```

## Check The Sensor's Bias

The kiosk takes no typed zero offset. The calibration helper still measures the
LIS3DH's own mounting and sensor bias, as a check: a large bias means the sensor
is not seated flat in the enclosure.

1. Put the complete enclosure on a firm, stationary surface.
2. Measure that surface in the radar tilt direction with a phone level app.
3. Keep the enclosure still and run the calibration helper.
4. Pass the phone reading to `--reference-pitch`, including its sign.

For a surface measured at `+0.1` degrees:

```bash
uv run python scripts/hardware-test/calibrate_lis3dh.py --reference-pitch 0.1
```

The script averages 50 samples and prints a value such as:

```text
Raw pitch mean: -1.401deg (std dev 0.071deg)
Reference pitch: +0.100deg
Bias: +1.501deg (a check; the kiosk takes no typed zero offset)
```

## The Fixed IWR6843 Tilt

The TI antenna face's mounting angle relative to the enclosure base comes only
from the enclosure's rig file (`iwr_boresight_pitch_deg`, read through
`--rig-geometry`). It is not a flag. It does not include the current floor slope;
the LIS3DH supplies that runtime correction.

!!! note "Saved phone calibration"

    A phone app can measure and save the TI tilt instead; see
    [Calibrate TI radar tilt with the phone](../ios-ble.md#calibrate-ti-radar-tilt-with-the-phone).
    At startup the tilt comes from `--iwr6843-tilt-deg` if given, otherwise from
    the saved phone calibration in
    `~/.config/openflight/iwr6843_phone_orientation.json`, otherwise from the
    calibration JSON.

## Start OpenFlight

Example production startup:

```bash
scripts/start-kiosk.sh --iwr6843 --inclinometer
```

`start-kiosk.sh` passes `config/enclosure_v3_rig_geometry.json` unless another
`--rig-geometry` file is given.

At startup, OpenFlight prints the raw enclosure pitch, calibrated pitch,
configured IWR tilt, and effective IWR tilt. It then samples the LIS3DH at 10 Hz.

For each shot, OpenFlight:

1. Takes the newest stable LIS3DH snapshot before the swing. Within two seconds
   of impact and steady through it, it is used at once (`rule: recent_stable`).
2. Otherwise, up to 60 seconds old, or shaken by the swing, it is used once the
   first quiet snapshot after impact agrees with it in pitch and roll
   (`rule: confirmed_after_impact`). The shot waits at most a second for it; an
   OPS-only kiosk never waits.
3. Gives no correction when the unit moved (`status: moved`, "the unit moved"),
   when nothing confirms it (`unconfirmed`), or past 60 seconds (`stale`).
4. Replaces that one eight-sample reading with the unit's steady average when
   there is one and the two agree (`gravity_source: steady_average`; otherwise
   `single_window`). See below.
5. Corrects the camera pose and the IWR tilt by the pitch's departure from the
   rig's expected pitch, and on a verified, zeroed unit both by the roll.
6. Uses a per-shot copy of the IWR calibration so shared calibration is never
   mutated.

### The steady average

One eight-sample reading is good to about 0.14° (a LIS3DH sample scatters about
0.35°), which is 5 mm of ball height at 2 m. A unit that has not moved gives
thousands of samples, and their mean is good to about 0.01°.

- A sample is kept only when every window that held it was stationary, so a
  swing's shake never enters the average.
- Going back from the impact, readings are kept while their pitch and roll
  agree with the newest half minute kept (within 0.1°, or four standard errors
  if that is more), for at most five minutes. The first stretch that disagrees
  ends the average there: the unit moved or drifted (`ended_by:
  readings_disagree`).
- The newest second kept, then the newest two, four and so on, are each put
  against all the older readings kept. Where they disagree, the newest alone
  are the average. A move with no shake shows soonest this way.
- A hard shake (a window scattering over twice the stability limit, or off
  one g) or a second without a sample may have been the unit being moved.
  Nothing older is kept until there is half a minute of readings since and
  they agree with the half minute before it (`ended_by: possible_move` until
  then). With nothing kept since, there is no average at all, unless the shake
  was in the last two seconds before impact: that is the swing's, and the
  selection rule above answers for it.
- The average is not applied when it disagrees with the shot's own reading
  (`steady_not_applied`), and never when the shot has no reading at all.
- It describes the unit, not the ball. No shot's ball position enters it.

What to expect, from simulated units with this sensor's noise (0.37° a sample;
60 units a case, 17 Nov 2026). One reading alone is 0.14° rms in every case.

| The unit | Average's error (rms) |
| --- | --- |
| Stood still five minutes | 0.007° |
| Handled (shaken), shot 8 s later | 0.05° |
| Handled (shaken), shot 20 s later | 0.03° |
| Sinking 0.1° a minute, no shake | 0.07° |
| Moved 0.2° with no shake, 20 s before the shot | 0.05° |
| Moved 0.2° with no shake, 10 s before the shot | 0.11° |
| Moved 0.2° with no shake, 5 s before the shot | 0.18° |
| Moved 0.3° with no shake, 2 s before the shot | 0.29° |

The last two rows are the rule's known limit: a few seconds of samples cannot
show a move of a few tenths of a degree, with or without the average. Leave
the unit alone for ten seconds before a shot.

Noise alone ends a still unit's average early on about 1 unit in 100; the
shorter average is as true as the others. The standard error assumes the
samples' noise is independent from one sample to the next. The four shots of
the 27 Oct 2026 session are consistent with that, but it has not been checked
against a raw LIS3DH log, and none of this has run on the hardware yet.

## Session Logging

The `session_start` entry records:

- Whether the inclinometer initialized.
- I2C bus and address.
- Sampling rate and zero offset.
- Startup reading or initialization error.

Each `shot_detected` entry records:

- Raw and calibrated pitch.
- X, Y, Z, and gravity magnitude.
- Reading timestamp and age at impact, and the rule that chose it.
- Whether those are the steady average or one window (`gravity_source`), the
  applied pitch's and roll's own standard errors (`pitch_reading_sigma_deg`,
  `roll_reading_sigma_deg`), the average's length and sample count (`steady`),
  and, beside an average, the shot's own eight-sample reading
  (`window_reading`).
- Status, reason, and the sensors it corrected (`applied_to`).
- The unit's roll direction and zero (`roll_calibration`).
- Configured and effective IWR tilt, and the effective IWR roll when applied.

Common statuses are `stable`, `moved`, `unconfirmed`, `stale`, `sensor_error`,
and `no_stable_preimpact_reading`.

## Troubleshooting

### Green LED Is On, But `0x18` Is Missing

The LED confirms power only. It does not prove SDA/SCL communication.

1. Confirm `/dev/i2c-1` exists.
2. Confirm I2C is enabled, then reboot.
3. Recheck blue to physical pin 3 and yellow to physical pin 5.
4. Confirm black is on ground and red is on 3.3 V.
5. Reseat both ends of the JST-SH cable.
6. Try the other identical STEMMA QT port on the LIS3DH.
7. Run `i2cdetect -y 1` again.

If the scan shows `0x19`, the board's address-selection input is pulled high.
Restore the default `0x18` configuration or use `--address 0x19` only with the
standalone readout while diagnosing it. The OpenFlight runtime currently expects
`0x18`.

### `WHO_AM_I expected 0x33`

OpenFlight reached an I2C device at the selected address, but it did not identify
as an LIS3DH. Check for another device using `0x18`, verify the breakout model,
and inspect the bus with `i2cdetect -y 1`.

### Permission Denied On `/dev/i2c-1`

Add the OpenFlight user to the `i2c` group, then log out and back in or reboot:

```bash
sudo usermod -aG i2c "$USER"
sudo reboot
```

### Pi Reboots, Shows A Black Screen, Or Runs The Fan At Full Speed

Power down immediately and inspect the GPIO connections. This commonly points
to a shifted connector, a power-to-ground short, or a wire on the wrong physical
pin. Remove the LIS3DH, confirm the Pi boots normally, and reconnect one signal
at a time with power removed.

### Pitch Sign Is Backward

Run `uv run python scripts/hardware-test/check_lis3dh_orientation.py`. If it
reports that +Y points at the golfer, turn the board 180° so the Y arrow and the
I2 / A1-A3 / SDO / CS pin row face the ball. A zero offset corrects bias; it
should not be used to hide a reversed axis.

### Pitch Is Noisy Or Shots Report `moved` Or `unconfirmed`

- Tighten the sensor mounting.
- Replace flexible foam tape with thin rigid tape or standoffs.
- Keep the cable from pulling on the breakout.
- Wait about ten seconds after repositioning the rig before taking a shot.
- Check that gravity magnitude is close to `1.0g` in the readout.

### Shots Report `stale`

OpenFlight has not received a recent stable reading. Check the I2C connection,
sensor mounting, and logs for sample errors. The shot is still processed using
the configured IWR tilt.

### Effective Tilt Looks Wrong

Confirm the inputs have distinct meanings:

- The rig file's `iwr_boresight_pitch_deg`: TI antenna angle relative to the
  enclosure.
- Runtime enclosure pitch: current enclosure angle relative to level.

The rig file's angle never includes the floor slope.

## Current Limitations

- Pitch compensation uses the LIS3DH Y direction.
- Roll is applied only on a unit that verified and zeroed it. The zero removes
  the board's seat and the sensor's offset, not the camera's or the IWR's own
  roll in the enclosure; those are not measured yet.
- The stability gate checks the roll's scatter as well as the pitch's.
- The IWR club path does not take the roll yet; its provenance says "roll not
  applied".
- Sensor bus, address, and calibration are command-line/runtime settings rather
  than a persisted rig configuration file.
