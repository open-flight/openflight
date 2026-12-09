# OpenGolfSim

OpenFlight streams shots into [OpenGolfSim](https://opengolfsim.com/) through its
**OpenConnect plugin** (TCP **921**), which speaks the **OpenConnect V1**
protocol — so the `opengolfsim` connector reuses the same shared codec as GSPro,
just pointed at OGS and reported as "OpenGolfSim".

See the connector architecture in [README.md](https://github.com/open-flight/openflight/blob/main/README.md). This page covers
setup specific to OpenGolfSim.

## Requirements

- **OpenGolfSim desktop app** with the official
  [OpenConnect plugin](https://github.com/OpenGolfSim/ogs-plugin-openconnect)
  installed (it listens on TCP 921). The plugin's README lists the plugins
  folder for Windows and macOS.
- **Network reachability.** The machine running OpenFlight (e.g. the Raspberry
  Pi) and the PC running OpenGolfSim must be on the same LAN, and OGS's 921 must
  be reachable (mind the host firewall). You need the OpenGolfSim PC's IP.
- No account/credentials are sent by OpenFlight — the API has no auth.

## Setup

1. Install the [OpenConnect plugin](https://github.com/OpenGolfSim/ogs-plugin-openconnect)
   into OpenGolfSim's plugins folder and relaunch OGS.
2. **Find the OpenGolfSim PC's IP** (e.g. `192.168.1.60`).
3. **Configure OpenFlight.** Copy the example config if you haven't already:
   ```bash
   cp config/sim.example.json config/sim.json
   ```
   Enable the OpenGolfSim connector with the PC's IP:
   ```jsonc
   {
     "connectors": [
       { "type": "opengolfsim", "enabled": true, "host": "192.168.1.60", "port": 921 }
     ]
   }
   ```
4. **Start OpenFlight with simulator connectors on** (`--sim`, off by default):
   ```bash
   scripts/start-kiosk.sh --sim
   ```
   The header OpenGolfSim pill should turn **green**.
5. **Hit a shot.** It appears in OpenGolfSim; with debug mode on, the "Sent to
   OpenGolfSim" panel shows the values sent with measured/estimated badges.

## What gets sent

OpenConnect V1 ball data (OGS computes carry itself; club/face data isn't sent):

```json
{ "DeviceID": "OpenFlight", "Units": "Yards", "ShotNumber": 1, "APIversion": "1",
  "BallData": { "Speed": 135.0, "VLA": 11.1, "HLA": 1.2, "TotalSpin": 4800, "SpinAxis": -2.5, ... } }
```

`TotalSpin` uses the measured value when high-confidence, otherwise a per-club
model — the "Sent to OpenGolfSim" badges (debug mode) show which.

## Club sync

The OpenConnect plugin sends a `201 Player` block with the club selected in
OpenGolfSim when OpenFlight connects and again whenever the club changes.
OpenFlight applies it to its club picker and carry/spin model. No patch is
needed.

> Club sync is **one-way: OGS → OpenFlight.** OpenConnect V1 has no command for
> a device to set the club, so OpenFlight can't push its club choice to the
> sim; the sim is the source of truth.

The patch in `scripts/setup/opengolfsim/` is only for older OGS builds whose
built-in Developer API on 3111 still accepted OpenConnect. OGS 1.21.2 no
longer does.

## Troubleshooting

- **Pill stays amber (connecting / reconnecting):** OpenFlight can't reach
  `host:port`. Verify the OpenConnect plugin is installed and OGS is running, the
  IP is correct, 921 isn't firewalled, and you launched with `--sim`. ("Connecting"
  means it has never connected yet; "reconnecting" means an established
  connection dropped.)
- **Shots don't appear:** confirm OGS is on a hittable screen with the
  launch monitor shown as connected. Check `sim_send` entries in the session log.
- **First shot after connecting sometimes doesn't register:** the first shot on a
  fresh connection occasionally doesn't play in OGS while later shots do. This
  appears to depend on OpenGolfSim's screen/round state (it must be on a hittable
  screen), not on OpenFlight — OpenFlight sends the shot correctly (confirm the
  `sim_send` entry in the session log; OGS replies, e.g. `Code 200 "Club Data
  received"`). Workaround: make sure OGS is on a hittable screen before you start,
  and/or hit a throwaway first shot.
- **Club shows "DR" / doesn't follow OGS:** the plugin reports `DR` until a
  club is selected in OGS. Change the club in OGS once after connecting.

## References

- [OpenGolfSim OpenConnect plugin](https://github.com/OpenGolfSim/ogs-plugin-openconnect)
- [OpenGolfSim APIs](https://help.opengolfsim.com/desktop/apis/)
