---
icon: lucide/wrench
---

# IWR6843 Troubleshooting

Start with the symptom shown in the terminal. Avoid changing estimator settings
until power, ports, firmware, config, and geometry are verified.

| Symptom | Likely cause | Action |
|---|---|---|
| `no IWR6843 CLI found` | Wrong USB interface, board still in flash mode, missing functional RESET, stale serial owner, or unstable power | Set functional switches, press RESET, verify interface `00`, stop serial processes, then retry with explicit `--iwr6843-port` |
| `IWR6843 not started: no country` in the log, and "TI radar off" on the kiosk | The IWR6843's radio settings depend on the country, and none is set | Set the Raspberry Pi's Wi-Fi country (`sudo raspi-config nonint do_wifi_country SE`, or `raspi-config` > Localisation Options > WLAN Country) and restart, or start with `--iwr6843-country SE`. Ball speed works meanwhile |
| "TI radar off: no setting fits ..." | The country's rule for 60 GHz radars does not fit any setting of this board, or it has not been read | Nothing to change on the kiosk; the OPS243 keeps working |
| `GPIO busy` | Another kiosk or calibration process owns BCM17 | Stop the old process; use `pgrep -af` and `sudo fuser -v /dev/gpiochip*` to locate it |
| `captureFormat` or `phaseCaptureCfg` rejected | Older firmware is flashed | Flash the configurable release, reset in functional mode, and retry with the default profile |
| Bootloader probe returns no response | Wrong CP2105 port or RESET occurred before the script opened UART | Use Enhanced/UARTA, rerun the probe, type `READY`, then RESET only when prompted |
| Flash fails after `Erasing existing SFLASH` | Transfer was interrupted after the old image was erased | Leave the board in flash mode and rerun the complete flash; the ROM bootloader is still available |
| Server starts only after unplugging TI | Board was not reset cleanly, a prior dump was still streaming, or USB/power wedged | Stop the old process, press RESET in functional mode, wait for the port, then reconnect USB only if needed |
| `short IWR6843 dump` | Interrupted UART transfer, process shutdown during dump, or wrong firmware format | Let the active dump finish, restart, and confirm about 733,800 to 734,400 bytes for wide on firmware 1.0.6 or later (the 732,812 bytes of samples, a clutter map of 12 bytes plus 9 per bin, and the 980-byte fire record). The dense profiles are about 687,000 and 550,000 bytes plus the same two blocks |
| Dense `stats` accumulates `hwa_missed` or `iq8_overrun` | The 2 ms processing budget is not being sustained | Stop using the capture for measurements, reset, and return to the wide profile while investigating |
| Clap produces `rejected_by_ball_tracker` in a `--debug` log | A clap has no moving ball range track. This is the host's LCMF estimate, which runs only on `--debug` readbacks and is logged, not shown | Expected for trigger testing; confirm the dump completed, then hit a ball |
| `rejected_track_quality` | A ball-like track was found but it was too thin, noisy, inconsistent, or net-contaminated | Verify geometry and aim; inspect the debug dump before relaxing acceptance gates |
| `rejected_missing_tdm_sign` | The ball track was usable, but the TX timing evidence did not resolve a trustworthy correction sign | Keep the estimated UI angle, inspect the debug dump, and verify signal quality before changing gates |
| All UI angles are estimated | The board gave no result (a sound-trigger build, or the shot did not reach its result), the verdict was invalid, or the launch angle was withheld | Check the `IWR6843 onboard` log line and `iwr6843_onboard` on the shot. The `rejected_*` rows above are the host's LCMF estimate in `--debug` logs; the shot's angles are the board's |
| OPS reports no data | Wrong OPS port, missing power, WiFi OPS connected through unsupported receive-only J3 UART, or non-WiFi UART wired incorrectly | For a WiFi OPS use the externally powered USB hub; otherwise verify `/dev/ttyAMA0`, power, shared ground, and crossed TX/RX |
| Either radar disconnects when both run | Insufficient USB power or unstable cabling | Use OPS GPIO power or a hub with its own external supply; verify the hub supply is connected and sized for both radars |
| Angles are consistently shifted | Tilt, antenna orientation, radar height, ball height, or tee distance is wrong | Re-measure all geometry from the antenna center and common floor reference |
| Dump file is missing from the session | OpenFlight was not launched with `--debug` | Re-run in debug mode when raw capture retention is required |

If the firmware itself must be rebuilt rather than flashed from the checked-in
binary, continue with the [firmware developer guide](../development/firmware.md).
