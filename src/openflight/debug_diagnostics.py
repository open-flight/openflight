"""What the kiosk's debug panel shows about a shot and about each radar.

Two pure builders, no hardware and no server state:

``build_shot_diagnostics`` turns what the pipeline already worked out for a
shot (and until now only wrote to the log) into the rows of the panel's "Last
shot" block. It rides on the existing ``debug_shot`` event.

``build_radar_settings`` lists the sensitivity settings in force on each radar,
so the panel can say which radar a setting belongs to. It rides on the existing
``trigger_status`` event. Only what the kiosk itself set or was told is
reported; everything else is None and shows as a dash.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

from .delivery import SMASH
from .launch_monitor import MAX_SMASH_FACTOR

STATE_OK = "ok"
STATE_WARN = "warn"
STATE_BAD = "bad"
STATE_UNKNOWN = "unknown"

# The OPS buffer's impact this long or longer after the trigger means the
# trigger came early. From the 2026-12-25 studio session, paired with TrackMan
# (Workbench release studio-trackman-2026-12-25): of the triggers TrackMan
# timed as on time, 27 of 28 had the OPS impact between -21 and +11.5 ms of the
# trigger (one read +29 ms); all 11 it timed as 23-69 ms early had it at
# +24.8 ms or later. 20 ms sits in that gap.
EARLY_TRIGGER_MS = 20.0

# Share of OPS I/Q samples at the ADC rail from which the row warns. A display
# threshold only: nothing in the pipeline sets a limit. On 2026-12-25 the
# typical shot had about 1 % and the worst 37.5 %.
CLIPPED_WARN_PCT = 5.0

# rolling_buffer.types.ImpactEstimate.source when the impact was read from the
# club-to-ball speed jump in the buffer; any other source is a fallback.
_IMPACT_FROM_BUFFER = "ops_transition"

# Fire-record source of the ball-leave fallback (iwr6843.fire_record
# SOURCE_NAMES). It warns: 15 of its 16 fires on 2026-12-25 were early.
_FIRE_SOURCE_RANGE = "range"
_FIRE_SOURCE_LEAVE = "leave"

_BOARD_VERDICT_STATES = {"valid": STATE_OK, "partial": STATE_WARN, "invalid": STATE_BAD}
_MEASURED_ANGLE_SOURCES = ("radar", "camera")

# OPS243-A rolling buffer: 32 segments of 128 samples (ops243.enter_rolling_buffer_mode).
_OPS_SEGMENT_SAMPLES = 128


def _mapping(value: Any) -> Mapping:
    return value if isinstance(value, Mapping) else {}


def _number(value: Any) -> float | None:
    """A finite number, else None (bools, strings, NaN and inf included)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _integer(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _row(key: str, label: str, state: str = STATE_UNKNOWN, summary=None, detail=None) -> dict:
    return {"key": key, "label": label, "state": state, "summary": summary, "detail": detail}


def _trigger_timing_row(ops: Mapping) -> dict:
    """Where the OPS saw impact against the trigger that froze its buffer."""
    key, label = "trigger_timing", "Trigger timing"
    source = _text(ops.get("impact_source"))
    if source is None:
        return _row(key, label)
    offset_ms = _number(ops.get("impact_offset_from_trigger_ms"))
    if source != _IMPACT_FROM_BUFFER or offset_ms is None:
        reason = _text(ops.get("impact_reason"))
        return _row(
            key,
            label,
            STATE_WARN,
            "no impact found in the buffer",
            reason.replace("_", " ") if reason else None,
        )
    whole_ms = round(abs(offset_ms))
    if whole_ms == 0:
        detail = "OPS impact at the trigger"
    else:
        side = "after" if offset_ms > 0 else "before"
        detail = f"OPS impact {whole_ms} ms {side} the trigger"
    if offset_ms >= EARLY_TRIGGER_MS:
        return _row(key, label, STATE_BAD, "early", detail)
    return _row(key, label, STATE_OK, "on time", detail)


def _valid_fire_record(iwr: Mapping) -> Mapping:
    record = _mapping(iwr.get("fire_record"))
    return record if record.get("valid") else {}


def _fire_rule_row(iwr: Mapping) -> dict:
    """Which of the board's self-trigger rules fired, and its cause."""
    key, label = "fire_rule", "IWR6843 fire rule"
    record = _valid_fire_record(iwr)
    source = _text(record.get("source"))
    if source is None:
        return _row(key, label)
    cause = _text(record.get("cause"))
    detail = f"cause {cause}" if cause else None
    if source == _FIRE_SOURCE_RANGE:
        return _row(key, label, STATE_OK, source, detail)
    if source == _FIRE_SOURCE_LEAVE:
        return _row(key, label, STATE_WARN, source, detail)
    return _row(key, label, STATE_UNKNOWN, source, detail)


def _ball_seen_row(iwr: Mapping) -> dict:
    """The board's no-ball verdict: did anything leave the tee at ball speed?"""
    key, label = "ball_seen", "IWR6843 ball"
    verdict = _mapping(_mapping(iwr.get("no_ball")).get("verdict"))
    if not verdict:
        return _row(key, label)
    if not verdict.get("ready"):
        return _row(key, label, STATE_UNKNOWN, "verdict not ready", _text(verdict.get("why")))
    parts = []
    score_db = _number(verdict.get("score_db"))
    if score_db is not None:
        parts.append(f"score {score_db:.1f} dB")
    line_why = _text(verdict.get("line_why"))
    if line_why:
        parts.append(f"line {line_why}")
    detail = ", ".join(parts) or None
    if verdict.get("no_ball"):
        return _row(key, label, STATE_BAD, "no ball seen", detail)
    return _row(key, label, STATE_OK, "ball seen", detail)


def _board_angle_withheld(onboard: Mapping) -> str | None:
    """Why the board's vertical launch stayed off the shot, None when it went on.

    The same order as server._apply_onboard_metrics / _launch_angle_withheld.
    """
    if not onboard:
        return None
    if onboard.get("verdict") == "invalid":
        return "board verdict invalid"
    metric = _mapping(_mapping(onboard.get("metrics")).get("vertical_launch"))
    if metric.get("value") is None:
        return "board angle missing"
    if metric.get("implausible"):
        return "board angle implausible"
    if metric.get("fallback"):
        return "board angle from the fallback tee"
    return None


def _pi_estimator_note(iwr: Mapping) -> str | None:
    """The host LCMF estimator's result. It runs on --debug readbacks and is
    logged beside the board's numbers, never put on the shot."""
    measurement = _mapping(iwr.get("measurement"))
    status = _text(measurement.get("status"))
    if status is None:
        return None
    angle_deg = _number(measurement.get("launch_angle_deg"))
    if status.startswith("accepted") and angle_deg is not None:
        return f"Pi estimator {status} {angle_deg:.1f}° (logged only)"
    return f"Pi estimator {status}"


def _launch_angle_row(shot: Mapping, iwr: Mapping) -> dict:
    """Where the shot's vertical launch angle came from."""
    key, label = "launch_angle", "Launch angle"
    source = _text(shot.get("launch_angle_vertical_source"))
    onboard = _mapping(shot.get("iwr6843_onboard"))
    withheld = _board_angle_withheld(onboard)
    notes = []
    if source == "estimated" and withheld:
        notes.append(withheld)
    pi_note = _pi_estimator_note(iwr)
    if pi_note:
        notes.append(pi_note)
    detail = "; ".join(notes) or None
    if source is None:
        return _row(key, label, STATE_UNKNOWN, None, detail)
    if source == "estimated":
        return _row(key, label, STATE_WARN, source, detail)
    if source in _MEASURED_ANGLE_SOURCES:
        from_board = source == "radar" and bool(onboard) and withheld is None
        return _row(key, label, STATE_OK, "IWR board" if from_board else source, detail)
    return _row(key, label, STATE_UNKNOWN, "simulated" if source == "mock" else source, detail)


def _board_verdict_row(shot: Mapping) -> dict:
    """The board's own verdict on its onboard result."""
    key, label = "board_verdict", "IWR6843 board verdict"
    onboard = _mapping(shot.get("iwr6843_onboard"))
    verdict = _text(onboard.get("verdict"))
    if verdict is None:
        return _row(key, label)
    club_points = _integer(onboard.get("club_points"))
    ball_points = _integer(onboard.get("ball_points"))
    detail = None
    if club_points is not None and ball_points is not None:
        detail = f"club {club_points} pts, ball {ball_points} pts"
    return _row(key, label, _BOARD_VERDICT_STATES.get(verdict, STATE_UNKNOWN), verdict, detail)


def _clipped_pct(ops: Mapping) -> float | None:
    fraction = _number(ops.get("clipped_fraction"))
    return None if fraction is None else fraction * 100.0


def _ops_clipping_row(ops: Mapping) -> dict:
    """Share of the OPS capture's I/Q samples at the ADC rail."""
    key, label = "ops_clipping", "OPS243-A clipping"
    pct = _clipped_pct(ops)
    if pct is None:
        return _row(key, label)
    state = STATE_WARN if pct >= CLIPPED_WARN_PCT else STATE_OK
    return _row(key, label, state, f"{pct:.1f}%", "of I/Q samples at the ADC rail")


def _smash_raw(shot: Mapping) -> float | None:
    """Ball over club speed, unclamped: Shot.smash_factor hides it above 1.5."""
    ball = _number(shot.get("ball_speed_mph"))
    club = _number(shot.get("club_speed_mph"))
    if ball is None or club is None or ball <= 0 or club <= 0:
        return None
    return ball / club


def _smash_row(shot: Mapping) -> dict:
    """Ball over club speed against the limits the code already has:
    delivery.SMASH (the firmware's physical bounds: outside them doubt both
    speeds) and launch_monitor.MAX_SMASH_FACTOR (above it the kiosk shows no
    smash, the club speed having read low)."""
    key, label = "smash", "Smash"
    smash = _smash_raw(shot)
    if smash is None:
        if _number(shot.get("ball_speed_mph")) is None:
            return _row(key, label)
        return _row(key, label, STATE_UNKNOWN, None, "no club speed")
    low, high = SMASH
    if not low <= smash <= high:
        return _row(
            key,
            label,
            STATE_BAD,
            "not believable",
            f"{smash:.2f}, outside {low:g}-{high:g}: doubt both speeds",
        )
    if smash > MAX_SMASH_FACTOR:
        return _row(
            key,
            label,
            STATE_WARN,
            f"{smash:.2f}",
            f"above {MAX_SMASH_FACTOR:.2f}: not shown on the shot, club speed read low",
        )
    detail = "club speed from the IWR6843" if shot.get("club_speed_source") == "iwr6843" else None
    return _row(key, label, STATE_OK, f"{smash:.2f}", detail)


def build_shot_diagnostics(
    shot: Mapping | None,
    *,
    ops: Mapping | None = None,
    iwr: Mapping | None = None,
) -> dict:
    """The debug panel's "Last shot" rows for one shot.

    ``shot`` is the shot as the UI gets it (server.shot_to_dict). ``ops`` is
    what the rolling-buffer monitor kept of the OPS capture
    (Shot.ops_capture_debug) and ``iwr`` what the server kept of the IWR
    capture (Shot.iwr6843_capture_debug). Any of them may be missing or
    partial: without --iwr6843, in mock mode and on a failed capture most of
    it is. A row with nothing to say has state "unknown" and no summary.

    Returns ``{"rows": [...], "values": {...}}``: the rows always in the same
    order, each ``{key, label, state, summary, detail}`` with state one of
    ok / warn / bad / unknown; ``values`` holds the raw numbers behind them for
    the debug log.
    """
    shot = _mapping(shot)
    ops = _mapping(ops)
    iwr = _mapping(iwr)
    record = _valid_fire_record(iwr)
    verdict = _mapping(_mapping(iwr.get("no_ball")).get("verdict"))
    measurement = _mapping(iwr.get("measurement"))
    smash = _smash_raw(shot)
    return {
        "rows": [
            _trigger_timing_row(ops),
            _fire_rule_row(iwr),
            _ball_seen_row(iwr),
            _launch_angle_row(shot, iwr),
            _board_verdict_row(shot),
            _ops_clipping_row(ops),
            _smash_row(shot),
        ],
        "values": {
            "impact_offset_from_trigger_ms": _number(ops.get("impact_offset_from_trigger_ms")),
            "impact_source": _text(ops.get("impact_source")),
            "impact_reason": _text(ops.get("impact_reason")),
            "fire_source": _text(record.get("source")),
            "fire_cause": _text(record.get("cause")),
            "no_ball_ready": bool(verdict.get("ready")) if verdict else None,
            "no_ball": bool(verdict.get("no_ball")) if verdict else None,
            "no_ball_score_db": _number(verdict.get("score_db")),
            "no_ball_line_why": _text(verdict.get("line_why")),
            "launch_angle_source": _text(shot.get("launch_angle_vertical_source")),
            "pi_estimator_status": _text(measurement.get("status")),
            "pi_estimator_angle_deg": _number(measurement.get("launch_angle_deg")),
            "board_verdict": _text(_mapping(shot.get("iwr6843_onboard")).get("verdict")),
            "clipped_pct": _clipped_pct(ops),
            "smash_raw": None if smash is None else round(smash, 3),
        },
    }


def _ops_settings(ops: Mapping) -> dict:
    segments = _integer(ops.get("pre_trigger_segments"))
    sample_rate_ksps = _integer(ops.get("sample_rate_ksps"))
    pre_trigger_ms = None
    if segments is not None and sample_rate_ksps:
        pre_trigger_ms = round(segments * _OPS_SEGMENT_SAMPLES / sample_rate_ksps, 1)
    return {
        "connected": bool(ops.get("connected")),
        "port": _text(ops.get("port")),
        "transmit_power": _integer(ops.get("transmit_power")),
        "min_magnitude": _integer(ops.get("min_magnitude")),
        "pre_trigger_segments": segments,
        "pre_trigger_ms": pre_trigger_ms,
        "sample_rate_ksps": sample_rate_ksps,
        "trigger_source": _text(ops.get("trigger_source")),
    }


def _self_trigger_bin_and_snr(command: str) -> tuple[int | None, float | None]:
    """``triggerCfg <bin> <snr> 1`` (iwr6843.monitor.SelfTriggerConfig.command)."""
    parts = command.split()
    if len(parts) < 3 or parts[0] != "triggerCfg":
        return None, None
    try:
        snr = float(parts[2])
        return int(parts[1]), snr if math.isfinite(snr) else None
    except ValueError:
        return None, None


def _iwr_settings(iwr: Mapping) -> dict:
    enabled = bool(iwr.get("enabled"))
    settings = {
        "enabled": enabled,
        "firmware": None,
        "self_trigger": None,
        "self_trigger_bin": None,
        "self_trigger_snr": None,
        "tee_m": None,
        "ball_snr": None,
        "error": _text(iwr.get("error")),
        # Which country's radio rules are in force, also when they keep
        # the radar off. None when the server was started without it.
        "radio": dict(_mapping(iwr.get("radio"))) or None,
    }
    if not enabled:
        return settings
    command = _text(iwr.get("self_trigger"))
    settings["firmware"] = _text(_mapping(iwr.get("firmware")).get("version"))
    settings["self_trigger"] = command is not None
    if command is not None:
        settings["self_trigger_bin"], settings["self_trigger_snr"] = _self_trigger_bin_and_snr(
            command
        )
    settings["tee_m"] = _number(iwr.get("tee_slant_range_m"))
    settings["ball_snr"] = _number(iwr.get("ball_snr"))
    return settings


def build_radar_settings(*, ops: Mapping | None, iwr: Mapping | None) -> dict:
    """The sensitivity settings in force, per radar, for the debug panel.

    ``ops`` is what the server reads off the OPS243-A monitor: ``connected``,
    ``port``, the ``transmit_power`` level and ``min_magnitude`` filter the
    kiosk last sent (None when it sent none this run: the radar then keeps
    what it had), the rolling buffer's ``pre_trigger_segments`` and
    ``sample_rate_ksps``, and ``trigger_source`` (what fires the buffer).
    ``iwr`` is server.iwr6843_runtime_config. A value of the wrong type is
    reported as None rather than guessed.
    """
    return {"ops243": _ops_settings(_mapping(ops)), "iwr6843": _iwr_settings(_mapping(iwr))}


__all__ = [
    "CLIPPED_WARN_PCT",
    "EARLY_TRIGGER_MS",
    "STATE_BAD",
    "STATE_OK",
    "STATE_UNKNOWN",
    "STATE_WARN",
    "build_radar_settings",
    "build_shot_diagnostics",
]
