#!/usr/bin/env python3
"""Replay one shot through saved raw OPS, optional IWR, and recorded camera stages."""
# ruff: noqa: E402

from __future__ import annotations

import argparse
import base64
import copy
import hashlib
import json
import os
import re
import sys
import tempfile
from dataclasses import asdict
from pathlib import Path, PurePosixPath, PureWindowsPath

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

import numpy as np

from openflight import rig_geometry
from openflight.camera.fusion_processing import process_camera_fusion
from openflight.camera.geometry_contract import geometry_fingerprint
from openflight.clubs import ClubType
from openflight.iwr6843.club import ClubWindowPolicy
from openflight.iwr6843.launch_range import LaunchRangePrior
from openflight.iwr6843.lcmf import antenna_layout
from openflight.iwr6843.monitor import tx_order_from_config
from openflight.iwr6843.replay import build_replay_calibration
from openflight.iwr6843.runtime import camera_horizontal_input
from openflight.measured_speed_projection import evaluate_measured_projection_total_speed
from openflight.moving_range_replay import (
    replay_moving_camera_iwr_anchor,
    replay_moving_iwr_range,
)
from openflight.raw_radar_replay import (
    benchmark_candidate_from_raw_replays,
    load_session_events,
    locate_recorded_capture,
    read_recorded_iwr,
    replay_iwr_shot_bytes,
    replay_ops_capture,
    session_shot_events,
)
from openflight.rolling_buffer.processor import RollingBufferProcessor
from openflight.runtime_provenance_export import source_content_manifest_sha256

try:
    from scripts.analysis.replay_camera_fusion import replay_frozen_shot
except ModuleNotFoundError:  # Direct execution places scripts/analysis first on sys.path.
    from replay_camera_fusion import replay_frozen_shot


def _one(events, event_type):
    matches = [event for event in events if event.get("type") == event_type]
    if len(matches) != 1:
        raise ValueError(f"expected exactly one {event_type} for the shot, found {len(matches)}")
    return matches[0]


def _is_sha256(value) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _antenna_layout_record(calibration) -> dict | None:
    """Where LCMF placed the antennas for this replay; None when it cannot say.

    A description only: an artifact must not fail for want of it.
    """
    try:
        return antenna_layout(calibration).as_dict()
    except (AttributeError, ValueError):
        return None


def _mapping(value) -> dict:
    return value if isinstance(value, dict) else {}


def _recorded_path(value: str):
    return PureWindowsPath(value) if "\\" in value else PurePosixPath(value)


def _session_location(session_start) -> tuple[str | None, str]:
    output_dir = _mapping(_mapping(session_start.get("config")).get("camera_capture")).get(
        "output_dir"
    )
    if isinstance(output_dir, str) and output_dir:
        path = _recorded_path(output_dir)
        if path.name == "camera" and path.parent.name:
            return path.parent.name, "session_start.config.camera_capture.output_dir location"
    return None, "session_start records no camera output location"


def _rig_geometry_hash(session_start) -> tuple[str | None, str]:
    snapshot = _mapping(_mapping(session_start.get("config")).get("rig_geometry")).get("snapshot")
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("parameters"), dict):
        return None, "session_start records no rig geometry snapshot"
    try:
        fingerprint = rig_geometry.geometry_fingerprint(snapshot["parameters"])
    except (TypeError, ValueError) as error:
        return None, f"rig geometry snapshot is invalid: {error}"
    if snapshot.get("sha256") != fingerprint:
        return None, "rig geometry snapshot hash does not match its parameters"
    return fingerprint, "session_start.config.rig_geometry.snapshot"


def _applied_controls(camera_event, session_dir: Path) -> tuple[float | None, float | None, str]:
    try:
        capture, _resolution = locate_recorded_capture(camera_event["capture_path"], session_dir)
        if capture.is_dir():
            capture = capture / "frames.npz"
        with np.load(capture, allow_pickle=False) as frames:
            exposure = np.asarray(frames["exposure_us"], dtype=float)
            gain = np.asarray(frames["analogue_gain"], dtype=float)
    except (FileNotFoundError, KeyError, OSError, ValueError) as error:
        return None, None, f"applied camera controls unreadable: {error}"
    if not exposure.size or not gain.size:
        return None, None, "capture records no per-frame exposure or gain"
    return (
        float(np.median(exposure)),
        float(np.median(gain)),
        "frames.npz exposure_us/analogue_gain (median of per-frame applied values)",
    )


def _source_identity(session_start, events, session_dir: Path) -> tuple[dict, dict]:
    """Identity recorded for this shot's evidence, and where each value came from.

    A value is null only when the session did not record it; the evidence map
    says why.
    """
    runtime = _mapping(session_start.get("runtime_provenance"))
    snapshot = _mapping(runtime.get("source_snapshot"))
    content_hash = snapshot.get("content_manifest_sha256")
    snapshot_hash = snapshot.get("sha256")
    if not (
        snapshot.get("status") == "preserved"
        and _is_sha256(content_hash)
        and _is_sha256(snapshot_hash)
    ):
        content_hash = None
        snapshot_hash = None
    arm_id, arm_source = _session_location(session_start)
    rig_hash, rig_source = _rig_geometry_hash(session_start)
    camera_events = [
        event
        for event in events
        if event.get("type") == "camera_capture" and not event.get("capture_error")
    ]
    setup_hash = placement_warned = exposure_us = gain = None
    if len(camera_events) == 1:
        trigger = _mapping(_mapping(camera_events[0].get("metadata")).get("tester_setup"))
        setup_hash = trigger.get("config_hash") if _is_sha256(trigger.get("config_hash")) else None
        setup_source = (
            "camera_capture.metadata.tester_setup.config_hash"
            if setup_hash
            else "camera capture recorded no tester setup hash"
        )
        guard = _mapping(
            _mapping(_mapping(trigger.get("observations")).get("lis3dh")).get("placement_guard")
        )
        placement_warned = guard.get("warned") if isinstance(guard.get("warned"), bool) else None
        placement_source = (
            "camera_capture.metadata.tester_setup.observations.lis3dh.placement_guard.warned"
            if placement_warned is not None
            else "camera capture recorded no placement guard"
        )
        exposure_us, gain, controls_source = _applied_controls(camera_events[0], session_dir)
    else:
        reason = (
            "shot has no successful camera capture"
            if not camera_events
            else "shot has more than one successful camera capture"
        )
        setup_source = placement_source = controls_source = reason
    identity = {
        "arm_id": arm_id,
        "rig_geometry_sha256": rig_hash,
        "capture_exposure_us": exposure_us,
        "capture_gain": gain,
        "captured_software_content_sha256": content_hash,
        "setup_config_hash": setup_hash,
        "placement_warned": placement_warned,
        "runtime_source_snapshot_status": snapshot.get("status"),
        "runtime_source_snapshot_sha256": snapshot_hash,
    }
    evidence = {
        "arm_id": arm_source,
        "rig_geometry_sha256": rig_source,
        "capture_exposure_us": controls_source,
        "capture_gain": controls_source,
        "setup_config_hash": setup_source,
        "placement_warned": placement_source,
    }
    return identity, evidence


def _replay_software_content_sha256() -> tuple[str | None, str]:
    """The same allowlisted content hash a capture session snapshots, when available."""
    try:
        return source_content_manifest_sha256(), (
            "allowlisted repository source and config on disk at replay time, keyed by "
            "repository-relative path; already-imported module bytes may differ"
        )
    except (OSError, ValueError) as error:
        return None, f"replay source content unavailable: {error}"


def _portable(path, root: Path | None) -> str:
    """Report a path relative to ``root`` when one is given, else as resolved."""
    resolved = Path(path).resolve()
    if root is None:
        return str(resolved)
    try:
        return resolved.relative_to(root.resolve()).as_posix()
    except ValueError:
        return resolved.name


def _recorded_ops_inputs(events, args) -> tuple[int | None, str | None, dict]:
    """Sample rate and club from the capture's recorded processor config unless overridden."""
    capture = next((e for e in events if e.get("type") == "rolling_buffer_capture"), {})
    recorded = _mapping(capture.get("processor_config"))
    shot = next((e for e in events if e.get("type") == "shot_detected"), {})
    rate = args.ops_sample_rate_hz
    rate_source = "operator_argument"
    if rate is None:
        rate = recorded.get("sample_rate_hz")
        rate_source = (
            "rolling_buffer_capture.processor_config.sample_rate_hz" if rate is not None else None
        )
    club = args.club
    club_source = "operator_argument"
    if club is None:
        club = recorded.get("club_type") or shot.get("club")
        club_source = (
            "rolling_buffer_capture.processor_config.club_type"
            if recorded.get("club_type")
            else "shot_detected.club"
            if club
            else None
        )
    return rate, club, {"ops_sample_rate_hz": rate_source, "club": club_source}


def _saved_iwr_raw(events, session_dir: Path):
    """Load the one saved IWR dump without depending on canonical calibration replay."""
    matches = [event for event in events if event.get("type") == "iwr6843_capture"]
    if len(matches) != 1:
        return {}, None, None, None, f"expected exactly one iwr6843_capture, found {len(matches)}"
    event = matches[0]
    partial = event.get("partial_capture")
    if isinstance(partial, dict) and partial.get("bytes"):
        # the bytes of a transfer that failed: kept for diagnosis, never replayed
        return (
            event,
            None,
            None,
            None,
            (
                f"IWR capture is incomplete: {partial['bytes']} of "
                f"{partial.get('expected_bytes') or 'unknown'} bytes kept as a partial dump"
            ),
        )
    if event.get("capture_error"):
        return event, None, None, None, "IWR capture event records a capture error"
    try:
        path, resolution, raw = read_recorded_iwr(event, events, session_dir)
    except (FileNotFoundError, OSError, TypeError, ValueError) as error:
        return event, None, None, None, f"saved IWR dump is unreadable: {error}"
    if not raw:
        return event, path, resolution, None, "saved IWR dump is empty"
    return event, path, resolution, raw, None


def replay(args, *, frozen_session=None) -> dict:
    """Run requested stages while preserving every stage failure."""
    session_hash, events = session_shot_events(
        args.session, args.shot, frozen_session=frozen_session
    )
    iwr_measurement = None
    full_iwr_inputs = None
    iwr_club_path = None
    moving_iwr_series = None
    camera_context = None
    camera_archive = None
    camera_unavailable_reason = None
    session_start = _one(events, "session_start")
    shot_event = next((event for event in events if event.get("type") == "shot_detected"), {})
    session_dir = args.session.resolve().parent
    path_root = getattr(args, "path_root", None)
    identity, identity_evidence = _source_identity(session_start, events, session_dir)
    software_hash, software_limitation = _replay_software_content_sha256()
    sample_rate_hz, club, input_sources = _recorded_ops_inputs(events, args)
    report = {
        "schema_version": 1,
        "session_file": _portable(args.session, path_root),
        "session_sha256": session_hash,
        "session_uuid": session_start["session_uuid"],
        "session_started_at": session_start.get("started_at_utc"),
        "source_identity": {
            **identity,
            "replay_software_content_sha256": software_hash,
            "replay_software_identity_limitation": software_limitation,
        },
        "source_identity_evidence": identity_evidence,
        "replay_inputs": {
            "ops_sample_rate_hz": sample_rate_hz,
            "club": club,
            "sources": input_sources,
        },
        "shot_number": args.shot,
        "equivalence_claim": "none_unless_each_stage_is_eligible",
        "stages": {},
        "input_paths": [],
    }
    for event in events:
        if event.get("type") in {"iwr6843_capture", "camera_capture"} and isinstance(
            event.get("capture_path"), str
        ):
            try:
                source, _resolution = locate_recorded_capture(event["capture_path"], session_dir)
            except (FileNotFoundError, ValueError):
                continue
            report["input_paths"].append(_portable(source, path_root))
    try:
        if sample_rate_hz is None or club is None:
            raise ValueError(
                "the capture records no OPS sample rate or club; pass --ops-sample-rate-hz "
                "and --club"
            )
        report["stages"]["ops"] = replay_ops_capture(
            _one(events, "rolling_buffer_capture"),
            sample_rate_hz=sample_rate_hz,
            club_type=ClubType(club),
        )
    except Exception as error:  # stage failures belong in the artifact
        report["stages"]["ops"] = {
            "status": "error",
            "error": f"{type(error).__name__}: {error}",
        }
    if args.projection_manifest:
        try:
            manifest_bytes = args.projection_manifest.read_bytes()
            manifest = json.loads(manifest_bytes)
            if not isinstance(manifest, dict):
                raise ValueError("projection manifest must be a JSON object")
            readings = report["stages"]["ops"].get("overlapping_readings")
            index = manifest.pop("reading_index", None)
            if isinstance(index, bool) or not isinstance(index, int):
                raise ValueError("projection reading_index must be an integer")
            if not isinstance(readings, list) or not 0 <= index < len(readings):
                raise ValueError("projection reading_index is outside replayed OPS readings")
            reading = readings[index]
            if (
                manifest.pop("expected_speed_mph", None) != reading["speed_mph"]
                or manifest.pop("expected_timestamp_ms", None) != reading["timestamp_ms"]
            ):
                raise ValueError("projection manifest does not match the selected OPS reading")
            session_start = _one(events, "session_start")
            session_uuid = session_start["session_uuid"]
            if manifest.pop("session_uuid", None) != session_uuid:
                raise ValueError("projection manifest session_uuid does not match the session")
            if manifest.pop("shot_number", None) != args.shot:
                raise ValueError(
                    "projection manifest shot_number does not match the requested shot"
                )
            ops_hash = report["stages"]["ops"]["canonical_capture_payload_sha256"]
            if manifest.pop("ops_capture_payload_sha256", None) != ops_hash:
                raise ValueError("projection manifest does not match the replayed OPS capture")
            origin_ns = manifest.pop("ops_capture_origin_ns", None)
            if isinstance(origin_ns, bool) or not isinstance(origin_ns, int):
                raise ValueError("projection manifest needs an integer OPS capture origin")
            window_ns = round(RollingBufferProcessor.WINDOW_SIZE / sample_rate_hz * 1_000_000_000)
            window_start_ns = origin_ns + round(reading["timestamp_ms"] * 1_000_000)
            window_end_ns = window_start_ns + window_ns
            center_ns = window_start_ns + window_ns // 2
            manifest["ops_radial_speed_mph"] = reading["speed_mph"]
            manifest["shot_id"] = f"{session_uuid}:{args.shot}"
            manifest["direction_shot_id"] = manifest["shot_id"]
            manifest["radial_observed_at_ns"] = center_ns
            manifest["radial_window_start_ns"] = window_start_ns
            manifest["radial_window_end_ns"] = window_end_ns
            manifest["radial_quantity"] = "fft_window_center_radial_speed"
            report["stages"]["measured_total_speed_candidate"] = {
                "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
                "reading_index": index,
                "selected_reading": reading,
                "time_mapping": {
                    "status": "operator_declared_common_clock_origin",
                    "ops_capture_origin_ns": origin_ns,
                    "window_size_samples": RollingBufferProcessor.WINDOW_SIZE,
                    "sample_rate_hz": sample_rate_hz,
                    "derived_window_start_ns": window_start_ns,
                    "derived_window_end_ns": window_end_ns,
                    "derived_center_ns": center_ns,
                    "limitation": "This mapping is an operator assertion, not a hardware timing validation.",
                },
                "candidate": evaluate_measured_projection_total_speed(**manifest),
            }
        except Exception as error:
            report["stages"]["measured_total_speed_candidate"] = {
                "status": "error",
                "error": f"{type(error).__name__}: {error}",
            }
    else:
        report["stages"]["measured_total_speed_candidate"] = {"status": "not_requested"}
    iwr_capture_event = {}
    iwr_capture_path = iwr_capture_resolution = iwr_raw = None
    iwr_load_error = None
    if args.iwr or args.iwr_calibration:
        (
            iwr_capture_event,
            iwr_capture_path,
            iwr_capture_resolution,
            iwr_raw,
            iwr_load_error,
        ) = _saved_iwr_raw(events, session_dir)
    if args.iwr or args.iwr_calibration:
        try:
            capture_event = iwr_capture_event
            if iwr_load_error:
                raise ValueError(iwr_load_error)
            if args.iwr_runtime_config:
                runtime_bytes = args.iwr_runtime_config.read_bytes()
                runtime_config = json.loads(runtime_bytes)
                runtime_config_source = "explicit_file_override"
            else:
                runtime_config = capture_event.get("runtime_config")
                runtime_bytes = json.dumps(
                    runtime_config, sort_keys=True, separators=(",", ":"), allow_nan=False
                ).encode("utf-8")
                runtime_config_source = "recorded_per_shot_snapshot"
            if not isinstance(runtime_config, dict):
                raise ValueError(
                    "IWR runtime config is absent; supply --iwr-runtime-config for a legacy capture"
                )
            recorded_runtime_hash = capture_event.get("runtime_config_sha256")
            embedded_runtime_hash = runtime_config.get("sha256")
            unhashed_runtime = dict(runtime_config)
            unhashed_runtime.pop("sha256", None)
            canonical_runtime_hash = hashlib.sha256(
                json.dumps(
                    unhashed_runtime, sort_keys=True, separators=(",", ":"), allow_nan=False
                ).encode("utf-8")
            ).hexdigest()
            if (
                recorded_runtime_hash is not None
                and recorded_runtime_hash != canonical_runtime_hash
            ):
                raise ValueError("recorded IWR runtime config hash mismatch")
            if (
                embedded_runtime_hash is not None
                and embedded_runtime_hash != canonical_runtime_hash
            ):
                raise ValueError("embedded IWR runtime config hash mismatch")
            calibration_snapshot = runtime_config.get("calibration")
            radar_snapshot = runtime_config.get("radar_config")
            per_shot_inputs = runtime_config.get("per_shot_inputs")
            effective = None
            if args.iwr_calibration:
                calibration_bytes = args.iwr_calibration.read_bytes()
                tee_range_m = args.iwr_tee_m
                tilt_deg = args.iwr_tilt_deg
                roll_deg = None
                radar_height_m = args.iwr_radar_height_m
                ball_height_m = args.ball_height_m
                # legacy flags: one height, read as the RX row of a +90 deg board
                board_rotation_deg = None
            elif isinstance(calibration_snapshot, dict):
                calibration_bytes = json.dumps(
                    calibration_snapshot["source_payload"], allow_nan=False
                ).encode("utf-8")
                effective = calibration_snapshot["effective"]
                tee_range_m = effective["tee_slant_range_m"]
                per_shot_tilt = (
                    per_shot_inputs.get("effective_tilt_deg")
                    if isinstance(per_shot_inputs, dict)
                    else None
                )
                tilt_deg = per_shot_tilt if per_shot_tilt is not None else effective["tilt_deg"]
                # the kiosk's roll, recorded only on a unit that verified and zeroed it
                roll_deg = (
                    per_shot_inputs.get("effective_roll_deg")
                    if isinstance(per_shot_inputs, dict)
                    else None
                )
                radar_height_m = effective["radar_height_m"]
                ball_height_m = effective["ball_height_m"]
                # recorded since LCMF-v2; older sessions fall back to the legacy reading
                board_rotation_deg = effective.get("iwr_board_rotation_deg")
            else:
                raise ValueError("recorded calibration is absent; supply legacy calibration flags")
            if args.iwr_config:
                radar_config_bytes = args.iwr_config.read_bytes()
            elif isinstance(radar_snapshot, dict) and isinstance(
                radar_snapshot.get("source_text"), str
            ):
                radar_config_bytes = radar_snapshot["source_text"].encode("utf-8")
            elif isinstance(radar_snapshot, dict) and isinstance(
                radar_snapshot.get("source_bytes_base64"), str
            ):
                radar_config_bytes = base64.b64decode(
                    radar_snapshot["source_bytes_base64"], validate=True
                )
            else:
                raise ValueError("recorded radar config is absent; supply --iwr-config")
            if (
                not args.iwr_config
                and radar_snapshot.get("source_sha256")
                != hashlib.sha256(radar_config_bytes).hexdigest()
            ):
                raise ValueError("recorded radar config source hash mismatch")
            with tempfile.TemporaryDirectory(prefix="openflight-iwr-replay-") as frozen_dir:
                frozen_calibration = Path(frozen_dir) / "calibration.json"
                frozen_radar_config = Path(frozen_dir) / "radar.cfg"
                frozen_calibration.write_bytes(calibration_bytes)
                frozen_radar_config.write_bytes(radar_config_bytes)
                calibration = build_replay_calibration(
                    frozen_calibration,
                    tee_range_m=tee_range_m,
                    tilt_deg=tilt_deg,
                    radar_height_m=radar_height_m,
                    ball_height_m=ball_height_m,
                    board_rotation_deg=board_rotation_deg,
                    roll_deg=roll_deg,
                    effective_snapshot=effective,
                )
                tx_order = tx_order_from_config(frozen_radar_config)
            capture_path, capture_resolution, raw = (
                iwr_capture_path,
                iwr_capture_resolution,
                iwr_raw,
            )
            recorded_bytes = capture_event.get("capture_bytes")
            if (
                isinstance(recorded_bytes, int)
                and not isinstance(recorded_bytes, bool)
                and recorded_bytes != len(raw)
            ):
                raise ValueError("IWR raw capture byte count differs from the session event")
            if (
                embedded_runtime_hash == canonical_runtime_hash
                or recorded_runtime_hash == canonical_runtime_hash
            ):
                full_iwr_inputs = {
                    "runtime": runtime_config,
                    "event": capture_event,
                    "raw": raw,
                    "path": capture_path,
                    "calibration": calibration,
                    "tx_order": tx_order,
                }
            ops_result = report["stages"]["ops"].get("result")
            ball_speed = ops_result.get("ball_speed_mph") if isinstance(ops_result, dict) else None
            if isinstance(ball_speed, bool) or not isinstance(ball_speed, (int, float)):
                raise ValueError("IWR capture event has no OPS ball speed")
            club_speed = ops_result.get("club_speed_mph") if isinstance(ops_result, dict) else None
            replayed_inputs = {
                "ball_speed_mph": ball_speed,
                "club": club,
                "club_speed_mph": club_speed,
            }
            changed_inputs = (
                [key for key, value in replayed_inputs.items() if per_shot_inputs.get(key) != value]
                if isinstance(per_shot_inputs, dict)
                else []
            )
            recompute_inputs = bool(getattr(args, "recompute_iwr_inputs", False))
            if changed_inputs and not recompute_inputs:
                raise ValueError(
                    "replayed OPS/club inputs differ from recorded IWR per-shot inputs"
                )
            capture_evidence = {
                "capture_path": _portable(capture_path, path_root),
                "capture_path_resolution": capture_resolution,
                "capture_sha256": hashlib.sha256(raw).hexdigest(),
                "calibration_reconstructed_payload_sha256": hashlib.sha256(
                    calibration_bytes
                ).hexdigest(),
                "calibration_recorded_source_sha256": (
                    calibration_snapshot.get("source_sha256")
                    if isinstance(calibration_snapshot, dict)
                    else None
                ),
                "config_sha256": hashlib.sha256(radar_config_bytes).hexdigest(),
                "runtime_config_sha256": canonical_runtime_hash,
                "runtime_config_source": runtime_config_source,
            }
            if recompute_inputs:
                capture_evidence["input_binding"] = {
                    "mode": "recomputed_ops_inputs",
                    "recorded": per_shot_inputs,
                    "replayed": replayed_inputs,
                    "changed": changed_inputs,
                }
            shot_inputs = per_shot_inputs if isinstance(per_shot_inputs, dict) else {}
            # the shot's recorded prior against the setup's: the runtime chooses as live
            # (an older log's look that disagrees with the setup prior gives way to it)
            setup_prior = LaunchRangePrior.from_dict(runtime_config.get("range_prior"))
            shot_prior = LaunchRangePrior.from_dict(shot_inputs.get("range_prior"))
            result = replay_iwr_shot_bytes(
                raw,
                calibration,
                ball_speed_mph=float(ball_speed),
                club=club,
                club_speed_mph=club_speed,
                net_range_m=runtime_config.get("net_range_m"),
                tx_order=tx_order,
                tdm_sign_policy=runtime_config["tdm_sign_policy"],
                azimuth_offset_deg=runtime_config["azimuth_offset_deg"],
                horizontal_phase_reference_rad=runtime_config.get("horizontal_phase_reference_rad"),
                club_window_policy=ClubWindowPolicy(**runtime_config["club_window_policy"]),
                club_impact_correction_s=float(runtime_config["club_impact_correction_s"]),
                range_prior=setup_prior,
                per_shot_range_prior=shot_prior,
                range_prior_rejection=shot_inputs.get("range_prior_rejection"),
                tee_range_m=shot_inputs.get("tee_range_m")
                if not args.iwr_calibration
                else tee_range_m,
            )
            measurement, club_path = result.measurement, result.club_path
            iwr_measurement, iwr_club_path = measurement, club_path
            report["stages"]["iwr6843"] = {
                **(
                    measurement.to_dict()
                    if measurement is not None
                    else {"status": "withheld", "reason": result.withheld_reason}
                ),
                "club_path": club_path.to_dict() if club_path is not None else None,
                "launch_range": result.launch_range.to_dict() if result.launch_range else None,
                "ball_range": result.ball_range.to_dict() if result.ball_range else None,
                **capture_evidence,
                # the replay runs today's estimator (to_dict names it) on
                # this layout, not necessarily what the session recorded
                "antenna_layout": _antenna_layout_record(calibration),
                "equivalence_status": (
                    "live_range_and_estimator_replayed_transport_timing_not_exercised"
                ),
            }
        except Exception as error:  # stage failures belong in the artifact
            report["stages"]["iwr6843"] = {
                "status": "error",
                "error": f"{type(error).__name__}: {error}",
            }
    else:
        report["stages"]["iwr6843"] = {
            "status": "not_requested",
            "reason": "explicit calibration and runtime options were not supplied",
        }
    if args.iwr or args.iwr_calibration:
        moving_stage, moving_iwr_series = replay_moving_iwr_range(
            iwr_raw,
            capture_event=iwr_capture_event,
            runtime_config=_mapping(iwr_capture_event.get("runtime_config")),
            shot_event=shot_event,
            club=club,
        )
        if iwr_load_error:
            moving_stage["capture_load_error"] = iwr_load_error
        report["stages"]["moving_iwr_range"] = moving_stage
    else:
        report["stages"]["moving_iwr_range"] = {
            "status": "not_requested",
            "reason": "IWR replay was not requested",
            "promotion_allowed": False,
        }
    if args.camera:
        try:
            frozen = replay_frozen_shot(
                events, args.session, args.shot, capture=args.camera_capture
            )
            context = frozen.pop("_context")
            archive = frozen.pop("_archive")
            camera_context = context
            camera_archive = archive
            frozen["capture_path"] = _portable(frozen["capture_path"], path_root)
            camera_stage = {"recorded_context": frozen}
            iwr_stage = report["stages"].get("iwr6843", {})
            if iwr_stage.get("status") in {"error", "withheld"} or "capture_path" not in iwr_stage:
                camera_stage["recomputed_radar_context"] = {
                    "status": "withheld",
                    "reason": "complete replayed IWR evidence is unavailable",
                }
            else:
                recomputed = dict(context)
                recomputed.pop("sha256", None)
                recomputed["ops_ball_speed_mph"] = report["stages"]["ops"]["result"][
                    "ball_speed_mph"
                ]
                recomputed["ops_club_speed_mph"] = report["stages"]["ops"]["result"].get(
                    "club_speed_mph"
                )
                accepted = bool(getattr(iwr_measurement, "accepted", False))
                recomputed["iwr_vertical_deg"] = (
                    getattr(iwr_measurement, "angle_deg", None) if accepted else None
                )
                # as the kiosk hands it: the coherent LCMF horizontal and confidence
                (
                    recomputed["iwr_horizontal_deg"],
                    recomputed["iwr_horizontal_confidence"],
                ) = camera_horizontal_input(iwr_measurement)
                recomputed["ball_range_evidence"] = None
                recomputed["club_range_evidence"] = None
                if iwr_measurement.range_evidence is not None:
                    recomputed["ball_range_evidence"] = {
                        "kind": "ball",
                        "track": asdict(iwr_measurement.range_evidence.track),
                        "geometry": asdict(iwr_measurement.range_evidence.geometry),
                        "impact_t_s": iwr_measurement.range_evidence.impact_t_s,
                    }
                if iwr_club_path is not None and iwr_club_path.range_evidence is not None:
                    recomputed["club_range_evidence"] = {
                        "kind": "club",
                        "track": asdict(iwr_club_path.range_evidence.track),
                        "geometry": asdict(iwr_club_path.range_evidence.geometry),
                        "impact_t_s": iwr_club_path.range_evidence.impact_t_s,
                    }
                recomputed["sha256"] = geometry_fingerprint(recomputed)
                camera_stage["recomputed_radar_context"] = {
                    "status": "replayed",
                    "context_sha256": recomputed["sha256"],
                    "result": process_camera_fusion(recomputed, archive),
                    "range_evidence_source": "recomputed_when_estimator_returned_evidence",
                }
            report["stages"]["camera"] = camera_stage
        except Exception as error:  # stage failures belong in the artifact
            report["stages"]["camera"] = {
                "status": "error",
                "error": f"{type(error).__name__}: {error}",
            }
            if camera_archive is None:
                camera_unavailable_reason = str(error)
    else:
        report["stages"]["camera"] = {"status": "not_requested"}
    if args.camera:
        ops_result = _mapping(report["stages"].get("ops")).get("result")
        report["stages"]["moving_camera_iwr_anchor"] = replay_moving_camera_iwr_anchor(
            context=camera_context,
            archive=camera_archive,
            shot_event=shot_event,
            iwr_ranges=moving_iwr_series,
            ops_ball_speed_mph=_mapping(ops_result).get("ball_speed_mph"),
            camera_unavailable_reason=camera_unavailable_reason,
        )
    else:
        report["stages"]["moving_camera_iwr_anchor"] = {
            "status": "not_requested",
            "reason": "camera replay was not requested",
            "promotion_allowed": False,
            "independent_camera_support": False,
        }
    from openflight.full_shot_replay import replay_full_shot, unavailable  # noqa: PLC0415

    if getattr(args, "full_shot", False):
        try:
            report["stages"]["full_shot"] = replay_full_shot(
                events,
                number=args.shot,
                session_dir=session_dir,
                ops_stage=report["stages"]["ops"],
                sample_rate=sample_rate_hz,
                club=club,
                iwr_inputs=full_iwr_inputs,
                include_camera=args.camera,
                include_timing_coverage=getattr(args, "timing_coverage", False),
            )
        except Exception as error:
            detail = str(error).replace(str(session_dir), "<session>")
            report["stages"]["full_shot"] = {
                **unavailable(
                    f"full shot inputs or producer refused: {type(error).__name__}: {detail}"
                ),
                "session_uuid": session_start["session_uuid"],
                "shot_number": args.shot,
                "source_published": bool(shot_event),
            }
    if getattr(args, "timing_coverage", False):
        try:
            from openflight.timing_coverage import timing_coverage_report  # noqa: PLC0415

            ledger = timing_coverage_report(
                events, report, camera_archive, native_run_root=session_dir
            )
            json.dumps(ledger, allow_nan=False)
            report["timing_coverage"] = ledger
        except Exception as error:  # Opt-in diagnostics never invalidate metric output.
            report["timing_coverage"] = {
                "status": "unavailable",
                "reason": "diagnostic_error",
                "error_type": type(error).__name__,
            }
    return report


def replay_session_benchmark_candidate(args, *, frozen_session=None) -> dict:
    """Replay every logged sensor shot and produce one scoreable session candidate."""
    frozen_session = frozen_session or load_session_events(args.session)
    _session_hash, _start, all_events = frozen_session
    shot_numbers = sorted(
        {event["shot_number"] for event in all_events if type(event.get("shot_number")) is int}
    )
    if not shot_numbers:
        raise ValueError("session has no logged sensor shot_number identities")
    reports = []
    for shot_number in shot_numbers:
        replay_args = copy.copy(args)
        replay_args.shot = shot_number
        if shot_number != args.shot:
            replay_args.projection_manifest = None
        reports.append(replay(replay_args, frozen_session=frozen_session))
    return benchmark_candidate_from_raw_replays(reports)


def _session_evidence_paths(session: Path, events) -> set[Path]:
    """Find every declared capture path before writing any replay artifact."""
    paths = {session.resolve()}
    for event in events:
        if not isinstance(event, dict) or not isinstance(event.get("capture_path"), str):
            continue
        source = Path(event["capture_path"]).expanduser()
        if not source.is_absolute():
            source = session.parent / source
        paths.add(source.resolve())
    return paths


def _protect_output(output: Path, protected: set[Path]) -> None:
    """Reject direct, hard-link, and capture-directory collisions with evidence."""
    if output in protected:
        raise ValueError("output cannot overwrite replay input evidence")
    if output.exists() and any(
        source.exists() and os.path.samefile(source, output) for source in protected
    ):
        raise ValueError("output cannot overwrite replay input evidence")
    if any(source.is_dir() and source in output.parents for source in protected):
        raise ValueError("output cannot be placed inside replay capture evidence")


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("session", type=Path)
    result.add_argument("shot", type=int)
    result.add_argument(
        "--ops-sample-rate-hz",
        type=int,
        help="Override the sample rate recorded in the capture's processor config",
    )
    result.add_argument(
        "--club",
        choices=[club.value for club in ClubType],
        help="Override the club recorded in the capture's processor config",
    )
    result.add_argument("--camera", action="store_true")
    result.add_argument(
        "--timing-coverage",
        action="store_true",
        help="Add a source-aware diagnostic ledger without qualifying physical timing",
    )
    result.add_argument(
        "--full-shot",
        action="store_true",
        help="Recompute full shot models and impact from the requested raw sensor stages",
    )
    result.add_argument("--camera-capture", type=Path)
    result.add_argument("--projection-manifest", type=Path)
    result.add_argument("--iwr", action="store_true")
    result.add_argument(
        "--recompute-iwr-inputs",
        action="store_true",
        help="Use this shot's recomputed OPS inputs for IWR; retain the recorded inputs and differences",
    )
    result.add_argument("--iwr-calibration", type=Path)
    result.add_argument("--iwr-config", type=Path)
    result.add_argument("--iwr-runtime-config", type=Path)
    result.add_argument("--iwr-tee-m", type=float)
    result.add_argument("--iwr-tilt-deg", type=float)
    result.add_argument(
        "--iwr-radar-height-m",
        type=float,
        help="Single radar height, read as the RX-row centre of a +90 deg board (legacy)",
    )
    result.add_argument("--ball-height-m", type=float, default=0.040)
    result.add_argument("--output", type=Path)
    result.add_argument(
        "--benchmark-candidate-output",
        type=Path,
        help="Write one normalized candidate for every logged sensor shot in this session",
    )
    return result


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.benchmark_candidate_output and args.camera_capture:
            raise ValueError(
                "--camera-capture is a one-shot override and cannot produce a session candidate"
            )
        frozen_session = load_session_events(args.session)
        report = replay(args, frozen_session=frozen_session)
        candidate = (
            replay_session_benchmark_candidate(args, frozen_session=frozen_session)
            if args.benchmark_candidate_output
            else None
        )
        payload = json.dumps(report, indent=2, allow_nan=False) + "\n"
        protected = _session_evidence_paths(args.session, frozen_session[2])
        for source in (
            args.camera_capture,
            args.iwr_calibration,
            args.iwr_config,
            args.iwr_runtime_config,
            args.projection_manifest,
        ):
            if source is not None:
                protected.add(source.resolve())
        protected.update(Path(source).resolve() for source in report.get("input_paths", []))
        report_output = args.output.resolve() if args.output else None
        candidate_output = (
            args.benchmark_candidate_output.resolve() if args.benchmark_candidate_output else None
        )
        if report_output:
            _protect_output(report_output, protected)
        if candidate_output:
            _protect_output(
                candidate_output, protected | ({report_output} if report_output else set())
            )
        if args.output:
            output = report_output
            output.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                "w", encoding="utf-8", dir=output.parent, delete=False
            ) as handle:
                temporary = Path(handle.name)
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.replace(temporary, output)
            finally:
                temporary.unlink(missing_ok=True)
        else:
            print(payload, end="")
        if args.benchmark_candidate_output:
            output = candidate_output
            output.parent.mkdir(parents=True, exist_ok=True)
            candidate_payload = json.dumps(candidate, indent=2, allow_nan=False) + "\n"
            with tempfile.NamedTemporaryFile(
                "w", encoding="utf-8", dir=output.parent, delete=False
            ) as handle:
                temporary = Path(handle.name)
                handle.write(candidate_payload)
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.replace(temporary, output)
            finally:
                temporary.unlink(missing_ok=True)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        print(f"raw fusion replay failed: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
