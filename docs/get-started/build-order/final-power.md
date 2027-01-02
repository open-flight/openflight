# 5. Final Power

Move the Pi from the bench supply to the power it will run on, the last step
before the case.

**→ [Powering OpenFlight](../power.md#choose-a-route)**

If you are staying on USB-C power from the official 27 W supply, there is
nothing to do: go on to [stage 6](case.md).

## With a UPS

**→ [Geekworm X1202/X1206 operator guide](../../build/battery.md#install-the-hardware)**

The guide has the detail behind each step below, including which screws to
use. Use it as you need to, then come back here for the next step.

!!! danger "The UPS goes in last for a reason"

    Once the Pi sits on the UPS, the UPS powers it from underneath, and its
    power button turns on the Pi and every board wired to it. Unplugging the
    adapter does not turn it off: the cells keep it running. A press of that
    button while you are still connecting boards can destroy the Pi.

1. Shut the Pi down and unplug its USB-C supply. Do not power the Pi through
   its own USB-C socket again while it is on the UPS.
2. With the adapter unplugged and without touching the UPS power button, fit
   the cells, matching the polarity shown on the holder.
3. Mount the Pi on the UPS, with its wiring still attached, so that every pogo
   pin is centred.
4. Plug the adapter into the UPS board's own input for now, and start the Pi
   with the UPS power button. The panel jack goes in with the case.

Update Raspberry Pi OS and reboot:

--8<-- "build/battery.md:ups-update"

Then set up the UPS software:

--8<-- "build/battery.md:ups-setup"

From here on, shut the Pi down and unplug the adapter before you touch any
wiring, and keep clear of the power button.

**Check:** the last command above, `setup.sh --verify`, passes.

## With the DC module

Wire the [DC in, USB-C out](../power.md#route-3-dc-in-usb-c-out-no-batteries)
module, checking polarity before it goes near the Pi, and move the Pi's USB-C
lead from the 27 W supply to the module.

## Check everything on the new power

Whichever route you took, the Pi boots on its new supply, and the earlier
checks for your build still pass:

- the sound detector's GATE LED flashes on a clap;
- with the OPS243 on USB, the trigger test from stage 2 reports
  `TRIGGER RECEIVED`;
- with the OPS243 on the Pi's header, the UART diagnostic reports 230,400 baud
  and passes its OPS243 and sound trigger checks. Ignore its K-LD7 checks: they
  can mistake the TI radar for a K-LD7 and report a failure;
- with an IWR6843, its serial ports appear;
- with an inclinometer or camera, its stage 4 check still passes.

!!! abstract "Where things stand"

    - **Power:** your final route: the 27 W supply, or the DC module, or the
      UPS with its adapter in the board's own input. With a UPS, its button and
      cells can power everything: shut down and unplug before touching wiring.
    - **Connected:** everything, still loose on the bench.
    - **Software:** the UPS configured, if you have one.
    - **Works:** every earlier check, on the final power.

**Next: [6. Into the case](case.md)**
