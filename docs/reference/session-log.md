---
icon: lucide/file-json
---

# Session Log Schema

Every session writes a JSON Lines file to
`~/openflight_sessions/session_<timestamp>.jsonl` (override with `--log-dir`,
disable with `--no-logging`).

One JSON object per line. Every entry carries at least:

```json
{"ts": "2026-08-23T14:31:07.882431", "type": "shot_detected", "...": "..."}
```

| Field | Meaning |
| --- | --- |
| `ts` | ISO 8601 local timestamp |
| `type` | Entry type, from the table below |

Everything else is type-specific and merged into the same object — entries are
flat, not nested under a payload key.

## Entry types

Written by `src/openflight/session_logger.py`.

### Session lifecycle

| Type | Written when |
| --- | --- |
| `session_start` | Session opens. Carries the session metadata block. With `--iwr6843`, `config.iwr6843.radio` says which country's radio rules are in force: `country`, `name`, `source` (`flag` or `wifi`), `status`, `group`, `profile`, `rules_version`, `tx_backoff_db`, whether the board checked the profile (`board_checked`; false on firmware before 1.2.0) and the board's `stats rf` fields (`board`). It is there also when the rules kept the IWR6843 off (`transmit` false, with the `reason`). Read from the cfg; not measured. |
| `session_end` | Session closes. Carries the summary. |
| `connection` | A radar connects — port, firmware, negotiated baud. For the IWR6843 the firmware field is a fixed label; the flashed version is in `session_start` (`config.iwr6843.firmware`). |
| `ops_clock_sync` | OPS243 clock synchronisation summary. |
| `config_change` | Runtime configuration changed, with its source. |
| `error` | An error, with optional context. |

### Shots and readings

| Type | Written when |
| --- | --- |
| `shot_detected` | A shot is measured. Ball speed, club speed, spin, angles, carry. With the IWR6843: `iwr6843_onboard` (the board's whole result packet: verdict, impact source, point counts, quality, and each metric with value, confidence and its `measured` / `implausible` / `fallback` flags), `launch_angle_vertical_source` and `launch_angle_horizontal_source` (`radar` or `estimated`), `experimental_club_path_deg` and `experimental_attack_angle_deg` with their `_status` (`onboard`), `club_speed_source` (`iwr6843` when the board filled an OPS gap), `iwr6843_ops_check` and `practice_swing`. |

### Capture data

| Type | Written when |
| --- | --- |
| `trigger_event` | Trigger accepted or rejected, with latency. `trigger_type` stays `sound` under the IWR6843 self-trigger: a self-trigger session is recognised by `session_start`'s `config.iwr6843.self_trigger`, and the rule that fired is in `iwr6843_onboard.impact_source`. |
| `rolling_buffer_capture` | Raw OPS243 I/Q samples — 4,096 each. |
| `rejected_capture` | Raw OPS243 I/Q of a trigger rejected as not a shot (`reason` as in its `trigger_event`, which it precedes). At most 200 per session; `session_end` stats count `rejected_captures_logged` and `rejected_captures_skipped`. |
| `camera_capture` | High-speed camera clip metadata and its correlated shot. |
| `iwr6843_capture` | One per shot with `--iwr6843`, whether or not a dump was saved: trigger timing (`trigger_delta_ms`), the saved dump's `capture_path` (only with `--debug` or raw uploads; otherwise null with `capture_bytes` 0), `capture_error`, the host diagnostics `measurement` and `club_path` (debug only, never on the shot), `temperature_report`, `fire_record` (which rule fired; read from the dump, so debug only), `trigger_aim` and the `no_ball` verdict. The board's result itself is on the shot: `shot_detected.iwr6843_onboard`. |
| `iwr_ops_comparison` | The board's ball and club speed against the OPS243's for one shot, and whether each agrees within a tolerance that widens as the board's confidence drops. The two are never averaged: the OPS stays the validator. |
| `late_window` | Open-flight late looks measured after the shot was published (`--iwr6843-flight range` or `course`). |
| `iwr6843_near_miss` | Swings the IWR6843's self-trigger did not fire on (firmware 1.0.7): what its rules came closest to, newest first, each with `rule`, `range_why`, `leave_why`, the club's and ball's points, bins and SNR against what was needed, and `age_ms` of armed time. `source` says what asked the board: `shot` (a shot the IWR did not capture, under `shot_number`; every swing the board holds, and an empty `records` means the radar tracked nothing), `capture` (after the capture `capture_sequence`; the swings recorded since the read before) or `stop` (the same, when the kiosk stops). `recorded` is the board's count of swings since it started. |
| `kld7_buffer` | K-LD7 frame timing and selected angle metadata (deprecated hardware). |

### Outbound and system

| Type | Written when |
| --- | --- |
| `sim_send` | A shot was forwarded to a simulator. |
| `sim_status` | Simulator connection status changed. |
| `sim_player` | Player state — target, handedness, club. |
| `power_status` | Battery and external-power status. |

## Size

Raw capture entries dominate. A session with a few hundred shots produces a
file in the tens of megabytes because `rolling_buffer_capture` stores 8,192
samples per shot. A range with neighbours' impacts adds up to about 10 MB
of `rejected_capture` entries (200 at ~52 KB).

This is deliberate — those captures are what make offline estimator work
possible without re-hitting balls. See
[spin replay](../development/spin-replay.md).

[Cloud sync](../using/cloud-sync.md) strips the raw ADC entries before upload;
that filtering is **required** by the wire contract, not optional — see the
[cloud uploader spec](cloud-uploader-spec.md).

## Querying

Locally, `jq` is usually enough:

```bash
# Every shot's ball speed
jq -r 'select(.type=="shot_detected") | .ball_speed' session_*.jsonl

# Trigger rejects and why
jq -r 'select(.type=="trigger_event" and .accepted==false)' session_*.jsonl
```

For LogQL queries against shipped logs, see
[observability](../using/observability.md#querying-session-data).

## Related

- [Observability & log shipping](../using/observability.md)
- [Cloud uploader contract](cloud-uploader-spec.md)
