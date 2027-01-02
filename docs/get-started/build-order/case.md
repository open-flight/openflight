# 6. Into The Case

Mount everything in the printed case. Nothing measures repeatably until the
boards are held in a fixed, repeatable arrangement, so the case is not an extra.

**→ [openflight-enclosure](https://github.com/open-flight/openflight-enclosure)**

The same printed set covers every build: the radar front carries mounts for the
OPS243 and the IWR6843, so an OPS-only build prints the same parts and leaves
the IWR mounts empty.

Shut the Pi down and unplug its power before handling the boards. With a UPS,
keep clear of its power button: the cells can still power everything.

The enclosure repository has its own order:

1. [Required hardware](https://github.com/open-flight/openflight-enclosure/blob/main/docs/hardware.md):
   the inserts and screws for your build.
2. [Printing](https://github.com/open-flight/openflight-enclosure/blob/main/docs/printing.md):
   started before stage 1.
3. [Assembly](https://github.com/open-flight/openflight-enclosure/blob/main/docs/assembly.md):
   inserts, boards, cables, then the fronts.

When the assembly guide has you connect the cables to the Pi, before any front
goes on, include the screen:
[reconnect its ribbon and jumpers](../../setup/raspberry-pi.md#connect-the-touch-display-2)
the same way as in stage 1. There is no room to do it once the fronts are on.

Come back here once the fronts are on.

> The older [IARC case](../../build/enclosure.md) page describes the housing this
> replaced. It is kept for existing builds; do not print it for a new one.

**Check:** the unit sits square behind the ball, and nothing shifts when you
pick it up and set it down again. With the case closed, the earlier checks for
your build still pass:

- the sound detector's GATE LED flashes on a clap, if you can see it;
- with the OPS243 on USB, the trigger test from stage 2 reports
  `TRIGGER RECEIVED`;
- with the OPS243 on the Pi's header, the UART diagnostic reports 230,400 baud
  and passes its OPS243 and sound trigger checks. Ignore its K-LD7 checks: they
  can mistake the TI radar for a K-LD7 and report a failure;
- with an IWR6843, its serial ports appear;
- with an inclinometer or camera, its stage 4 check still passes.

!!! abstract "Where things stand"

    - **Power:** your final route, through the panel jack and power button if
      you have them.
    - **Connected:** everything, mounted in the case with the fronts on. The
      screen is reconnected.
    - **Works:** every earlier check, with the case closed. Launch angles are
      not trustworthy yet: the IWR6843 is not measured.

**Next: [7. Measure and first shot](first-shot.md)**
