# Battery Monitoring

OpenFlight can display battery percentage, external-power state, and low-battery
warnings when a supported UPS provider is selected. Monitoring is disabled by
default and is read-only: OpenFlight does not change charging behavior or shut
down Linux automatically. A separate, optional
[low-battery shutdown](../build/battery.md#low-battery-shutdown) service can
power the Pi off before the cells run flat.

## Supported Providers

| Provider | CLI value | Hardware | Setup guide |
|---|---|---|---|
| Geekworm | `geekworm` | X1202 and X1206 | [Geekworm X1202/X1206](../build/battery.md) |
| Simulated | `mock` | None: cycles through every power state for testing the UI and phone apps | [Simulating hardware](../ios-ble.md#simulating-hardware-on-a-pi-without-it) |

Start OpenFlight with an installed provider:

```bash
scripts/start-kiosk.sh --battery geekworm
```

The `--battery` argument is intentionally explicit. When it is absent,
OpenFlight does not probe UPS hardware and does not show the battery UI.

## Implementation

Battery support is split into generic monitoring and hardware providers:

```text
CLI provider selection
        |
        v
PowerReader factory --> Linux power_supply reader
        |                       |
        | unavailable           | PowerSample
        v                       v
Provider reader ----------> PowerMonitor --> WebSocket UI
                                      `--> session JSONL
```

Every provider implements the `PowerReader` contract and returns the common
`PowerSample` fields:

- Battery percentage
- Battery voltage
- External-power availability

The factory first uses standard Linux devices under `/sys/class/power_supply`
when the installed kernel driver exposes both a battery and mains supply. It
falls back to the selected provider's direct hardware reader when native Linux
telemetry is unavailable.

The generic `PowerMonitor` owns polling, retry, state classification, UI
publication, and throttled session logging. Hardware readers do not implement
warnings or shutdown policy.

## UI And Logging

The UI reports plugged-in, on-battery, low, critical, and unavailable states.
Warnings at 20% and 10% are dismissible and appear only while discharging.

![OpenFlight showing a plugged-in battery at 78%](images/openflight-battery-status.jpg)

### Indicator States

| Plugged in | On battery | Low | Critical | Unavailable |
|---|---|---|---|---|
| ![Plugged in at 78%](images/battery-icon-plugged-in.jpg) | ![On battery at 64%](images/battery-icon-on-battery.jpg) | ![Low battery at 20%](images/battery-icon-low.jpg) | ![Critical battery at 10%](images/battery-icon-critical.jpg) | ![Battery telemetry unavailable](images/battery-icon-unavailable.jpg) |

### Warning Dialogs

| Low battery | Critically low battery |
|---|---|
| ![Dismissible low-battery warning at 20%](images/battery-alert-low.jpg) | ![Dismissible critical-battery warning at 10%](images/battery-alert-critical.jpg) |

> [!WARNING]
> **Do not charge lithium-ion cells below 0 °C (32 °F).** Charging below
> freezing plates metallic lithium onto the anode, which permanently reduces
> capacity and can make the cell unsafe. When a low-battery warning appears on a
> cold day, bring the launch monitor indoors, or let it warm above freezing,
> before connecting external power. See the
> [UPS cell warnings](../build/battery.md#choose-a-board).

Session logs contain `power_status` records with the provider, percentage,
voltage, external-power state, availability, timestamp, and any read error.
The session-start configuration also records the selected provider.

## Raspberry Pi Taskbar Compatibility

Raspberry Pi's `wfplug-batt` taskbar plugin reads a battery driver's
standard `capacity` value from version 1.12
([raspberrypi-ui/pplug-batt#17](https://github.com/raspberrypi-ui/pplug-batt/pull/17)),
and takes the charging icon from the battery's `status`. An up-to-date
Raspberry Pi OS needs no OpenFlight package for it.

![Raspberry Pi desktop showing the taskbar battery indicator](images/raspberry-pi-taskbar.png)

The plugin affects only the Raspberry Pi desktop; OpenFlight's UI reads the
same Linux telemetry directly.

## Adding A Provider

Add hardware integrations under `src/openflight/power/providers/`, register the
provider name and reader in `src/openflight/power/factory.py`, and add focused
reader and factory tests. Provider-specific Pi provisioning belongs under
`scripts/battery/<provider>/`, with its operator guide under `docs/battery/`.

Keep provider readers read-only. Controlled shutdown stays a separate policy
that first stops OpenFlight cleanly, asks Linux to halt, and only then allows
the UPS to remove Pi power. `scripts/battery/battery_guard.sh` is that policy;
it reads the standard `/sys/class/power_supply` devices, so a new provider
whose kernel driver exposes them needs no changes there.
