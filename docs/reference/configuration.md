---
icon: lucide/file-cog
---

# Configuration Files

Settings that live in files rather than on the command line.

## `config/sim.json`

Simulator connectors. Not tracked in git — copy the example and edit:

```bash
cp config/sim.example.json config/sim.json
```

```json
{
  "connectors": [
    {
      "type": "opengolfsim",
      "enabled": false,
      "host": "127.0.0.1",
      "port": 921,
      "device_id": "OpenFlight"
    },
    {
      "type": "gspro",
      "enabled": false,
      "host": "127.0.0.1",
      "port": 921,
      "device_id": "OpenFlight",
      "units": "Yards",
      "heartbeat_interval_s": 5
    }
  ]
}
```

| Key | Meaning |
| --- | --- |
| `type` | Connector to use — `opengolfsim`, `gspro`, `partee` |
| `enabled` | Whether this connector is active |
| `host`, `port` | Where the simulator is listening |
| `device_id` | Identifier the simulator displays |
| `units` | `Yards` or `Meters` (GSPro) |
| `heartbeat_interval_s` | Keepalive cadence (GSPro) |

Enable connectors at runtime with `--sim`. See
[simulator connectors](../using/simulator/index.md).

## `~/.config/openflight/cloud.json`

Cloud sync credentials and endpoint. Mode `0600` — it holds a device token.

Created by the device-linking flow rather than by hand; see
[cloud sync](../using/cloud-sync.md#linking-a-device) and the
[wire contract](cloud-uploader-spec.md#6-config-configopenflightcloudjson-mode-0600).

## IWR6843 radar configs

`config/iwr6843_l3dump_*.cfg` — TI RF configuration matching the flashed L3
firmware. Selected with `--iwr6843-config`.

| File | Profile |
| --- | --- |
| `iwr6843_l3dump_wide_24f2ms_53bin_iq16_window_hann.cfg` | Wide, 24 frames × 2 ms, 53 bins, IQ16, Hann range window. **Default** (`DEFAULT_IWR6843_CONFIG`). |
| `iwr6843_l3dump_wide_24f3ms_53bin_iq16.cfg` | Wide, 24 frames × 3 ms, 53 bins, IQ16. Fallback to the 2 ms Hann default. |
| `iwr6843_l3dump_wide_24f3ms_53bin_iq16_window_hann.cfg`, `iwr6843_l3dump_wide_24f3ms_53bin_iq16_window_none.cfg` | The wide 3 ms profile with `captureCfg window hann` or `none` set, for comparing the range window. |
| `iwr6843_l3dump_diagnostic_24f2ms_53bin_iq16.cfg` | Diagnostic: 24 frames × 2 ms, IQ16, no range window line. For acquisition and rearm reliability checks. |
| `iwr6843_l3dump_adaptive_64f2ms_53bin_a16_window_hann.cfg` | Adaptive IQ16 at 2 ms, Hann: 64 frames (24 pre, 7 impact, 33 ball), 128 ms, 622,080 B of retained bins. Experimental; soak first. Needs the compact-format firmware. |
| `iwr6843_l3dump_adaptive_47f3ms_53bin_a16.cfg` | Adaptive IQ16 at 3 ms: 47 frames, 141 ms. Needs the compact-format firmware. |
| `iwr6843_l3dump_adaptive_36f2ms_iq16.cfg` | Superseded. Its +2-bin window shift is one board's range-bias correction. |
| `iwr6843_l3dump_dense_45f2ms_53bin_iq8.cfg` | Dense, 45 frames × 2 ms, 53 bins, IQ8, 54 ms ball phase |
| `iwr6843_l3dump_dense_36f2ms_53bin_iq8_wide_late.cfg` | Experimental dense IQ8 profile, 36 frames × 2 ms. Its cfg keeps the wide profile's late-flight window, but the kiosk places every profile's windows on the tee itself |
| `iwr6843_l3dump_dense_51f2ms_53bin_iq8.cfg` | Experimental dense IQ8 profile, 51 frames × 2 ms, 53 bins, 66 ms ball phase. Not validated against TrackMan. |
| `iwr6843_l3dump_dense_54f2ms_32prebin_iq8.cfg` | Experimental dense IQ8 profile, 54 frames × 2 ms, 32-bin pre window (53-bin impact/ball), 72 ms ball phase. Opt-in only: narrows the range the self-trigger sees before impact and may reduce trigger reliability. Not validated against TrackMan; not promoted to default until a range session confirms trigger reliability. |
| `iwr6843_l3dump_paused_24f4ms_53bin_iq16_window_hann.cfg` | **Experimental, not run on a board.** The profile for the United States, Canada, Brazil and Mexico: sweep 60.0-61.5 GHz, TX back-off 3 dB, a 1.62 ms burst every 4 ms (16.66 ms off in any 33 ms). Configured for those limits; not measured. A range bin is 11.9 cm, not 4.7 cm; the kiosk sends that to the board and aims the tee and trigger bins with it. Known limits: the firmware solves angles with the wide sweep's wavelength (about 2 % off), its thresholds were set on the wide profiles, and the `--debug` readback and the dump tools still assume 4.7 cm bins. |

All of them run on the same flashed image (the adaptive ones need it built with the compact formats) — the profile is selected at runtime, not
at flash time. See
[choosing a profile](../iwr6843/index.md#choose-a-profile).

## `config/iwr6843_calibration_reference.json`

Per-board complex array and range calibration. The kiosk loads
`--iwr6843-cal` when given, else this board's own
`~/.config/openflight/iwr6843_calibration.json` when it has been measured
(written by the [azimuth calibration](../iwr6843/azimuth-check.md)), else this
shipped reference. It sends the calibration to the board at every start
(`trackCfg cal`, `elem` and `fitGeom`), because the board's own fit is what
puts the angles on the shot.

| Key | Meaning |
| --- | --- |
| `range_scale`, `range_offset_m`, `range_bias_const_m` | Range correction |
| `elem_phase_rad` | Per-element phase correction, 8 elements |
| `elem_gain` | Per-element gain correction, 8 elements |
| `convention` | How the correction is applied to the array |
| `azimuth_offset_rad` | The board's lateral zero, fitted by the azimuth calibration |
| `tilt_deg` | Mount tilt; `--iwr6843-tilt-deg` or a saved phone calibration overrides it |
| `radar_height_m` | Antenna-centre height; `--iwr6843-radar-height-m` overrides it |
| `array_depth_m` | Optional. Depth of the antenna array behind the enclosure front, added to the tee and net tapes; `--iwr6843-array-depth-m` overrides it |
| `range_correction_m` | Optional. This rig's measured range correction for the self-trigger's aim; `--iwr6843-range-correction-m` overrides it |

The shipped file is a **validated starting point**, not a guarantee — per-board
calibration may be required.

## `config/alloy.alloy`

Grafana Alloy pipeline for shipping session logs. See
[observability](../using/observability.md).

## `config/credentials.env.example`

Template for Grafana Cloud credentials. Copy to `credentials.env` — which is
gitignored — and fill in.

## Related

- [CLI flags](cli.md)
- [Constants](constants.md)
