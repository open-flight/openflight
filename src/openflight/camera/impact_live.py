"""EXPERIMENTAL impact location on the kiosk, read after each shot.

The owner chose to show testers the camera's impact location before it is
validated, so they can judge it against their own face spray marks. It is the
post-session method of ``openflight.camera.impact_location`` and
``impact_session``, run live:

- once a shot with a saved camera clip has been shown, its clip goes to a
  worker process at low priority, which never holds up the kiosk, the next shot,
  the ready light or the camera;
- each shot is read by ONE impact model, the placement (``impact_placement``: the
  category's club model, the club-type geometry TrackMan uses too, placed at the
  shot's orientation), as a one-route ``source_chain`` resolution. The placement
  degrades within itself (a frame without its toe edge takes its heel-toe from the
  other bracket frame, carried by the club's motion, labelled) and, when it cannot
  place, the impact is not measured with the placement's own reason. The 2D outline
  learned from a session's earlier swings (``impact_location``/``impact_session``)
  is an offline research tool only, never a live route (owner, 3 Nov 2026; C22b).
  The orientation is ``impact_placement.orientation_for_shot``'s: the shot's
  capture-bound angles, else its own D-plane outputs, else the category priors,
  each labelled. The record names the route, the label of its weakest input
  (``input_label``/``weakest_inputs``), the orientation's origin, and the
  placement's diagnostics;
- clips wider than ``analysis_max_width`` are averaged down to it first, which
  keeps a reading to a few seconds on a Pi 5;
- the reading goes on ``Shot.impact_location`` and out as a shot update. Its two
  metric records are labelled ``experimental`` and feed no other metric;
- readings remain queued when subsequent shots arrive. Every reading and refusal
  is written to the session log
  (``impact_location`` entries).

The kiosk loads this module through the ``openflight.kiosk_extensions`` entry
point; ``--no-impact-live`` turns it off. The worker is this module run with
``--worker``; it reads jobs as JSON lines on stdin and answers on stdout.
"""

from __future__ import annotations

import importlib
import json
import logging
import math
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

from openflight import kiosk_extensions, source_chain
from openflight.source_labels import LABEL_ESTIMATED, LABEL_MEASURED

logger = logging.getLogger(__name__)

SCHEMA = "openflight.impact_location.live.v1"
ANALYSIS_MAX_WIDTH = 640
WORKER_NICE = 10
STOP_WAIT_S = 3.0
RECENT_CLIPS = 32
START_KEYS = ("golfer", "rig_geometry", "target_line", "tee_range_handoff")
PLACEMENT = "placement"
# The one impact model (C22b): the placement, degrading within itself; no hand-off.
ROUTES = (PLACEMENT,)
RESOLVED_INPUT = "impact_location"
OPS_CLUB_SPEED = "shot_ops_club_speed"
OWN_SHOT_IWR_RANGE = "shot_iwr_post_impact"

DROPPED_CODE = "dropped_the_next_shot_arrived"
DROPPED_REASON = "dropped: the next shot arrived before this one was read"
STOPPED_REASON = "the impact analysis stopped before it read this shot"
OTHER_SHOT_CODE = "analysis_failed_reading_for_another_shot"

PLAIN_REASONS: tuple[tuple[str, str], ...] = (
    (r"^no_ball_range_for_this_shot", "no radar distance to the ball on this shot"),
    (r"^ball_range_.*_implausible", "the ball's distance is implausible"),
    (r"^resting_ball_size_", "the resting ball's size disagrees with its distance"),
    (r"^resting_ball_not_found", "no resting ball found in the clip"),
    (r"^frames_saturat", "glare: the picture is saturated around the ball"),
    (r"^resting_ball_contrast_", "the ball does not stand out from what is behind it"),
    (r"^ball_never_moved", "the camera never saw the ball leave"),
    (r"^ball_departure_witnesses_disagree", "the moment the ball left is unclear"),
    (r"^ball_departure_bracket_disagrees_with_contact", "the contact estimates disagree"),
    (r"^ball_moved_before", "the ball moved before the clip's reference frames ended"),
    (r"^clip_has_\d+_frames", "the clip is too short"),
    (r"^no_background_frames", "the swing starts too early in the clip"),
    (r"^no_template_for_this_club_no_head_mask", "the club head could not be isolated in the clip"),
    (r"^no_accepted_frame_", "the head outline did not fit the frames around contact"),
    (r"^bracket_", "the frames around contact are too far apart"),
    (r"^carried_outline_has_no_heel_toe_span", "the head outline has no heel-to-toe span"),
    (r"^contact_.*(beyond_the_toe|beyond_any_iron_face)", "the reading falls off the face"),
    (r"^ball_centre_.*below_the_sole_line", "the ball sits below the head's sole line"),
    (r"^height_.*_is_off_any_face", "the height falls off the face"),
    (r"^the_ball_is_beyond_the_outline_sole", "the ball is beyond the outline's sole"),
    (r"^no_sole_line_at_contact", "no sole line at contact"),
    (r"^frame_rate_unknown", "the clip's frame rate is unknown"),
    (r"^(unreadable_frames_npz|frames_npz_is_not_a_clip)", "the camera clip could not be read"),
    (r"^head_outline_did_not_build", "the head outline did not build from this club's swings"),
    (r"^analysis_failed", "the impact analysis failed on this shot"),
    (r"^error: ", "the impact analysis failed on this shot"),
    (r"^no_outline_model_for_category_", "no head model for this club category"),
    (r"^(toe|sole)_edge_not_found_on_frame_", "the head's edge was not found around contact"),
    (r"^head_not_found_on_frame_", "the head was not found around contact"),
    (r"^orientation_.*_not_finite", "the club's orientation is not usable"),
    (r"^no_frame_after_contact", "the clip ends at contact"),
)


def _server():
    """The kiosk server, imported only on the kiosk side (the worker never loads it)."""
    from openflight import server  # noqa: PLC0415  # pylint: disable=import-outside-toplevel

    return server


def plain_reason(code: str | None) -> str:
    """A refusal code in the words the kiosk shows; an unknown code with spaces."""
    text = str(code or "not_read")
    for pattern, words in PLAIN_REASONS:
        if re.search(pattern, text):
            return words
    return text.replace("_", " ")


def _number(value: Any, digits: int = 2) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return round(number, digits) if math.isfinite(number) else None


class LiveAnalyser:
    """Reads one shot at a time with the placement, the one impact model (EXPERIMENTAL)."""

    def __init__(
        self,
        *,
        analysis_max_width: int | None = ANALYSIS_MAX_WIDTH,
        lens_id: str | None = None,
        club_part_diagnostics: bool = False,
        multiframe_comparison: bool = False,
    ):
        self.routes = ROUTES
        self.analysis_max_width = analysis_max_width
        self.lens_id = lens_id
        if not isinstance(club_part_diagnostics, bool):
            raise ValueError("club_part_diagnostics must be boolean")
        self.club_part_diagnostics = club_part_diagnostics
        if not isinstance(multiframe_comparison, bool):
            raise ValueError("multiframe_comparison must be boolean")
        self.multiframe_comparison = multiframe_comparison

    def _prepare(self, job: Mapping[str, Any]):
        from openflight.camera import impact_session  # noqa: PLC0415

        path = Path(str(job["clip_path"]))
        number = job.get("shot_number")
        clip = impact_session.Clip(path.name, path, path.name, run_dir=path.parent)
        run = impact_session.RunRecord(
            {"config": dict(job.get("start") or {}), "session_uuid": job.get("session_uuid")},
            {number: dict(job.get("shot") or {})},
            {path.name: number},
            {},
            None,
        )
        options = impact_session.Options(
            handedness=job.get("handedness"),
            analysis_max_width=self.analysis_max_width,
            lens_id=self.lens_id,
        )
        impact_session.prepare_clip(clip, {path.parent: run}, {}, options)
        return clip

    def analyse(  # pylint: disable=too-many-return-statements
        self, job: Mapping[str, Any], should_stop: Callable[[], bool] | None = None
    ) -> dict[str, Any]:
        """One shot's reading: ok with both axes, or refused with a named reason."""
        from openflight.camera import impact_location as il  # noqa: PLC0415
        from openflight.camera.impact_session import ball_size_input_decision  # noqa: PLC0415

        started = time.perf_counter()
        stop = should_stop or (lambda: False)
        stages: dict[str, float] = {}
        clip = self._prepare(job)
        stages["prepare_ms"] = (time.perf_counter() - started) * 1000.0
        base = {
            "schema": SCHEMA,
            "shot_number": job.get("shot_number"),
            "label": il.EXPERIMENTAL_LABEL,
            "club": clip.club,
            "club_category": il.club_category(clip.club),
            "handedness": clip.handedness,
            "analysis_frame_size": clip.frame_size,
            "recorded_frame_size": clip.extra.get("recorded_frame_size", clip.frame_size),
            "ball_range_source": clip.range_source,
            "ball_size_input_decision": ball_size_input_decision(clip),
            "stages_ms": stages,
            "dynamic_lie": clip.extra.get("dynamic_lie"),
            "angle_input_decisions": clip.extra.get("angle_input_decisions", {}),
            "range_input_decision": clip.extra.get("range_input_decision", {}),
            "optics_input_decision": clip.extra.get("optics_input_decision", {}),
            "contact_input_decision": clip.extra.get("contact_input_decision", {}),
        }
        if self.club_part_diagnostics:
            from .club_diagnostics import analyse_clip  # noqa: PLC0415

            diagnostic_started = time.perf_counter()
            try:
                base["club_part_diagnostics"] = analyse_clip(clip)
                base["club_part_diagnostics"]["owner"] = {
                    "session_uuid": job.get("session_uuid"),
                    "shot_number": job.get("shot_number"),
                }
            except Exception as error:  # pylint: disable=broad-exception-caught
                base["club_part_diagnostics"] = {
                    "status": "withheld_invalid_diagnostic_inputs",
                    "reason": f"diagnostic_failed_{type(error).__name__}",
                    "physical_pose": None,
                    "strike": None,
                }
            stages["club_diagnostics_ms"] = (time.perf_counter() - diagnostic_started) * 1000

        def finish(reading: dict[str, Any]) -> dict[str, Any]:
            reading["analysis_ms"] = round((time.perf_counter() - started) * 1000.0, 1)
            for key, value in stages.items():
                stages[key] = round(value, 1)
            result = {**base, **reading}
            if reading.get("status") == "dropped":
                result.pop("dynamic_lie", None)
            return result

        prepared = clip.prepared
        if prepared is None:
            shared = clip.error or "not_analysed"
        elif prepared.contact.status != "ok":
            shared = prepared.contact.reason
        else:
            shared = None
        if shared is None and stop():
            return finish(_dropped())
        readings: dict[str, dict[str, Any]] = {}

        def placement() -> source_chain.RouteResult:
            from openflight.camera import impact_placement as ip  # noqa: PLC0415

            if shared is not None:
                return shared
            placed = time.perf_counter()
            try:
                placed_clip, orientation, _scene = ip.place_clip(
                    clip,
                    job.get("shot") or {},
                    run_start,
                    multiframe_comparison=self.multiframe_comparison,
                )
            finally:
                stages["placement_ms"] = (time.perf_counter() - placed) * 1000.0
            reading = _reading(placed_clip, clip)
            if reading["status"] == "ok":
                reading["dynamic_loft_source"] = orientation.dynamic_loft.source
            reading["diagnostics"] = _plain(placed_clip.diagnostics)
            readings[PLACEMENT] = _with_inputs(reading, clip, orientation, ip.ANGLES)
            return _candidate(readings[PLACEMENT], "impact_placement")

        run_start = {
            "session_uuid": job.get("session_uuid"),
            "config": dict(job.get("start") or {}),
        }
        resolution = source_chain.resolve(
            RESOLVED_INPUT, [source_chain.Route(PLACEMENT, placement)]
        )
        record = {
            "route": resolution.route,
            "input_label": resolution.label,
            "resolution": resolution.to_dict(),
            "routes": readings,
        }
        if resolution.present:
            return finish({**_shown(readings[resolution.route]), **record})
        if any(why == DROPPED_CODE for _name, why in resolution.tried):
            return finish({**_dropped(), **record})
        # Nothing read: the placement's own reason, kept in ``resolution.tried`` too.
        last = readings.get(PLACEMENT)
        if last is None:
            last = _refused(_error_code(resolution.tried[-1][1]))
        return finish({**_shown(last), "weakest_inputs": [], **record})


def _refused(code: str) -> dict[str, Any]:
    words = plain_reason(code)
    return {
        "status": "rejected",
        "reason": words,
        "reason_code": code,
        "height_status": "rejected",
        "height_reason": words,
        "height_reason_code": code,
    }


def _dropped() -> dict[str, Any]:
    return {
        "status": "dropped",
        "reason": DROPPED_REASON,
        "reason_code": DROPPED_CODE,
        "height_status": "rejected",
        "height_reason": DROPPED_REASON,
        "height_reason_code": DROPPED_CODE,
    }


def _reading(location, clip) -> dict[str, Any]:
    if location.status != "ok":
        return _refused(location.reason)
    height_ok = location.height_status == "ok"
    face = clip.face
    return {
        "status": "ok",
        "reason": None,
        "reason_code": None,
        "impact_offset_mm": _number(location.impact_offset_mm),
        "impact_offset_sigma_mm": _number(location.impact_offset_sigma_mm),
        "height_status": location.height_status,
        "height_reason": None if height_ok else plain_reason(location.height_reason),
        "height_reason_code": None if height_ok else location.height_reason,
        "impact_height_mm": _number(location.impact_height_mm) if height_ok else None,
        "impact_height_sigma_mm": _number(location.impact_height_sigma_mm) if height_ok else None,
        "contact_frame": location.contact_frame,
        "notes": list(getattr(location, "notes", ()) or ()),
        "face_centre_height_source": face.face_centre_height.source if face else None,
        "face_centre_from_toe_source": face.face_centre_from_toe.source if face else None,
        "dynamic_loft_source": face.dynamic_loft.source if face else None,
    }


def _plain(value: Any) -> Any:
    """Diagnostics as plain JSON values (numpy scalars and arrays included)."""

    def default(item: Any) -> Any:
        tolist = getattr(item, "tolist", None)
        return tolist() if callable(tolist) else str(item)

    return json.loads(json.dumps(value, default=default))


def _shown(reading: dict[str, Any]) -> dict[str, Any]:
    """A route's reading for the record's top level; its diagnostics stay under ``routes``."""
    return {key: value for key, value in reading.items() if key != "diagnostics"}


def _error_code(why: str) -> str:
    """A route's refusal as a code: a route that raised is ``analysis_failed_<error>``."""
    if why.startswith("error: "):
        return "analysis_failed_" + why[len("error: ") :].split(":", 1)[0].strip()
    return why


def _input_labels(clip, orientation, angles: tuple[str, ...]) -> dict[str, dict[str, str]]:
    """Each input a route reads with its label (source_labels) and source.

    Orientation angles carry their provenance label (a prior is estimated); the ball
    range is measured only from the shot's own bound IWR evidence; the club speed only
    from the shot's OPS reading; the lens only with calibrated intrinsics on capture evidence
    that proves no less than every capture's (``impact_optics.ALWAYS_UNQUALIFIED``); the face
    centre is the category's population reference or a given anchor (estimated).
    """
    provenance = orientation.provenance()
    inputs = {
        name: {"label": provenance[name]["label"], "source": getattr(orientation, name).source}
        for name in angles
    }
    range_source = str(clip.range_source)
    speed_source = str(clip.extra.get("club_speed_source"))
    lens_source = str(clip.prepared.camera.source)
    inputs["ball_range"] = {
        # the shot's own IWR launch point is measured; its located tee (C9c) estimated
        "label": LABEL_MEASURED if range_source == OWN_SHOT_IWR_RANGE else LABEL_ESTIMATED,
        "source": range_source,
    }
    inputs["club_speed"] = {
        "label": LABEL_MEASURED if speed_source == OPS_CLUB_SPEED else LABEL_ESTIMATED,
        "source": speed_source,
    }
    calibrated = "calibrated" in lens_source and "uncalibrated" not in lens_source
    # calibrated optics on unproven capture evidence (impact_optics.check_mode) are estimated
    mode = (clip.extra.get("optics_input_decision") or {}).get("mode_evidence") or {}
    calibrated = calibrated and not mode.get("unproven")
    inputs["lens"] = {
        "label": LABEL_MEASURED if calibrated else LABEL_ESTIMATED,
        "source": lens_source,
    }
    inputs["face_centre"] = {
        "label": LABEL_ESTIMATED,
        "source": clip.face.face_centre_from_toe.source,
    }
    return inputs


def _with_inputs(reading: dict[str, Any], clip, orientation, angles) -> dict[str, Any]:
    """A route's reading with its inputs, their weakest label, and the orientation used."""
    inputs = _input_labels(clip, orientation, angles)
    weakest = source_chain.weakest_label(*(entry["label"] for entry in inputs.values()))
    provenance = orientation.provenance()
    return {
        **reading,
        "inputs": inputs,
        "input_label": weakest,
        "weakest_inputs": [name for name, entry in inputs.items() if entry["label"] == weakest],
        "orientation_source": " ".join(f"{n}={provenance[n]['origin']}" for n in angles),
        "orientation": {
            name: {**getattr(orientation, name).as_dict(), **provenance[name]} for name in angles
        },
    }


def _candidate(reading: dict[str, Any], source: str) -> source_chain.RouteResult:
    """A route's reading as a source_chain candidate (heel-toe offset), or its refusal code."""
    if reading.get("status") != "ok":
        return reading.get("reason_code") or "not_read"
    return source_chain.Candidate(
        reading.get("impact_offset_mm"),
        reading["input_label"],
        source,
        uncertainty=reading.get("impact_offset_sigma_mm"),
    )


def read_lines(fd: int):
    """Each line of a pipe as it arrives (a buffered reader can wait for a full block)."""
    pending = b""
    while chunk := os.read(fd, 65536):
        pending += chunk
        *lines, pending = pending.split(b"\n")
        yield from (line.decode("utf-8") for line in lines if line.strip())


def worker_main(argv: list[str]) -> int:
    """The worker process: jobs in on stdin, readings out on stdout, one JSON line each."""
    protocol = os.dup(1)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    if hasattr(os, "nice"):
        try:
            os.nice(WORKER_NICE)
        except OSError:
            pass
    settings = json.loads(argv[0]) if argv else {}
    analyser = LiveAnalyser(**settings)
    # Everything the analysis imports is loaded before stdin is read: on Windows an
    # import that looks at stdin waits for a pending pipe read on another thread.
    importlib.import_module("openflight.camera.impact_session")
    importlib.import_module("openflight.camera.impact_placement")
    importlib.import_module("cv2").setNumThreads(1)
    jobs: queue.Queue = queue.Queue(maxsize=1)
    cancelled = {"through": 0}

    def read_commands() -> None:
        for line in read_lines(sys.stdin.fileno()):
            try:
                command = json.loads(line)
            except ValueError:
                continue
            if not isinstance(command, dict):
                continue
            if command.get("type") == "job":
                jobs.put(command)
            elif command.get("type") == "cancel":
                cancelled["through"] = max(cancelled["through"], int(command.get("through") or 0))
            elif command.get("type") == "stop":
                break
        jobs.put(None)

    threading.Thread(target=read_commands, name="impact-live-commands", daemon=True).start()
    while True:
        job = jobs.get()
        if job is None:
            return 0
        job_id = int(job["job_id"])
        if cancelled["through"] >= job_id:
            continue
        try:
            reading = analyser.analyse(job, should_stop=lambda: cancelled["through"] >= job_id)
        except Exception as error:  # pylint: disable=broad-exception-caught
            logger.warning("[IMPACT] shot #%s failed: %s", job.get("shot_number"), error)
            reading = _refused(f"analysis_failed_{type(error).__name__}")
        message = {"type": "result", "job_id": job_id, "reading": reading}
        os.write(protocol, (json.dumps(message) + "\n").encode("utf-8"))


class ProcessRunner:
    """The worker process, started at low priority with one thread for its maths."""

    def __init__(self, on_result: Callable[[dict], None], *, settings: dict | None = None):
        self._on_result = on_result
        self._settings = dict(settings or {})
        self._lock = threading.Lock()
        self._process: subprocess.Popen | None = None
        self._start()

    def _start(self) -> None:
        env = {**os.environ, "OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1"}
        flags = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
        process = subprocess.Popen(  # pylint: disable=consider-using-with
            [sys.executable, "-m", __name__, "--worker", json.dumps(self._settings)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            bufsize=0,
            env=env,
            creationflags=flags,
        )
        self._process = process
        threading.Thread(
            target=self._read, args=(process,), name="impact-live-results", daemon=True
        ).start()

    def _read(self, process: subprocess.Popen) -> None:
        try:
            for line in read_lines(process.stdout.fileno()):
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if isinstance(message, dict) and message.get("type") == "result":
                    self._on_result(message)
        except (OSError, UnicodeError) as error:
            logger.warning("[IMPACT] result pipe failed: %s", error)
            if process.poll() is None:
                process.terminate()
        finally:
            self._on_result({"type": "worker_exited", "runner": self})

    @staticmethod
    def _write(process: subprocess.Popen, command: dict) -> None:
        process.stdin.write((json.dumps(command, default=str) + "\n").encode("utf-8"))
        process.stdin.flush()

    def alive(self) -> bool:
        """Whether the worker process is running."""
        return self._process is not None and self._process.poll() is None

    def submit(self, job: dict) -> None:
        """Queue one shot's job; raises OSError when the worker cannot take it."""
        with self._lock:
            if not self.alive():
                raise OSError("the impact worker is not running")
            self._write(self._process, {"type": "job", **job})

    def cancel_through(self, job_id: int) -> None:
        """Drop every job up to ``job_id``, the one being read included."""
        with self._lock:
            if self.alive():
                try:
                    self._write(self._process, {"type": "cancel", "through": job_id})
                except OSError:
                    pass

    def stop(self) -> None:
        """Ask the worker to finish, and end it if it does not."""
        with self._lock:
            process, self._process = self._process, None
        if process is None:
            return
        try:
            self._write(process, {"type": "stop"})
            process.stdin.close()
        except OSError:
            pass
        try:
            process.wait(timeout=STOP_WAIT_S)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=STOP_WAIT_S)


@dataclass
class _OpenJob:
    shot: Any
    session_uuid: str | None
    submitted: float
    runner: Any = None
    body_path: Path | None = None


class Dispatcher:
    """Retains shot requests with one active worker job and spooled waiting bodies."""

    def __init__(self, runner_factory, publish, log):
        self._runner_factory = runner_factory
        self._publish = publish
        self._log = log
        self._lock = threading.Lock()
        self._open: dict[int, _OpenJob] = {}
        self._next_id = 0
        self._runner = None
        self._waiting = deque()
        self._active_id = None
        self._spool = None
        self._stopped = False
        self._publishing = 0

    @contextmanager
    def checkpoint_guard(self):
        """Exclude admission and require every retained result callback to finish."""
        if not self._lock.acquire(blocking=False):
            raise RuntimeError("Impact admission or publication is busy")
        try:
            if self._open or self._active_id is not None or self._waiting or self._publishing:
                raise RuntimeError("Impact analysis is still writing evidence")
            yield
        finally:
            self._lock.release()

    def _ensure_runner(self):
        if self._runner is None:
            self._runner = self._runner_factory(self.on_result)
        return self._runner

    def warm(self) -> None:
        """Start the worker now, so its imports are done before the first shot."""
        try:
            with self._lock:
                if self._stopped:
                    return
                self._ensure_runner()
        except OSError as error:
            logger.warning("[IMPACT] the impact worker did not start: %s", error)

    def submit(self, shot, body: dict) -> int:
        """Send one shot's clip to the worker; its reading arrives in ``on_result``."""
        with self._lock:
            self._next_id += 1
            job_id = self._next_id
            job = _OpenJob(shot, body.get("session_uuid"), time.monotonic())
            self._open[job_id] = job
            try:
                if self._stopped:
                    raise OSError("impact analysis is stopped")
                if self._spool is None:
                    self._spool = tempfile.TemporaryDirectory(prefix="openflight-impact-")
                job.body_path = Path(self._spool.name) / f"{job_id}.json"
                job.body_path.write_text(json.dumps(body, default=str), encoding="utf-8")
                self._waiting.append(job_id)
                queued = True
            except (OSError, TypeError, ValueError):
                queued = False
        if queued:
            self._dispatch_next()
        else:
            self._finish(job_id, _refused("analysis_failed_job_not_retained"))
        return job_id

    def next_shot_arrived(self) -> None:
        """Keep active and waiting readings: D19 is a goal, never a cutoff."""

    def _dispatch_next(self) -> None:
        while True:
            with self._lock:
                if self._active_id is not None or not self._waiting or self._stopped:
                    return
                job_id = self._waiting.popleft()
                job = self._open[job_id]
                self._active_id = job_id
                try:
                    runner = self._ensure_runner()
                except OSError:
                    runner = None
                job.runner = runner
            try:
                if runner is None:
                    raise OSError("the impact worker did not start")
                body = json.loads(job.body_path.read_text(encoding="utf-8"))
                runner.submit({**body, "job_id": job_id})
                job.body_path.unlink(missing_ok=True)
                return
            except (OSError, TypeError, ValueError) as error:
                logger.warning(
                    "[IMPACT] worker did not take shot #%s: %s", job.shot.shot_number, error
                )
                with self._lock:
                    if self._runner is runner:
                        self._runner = None
                self._finish(job_id, _refused("analysis_failed_worker_unavailable"), dispatch=False)

    def on_result(self, message: dict) -> None:
        """A reading from the worker, or word that it exited."""
        if message.get("type") == "worker_exited":
            runner = message.get("runner")
            if runner is None:
                return
            with self._lock:
                orphans = sorted(k for k, job in self._open.items() if job.runner is runner)
                if self._runner is runner:
                    self._runner = None
            for job_id in orphans:
                self._finish(job_id, {**_refused("worker_stopped"), "reason": STOPPED_REASON})
            return
        job_id = message.get("job_id")
        if not isinstance(job_id, int) or isinstance(job_id, bool):
            return
        with self._lock:
            if job_id != self._active_id:
                return
        reading = message.get("reading")
        self._finish(
            job_id,
            dict(reading)
            if isinstance(reading, dict)
            else _refused("analysis_failed_invalid_worker_reading"),
        )

    def _finish(self, job_id: int, reading: dict, *, dispatch=True) -> None:
        with self._lock:
            job = self._open.pop(job_id, None)
            if self._active_id == job_id:
                self._active_id = None
            if job is not None:
                self._publishing += 1
        if job is None:
            return
        try:
            self._publish_finished(job, reading)
        finally:
            with self._lock:
                self._publishing -= 1
        if dispatch:
            self._dispatch_next()

    def _publish_finished(self, job, reading):
        if job.body_path is not None:
            try:
                job.body_path.unlink(missing_ok=True)
            except OSError as error:
                logger.warning("[IMPACT] retained job cleanup failed: %s", error)
        if reading.get("shot_number") not in (None, job.shot.shot_number):
            logger.warning(
                "[IMPACT] a reading for shot #%s came back on shot #%s; not shown",
                reading.get("shot_number"),
                job.shot.shot_number,
            )
            reading = {**_refused(OTHER_SHOT_CODE), "shot_number": job.shot.shot_number}
        reading["latency_ms"] = round((time.monotonic() - job.submitted) * 1000.0, 1)
        try:
            self._publish(job.shot, reading, job.session_uuid)
            self._log(job.session_uuid, {"shot_number": job.shot.shot_number, **reading})
        except Exception as error:  # pylint: disable=broad-exception-caught
            logger.warning("[IMPACT] shot #%s reading not shown: %s", job.shot.shot_number, error)

    def stop(self) -> None:
        """Stop the worker (kiosk shutdown)."""
        with self._lock:
            runner, self._runner = self._runner, None
            self._stopped = True
            self._waiting.clear()
            pending = list(self._open)
        if runner is not None:
            runner.stop()
        for job_id in pending:
            self._finish(
                job_id, {**_refused("worker_stopped"), "reason": STOPPED_REASON}, dispatch=False
            )
        if self._spool is not None:
            self._spool.cleanup()


class ImpactLiveExtension(kiosk_extensions.KioskExtension):
    """The kiosk's hooks: retain each shot's clip request and publish its late reading.

    Off until the kiosk configures it (``configure``), so importing it changes nothing.
    """

    name = "impact_live"

    def __init__(self, runner_factory=None):
        self.enabled = False
        self.club_part_diagnostics = False
        self.multiframe_comparison = False
        self._start: dict[str, Any] = {}
        self._clips: dict[tuple, str] = {}
        self.dispatcher = Dispatcher(
            runner_factory
            or (
                lambda on_result: ProcessRunner(
                    on_result,
                    settings={
                        "club_part_diagnostics": self.club_part_diagnostics,
                        "multiframe_comparison": self.multiframe_comparison,
                    },
                )
            ),
            self._publish,
            self._log,
        )

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--impact-multiframe-comparison",
            action="store_true",
            help="Include conditional model-clock multi-frame comparison diagnostics",
        )
        parser.add_argument(
            "--impact-club-part-diagnostics",
            action="store_true",
            help="Include experimental club-image evidence with post-shot impact readings",
        )
        parser.add_argument(
            "--no-impact-live",
            action="store_true",
            help="Do not read the experimental impact location after each shot",
        )

    def configure(self, args, parser) -> None:
        self.enabled = not getattr(args, "no_impact_live", False)
        self.club_part_diagnostics = getattr(args, "impact_club_part_diagnostics", False) is True
        value = getattr(args, "impact_multiframe_comparison", False)
        if not isinstance(value, bool):
            raise ValueError("multiframe_comparison must be boolean")
        self.multiframe_comparison = value

    def session_start_config(self, config: dict) -> None:
        start = {key: config.get(key) for key in START_KEYS if key in config}
        self._start = json.loads(json.dumps(start, default=str))

    def after_camera_setup(self) -> None:
        if self.enabled and (_server().camera_capture_config or {}).get("enabled"):
            self.dispatcher.warm()

    def on_shot_accepted(self, shot) -> None:
        if self.enabled:
            self.dispatcher.next_shot_arrived()

    def on_camera_capture(self, shot, camera_capture) -> None:
        if not self.enabled or not getattr(camera_capture, "valid", False):
            return
        if getattr(camera_capture, "path", None) is None:
            return
        self._clips[(shot.camera_fusion_session_uuid, shot.shot_number)] = str(camera_capture.path)
        while len(self._clips) > RECENT_CLIPS:
            self._clips.pop(next(iter(self._clips)))

    def on_capture_completed(self, shot, *, background_work_complete: bool) -> None:
        """Release an unconfirmed candidate's cached path once its worker has finished."""
        from openflight.strike_corroboration import accepted, required

        if background_work_complete and required(shot) and not accepted(shot):
            self._clips.pop((shot.camera_fusion_session_uuid, shot.shot_number), None)

    def after_shot_published(self, shot, *, update_kind: str) -> None:
        if not self.enabled:
            return
        path = self._clips.pop((shot.camera_fusion_session_uuid, shot.shot_number), None)
        if path is None:
            return
        server = _server()
        # the hand the shot was hit with, not one the golfer chose since
        handed = server.shot_handedness(shot)
        self.dispatcher.submit(
            shot,
            {
                "session_uuid": shot.camera_fusion_session_uuid,
                "shot_number": shot.shot_number,
                "clip_path": path,
                "shot": json.loads(json.dumps(server.shot_to_dict(shot), default=str)),
                "start": deepcopy(self._start),
                "handedness": "left" if handed == "LH" else "right",
            },
        )

    def on_shutdown(self) -> None:
        self.dispatcher.stop()

    @staticmethod
    def _publish(shot, reading: dict, session_uuid: str | None) -> None:
        shot.impact_location = reading
        _server().publish_shot_update(
            shot,
            update={"reason": "impact_location", "status": reading.get("status")},
            session_uuid=session_uuid,
        )

    @staticmethod
    def _log(session_uuid: str | None, record: dict) -> None:
        session_log = _server().get_session_logger()
        if session_log is None:
            return
        active = getattr(session_log, "active_session_uuid", None)
        if session_uuid is not None and active != session_uuid:
            return
        session_log.log_event("impact_location", record)


extension = kiosk_extensions.register(ImpactLiveExtension())

if __name__ == "__main__" and sys.argv[1:2] == ["--worker"]:
    sys.exit(worker_main(sys.argv[2:]))
