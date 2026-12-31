---
icon: lucide/radar
---

# OpenFlight

**A golf launch monitor you build yourself.** An OPS243-A Doppler radar measures
ball and club speed; a TI IWR6843 mmWave radar measures launch angle and club
path; a Raspberry Pi ties them together and streams shots to your simulator.

Everything here is open source, and every part is off the shelf.

---

## What it measures

| Metric | Source | Notes |
| --- | --- | --- |
| Ball speed | OPS243-A | Rolling-buffer I/Q, FFT mode extraction |
| Club speed | OPS243-A | Pre-impact window of the same capture |
| Launch angle | IWR6843 | LCMF-v1 over the raw radar cube |
| Launch direction | IWR6843 | Horizontal plane |
| Club path | IWR6843 | Pre-impact frames |
| Spin rate | OPS243-A | **Experimental** — not used for carry by default |
| Carry | Computed | RK4 trajectory with drag and Magnus |

## Start here

<div class="grid cards" markdown>

- :material-cart-outline: **[Parts list](get-started/parts.md)**

    What to buy, with purchase links and a cost summary.

- :material-cog-outline: **[Raspberry Pi setup](setup/raspberry-pi.md)**

    Install, configure, and auto-start the software.

- :material-flash-outline: **[Sound trigger wiring](build/sound-trigger.md)**

    Wire the SEN-14262 to the OPS243-A. Do this first.

- :material-angle-acute: **[IWR6843 operator guide](iwr6843/index.md)**

    Wire, flash, mount, aim, and calibrate the angle radar.

</div>

## Build order

The hardware has real prerequisites — doing these out of order means redoing
work. Order the [parts](get-started/parts.md) and start the case prints first,
then follow the **[build order](get-started/build-order.md)**: eight stages,
each with a few steps and a check, built and tested on the bench before
anything goes into the case.

## Once it's running

- **[Simulator connectors](using/simulator/index.md)** — stream shots to
  [GSPro](using/simulator/gspro.md), [OpenGolfSim](using/simulator/opengolfsim.md),
  [PAR-TEE](using/simulator/partee.md), and others.
- **[Swing speed training](using/swing-speed.md)** — club-only mode for air
  swings and speed sticks. No ball strike, no sound trigger.
- **[Cloud sync](using/cloud-sync.md)** — push filtered sessions to FlightWeb.
- **[Observability](using/observability.md)** — ship session logs to Grafana Cloud.

## Understanding the numbers

- **[Rolling buffer and spin detection](how-it-works/rolling-buffer.md)** —
  how a capture becomes a ball speed, and why spin is still experimental.
- **[Dechirped-sideband spin replay](development/spin-replay.md)** — the next-gen
  spin estimator test bench.

!!! warning "The K-LD7 angle radars are deprecated"

    The supported angle radar is the **TI IWR6843**. Don't buy K-LD7s for a new
    build — their software support is retained for existing builds only. See
    [Legacy (K-LD7)](legacy/index.md).

!!! info "The IWR6843 needs custom firmware"

    The stock TI demo doesn't expose the raw radar cube OpenFlight needs. A
    validated prebuilt image ships in `firmware/releases/`, so flashing it does
    not require the TI toolchain.
