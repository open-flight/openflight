# 1. Set Up The Pi

Install Raspberry Pi OS and OpenFlight, and check the screen works. Nothing
else is connected yet.

**You need:** the Raspberry Pi 5, a microSD card, the official 27 W USB-C
supply, the Touch Display 2 with its 200 mm ribbon and two female/male jumpers,
and another computer.

Power the Pi from the 27 W supply for the whole bench build, even if it will
finally run on a UPS or the DC module. Those go in at
[stage 5](final-power.md), once the wiring is done.

## Install Raspberry Pi OS

Flash the card and enable SSH as described in
[Install Raspberry Pi OS](../../setup/raspberry-pi.md#1-install-raspberry-pi-os-and-dependencies),
then connect to the Pi over SSH. No screen is needed.

Install the build dependencies:

--8<-- "setup/raspberry-pi.md:pi-apt-deps"

Install Node.js 22, which the UI needs:

--8<-- "setup/raspberry-pi.md:pi-node"

## Install OpenFlight

Clone OpenFlight and run the setup script with `--deps-only`:

```bash
cd ~
git clone https://github.com/open-flight/openflight.git
cd openflight
./scripts/setup/setup.sh --deps-only
```

That installs everything and skips the script's questions about hardware,
auto-start and the rest. Nothing else is connected yet, and you run the full
script once, at [stage 8](software.md), when everything is. Afterwards, open a
new terminal so your shell picks up the new `PATH`, and go back to the
OpenFlight folder. Every command in this walkthrough runs from there,
including after a reboot:

```bash
cd ~/openflight
```

**Check:** the server starts in mock mode:

```bash
./scripts/start-kiosk.sh --mock
```

The screen is not connected yet, so open the UI from your other computer, at
`http://<hostname>.local:8080`, using the hostname you set when you flashed the
card. Stop the server with Ctrl+C.

## Test the screen

Shut the Pi down, then
[connect the Touch Display 2](../../setup/raspberry-pi.md#connect-the-touch-display-2)
and power it back on. Come back here once it shows the desktop.

[Rotate it to landscape](../../setup/raspberry-pi.md#rotate-the-touch-display-2),
then come back here. Shut down and disconnect the screen again for the rest of
the bench build. It goes back on at [stage 6](case.md), and the rotation
setting stays.

**Check:** the screen shows the desktop in landscape and responds to touch.

!!! abstract "Where things stand"

    - **Power:** the 27 W supply.
    - **Connected:** nothing. The screen has been tested and disconnected again.
    - **Software:** Raspberry Pi OS and OpenFlight installed, and the screen's
      landscape rotation set. No hardware configured.
    - **Works:** mock mode.

**Next: [2. Sound trigger and OPS243](trigger-and-ops.md)**
