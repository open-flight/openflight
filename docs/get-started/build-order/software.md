# 8. Finish The Software

Set up how OpenFlight starts, using the exact launch command that worked in
[stage 7](first-shot.md). A speed-only build with the OPS243 on USB, no UPS and
no camera needs no options. Any other build does: the OPS243's port on the Pi's
header, the IWR6843 and its measured geometry, the inclinometer's zero offset,
`--battery geekworm` for a UPS, `--camera-capture` for the camera, and `--ble`
for the iPhone app. Leave out `--debug`: it was for checking the first capture,
and it writes a radar dump for every shot.

## Run the full setup script

This is the one time it runs with everything connected:

```bash
./scripts/setup/setup.sh
```

It asks these questions, in this order:

- **Configure the OPS243-A radar now:** no. Its rolling-buffer mode was saved
  at stage 2, and redoing it means power-cycling the radar again.
- **K-LD7 angle radars:** no.
- **Geekworm UPS:** yes if you have one. Its setup already ran at stage 5, and
  running it again is harmless. It is followed by the low-battery shutdown
  question: answer yes, because the cells are unprotected.
- **Idle the OPS243-A at boot:** yes if you run on a UPS, where it saves power.
  Give `/dev/ttyAMA0` as the port, or press Enter on a speed-only build with the
  OPS243 on USB.
- **Rechargeable RTC battery:** yes only if one is fitted. Never a CR2032.
- **LIS3DH inclinometer:** optional. It was set up and calibrated at stage 7,
  and answering yes again is harmless.
- **Bluetooth:** yes if you use the iPhone app. This only sets up the Pi: add
  `--ble` to your launch options too, or OpenFlight does not advertise to the
  app.
- **Start automatically on boot** and **desktop shortcut:** yes to either or
  both, then add your options as below.
- **Cloud sync:** yes if you use [FlightWeb](../../using/cloud-sync.md).

## Start on boot

The service the script installs runs `scripts/start-kiosk.sh` with no options.
Add yours to its `ExecStart` line, as the
[auto-start guide](../../setup/auto-start.md) describes:

--8<-- "setup/auto-start.md:service-edit"

## Desktop shortcut

The shortcut starts OpenFlight through a small script, `~/run-openflight.sh`.
Put your options in it, as the
[launcher guide](../../setup/splash-screen.md#recommended-raspberry-pi-launcher)
describes:

--8<-- "setup/splash-screen.md:launcher-edit"

**Check:** reboot. With auto-start, OpenFlight comes up by itself; otherwise,
the desktop shortcut starts it. Either way, a shot shows the same numbers as in
stage 7.

!!! abstract "Where things stand"

    - **Built:** the finished unit, in its case.
    - **Software:** fully set up, with your launch command in auto-start or the
      desktop shortcut.
    - **Works:** OpenFlight starts on boot, or from the shortcut, and measures
      shots.

## What's next

Add whatever else you want, in any order:

| Add-on | Guide | Why |
| --- | --- | --- |
| Simulators | [Connectors](../../using/simulator/index.md) | Stream shots to GSPro, OpenGolfSim, PAR-TEE, E6 |
| Log shipping | [Observability](../../using/observability.md) | Query sessions in Grafana Cloud |

**Next: [Reference and troubleshooting](reference.md)**
