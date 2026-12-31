# 6. Into The Case

Mount everything in the printed case. Nothing measures repeatably until the
boards are held in a fixed, repeatable arrangement, so the case is not an extra.

**→ [openflight-enclosure](https://github.com/open-flight/openflight-enclosure)**

The same printed set covers every build: the radar front carries mounts for the
OPS243 and the IWR6843, so an OPS-only build prints the same parts and leaves
the IWR mounts empty.

The enclosure repository has its own order:

1. [Required hardware](https://github.com/open-flight/openflight-enclosure/blob/main/docs/hardware.md):
   the inserts and screws for your build.
2. [Printing](https://github.com/open-flight/openflight-enclosure/blob/main/docs/printing.md):
   started before stage 1.
3. [Assembly](https://github.com/open-flight/openflight-enclosure/blob/main/docs/assembly.md):
   inserts, boards, cables, then the fronts.

Come back here once the fronts are on.

With a UPS or the DC module, shut down and unplug the adapter before handling
the boards. Connect the screen last, in its front:
[reconnect it](../../setup/raspberry-pi.md#connect-the-touch-display-2) the same
way as in stage 1.

> The older [IARC case](../../build/enclosure.md) page describes the housing this
> replaced. It is kept for existing builds; do not print it for a new one.

**Check:** the unit sits square behind the ball, and nothing shifts when you
pick it up and set it down again. Every earlier check still passes with the case
closed.

!!! abstract "Where things stand"

    - **Power:** your final route, through the panel jack and power button if
      you have them.
    - **Connected:** everything, mounted in the case with the fronts on. The
      screen is reconnected.
    - **Works:** every earlier check, with the case closed. Launch angles are
      not trustworthy yet: the IWR6843 is not measured.

**Next: [7. Measure and first shot](first-shot.md)**
