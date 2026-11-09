"""One review record per attempted shot, from the evidence on disk and its replay reports.

Every path in the review is relative to the folder that holds the tester
directory, which is also the root of a session bundle, so the same review reads
on the Pi and from an extracted or imported bundle.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from typing import Any, Iterable, Mapping

from openflight.camera import attempt_ledger
from openflight.camera.paired_eligibility import NO_RADAR_SHOT
from openflight.camera.trigger_comparison import build_comparison
from openflight.capture_facts import capture_facts
from openflight.raw_radar_replay import load_session_events
from openflight.review_metrics import STATUSES, finite, mapping, overlay, review_replay
from openflight.shot_metrics import LABELS, METRICS, records as shot_metric_records

SCHEMA = "openflight.session_review.v1"
ANALYSIS_DIR = "analysis"
REPLAY_DIR = "replay"
MAX_REJECTED_TRIGGERS_PER_RUN = 200
PREVIEW_LABELS = ("first", "trigger", "last")

_REVIEW_COLUMNS = (
    "attempt_id",
    "arm_id",
    "run",
    "shot_number",
    "kind",
    "metric",
    "status",
    "value",
    "unit",
    "source",
    "confidence",
    "reason",
)


def _relative(path: Path, root: Path) -> str | None:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except (OSError, ValueError):
        return None


def replay_report_path(analysis_dir: Path, arm_id: str, run: str, shot_number: int) -> Path:
    """Where the analysis keeps one shot's replay report."""
    return analysis_dir / REPLAY_DIR / arm_id / run / f"shot-{shot_number:03d}.json"


def _previews(capture_dir: Path | None, root: Path) -> dict[str, str | None]:
    if capture_dir is None:
        return {label: None for label in PREVIEW_LABELS}
    return {
        label: _relative(capture_dir / f"{label}.pgm", root)
        if (capture_dir / f"{label}.pgm").is_file()
        else None
        for label in PREVIEW_LABELS
    }


def _ladder_index(tester_dir: Path) -> tuple[dict[str, dict], dict[str, str], dict[str, dict]]:
    """Picture verdicts, impact photos and ineligible captures keyed by capture name."""
    try:
        ladder = json.loads((tester_dir / "ladder.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        ladder = {}
    ladder = mapping(ladder)
    verdicts = {}
    for rung_id, rung in mapping(ladder.get("rungs")).items():
        for swing in mapping(rung).get("swings") or []:
            if isinstance(swing, Mapping) and isinstance(swing.get("capture"), str):
                verdicts[swing["capture"]] = {
                    "rung_id": rung_id,
                    "color": swing.get("color"),
                    "reasons": list(swing.get("reasons") or []),
                    "meaning": "picture quality only; not a fused-metric verdict",
                }
    photos: dict[str, str] = {}
    for capture, recorded in mapping(ladder.get("photos")).items():
        if not isinstance(recorded, str):
            continue
        candidate = Path(recorded)
        if not candidate.is_absolute():
            candidate = tester_dir / candidate
        if not candidate.is_file():
            candidate = tester_dir / "impact" / Path(recorded.replace("\\", "/")).name
        if candidate.is_file():
            photos[capture] = str(candidate)
    impact = tester_dir / "impact"
    if impact.is_dir():
        for photo in sorted(impact.glob("*.pgm")):
            photos.setdefault(photo.stem, str(photo))
    ineligible = {
        item["capture"]: item
        for item in ladder.get("ineligible_captures") or []
        if isinstance(item, Mapping) and isinstance(item.get("capture"), str)
    }
    return verdicts, photos, ineligible


def _live_values(shot: Mapping[str, Any]) -> dict[str, Any]:
    keys = (
        "ball_speed_mph",
        "club_speed_mph",
        "spin_rpm",
        "spin_confidence",
        "launch_angle_vertical",
        "launch_angle_horizontal",
        "club_path_deg",
        "club_angle_deg",
        "experimental_fused_status",
    )
    return {key: shot.get(key) for key in keys if key in shot}


def kiosk_metrics(shot: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """Every metric the kiosk reported for this shot, labelled (openflight.shot_metrics).

    Read from the logged ``metrics`` block, or rebuilt from the record's fields for
    a log written before the block existed. Empty when no shot was logged.
    """
    if shot is None:
        return []
    found = shot_metric_records(shot)
    return [
        {"key": spec.id, "label": spec.label, "group": spec.group, **found[spec.id]}
        for spec in METRICS
    ]


def _diagnostic_outcomes(events: Iterable[Mapping[str, Any]]) -> dict[int, dict[str, Any]]:
    outcomes: dict[int, dict[str, Any]] = {}
    for event in events:
        if event.get("type") != "fusion_diagnostic" or not isinstance(
            event.get("shot_number"), int
        ):
            continue
        current = outcomes.get(event["shot_number"])
        if current is None or (event.get("revision") or 0) >= current["revision"]:
            outcome = event.get("outcome")
            outcomes[event["shot_number"]] = {
                "revision": event.get("revision") or 0,
                "outcome": outcome,
                "label": "processing finished" if outcome == "complete" else outcome,
                "reason": event.get("reason"),
            }
    return outcomes


def _capture_dirs(run: Path, arm_id: str) -> dict[str, Path]:
    camera = run / arm_id / "camera"
    if not camera.is_dir():
        return {}
    return {
        folder.name: folder
        for folder in sorted(camera.glob("camera_*"))
        if folder.is_dir() and not folder.is_symlink()
    }


def _recorded_name(recorded: Any) -> str | None:
    if not isinstance(recorded, str) or not recorded:
        return None
    return recorded.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]


@dataclass
class _Run:
    """One capture run and the tester-wide evidence it is reviewed against."""

    tester_dir: Path
    root: Path
    arm_id: str
    path: Path
    verdicts: dict[str, dict]
    photos: dict[str, str]
    ineligible: dict[str, dict]
    summary: dict[str, Any] = field(default_factory=dict)
    start: dict[str, Any] = field(default_factory=dict)
    reference_photos: dict[int, list[dict]] = field(default_factory=dict)

    def relative(self, path: Path | None) -> str | None:
        """A bundle-relative path, or None."""
        return _relative(path, self.root) if path is not None else None

    def annotation(self, capture: str | None) -> str | None:
        """Point tracks a reviewer saved against a capture, if any."""
        if not capture:
            return None
        path = self.tester_dir / "annotations" / self.arm_id / self.path.name
        path = path / f"{capture}.tracks.json"
        return self.relative(path) if path.is_file() else None

    def photo(self, capture: str | None) -> str | None:
        """The impact photo recorded against a capture, if any."""
        return self.relative(Path(self.photos[capture])) if capture in self.photos else None


def _read_session(run: _Run) -> list[dict[str, Any]]:
    """The run's session events, recording why they are missing when they are."""
    sessions = sorted(run.path.glob("session_*.jsonl"))
    if len(sessions) != 1:
        run.summary["errors"].append(f"expected one session log in the run, found {len(sessions)}")
        return []
    run.summary["session_file"] = run.relative(sessions[0])
    try:
        session_hash, start, events = load_session_events(sessions[0])
    except (OSError, ValueError) as error:
        run.summary["errors"].append(f"session log unreadable: {error}")
        return []
    run.summary["session_sha256"] = session_hash
    run.summary["session_uuid"] = start.get("session_uuid")
    run.start = start
    return events


def _reference_photo_index(run: _Run, events: list[dict]) -> tuple[dict, list]:
    bound: dict[int, list[dict]] = {}
    unlinked = []
    session = run.start.get("session_uuid")
    free_play = mapping(mapping(run.start.get("config")).get("free_play"))
    logical_run = free_play.get("run_id")
    numbers = {
        event["shot_number"]
        for event in events
        if event.get("type") not in {"face_photo", "face_photo_skipped"}
        and type(event.get("shot_number")) is int
    }
    for event in events:
        if event.get("type") != "face_photo":
            continue
        number = event.get("shot_number")
        target = event.get("photo_target")
        reasons = []
        if number is None:
            reasons.append("unlinked reference; no raw capture identity")
        elif type(number) is not int or number <= 0:
            reasons.append("invalid raw capture identity")
        elif number not in numbers:
            reasons.append("raw capture identity is not recorded")
        if event.get("session_uuid") not in (None, session):
            reasons.append("reference session identity mismatch")
        if event.get("run_id") is not None and event["run_id"] != logical_run:
            reasons.append("reference run identity mismatch")
        if event.get("tester_id") is not None and event["tester_id"] != run.tester_dir.name:
            reasons.append("reference tester identity mismatch")
        if target is not None and (
            not isinstance(target, Mapping)
            or target.get("session_uuid") != session
            or target.get("run_id") != logical_run
            or target.get("tester_id") != run.tester_dir.name
            or target.get("shot_number") != number
            or (number is not None and type(target.get("shot_number")) is not int)
        ):
            reasons.append("pinned reference identity mismatch")
        if target is None and not (
            logical_run is not None
            and event.get("run_id") == logical_run
            and event.get("session_uuid") == session
            and event.get("tester_id") == run.tester_dir.name
        ):
            reasons.append("legacy reference lacks recorded run/session/tester identity")
        if logical_run is None:
            reasons.append("session has no recorded free-play run identity")
        photo = {
            "path": None,
            "recorded_path": event.get("path"),
            "session_uuid": session,
            "run": run.path.name,
            "run_id": logical_run,
            "shot_number": number,
            "photo_target": target,
            "recorded_sha256": event.get("sha256"),
            "integrity": "unavailable",
            "reason": None,
        }
        recorded = event.get("path")
        try:
            if not isinstance(recorded, str) or not recorded:
                raise ValueError("reference path is absent")
            relative = Path(recorded.replace("\\", "/"))
            if relative.is_absolute() or PureWindowsPath(recorded).drive or ".." in relative.parts:
                raise ValueError("unsafe reference path")
            path = run.path / relative
            path.resolve().relative_to(run.path.resolve())
            if any((run.path / part).is_symlink() for part in (relative, *relative.parents)):
                raise ValueError("unsafe reference symlink")
            if not path.is_file():
                raise ValueError("reference file is missing")
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            photo.update(path=run.relative(path), sha256=digest)
            expected = event.get("sha256")
            if expected is None:
                photo["integrity"] = "unverified_legacy"
            elif not isinstance(expected, str) or expected.lower() != digest:
                photo["integrity"] = "hash_mismatch"
                reasons.append("reference file hash mismatch")
            else:
                photo["integrity"] = "verified"
        except (OSError, ValueError) as error:
            reasons.append(str(error))
        if reasons:
            photo["reason"] = "; ".join(reasons)
            unlinked.append(photo)
        else:
            bound.setdefault(number, []).append(photo)
    return bound, unlinked


_TRIGGER_REJECTION_CATEGORIES = {
    "save_backlog_full": "trigger_rejected_backlog",
    "ring_busy": "trigger_rejected_ring_busy",
    "camera_stopped": "trigger_rejected_camera_stopped",
}
CAMERA_OUTCOME_TEXT = {
    "captured": "camera clip saved",
    "trigger_rejected_backlog": "camera refused the trigger: earlier clips were still being saved",
    "trigger_rejected_ring_busy": "camera refused the trigger: it was still busy with another clip",
    "trigger_rejected_camera_stopped": "camera refused the trigger: capture was not running",
    "trigger_rejected": "camera refused the trigger",
    "save_failed": "the clip was captured but could not be saved",
    "association_timeout": "no saved clip matched this shot within the association window",
    "capture_error": "the camera reported an error",
    "not_recorded": "the session recorded no camera outcome for this shot",
}


def camera_outcome(captures: list[Mapping[str, Any]]) -> dict[str, Any]:
    """What happened on the camera for one shot, in the categories the tester reports."""
    saved = next((event for event in captures if not event.get("capture_error")), None)
    if saved is not None:
        category, detail = "captured", None
    elif not captures:
        category, detail = "not_recorded", None
    else:
        error = str(captures[0]["capture_error"])
        rejection = mapping(mapping(captures[0].get("metadata")).get("trigger_rejection"))
        if error.startswith("camera_trigger_rejected:"):
            reason = error.split(":", 1)[1]
            category = _TRIGGER_REJECTION_CATEGORIES.get(reason, "trigger_rejected")
            detail = rejection.get("detail") or reason
        elif error.startswith("camera_save_failed"):
            category, detail = "save_failed", error.split(":", 1)[-1].strip()
        elif error == "no_matching_camera_capture":
            category, detail = "association_timeout", None
        else:
            category, detail = "capture_error", error
    return {"category": category, "label": CAMERA_OUTCOME_TEXT[category], "detail": detail}


def _summarize_triggers_and_ledger(run: _Run, events: list[dict[str, Any]], shots: int) -> None:
    for event in events:
        if event.get("type") == "camera_trigger_rejected":
            reason = str(event.get("reason"))
            counts = run.summary["camera_trigger_rejections"]["counts"]
            counts[reason] = counts.get(reason, 0) + 1
            listed = run.summary["camera_trigger_rejections"]["recent"]
            if len(listed) < MAX_REJECTED_TRIGGERS_PER_RUN:
                listed.append(
                    {
                        key: event.get(key)
                        for key in ("ts", "trigger_timestamp", "reason", "detail", "pending_saves")
                    }
                )
        if event.get("type") == "trigger_event" and event.get("accepted") is False:
            run.summary["rejected_trigger_count"] += 1
            if len(run.summary["rejected_triggers"]) < MAX_REJECTED_TRIGGERS_PER_RUN:
                run.summary["rejected_triggers"].append(
                    {
                        key: event.get(key)
                        for key in ("ts", "reason", "peak_outbound_mph", "peak_inbound_mph")
                    }
                )
    ledger = run.path / "attempt_ledger.jsonl"
    if ledger.is_file():
        scope = {"tester_id": run.tester_dir.name, "arm_id": run.arm_id, "run": run.path.name}
        try:
            run.summary["attempt_ledger"] = attempt_ledger.summarize(ledger, scope, shots)["counts"]
        except (attempt_ledger.LedgerError, OSError, ValueError) as error:
            run.summary["attempt_ledger"] = {"error": str(error)}


def _load_report(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    if not path.is_file():
        return None, None
    try:
        return json.loads(path.read_text(encoding="utf-8")), None
    except (OSError, ValueError) as error:
        return None, f"replay report unreadable: {error}"


def _shot_attempt(
    run: _Run, number: int, shot_events: list[dict[str, Any]], shot: Mapping[str, Any] | None
) -> dict[str, Any]:
    captures = [e for e in shot_events if e.get("type") == "camera_capture"]
    camera_event = next((e for e in captures if not e.get("capture_error")), {})
    camera_error = next((e["capture_error"] for e in captures if e.get("capture_error")), None)
    iwr_event = next((e for e in shot_events if e.get("type") == "iwr6843_capture"), {})
    capture_name = _recorded_name(camera_event.get("capture_path"))
    capture_dir = run.path / run.arm_id / "camera" / capture_name if capture_name else None
    if capture_dir is not None and not capture_dir.is_dir():
        capture_dir = None
    iwr_name = _recorded_name(iwr_event.get("capture_path"))
    iwr_file = run.path / "iwr6843" / iwr_name if iwr_name else None
    report_path = replay_report_path(
        run.tester_dir / ANALYSIS_DIR, run.arm_id, run.path.name, number
    )
    report, report_error = _load_report(report_path)
    full = mapping(mapping((report or {}).get("stages")).get("full_shot"))
    live = _live_values(shot or {})
    reviewed = review_replay(
        report,
        live,
        tee_range=mapping(mapping(run.start.get("config")).get("tee_range_handoff")) or None,
    )
    if report_error:
        for metric in reviewed["metrics"]:
            metric.update(status="processing_failed", value=None, reason=report_error)
    return {
        "attempt_id": f"{run.summary['session_uuid']}:{number}",
        "kind": "shot" if shot is not None else "sensor_event_without_shot",
        "arm_id": run.arm_id,
        "run": run.path.name,
        "session_uuid": run.summary["session_uuid"],
        "shot_number": number,
        "recorded_at": (shot or {}).get("ts"),
        "capture_id": capture_name,
        # Trigger evidence the server kept this shot without (P7-3).
        "missing_trigger_evidence": list((shot or {}).get("missing_trigger_evidence") or []),
        # what blocked trigger evidence said about a shot the kiosk kept (D15)
        "trigger_evidence_notes": list((shot or {}).get("trigger_evidence_notes") or []),
        "evidence": {
            "session_file": run.summary["session_file"],
            "camera_capture": run.relative(capture_dir),
            "camera_capture_error": camera_error,
            "camera_outcome": camera_outcome(captures),
            "preview_frames": _previews(capture_dir, run.root),
            "iwr_dump": run.relative(iwr_file) if iwr_file and iwr_file.is_file() else None,
            "impact_photo": run.photo(capture_name),
            "reference_photos": list(run.reference_photos.get(number, [])),
            "track_annotation": run.annotation(capture_name),
            "replay_report": run.relative(report_path) if report is not None else None,
        },
        "picture_verdict": run.verdicts.get(capture_name),
        "camera": capture_facts(capture_dir, camera_event, run.start),
        "live": live,
        "kiosk_metrics": kiosk_metrics(shot),
        "replayed_kiosk_metrics": kiosk_metrics({"metrics": full["metrics"]})
        if full.get("metrics")
        else [],
        "replayed_impact": full.get("impact"),
        "full_shot_replay": {
            key: full.get(key)
            for key in (
                "status",
                "session_uuid",
                "shot_number",
                "source_published",
                "errors",
                "limitations",
            )
        },
        "identity": mapping((report or {}).get("source_identity")),
        "identity_evidence": mapping((report or {}).get("source_identity_evidence")),
        **reviewed,
    }


# A camera trigger the ladder never judged: nothing logged a shot for it.
NO_RADAR_SHOT_REASON = f"{NO_RADAR_SHOT}: no OPS243 shot was logged for this camera trigger"


def _rejection(ineligible: Mapping[str, Any]) -> dict[str, Any]:
    """Why a camera trigger counts as no shot, headed "No radar shot" when the OPS243 logged none.

    Real swings the radar missed were headed "Not a shot" (P7-10).
    """
    reason = str(ineligible.get("reason") or NO_RADAR_SHOT_REASON)
    prefix = f"{NO_RADAR_SHOT}: "
    no_radar_shot = reason.startswith(prefix)
    return {
        "label": "No radar shot" if no_radar_shot else "Not a shot",
        "detail": reason[len(prefix) :] if no_radar_shot else reason,
        "reason": reason,
        "readiness": ineligible.get("readiness"),
    }


def _stray_capture_attempt(run: _Run, name: str, folder: Path) -> dict[str, Any]:
    ineligible = run.ineligible.get(name, {})
    return {
        "attempt_id": f"{run.path.name}:{name}",
        "kind": "camera_trigger_without_shot",
        "arm_id": run.arm_id,
        "run": run.path.name,
        "session_uuid": run.summary["session_uuid"],
        "shot_number": None,
        "recorded_at": None,
        "capture_id": name,
        "evidence": {
            "session_file": run.summary["session_file"],
            "camera_capture": run.relative(folder),
            "camera_capture_error": None,
            "preview_frames": _previews(folder, run.root),
            "iwr_dump": None,
            "impact_photo": run.photo(name),
            "track_annotation": run.annotation(name),
            "replay_report": None,
        },
        "picture_verdict": run.verdicts.get(name),
        "camera": capture_facts(folder, {}, run.start),
        "live_processing": None,
        "live": {},
        "kiosk_metrics": [],
        "identity": {},
        "identity_evidence": {},
        "metrics": [],
        "stages": {},
        "overlay": overlay({}),
        "agreements": [],
        "moving_range_diagnostics": {"iwr_range": {}, "camera_iwr_anchor": {}},
        "rejection": _rejection(ineligible),
    }


def _review_run(run: _Run) -> list[dict[str, Any]]:
    run.summary.update(
        arm_id=run.arm_id,
        run=run.path.name,
        path=run.relative(run.path),
        session_file=None,
        session_sha256=None,
        session_uuid=None,
        errors=[],
        rejected_triggers=[],
        camera_trigger_rejections={"counts": {}, "recent": []},
        rejected_trigger_count=0,
        attempt_ledger=None,
    )
    events = _read_session(run)
    run.reference_photos, run.summary["unlinked_reference_photos"] = _reference_photo_index(
        run, events
    )
    shots = {
        e["shot_number"]: e
        for e in events
        if e.get("type") == "shot_detected" and isinstance(e.get("shot_number"), int)
    }
    _summarize_triggers_and_ledger(run, events, len(shots))
    run.summary["trigger_comparison"] = build_comparison(run.path, run.root, events)
    outcomes = _diagnostic_outcomes(events)
    by_number: dict[int, list[dict[str, Any]]] = {}
    for event in events:
        if isinstance(event.get("shot_number"), int) and event.get("type") not in {
            "face_photo",
            "face_photo_skipped",
        }:
            by_number.setdefault(event["shot_number"], []).append(event)
    attempts = []
    for number in sorted(by_number):
        attempt = _shot_attempt(run, number, by_number[number], shots.get(number))
        attempt["live_processing"] = outcomes.get(number)
        attempts.append(attempt)
    matched = {attempt["capture_id"] for attempt in attempts}
    attempts.extend(
        _stray_capture_attempt(run, name, folder)
        for name, folder in _capture_dirs(run.path, run.arm_id).items()
        if name not in matched
    )
    return attempts


def build_session_review(
    sessions_root: Path, tester_id: str, *, analysis: Mapping[str, Any]
) -> dict[str, Any]:
    """Review every run of one tester from the evidence on disk and its replay reports."""
    root = Path(sessions_root).resolve()
    tester_dir = root / tester_id
    ladder = _ladder_index(tester_dir)
    runs, attempts = [], []
    for arm_dir in sorted(
        p for p in tester_dir.iterdir() if p.is_dir() and (p / "paired").is_dir()
    ):
        for run in sorted(
            p for p in (arm_dir / "paired").glob("run-*") if p.is_dir() and not p.is_symlink()
        ):
            reviewed = _Run(tester_dir, root, arm_dir.name, run, *ladder)
            attempts.extend(_review_run(reviewed))
            runs.append(reviewed.summary)
    _verdicts, photos, _ineligible = ladder
    attached = {
        a["evidence"]["impact_photo"] for a in attempts if a["evidence"].get("impact_photo")
    }
    unattached = sorted(
        path
        for path in (_relative(Path(p), root) for p in photos.values())
        if path and path not in attached
    )
    counts: dict[str, Counter] = {}
    labels: dict[str, Counter] = {spec.id: Counter() for spec in METRICS}
    for attempt in attempts:
        for metric in attempt["metrics"]:
            counts.setdefault(metric["key"], Counter())[metric["status"]] += 1
        for metric in attempt.get("kiosk_metrics") or []:
            labels[metric["key"]][metric["status"]] += 1
    return {
        "schema": SCHEMA,
        "tester_id": tester_id,
        "analysis": dict(analysis),
        "status_vocabulary": list(STATUSES),
        # the kiosk's labels on every metric it reported (D38, D39, D17)
        "label_vocabulary": list(LABELS),
        "runs": runs,
        "attempts": attempts,
        "unattached_impact_photos": unattached,
        "unlinked_reference_photos": [
            photo for run in runs for photo in run.get("unlinked_reference_photos", [])
        ],
        "metric_status_counts": {key: dict(counter) for key, counter in sorted(counts.items())},
        "kiosk_metric_label_counts": {key: dict(counter) for key, counter in labels.items()},
    }


def attempts_csv(review: Mapping[str, Any]) -> str:
    """One row per attempt and metric; attempts without metrics keep one row."""
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=_REVIEW_COLUMNS, lineterminator="\n")
    writer.writeheader()
    for attempt in review.get("attempts") or []:
        base = {
            key: attempt.get(key) for key in ("attempt_id", "arm_id", "run", "shot_number", "kind")
        }
        metrics = attempt.get("metrics") or []
        if not metrics:
            writer.writerow({**base, "reason": (attempt.get("rejection") or {}).get("reason")})
        for metric in metrics:
            writer.writerow(
                {
                    **base,
                    "metric": metric["key"],
                    "status": metric["status"],
                    "value": metric["value"],
                    "unit": metric["unit"],
                    "source": metric["source"],
                    "confidence": metric["confidence"],
                    "reason": metric["reason"],
                }
            )
        for metric in attempt.get("replayed_kiosk_metrics") or []:
            writer.writerow(
                {
                    **base,
                    "metric": f"replayed.{metric['key']}",
                    "status": metric["status"],
                    "value": metric["value"],
                    "unit": metric["unit"],
                    "source": metric["source"],
                    "reason": metric["reason"] or metric.get("note"),
                }
            )
        for metric in attempt.get("kiosk_metrics") or []:
            writer.writerow(
                {
                    **base,
                    "metric": f"kiosk.{metric['key']}",
                    "status": metric["status"],
                    "value": metric["value"],
                    "unit": metric["unit"],
                    "source": metric["source"],
                    "confidence": None,
                    "reason": metric["reason"] or metric.get("note"),
                }
            )
    return output.getvalue()


def _fmt(value: Any) -> str:
    number = finite(value)
    if number is None:
        return "—"
    return f"{number:.1f}" if abs(number) >= 10 else f"{number:.2f}"


def _cell(text: Any) -> str:
    return str(text or "").replace("|", "/")


def _kiosk_metric_lines(
    metrics: list[Mapping[str, Any]], heading="Kiosk metrics (as the kiosk reported them):"
) -> list[str]:
    """The kiosk's metrics for one shot, each with its label, range, source and reason."""
    if not metrics:
        return []
    lines = [
        "",
        heading,
        "",
        "| Metric | Label | Value | Range | Source | Reason or note |",
        "|---|---|---|---|---|---|",
    ]
    for metric in metrics:
        value = f"{_fmt(metric['value'])} {metric['unit']}".rstrip()
        span = metric.get("range")
        shown_range = f"{_fmt(span[0])} to {_fmt(span[1])}" if span else ""
        note = _cell(metric.get("reason") or metric.get("note"))
        lines.append(
            f"| {metric['label']} | {metric['status']} | {value} | {shown_range} "
            f"| {_cell(metric.get('source'))} | {note} |"
        )
    return lines


def _ops_coverage_lines(capture: Mapping[str, Any]) -> list[str]:
    coverage = mapping(capture.get("ops_buffer_coverage"))
    if not coverage:
        status = capture.get("ops_buffer_coverage_status", "missing")
        return [f"- OPS retained coverage: {status}; ball/club coverage unknown"]
    shown = {
        key: f"{_fmt(coverage[key])} ms" if finite(coverage.get(key)) is not None else "unknown"
        for key in (
            "planned_history_before_request_ms",
            "planned_after_request_ms",
            "buffer_ms",
            "last_window_centre_ms",
            "ball_first_ms",
            "ball_last_ms",
            "ball_visible_ms",
            "history_before_ball_ms",
            "club_first_ms",
        )
    }
    split = coverage.get("ops_pre_trigger_segments")
    split_label = (
        f"S#{split}" if isinstance(split, int) and not isinstance(split, bool) else "unknown"
    )
    reaches = coverage.get("ball_reaches_buffer_end")
    reaches_label = "yes" if reaches is True else "no" if reaches is False else "unknown"
    return [
        f"- OPS nominal split: {split_label}; "
        f"before request={shown['planned_history_before_request_ms']}; "
        f"after request={shown['planned_after_request_ms']}",
        f"- OPS retained buffer={shown['buffer_ms']}; "
        f"last window centre={shown['last_window_centre_ms']}; "
        f"club first={shown['club_first_ms']}",
        f"- OPS selected ball support: first={shown['ball_first_ms']}; "
        f"last={shown['ball_last_ms']}; visible={shown['ball_visible_ms']}; "
        f"history before ball={shown['history_before_ball_ms']}; "
        f"reaches buffer end={reaches_label}",
    ]


def report_markdown(review: Mapping[str, Any]) -> str:
    """A plain summary that reads without any viewer."""
    lines = [
        f"# OpenFlight session review: {review.get('tester_id')}",
        "",
        "No value here is validated against a reference. Status vocabulary: "
        + ", ".join(review.get("status_vocabulary") or STATUSES)
        + ". Kiosk label vocabulary: "
        + ", ".join(review.get("label_vocabulary") or LABELS)
        + ".",
        "",
    ]
    analysis = mapping(review.get("analysis"))
    if analysis:
        lines += [
            f"Analysed with software {analysis.get('software_content_sha256') or 'unrecorded'}.",
            "",
        ]
    for run in review.get("runs") or []:
        lines.append(
            f"## {run['arm_id']} / {run['run']} — session {run.get('session_uuid') or 'unreadable'}"
        )
        for error in run.get("errors") or []:
            lines.append(f"- run problem: {error}")
        if run.get("rejected_trigger_count"):
            lines.append(
                f"- {run['rejected_trigger_count']} triggers rejected before a shot was logged"
            )
        refused = (run.get("camera_trigger_rejections") or {}).get("counts") or {}
        if refused:
            listed = ", ".join(f"{count} {reason}" for reason, count in sorted(refused.items()))
            lines.append(f"- camera refused triggers: {listed}")
        comparison = run.get("trigger_comparison")
        if comparison:
            lines.append(
                f"- trigger policy: {comparison['settings'].get('label', 'legacy native')}"
            )
            lines.extend(f"- {key}: {value}" for key, value in comparison["counts"].items())
            for capture in comparison["attempts"]:
                lines.append(
                    f"- {capture['attempt']}: published={capture['published']}; "
                    f"{capture['decision'].get('reason')}; evidence={capture['evidence_directory']}"
                )
                lines.extend(_ops_coverage_lines(capture))
            lines.extend(f"- limitation: {reason}" for reason in comparison["limitations"])
        lines.append("")
        for attempt in review.get("attempts") or []:
            if attempt["arm_id"] != run["arm_id"] or attempt["run"] != run["run"]:
                continue
            title = (
                f"Shot {attempt['shot_number']}"
                if attempt.get("shot_number") is not None
                else f"Camera trigger {attempt.get('capture_id')}"
            )
            lines.append(f"### {title}")
            verdict = attempt.get("picture_verdict")
            if verdict:
                reasons = "; ".join(verdict["reasons"])
                lines.append(
                    f"Picture: {verdict['color']} ({verdict['rung_id']}) {reasons}".rstrip()
                )
            if attempt.get("rejection"):
                rejection = attempt["rejection"]
                label = rejection.get("label") or "Not a shot"
                lines.append(f"{label}: {rejection.get('detail') or rejection['reason']}")
            for missing in attempt.get("missing_trigger_evidence") or []:
                lines.append(
                    f"Shot kept without trigger evidence: {missing.get('id')} "
                    f"({missing.get('reason')})"
                )
            for note in attempt.get("trigger_evidence_notes") or []:
                lines.append(f"Trigger readiness note: {note.get('id')}: {note.get('reason')}")
            outcome = attempt["evidence"].get("camera_outcome") or {}
            if outcome and outcome.get("category") != "captured":
                detail = f" ({outcome['detail']})" if outcome.get("detail") else ""
                lines.append(f"Camera: {outcome['label']}{detail}")
            if attempt["evidence"].get("impact_photo"):
                lines.append(f"Impact photo: {attempt['evidence']['impact_photo']}")
            for photo in attempt["evidence"].get("reference_photos", []):
                lines.append(f"Photographed face reference: {photo['path']} ({photo['integrity']})")
            moving = mapping(attempt.get("moving_range_diagnostics"))
            moving_iwr = mapping(moving.get("iwr_range"))
            moving_anchor = mapping(moving.get("camera_iwr_anchor"))
            if moving_iwr:
                candidate = mapping(moving_iwr.get("tee_range_candidate"))
                value = finite(candidate.get("radar_slant_range_m"))
                suffix = f" ({value:.3f} m diagnostic candidate)" if value is not None else ""
                lines.append(
                    f"Moving IWR range: {moving_iwr.get('status') or 'unknown'}{suffix}; "
                    "never eligible to promote tee range."
                )
                if moving_iwr.get("reason"):
                    lines.append(f"Moving IWR withheld: {moving_iwr['reason']}")
            if moving_anchor:
                lines.append(
                    "Moving camera/IWR anchor: "
                    f"{moving_anchor.get('status') or 'unknown'}; downstream diagnostic only."
                )
                if moving_anchor.get("reason"):
                    lines.append(f"Moving anchor withheld: {moving_anchor['reason']}")
            if attempt.get("metrics"):
                lines += [
                    "",
                    "| Metric | Status | Value | Confidence | Reason |",
                    "|---|---|---|---|---|",
                ]
                for metric in attempt["metrics"]:
                    reason = (metric.get("reason") or "").replace("|", "/")
                    value = f"{_fmt(metric['value'])} {metric['unit']}"
                    lines.append(
                        f"| {metric['label']} | {metric['status']} | {value} "
                        f"| {_fmt(metric['confidence'])} | {reason} |"
                    )
            lines += _kiosk_metric_lines(attempt.get("kiosk_metrics") or [])
            if attempt.get("replayed_kiosk_metrics"):
                lines.append("Freshly recomputed full shot (separate from saved live metrics):")
                lines += _kiosk_metric_lines(
                    attempt["replayed_kiosk_metrics"], "Freshly recomputed metric records:"
                )
                impact = attempt.get("replayed_impact") or {}
                reason = impact.get("reason") or impact.get("route")
                lines.append(f"Replayed impact: {impact.get('status')} — {reason}")
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"
