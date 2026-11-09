"""Child-process report adapter for an immutable native run snapshot."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from openflight.native_timing_coverage import native_run_coverage


def _inventory(root):
    result = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError("checkpoint snapshot contains symlink")
        if path.is_file():
            digest = hashlib.sha256()
            with path.open("rb") as stream:
                while chunk := stream.read(1024 * 1024):
                    digest.update(chunk)
            result[path.relative_to(root).as_posix()] = digest.hexdigest()
    return result


def _fresh_detail(result):
    camera = result.get("timing_coverage", {}).get("fresh_full_shot", {}).get("camera", {})
    selected = camera.get("selection", {})
    flight = camera.get("flight_support", {})
    support = camera.get("pilot_support", {})

    def milliseconds(key):
        value = support.get(key)
        return f"{value / 1e6:.3f} ms" if isinstance(value, (int, float)) else "unavailable"

    bracket = (
        f"bracket {support.get('bracket_frames')}: {milliseconds('bracket_interval_ns')} "
        f"vs local median {milliseconds('local_interval_median_ns')} "
        f"over frames {support.get('local_median_frames')}"
    )
    comparison = result.get("timing_coverage", {}).get("contact_model_comparison", {})
    disagreement = comparison.get("full_minus_standalone_ms")
    models = (
        f"Own full-shot minus standalone camera contact: {disagreement:.3f} ms; no winner chosen."
        if isinstance(disagreement, (int, float))
        else "Two own same-clock contact models: unavailable."
    )
    corroboration = result.get("stages", {}).get("full_shot", {}).get("strike_corroboration") or {}
    search = support.get("search_frame_window") or {}
    membership = support.get("search_membership") or {}
    cadence = (
        ", ".join(
            f"{name}: {item.get('cadence', {}).get('status', 'unknown')}"
            for name, item in (selected.get("temporal_support") or {}).items()
            if isinstance(item, dict)
        )
        or "unavailable"
    )
    contact = selected.get("contact_t_s")
    text = (
        f"Contact {contact:.6f} s" if isinstance(contact, (int, float)) else "Contact unavailable"
    )
    return (
        f"{text} in {selected.get('clock') or 'unknown clock'}; source "
        f"{selected.get('contact_source') or 'unavailable'}, sigma {selected.get('contact_sigma_ms')} ms. "
        f"Selected last-rest frame {selected.get('impact_frame')}; "
        f"head positions {len(selected.get('head_position_times', {}).get('values', []))}; "
        f"path frames {selected.get('path_window_frames')}. "
        f"Flight support {flight.get('first_frame')}..{flight.get('last_frame')} "
        f"({flight.get('n_points')} points, status {flight.get('status') or 'unavailable'}). "
        f"{bracket}; model contact from clip start {support.get('contact_from_clip_start_ms')} ms, "
        f"clip end after model contact {support.get('clip_end_after_contact_ms')} ms. "
        f"Search last-rest frames {search.get('first_last_rest_frame')}..{search.get('last_last_rest_frame_inclusive')}, "
        f"selected frame in search {membership.get('selected_last_rest_in_search')}; cadence {cadence}. "
        f"pre-contact head history {support.get('head_history_before_model_contact_ms')} ms "
        f"({support.get('precontact_head_positions')} points). "
        f"Corroboration: {corroboration.get('status', 'unavailable')}. {models} "
        "These are fresh producer coordinates; physical contact/exposure phase remains unqualified."
    )


def generate_checkpoint_report(snapshot_run_root, output_dir):
    """Run existing fresh replay once per actual sensor identity, outside the snapshot."""
    from scripts.analysis import (  # noqa: PLC0415
        analyze_tester_session,
        replay_camera_fusion,
        replay_raw_fusion,
    )
    from scripts.analysis.analyze_tester_session import _replay_args  # noqa: PLC0415
    from scripts.analysis.replay_raw_fusion import load_session_events, replay  # noqa: PLC0415

    root, output = Path(snapshot_run_root).resolve(), Path(output_dir).resolve()
    if not root.is_dir() or output.is_relative_to(root) or root.is_relative_to(output):
        raise ValueError("report output must be separate from the immutable snapshot")
    before = _inventory(root)
    output.mkdir(parents=True, exist_ok=True)
    native = native_run_coverage(root)
    replay_sources = {
        Path(module.__file__).name: hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest()
        for module in (analyze_tester_session, replay_camera_fusion, replay_raw_fusion)
    }
    sections, needed = list(native["sections"]), list(native["needed_actions"])
    needed.append(
        "Capture, self-trigger and accepted-strike counts are not reconstructed by this timing-only report."
    )
    replays = []
    sessions = sorted(root.glob("session_*.jsonl"))
    if len(sessions) != 1:
        sections.append(
            {
                "label": "Fresh shot replay",
                "status": "unknown",
                "detail": "one exact session event journal unavailable; no shot identity invented",
            }
        )
    else:
        try:
            frozen = load_session_events(sessions[0])
            numbers = sorted(
                {
                    row["shot_number"]
                    for row in frozen[2]
                    if row.get("type")
                    in {"rolling_buffer_capture", "iwr6843_capture", "camera_capture"}
                    and type(row.get("shot_number")) is int
                    and row["shot_number"] > 0
                }
            )
            for number in numbers:
                args = _replay_args(sessions[0], number, root)
                args.timing_coverage = True
                try:
                    result = replay(args, frozen_session=frozen)
                    artifact = f"fresh-shot-{number:04d}.json"
                    (output / artifact).write_text(
                        json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8"
                    )
                    full = result.get("stages", {}).get("full_shot", {})
                    status = (
                        "partial" if full.get("status") in {"replayed", "partial"} else "unknown"
                    )
                    sections.append(
                        {
                            "label": f"{result.get('timing_coverage', {}).get('native_journal_join', {}).get('attempt', 'Shot ' + str(number))}: fresh support",
                            "status": status,
                            "detail": _fresh_detail(result),
                        }
                    )
                    replays.append(
                        {
                            "shot_number": number,
                            "session_uuid": result.get("session_uuid"),
                            "session_sha256": result.get("session_sha256"),
                            "artifact": artifact,
                            "timing_coverage": result.get("timing_coverage"),
                            "status": full.get("status"),
                            "reason": full.get("reason"),
                        }
                    )
                except (OSError, ValueError, KeyError, TypeError, RuntimeError) as error:
                    replays.append(
                        {"shot_number": number, "status": "refused", "reason": str(error)}
                    )
                    sections.append(
                        {
                            "label": f"Shot {number}: fresh support",
                            "status": "refused",
                            "detail": str(error),
                        }
                    )
            if not numbers:
                sections.append(
                    {
                        "label": "Fresh shot replay",
                        "status": "unknown",
                        "detail": (
                            "no retained sensor shot identities; manual/no-event attempts "
                            "remain in native coverage"
                        ),
                    }
                )
        except (OSError, ValueError, KeyError, TypeError) as error:
            sections.append(
                {"label": "Fresh shot replay", "status": "refused", "detail": str(error)}
            )
    if before != _inventory(root):
        raise RuntimeError("immutable checkpoint inputs changed during report")
    report = {
        "schema": "openflight.native-checkpoint-report.v1",
        "status": "reported",
        "summary": (
            "Offline retained timing evidence and fresh replay; "
            "physical sensor timing remains unqualified."
        ),
        "sections": sections,
        "needed_actions": needed,
        "native_coverage": native,
        "fresh_replays": replays,
        "input_sha256": before,
        "replay_analysis_source_sha256": replay_sources,
        "physical_impact_epoch": None,
        "cross_sensor_offset_ns": None,
        "physical_timing_qualified": False,
    }
    (output / "checkpoint-report.json").write_text(
        json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    return report
