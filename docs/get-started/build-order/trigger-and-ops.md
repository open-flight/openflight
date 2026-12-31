# 2. Sound Trigger And OPS243

Wire the sound trigger and set up the OPS243 radar. This stage ends with a
working speed-only launch monitor.

**You need:** the SparkFun SEN-14262 sound detector, the R17 resistor (47 kΩ,
and a 33 kΩ as backup), a soldering iron, jumper wires, and the OPS243-A with
its USB cable.

## Solder R17

[Solder the gain resistor](../../build/sound-trigger.md#before-you-wire-solder-r17)
onto the sound detector. This is the one soldering job in the build. Once it
is soldered, come back here to wire the trigger.

## Wire the sound trigger

Shut the Pi down and unplug its supply, then make these connections:

--8<-- "build/sound-trigger.md:trigger-wiring"

![Sound trigger wiring: the SEN-14262 sound detector runs on 3.3V from Raspberry Pi header pin 1 with ground on pin 9, its GATE output drives HOST_INT on OPS243 J3 pin 3, and OPS243 ground on J3 pin 10 returns to Pi pin 6.](../../assets/sound-trigger-wiring.svg)

The OPS243 stays on its USB cable for now. The
[sound trigger guide](../../build/sound-trigger.md#wiring) has the diagram and
the J3 pin layout.

**Check:** power the Pi on. The
[GATE LED flashes when you clap](../../build/sound-trigger.md#quick-test-visual)
and goes out again. If it stays lit, fit a lower-value R17.

## Save rolling-buffer mode

One time, per radar. Without it, hardware triggers will not work. With the
OPS243 on USB, save rolling-buffer mode to its flash, power-cycling it by
unplugging the USB cable when the script asks:

--8<-- "setup/rolling-buffer.md:persist"

**Check:** the software trigger test reports `TRIGGER RECEIVED` when you clap:

--8<-- "build/sound-trigger.md:trigger-test"

!!! success "You now have a working launch monitor"

    Ball speed, club speed, spin (still experimental) and carry all work from
    here. Start OpenFlight and
    play with it at this stage before continuing: it confirms the whole trigger
    and capture path is sound.

    ```bash
    ./scripts/start-kiosk.sh
    ```

    The screen is still off, so watch the shots from your other computer, at
    `http://<hostname>.local:8080`. A speed-only build goes on to
    [stage 5](final-power.md).

## Move the OPS243 to the Pi's header

Required before the IWR6843. The Pi cannot power both radars over USB, so the
OPS243 moves to the Pi's GPIO UART. Do this on its own; adding the TI radar at
the same time makes any failure ambiguous.

Follow [Connecting the OPS243 to the Pi](../../build/ops243-uart.md) through
step 3, *Prepare the Pi UART*: power down, wire it, including the `GATE` splice
to Pi pin 11, and prepare the UART.
Stop there, and come back here for the check: the rest of that guide is
covered by this walkthrough.

### Check your permissions

Using the Pi's UART, and later the IWR6843 and the trigger on pin 11, needs
your user in the `dialout` and `gpio` groups. Raspberry Pi OS normally adds
the first user to both. Check:

--8<-- "iwr6843/wiring.md:groups-check"

If either is missing from the list, add them and reboot:

--8<-- "iwr6843/wiring.md:groups-add"

**Check:** the diagnostic reports `230400 baud` and roughly 22 KB/s:

--8<-- "build/ops243-uart.md:uart-diagnose"

A pass reporting 19,200 is treated as a failure on purpose — it means the radar
never received the `I5` command, so check the Pi pin 8 → J3 pin 6 wire.

!!! abstract "Where things stand"

    - **Power:** the 27 W supply.
    - **Connected:** the sound detector on Pi pins 1 (3.3V) and 9 (GND), its `GATE`
      on the OPS243's J3 pin 3, and the OPS243's ground from J3 pin 10 to Pi
      pin 6. On a speed-only build, the OPS243 stays on USB. Otherwise it is on
      the Pi's header, on pins 4, 6, 8 and 10, with its USB cable unplugged, and
      the sound detector's `GATE` spliced to Pi pin 11 as well.
    - **Software:** rolling-buffer mode saved in the OPS243's flash.
    - **Works:** ball speed, club speed, spin (still experimental) and carry
      from real shots. On the
      Pi's header, the diagnostic reports 230,400 baud.

**Next: [3. IWR6843: wire and flash](iwr6843.md)**, or for a speed-only build,
[5. Final power](final-power.md).
