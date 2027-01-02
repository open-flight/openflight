"""The setup written next to a session's IWR6843 dumps (#383).

A ``.l3dump`` holds raw I/Q, not the setup it was recorded on. Replaying it
correctly needs the tee and net tapes, the array depth, the mount heights and
tilt, the cfg, the calibration file, the firmware versions and the trigger
settings. The session JSONL's ``session_start`` holds most of that, but the
dump folder is shared by every session and the calibration file can change
after the session. So each session that saves dumps also writes
``manifest_<session_id>.json`` beside them, with copies of the calibration
JSON and the cfg, and a list of the values that were defaults rather than
measured.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Sequence

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1

# Geometry keys copied from the IWR6843 runtime config.
_GEOMETRY_KEYS = (
    "tee_slant_range_m",
    "net_range_m",
    "array_depth_m",
    "array_depth_source",
    "radar_height_m",
    "ball_height_m",
    "tilt_deg",
    "tilt_source",
    "azimuth_offset_deg",
)

# Trigger, tracker and capture settings copied from the IWR6843 runtime config.
_IWR6843_KEYS = (
    "firmware",
    "port",
    "self_trigger",
    "trigger_aim",
    "follow_lead_bins",
    "tee_band_bins",
    "ball_snr",
    "veto_no_ball",
    "flight",
    "tx_order",
    "capture_format",
    "onboard_tracking",
    "full_capture",
    "ball_detector",
    "board_calibration",
    "radio",
    "config",
    "calibration",
    "output_dir",
)


def _not_measured(iwr6843: dict[str, Any]) -> list[str]:
    """The geometry values that are defaults, not measurements of this setup."""
    missing = []
    if iwr6843.get("array_depth_source") in (None, "default"):
        missing.append("array_depth_m")
    if iwr6843.get("radar_height_m") is None:
        missing.append("radar_height_m")
    # The calibration file's tilt is the reference board's unless someone
    # measured this mount and passed it, or saved it from the phone.
    if iwr6843.get("tilt_source") not in ("command_line", "ios_companion"):
        missing.append("tilt_deg")
    aim = iwr6843.get("trigger_aim") or {}
    if aim and aim.get("range_correction_m") is None:
        missing.append("range_correction_m")
    return missing


def _read_text(path: Any) -> str | None:
    if not path:
        return None
    try:
        return Path(path).expanduser().read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        logger.warning("[MANIFEST] Could not read %s: %s", path, error)
        return None


def _read_json(path: Any) -> Any:
    text = _read_text(path)
    if text is None:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError as error:
        logger.warning("[MANIFEST] %s is not JSON: %s", path, error)
        return None


def git_commit(repo_dir: Path | None = None) -> str | None:
    """The checkout's HEAD commit, or None (no git, not a checkout, too slow)."""
    cwd = repo_dir if repo_dir is not None else Path(__file__).resolve().parent
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def build_capture_manifest(
    *,
    session_id: str,
    session_log: Path | str | None,
    app_version: str,
    git_commit: str | None,  # pylint: disable=redefined-outer-name
    argv: Sequence[str],
    iwr6843: dict[str, Any],
    ops: dict[str, Any] | None,
) -> dict[str, Any]:
    """The manifest for one session, from the IWR6843 runtime config."""
    calibration_file = _read_json(iwr6843.get("calibration"))
    cfg = _read_text(iwr6843.get("config"))
    unreadable = [
        name
        for name, key, value in (
            ("calibration_file", "calibration", calibration_file),
            ("iwr6843_cfg", "config", cfg),
        )
        if iwr6843.get(key) and value is None
    ]
    return {
        "schema_version": SCHEMA_VERSION,
        "session_id": session_id,
        "session_log": None if session_log is None else str(session_log),
        "openflight": {
            "version": app_version,
            "git_commit": git_commit,
            "argv": list(argv),
        },
        "geometry": {key: iwr6843.get(key) for key in _GEOMETRY_KEYS},
        "not_measured": _not_measured(iwr6843),
        "iwr6843": {key: iwr6843.get(key) for key in _IWR6843_KEYS},
        "ops243": dict(ops) if ops else None,
        "calibration_file": calibration_file,
        "iwr6843_cfg": cfg,
        "unreadable": unreadable,
    }


def write_capture_manifest(directory: Path | str, manifest: dict[str, Any]) -> Path:
    """Write ``manifest_<session_id>.json`` into ``directory``, all or nothing."""
    directory = Path(directory).expanduser()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"manifest_{manifest['session_id']}.json"
    handle, temp = tempfile.mkstemp(dir=directory, prefix=".manifest-", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            json.dump(manifest, file, indent=2, sort_keys=False)
            file.write("\n")
        os.replace(temp, path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise
    return path
