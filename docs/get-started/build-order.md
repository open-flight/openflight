---
icon: lucide/list-ordered
---

# Build Order

The hardware has genuine prerequisites. Each stage below assumes the previous one
is done **and verified** — the point of the order is that when something breaks,
only one thing changed.

Work through the stages in order. Each page gives you a few steps, a check, a
summary of where things stand, and a link to the next stage. The component
guides it links to cover every option; the stage pages tell you which parts to
do now.

Skip what your build does not include. A speed-only build, for example, skips
stage 3 and the inclinometer in stage 4.

!!! warning "Build and test everything on the bench first"

    Stages 1 to 5 happen on the bench, with every board loose and easy to reach.
    Nothing goes into the case until each of them has passed its check. Once
    the boards are screwed in and the fronts are on, a loose wire or a missed
    setting means taking the case apart again.

    The exception is the IWR6843: it can be wired and flashed on the bench, but
    its real test needs it mounted and measured, so that waits for stage 7.

!!! tip "Verify at every step"

    The most common way to lose an afternoon is to wire everything, turn it on,
    and get nothing. Each stage ends with a check that produces visible output.
    Do not move on until it passes.

## Before you start: order the parts and start printing

**→ [Parts list](parts.md)** ·
**→ [Enclosure print list](https://github.com/open-flight/openflight-enclosure/blob/main/docs/choosing-a-variant.md)**

Some items ship slowly. Order everything before you start, including the R17
resistor (47 kΩ, and a 33 kΩ as backup) for the sound detector, and the
heat-set inserts and screws from the enclosure's
[required hardware](https://github.com/open-flight/openflight-enclosure/blob/main/docs/hardware.md)
list for the variant you print.

The case prints take many hours and depend on nothing else, so start them now.
They are needed at stage 6.

## The stages

<div class="grid cards" markdown>

- :material-numeric-1-circle-outline: **[Set up the Pi](build-order/pi.md)**

    Install Raspberry Pi OS and OpenFlight, and check the screen works.

- :material-numeric-2-circle-outline: **[Sound trigger and OPS243](build-order/trigger-and-ops.md)**

    Wire the trigger and set up the radar. Ends with a working speed-only
    launch monitor.

- :material-numeric-3-circle-outline: **[IWR6843: wire and flash](build-order/iwr6843.md)**

    The angle radar, on the bench. Its real test comes after the case.

- :material-numeric-4-circle-outline: **[Inclinometer and camera](build-order/extras.md)**

    Optional. Bench checks only; both are mounted and calibrated later.

- :material-numeric-5-circle-outline: **[Final power](build-order/final-power.md)**

    The UPS or DC module goes in last, once the wiring is done.

- :material-numeric-6-circle-outline: **[Into the case](build-order/case.md)**

    Mount everything, connect every cable, then the screen.

- :material-numeric-7-circle-outline: **[Measure and first shot](build-order/first-shot.md)**

    Measure the IWR6843, calibrate the inclinometer, and hit a ball.

- :material-numeric-8-circle-outline: **[Finish the software](build-order/software.md)**

    The full setup script, auto-start and the desktop shortcut.

</div>

## When something does not work

Start at the **[troubleshooting symptom index](../troubleshooting/index.md)**,
which routes by what you are seeing rather than by which component you suspect.
[Reference and troubleshooting](build-order/reference.md) lists every
component's guide, for the options and detail the walkthrough leaves out.
