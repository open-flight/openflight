"""
Session logging for OpenFlight field testing.

Provides structured logging of all radar data, shots, and metrics
for analysis and debugging.
"""

import json
import logging
import threading
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from . import __version__
from .launch_monitor import Shot
from .runtime_provenance import capture_runtime_provenance

# Version of the session JSONL format itself. Bump on breaking changes to
# entry structure; additive changes (new fields, new entry types) do not
# require a bump. Consumed by offline analysis and (eventually) cloud sync.
SESSION_FORMAT_VERSION = 2


@dataclass
class SessionMetadata:
    """Metadata about a logging session."""

    session_id: str
    start_time: str
    radar_port: Optional[str]
    firmware_version: Optional[str]
    camera_enabled: bool
    camera_model: Optional[str]
    config: Dict[str, Any]
    mode: str  # "rolling-buffer" or "mock"
    trigger_type: Optional[str]  # For rolling-buffer mode: "sound" or "speed"
    # Globally unique session identity for cloud sync dedupe. The
    # timestamp-based session_id stays for filenames and display; this
    # UUID travels inside the data so renamed/copied session files keep
    # their identity (see docs/reference/cloud-uploader-spec.md).
    session_uuid: str = ""
    format_version: int = SESSION_FORMAT_VERSION
    app_version: str = ""
    runtime_provenance: Optional[Dict[str, Any]] = None


class SessionLogger:
    """
    Comprehensive session logger for field testing.

    Creates structured log files with semantic naming:
    - session_YYYYMMDD_HHMMSS_<location>.jsonl - Main session log (JSON lines)
    - radar_raw_YYYYMMDD_HHMMSS.log - Raw radar serial data

    Log entry types:
    - session_start: Session metadata
    - session_end: Session summary
    - shot_detected: A shot was recorded
    - config_change: Radar configuration changed
    - error: Processing failures (component, context, optional exception metadata)
    """

    DEFAULT_LOG_DIR = Path.home() / "openflight_sessions"

    def __init__(
        self,
        log_dir: Optional[Path] = None,
        location: str = "range",
        enabled: bool = True,
        provenance_collector: Optional[Callable[[Path, str], Dict[str, Any]]] = None,
    ):
        """
        Initialize session logger.

        Args:
            log_dir: Directory for log files (default: ~/openflight_sessions)
            location: Location identifier for file naming (e.g., "range", "course", "home")
            enabled: Whether logging is enabled
        """
        self.log_dir = Path(log_dir) if log_dir else self.DEFAULT_LOG_DIR
        self.location = location
        self.enabled = enabled
        self._provenance_collector = provenance_collector or capture_runtime_provenance

        self._session_id: Optional[str] = None
        self._session_uuid: Optional[str] = None
        self._session_file: Optional[Any] = None
        self._session_path: Optional[Path] = None
        self._raw_path: Optional[Path] = None

        # Serializes all access to ``_session_file``. The log_* methods are
        # called concurrently from the OPS243 capture thread, the K-LD7
        # stream thread, and Flask-SocketIO handlers; without this lock,
        # large entries' writes interleave (corrupting the JSONL replay
        # corpus) and a write can race end_session() closing the file.
        self._write_lock = threading.Lock()

        # Counters for session summary
        self._stats = {
            "shots_detected": 0,
            "errors": 0,
        }

        # Setup Python logger for raw radar data
        self._raw_logger = logging.getLogger("ops243.raw")
        self._radar_logger = logging.getLogger("ops243")

    def start_session(
        self,
        radar_port: Optional[str] = None,
        firmware_version: Optional[str] = None,
        camera_enabled: bool = False,
        camera_model: Optional[str] = None,
        config: Optional[Dict[str, Any]] = None,
        mode: str = "rolling-buffer",
        trigger_type: Optional[str] = None,
    ) -> str:
        """
        Start a new logging session.

        Args:
            radar_port: Serial port for radar
            firmware_version: Radar firmware version
            camera_enabled: Whether camera is enabled
            camera_model: Camera/YOLO model being used
            config: Current radar configuration
            mode: Radar mode ("rolling-buffer" or "mock")
            trigger_type: Trigger strategy for rolling-buffer mode

        Returns:
            Session ID
        """
        if not self.enabled:
            return ""

        # Create log directory
        self.log_dir.mkdir(parents=True, exist_ok=True)

        # Generate session ID and filenames
        timestamp = datetime.now()
        self._session_id = timestamp.strftime("%Y%m%d_%H%M%S")

        # Semantic file naming: session_DATE_TIME_LOCATION.jsonl
        session_filename = f"session_{self._session_id}_{self.location}.jsonl"
        raw_filename = f"radar_raw_{self._session_id}.log"

        session_path = self.log_dir / session_filename
        raw_path = self.log_dir / raw_filename
        # Setup raw radar logging to file
        self._session_path = session_path
        self._raw_path = raw_path
        self._setup_raw_logging()

        # Reset stats
        self._stats = {k: 0 for k in self._stats}

        # Write session start entry
        session_uuid = str(uuid.uuid4())
        try:
            runtime_provenance = self._provenance_collector(self.log_dir, session_uuid)
        except Exception as exc:  # Provenance must never interrupt acquisition.
            runtime_provenance = {
                "schema_version": 1,
                "scope": "Runtime provenance was requested at session startup.",
                "limitations": [
                    "Runtime provenance collection failed before a snapshot was saved."
                ],
                "repository": {"status": "unavailable", "reason": str(exc)},
                "source_snapshot": {"status": "unavailable", "reason": str(exc)},
            }

        metadata = SessionMetadata(
            session_id=self._session_id,
            start_time=timestamp.isoformat(),
            radar_port=radar_port,
            firmware_version=firmware_version,
            camera_enabled=camera_enabled,
            camera_model=camera_model,
            config=config or {},
            mode=mode,
            trigger_type=trigger_type,
            session_uuid=session_uuid,
            format_version=SESSION_FORMAT_VERSION,
            app_version=__version__,
            runtime_provenance=runtime_provenance,
        )

        started_at_utc = datetime.now().astimezone().astimezone(timezone.utc).isoformat()
        session_start = (
            json.dumps(
                {
                    "ts": datetime.now().isoformat(),
                    "started_at_utc": started_at_utc,
                    "type": "session_start",
                    **asdict(metadata),
                }
            )
            + "\n"
        )
        with self._write_lock:
            if self._session_file:
                self._session_file.close()
            session_file = open(session_path, "w", encoding="utf-8")
            self._session_file = session_file
            self._session_uuid = session_uuid
            session_file.write(session_start)
            session_file.flush()

        print(f"[SESSION] Started logging: {self._session_path}")
        print(f"[SESSION] Mode: {mode}" + (f" (trigger: {trigger_type})" if trigger_type else ""))
        print(f"[SESSION] Raw radar log: {self._raw_path}")

        return self._session_id

    def log_connection(
        self,
        device: str,
        port: str,
        baud: int = 0,
        firmware: str = None,
        radc_available: bool = None,
        **kwargs,
    ):
        """Log device connection details."""
        if not self.enabled:
            return
        entry = {
            "device": device,
            "port": port,
            "baud": baud,
        }
        if firmware:
            entry["firmware"] = firmware
        if radc_available is not None:
            entry["radc_available"] = radc_available
        entry.update(kwargs)
        self._write_entry("connection", entry)

    def log_clock_sync(self, device: str, port: str, summary: Dict[str, Any]):
        """Log an OPS clock-sync block (radar-clock -> host-epoch mapping).

        The ``summary`` comes from OPS243Radar.read_clock_sync and carries the
        per-read offsets plus the best offset/latency, so the radar's internal
        trigger_time can be converted to a host epoch in live capture and
        offline analysis.
        """
        if not self.enabled:
            return
        entry = {"device": device, "port": port}
        if summary:
            entry.update(summary)
        self._write_entry("ops_clock_sync", entry)

    def log_ops_capture_evidence(self, evidence: Dict[str, Any]):
        """Retain original dump evidence before shot acceptance and radar re-arm."""
        if self.enabled:
            self._write_entry("ops_capture_evidence", evidence)

    def _setup_raw_logging(self):
        """Configure Python logging for raw radar data."""
        # Remove existing handlers
        for handler in self._raw_logger.handlers[:]:
            self._raw_logger.removeHandler(handler)
        for handler in self._radar_logger.handlers[:]:
            self._radar_logger.removeHandler(handler)

        # Add file handler for raw data
        file_handler = logging.FileHandler(self._raw_path)
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(
            logging.Formatter("%(asctime)s.%(msecs)03d - %(message)s", datefmt="%H:%M:%S")
        )

        self._raw_logger.addHandler(file_handler)
        self._raw_logger.setLevel(logging.DEBUG)

        self._radar_logger.addHandler(file_handler)
        self._radar_logger.setLevel(logging.DEBUG)

    def end_session(self):
        """End the current logging session and write summary."""
        if not self.enabled or not self._session_file:
            return

        # Calculate session duration
        end_time = datetime.now()

        # Write session end with summary
        summary = {
            "end_time": end_time.isoformat(),
            "stats": self._stats.copy(),
        }

        self._write_entry("session_end", summary)

        # Close the session file under the write lock so it cannot be
        # closed out from under a concurrent _write_entry call.
        with self._write_lock:
            if self._session_file:
                self._session_file.close()
                self._session_file = None
            self._session_uuid = None

        # Remove logging handlers
        for handler in self._raw_logger.handlers[:]:
            handler.close()
            self._raw_logger.removeHandler(handler)
        for handler in self._radar_logger.handlers[:]:
            handler.close()
            self._radar_logger.removeHandler(handler)

        print(f"[SESSION] Ended. Total shots: {self._stats['shots_detected']}")
        print(f"[SESSION] Logs saved to: {self._session_path}")

    @contextmanager
    def frozen_evidence(self):
        """Flush and exclude both JSONL and raw logging without closing the owner."""
        handlers = sorted(set(self._raw_logger.handlers + self._radar_logger.handlers), key=id)
        if not self._write_lock.acquire(blocking=False):
            raise RuntimeError("Session evidence writer is busy")
        acquired = []
        try:
            for handler in handlers:
                if handler.lock is None or not handler.lock.acquire(blocking=False):
                    raise RuntimeError("Raw evidence writer is busy")
                acquired.append(handler)
            if self._session_file:
                self._session_file.flush()
            for handler in handlers:
                handler.flush()
            yield
        finally:
            for handler in reversed(acquired):
                handler.release()
            self._write_lock.release()

    def _write_entry(self, entry_type: str, data: Dict[str, Any]):
        """Write a log entry to the session file.

        Serialized with ``_write_lock`` so concurrent log_* calls from
        different threads cannot interleave a partial line into the JSONL
        stream or write to a file that end_session() is closing. The entry
        is serialized outside the lock to keep the critical section to the
        write+flush.
        """
        if not self._session_file:
            return

        line = json.dumps({"ts": datetime.now().isoformat(), "type": entry_type, **data}) + "\n"

        with self._write_lock:
            if not self._session_file:
                return
            self._session_file.write(line)
            self._session_file.flush()

    def log_shot(
        self,
        shot: Shot,
        pipeline_ms: Optional[Dict] = None,
        *,
        expected_session_uuid: Optional[str] = None,
    ) -> bool:
        """Log a shot using the canonical raw shot schema."""
        if not self.enabled:
            return False

        data = self._shot_entry_data(shot, pipeline_ms)
        with self._write_lock:
            if not self._session_file or (
                expected_session_uuid is not None and self._session_uuid != expected_session_uuid
            ):
                return False
            self._stats["shots_detected"] += 1
            if data["shot_number"] is None:
                data["shot_number"] = self._stats["shots_detected"]
            line = (
                json.dumps({"ts": datetime.now().isoformat(), "type": "shot_detected", **data})
                + "\n"
            )
            self._session_file.write(line)
            self._session_file.flush()
            return True

    def log_shot_update(
        self,
        shot: Shot,
        pipeline_ms: Optional[Dict] = None,
        *,
        update: Dict[str, Any],
        expected_session_uuid: Optional[str] = None,
    ) -> bool:
        """Log a fuller version of a logged shot (``shot_updated``); never counted as another."""
        if not self.enabled:
            return False
        if isinstance(shot.shot_number, bool) or not isinstance(shot.shot_number, int):
            return False
        if shot.shot_number <= 0:
            return False

        data = self._shot_entry_data(shot, pipeline_ms)
        line = (
            json.dumps(
                {"ts": datetime.now().isoformat(), "type": "shot_updated", **data, "update": update}
            )
            + "\n"
        )
        with self._write_lock:
            if not self._session_file or (
                expected_session_uuid is not None and self._session_uuid != expected_session_uuid
            ):
                return False
            self._session_file.write(line)
            self._session_file.flush()
            return True

    @staticmethod
    def _shot_entry_data(shot: Shot, pipeline_ms: Optional[Dict]) -> Dict[str, Any]:
        """The canonical raw shot schema shared by shot_detected and shot_updated."""
        data = shot.to_dict()
        if pipeline_ms is not None:
            data["pipeline_ms"] = pipeline_ms
            monotonic_stages = {
                stage: "host_monotonic" for stage in pipeline_ms if stage != "initial_ui"
            }
            data["pipeline_timing"] = {
                "schema_version": 1,
                "legacy": True,
                "authoritative_contract": "stage_timing",
                "clock_domains": {
                    "initial_ui": "host_epoch_difference",
                    **monotonic_stages,
                },
                "definitions": {
                    "initial_ui": (
                        "legacy inferred-impact wall difference to initial server WebSocket "
                        "emit return; does not include browser rendering, receive, or paint"
                    ),
                    "iwr6843": (
                        "legacy aggregate IWR server operation; not UART transport duration"
                    ),
                    "camera_capture": "camera association wait, overlapped with IWR when enabled",
                    "camera_wait": "non-overlapped wait after radar stages",
                    "enrichment": "optional-hardware worker elapsed time",
                },
                "unavailable": {
                    "browser_receive": "not instrumented",
                    "browser_paint": "not instrumented",
                },
            }
        return data

    def log_shot_pinned(
        self,
        expected_session_uuid: str,
        shot: Shot,
        pipeline_ms: Optional[Dict] = None,
    ) -> bool:
        """Write a shot only while the session pinned at admission remains active."""
        return self.log_shot(
            shot,
            pipeline_ms,
            expected_session_uuid=expected_session_uuid,
        )

    def log_shot_publication(
        self,
        expected_session_uuid: str,
        evidence: Dict[str, Any],
    ) -> bool:
        """Persist post-emit timing evidence without counting another shot."""
        if (
            not self.enabled
            or evidence.get("session_uuid") != expected_session_uuid
            or not isinstance(evidence.get("shot_number"), int)
            or evidence["shot_number"] <= 0
        ):
            return False
        line = (
            json.dumps(
                {"ts": datetime.now().isoformat(), "type": "shot_publication", **evidence},
                allow_nan=False,
            )
            + "\n"
        )
        with self._write_lock:
            if not self._session_file or self._session_uuid != expected_session_uuid:
                return False
            self._session_file.write(line)
            self._session_file.flush()
            return True

    @property
    def active_session_uuid(self) -> Optional[str]:
        """Return the UUID only while its session file remains writable."""
        with self._write_lock:
            return self._session_uuid if self._session_file else None

    def log_pinned(self, entry_type: str, expected_session_uuid: str, data: Dict[str, Any]) -> bool:
        """Write one strict-JSON entry only to the session pinned at shot admission."""
        if not self.enabled:
            return False
        line = (
            json.dumps(
                {"ts": datetime.now().isoformat(), "type": entry_type, **data}, allow_nan=False
            )
            + "\n"
        )
        with self._write_lock:
            if not self._session_file or self._session_uuid != expected_session_uuid:
                return False
            self._session_file.write(line)
            self._session_file.flush()
            return True

    def log_shot_enrichment(self, expected_session_uuid: str, lifecycle: Dict[str, Any]) -> bool:
        """Record deadline continuation and how each late enrichment result was applied."""
        return self.log_pinned("shot_enrichment", expected_session_uuid, lifecycle)

    def log_camera_capture(
        self,
        *,
        shot_number: int,
        shot_timestamp: Optional[float],
        trigger_timestamp: Optional[float],
        capture_path: Optional[str],
        metadata: Optional[Dict] = None,
        capture_error: Optional[str] = None,
    ):
        """Log a high-speed camera clip saved for offline shot correlation."""
        if not self.enabled:
            return

        self._write_entry(
            "camera_capture",
            {
                "shot_number": shot_number,
                "shot_timestamp": shot_timestamp,
                "trigger_timestamp": trigger_timestamp,
                "trigger_delta_ms": (
                    (trigger_timestamp - shot_timestamp) * 1000.0
                    if shot_timestamp is not None and trigger_timestamp is not None
                    else None
                ),
                "capture_path": capture_path,
                "capture_error": capture_error,
                "metadata": metadata or {},
            },
        )

    def log_camera_trigger_rejected(
        self,
        *,
        trigger_timestamp: float,
        reason: str,
        detail: Optional[str] = None,
        pending_saves: Optional[int] = None,
    ):
        """Log a trigger edge the camera refused, with the reason, even without a shot."""
        if not self.enabled:
            return

        self._write_entry(
            "camera_trigger_rejected",
            {
                "trigger_timestamp": trigger_timestamp,
                "reason": reason,
                "detail": detail,
                "pending_saves": pending_saves,
            },
        )

    def log_kld7_buffer(
        self,
        shot_number: int,
        shot_timestamp: float,
        orientation: str,
        buffer_frames: list,
        ball_angle: Optional[Dict] = None,
        club_angle: Optional[Dict] = None,
    ):
        """Log K-LD7 frame timing alongside OPS243 shot data."""
        if not self.enabled:
            return

        radc_frame_count = sum(1 for frame in buffer_frames if frame.get("has_radc"))
        self._write_entry(
            "kld7_buffer",
            {
                "shot_number": shot_number,
                "shot_timestamp": shot_timestamp,
                "orientation": orientation,
                "frame_count": len(buffer_frames),
                "radc_frame_count": radc_frame_count,
                "frames": buffer_frames,
                "ball_angle": ball_angle,
                "club_angle": club_angle,
            },
        )

    def log_iwr6843_capture(
        self,
        *,
        shot_number: int,
        shot_timestamp: Optional[float],
        trigger_timestamp: Optional[float],
        capture_path: Optional[str],
        capture_bytes: int,
        dump_duration_s: Optional[float],
        capture_error: Optional[str],
        ball_speed_mph: float,
        measurement: Optional[Dict] = None,
        club_path: Optional[Dict] = None,
        temperature_report: Optional[Dict[str, Any]] = None,
        runtime_config: Optional[Dict[str, Any]] = None,
        runtime_config_sha256: Optional[str] = None,
        launch_range: Optional[Dict[str, Any]] = None,
        ball_range: Optional[Dict[str, Any]] = None,
        gate_event: Optional[Dict[str, Any]] = None,
        partial_capture: Optional[Dict[str, Any]] = None,
        dump_transfer_timing: Optional[Dict[str, Any]] = None,
        gate_to_request_ns: Optional[int] = None,
        gate_to_request_uncertainty_ns: Optional[int] = None,
    ):
        """Log the TI raw-dump reference and complete LCMF evidence, with the shot's IWR ranges.

        ``capture_path`` only ever names a complete dump. A transfer that failed
        keeps its bytes in ``partial_capture`` (a ``.partial.l3dump`` path, its
        bytes, the size its header declares, ``complete``), never in the capture.
        ``dump_transfer_timing`` holds the transfer's absolute host monotonic marks
        (``request_written_ns`` .. ``cli_ready_ns``); ``gate_to_request_ns`` is the
        request after the GATE's kernel tick interval midpoint, +- the interval's
        half-width ``gate_to_request_uncertainty_ns``.
        """
        if not self.enabled:
            return
        self._write_entry(
            "iwr6843_capture",
            {
                "shot_number": shot_number,
                "shot_timestamp": shot_timestamp,
                "trigger_timestamp": trigger_timestamp,
                "trigger_delta_ms": (
                    round((trigger_timestamp - shot_timestamp) * 1000.0, 3)
                    if trigger_timestamp is not None and shot_timestamp is not None
                    else None
                ),
                "capture_path": capture_path,
                "capture_bytes": capture_bytes,
                "capture_complete": capture_error is None and capture_bytes > 0,
                "partial_capture": partial_capture,
                "dump_duration_s": dump_duration_s,
                "capture_error": capture_error,
                "ball_speed_source": "ops243",
                "ball_speed_mph": ball_speed_mph,
                "measurement": measurement,
                "club_path": club_path,
                "temperature_report": temperature_report,
                "runtime_config": runtime_config,
                "launch_range": launch_range,
                "ball_range": ball_range,
                "gate_event": gate_event,
                "dump_transfer_timing": dump_transfer_timing,
                "gate_to_request_ns": gate_to_request_ns,
                "gate_to_request_uncertainty_ns": gate_to_request_uncertainty_ns,
                "runtime_config_sha256": runtime_config_sha256,
            },
        )

    def log_event(self, entry_type: str, data: Dict[str, Any]) -> None:
        """Log one named event with its data (a target line moving, a face photo)."""
        if self.enabled:
            self._write_entry(entry_type, data)

    def log_config_change(self, config: Dict[str, Any], source: str = "user"):
        """Log a radar configuration change."""
        if not self.enabled:
            return

        self._write_entry(
            "config_change",
            {
                "config": config,
                "source": source,
            },
        )

    def log_sim_send(
        self,
        target: str,
        shot_number: int,
        provenance: Dict[str, str],
        values: Optional[Dict[str, Any]] = None,
    ):
        """Log a shot forwarded to a simulator connector."""
        if not self.enabled:
            return

        self._write_entry(
            "sim_send",
            {
                "sent": True,
                "target": target,
                "shot_number": shot_number,
                "provenance": provenance,
                "values": values or {},
            },
        )

    def log_sim_not_sent(
        self,
        targets: List[str],
        reason: str,
        missing: List[str],
        shot_timestamp: str,
    ):
        """Log a shot withheld from the simulators, with the reason; no shot number is spent."""
        if not self.enabled:
            return

        self._write_entry(
            "sim_send",
            {
                "sent": False,
                "targets": list(targets),
                "reason": reason,
                "missing": list(missing),
                "shot_timestamp": shot_timestamp,
            },
        )

    def log_sim_status(
        self,
        target: str,
        state: str,
        host: str = "",
        port: int = 0,
        message: str = "",
        attempt: int = 0,
        next_retry_in_s: float = 0.0,
    ):
        """Log a simulator connector connection-state change."""
        if not self.enabled:
            return

        self._write_entry(
            "sim_status",
            {
                "target": target,
                "state": state,
                "host": host,
                "port": port,
                "message": message,
                "attempt": attempt,
                "next_retry_in_s": next_retry_in_s,
            },
        )

    def log_sim_player(self, target: str, handed: str, club: str):
        """Log a player/club update pushed by a simulator."""
        if not self.enabled:
            return

        self._write_entry(
            "sim_player",
            {
                "target": target,
                "handed": handed,
                "club": club,
            },
        )

    def log_power_status(self, status: Dict[str, Any]) -> None:
        """Log a battery snapshot or power-state transition."""
        if not self.enabled:
            return
        self._write_entry("power_status", status)

    def log_trigger_event(
        self,
        trigger_type: str,
        accepted: bool,
        reason: str = "",
        response_bytes: int = 0,
        total_readings: int = 0,
        outbound_readings: int = 0,
        inbound_readings: int = 0,
        peak_outbound_mph: float = 0.0,
        peak_inbound_mph: float = 0.0,
        all_outbound_speeds: Optional[List[float]] = None,
        all_inbound_speeds: Optional[List[float]] = None,
        ball_speed_mph: Optional[float] = None,
        club_speed_mph: Optional[float] = None,
        spin_rpm: Optional[float] = None,
        table_carry_estimate_yards: Optional[float] = None,
        latency_ms: Optional[float] = None,
        stage_timing: Optional[Dict] = None,
    ):
        """Log the single enriched event for one physical trigger."""
        if not self.enabled:
            return

        if "triggers_total" not in self._stats:
            self._stats["triggers_total"] = 0
            self._stats["triggers_accepted"] = 0
            self._stats["triggers_rejected"] = 0

        self._stats["triggers_total"] += 1
        if accepted:
            self._stats["triggers_accepted"] += 1
        else:
            self._stats["triggers_rejected"] += 1

        self._write_entry(
            "trigger_event",
            {
                "trigger_type": trigger_type,
                "accepted": accepted,
                "reason": reason,
                "response_bytes": response_bytes,
                "total_readings": total_readings,
                "outbound_readings": outbound_readings,
                "inbound_readings": inbound_readings,
                "peak_outbound_mph": peak_outbound_mph,
                "peak_inbound_mph": peak_inbound_mph,
                "all_outbound_speeds": all_outbound_speeds or [],
                "all_inbound_speeds": all_inbound_speeds or [],
                "ball_speed_mph": ball_speed_mph,
                "club_speed_mph": club_speed_mph,
                "spin_rpm": spin_rpm,
                # a diagnostic: the ball-speed table at detection, not the shot's carry
                "table_carry_estimate_yards": table_carry_estimate_yards,
                "latency_ms": latency_ms,
                "stage_timing": stage_timing,
            },
        )

    def log_rolling_buffer_capture(
        self,
        shot_number: int,
        sample_time: float,
        trigger_time: float,
        i_samples: List[int],
        q_samples: List[int],
        ball_speed_mph: Optional[float] = None,
        club_speed_mph: Optional[float] = None,
        ball_timestamp_ms: Optional[float] = None,
        club_timestamp_ms: Optional[float] = None,
        impact_timestamp_ms: Optional[float] = None,
        impact_source: Optional[str] = None,
        impact_reason: Optional[str] = None,
        impact_speed_delta_mph: Optional[float] = None,
        impact_transition_gap_ms: Optional[float] = None,
        impact_last_club_speed_mph: Optional[float] = None,
        impact_last_club_timestamp_ms: Optional[float] = None,
        impact_last_club_center_ms: Optional[float] = None,
        impact_first_ball_speed_mph: Optional[float] = None,
        impact_first_ball_timestamp_ms: Optional[float] = None,
        impact_first_ball_center_ms: Optional[float] = None,
        impact_min_transition_delta_mph: Optional[float] = None,
        trigger_latency_ms: Optional[float] = None,
        smash_factor: Optional[float] = None,
        spin_rpm: Optional[float] = None,
        spin_confidence: Optional[float] = None,
        spin_method: Optional[str] = None,
        spin_quality: Optional[str] = None,
        spin_multipath_fade_hz: Optional[float] = None,
        spin_snr: Optional[float] = None,
        spin_modulation_depth: Optional[float] = None,
        spin_peak_freq_hz: Optional[float] = None,
        spin_seam_cycles: Optional[float] = None,
        spin_at_lower_rail: Optional[bool] = None,
        spin_at_upper_rail: Optional[bool] = None,
        spin_candidates: Optional[List[Dict]] = None,
        spin_phase_method: Optional[str] = None,
        spin_phase_rpm: Optional[float] = None,
        spin_phase_snr: Optional[float] = None,
        spin_phase_agreement_pct: Optional[float] = None,
        spin_phase_confirmed: Optional[bool] = None,
        spin_rejection_reason: Optional[str] = None,
        first_byte_timestamp: Optional[float] = None,
        trigger_timestamp: Optional[float] = None,
        trigger_timestamp_source: Optional[str] = None,
        clock_sync_offset_s: Optional[float] = None,
        post_trigger_duration_ms: Optional[float] = None,
        processor_config: Optional[Dict] = None,
        stage_timing: Optional[Dict] = None,
        capture_id: Optional[str] = None,
        trigger_type: Optional[str] = None,
    ):
        """
        Log raw rolling buffer capture data for offline analysis.

        Args:
            shot_number: Shot number this capture belongs to
            sample_time: When sampling started (radar timestamp)
            trigger_time: When trigger fired (radar timestamp)
            i_samples: Raw I channel samples (4096 values)
            q_samples: Raw Q channel samples (4096 values)
            ball_speed_mph: Detected ball speed (if any)
            club_speed_mph: Detected club speed (if any)
            ball_timestamp_ms: Ball signal position in buffer (ms from start)
            club_timestamp_ms: Club signal position in buffer (ms from start)
            impact_timestamp_ms: Selected impact position in buffer (ms from start)
            impact_source: Source used for impact timing
            impact_reason: Fallback reason when source is not OPS transition
            impact_speed_delta_mph: Speed jump across club-to-ball transition
            impact_transition_gap_ms: Gap between transition frame centers
            impact_last_club_speed_mph: Last club-like frame speed
            impact_last_club_timestamp_ms: Last club-like frame start time
            impact_last_club_center_ms: Last club-like frame center time
            impact_first_ball_speed_mph: First ball-like frame speed
            impact_first_ball_timestamp_ms: First ball-like frame start time
            impact_first_ball_center_ms: First ball-like frame center time
            impact_min_transition_delta_mph: Minimum speed jump for transition
            trigger_latency_ms: Whole trigger-strategy wall duration (ms), including idle wait
            stage_timing: Versioned monotonic duration/provenance contract
            capture_id: Join to the original ops_capture_evidence entry, when available
            smash_factor: Ball speed / club speed ratio
            spin_rpm: Detected spin rate in RPM
            spin_confidence: Confidence of spin detection (0-1)
            spin_method: Estimator that produced the spin candidate
            spin_quality: Quality assessment ("high", "medium", "low", "experimental")
            spin_multipath_fade_hz: Fitted two-ray fade frequency
            spin_snr: Signal-to-noise ratio of spin detection
            spin_modulation_depth: Envelope std/mean ratio (1-5% real seam,
                <0.5% noise floor, 0.5-1% suspicious)
            spin_peak_freq_hz: Frequency of the picked envelope-FFT peak
            spin_seam_cycles: Seam cycles in analysis window
            spin_at_lower_rail: True when peak landed at the bottom of
                the seam search range (envelope-DC leakage suspect)
            spin_at_upper_rail: True when peak landed at the top of the
                seam search range (bandpass-shoulder noise suspect)
            spin_candidates: Ranked envelope-FFT spin peaks for offline analysis
            spin_phase_method: Phase confirmation method, if attempted
            spin_phase_rpm: Phase-derived spin candidate, if available
            spin_phase_snr: Phase-derived candidate SNR
            spin_phase_agreement_pct: Envelope/phase agreement percentage
            spin_phase_confirmed: True when phase recovered a low-SNR spin
            spin_rejection_reason: Human-readable reason if spin was
                rejected (None on a clean accept)
            first_byte_timestamp: Host epoch timestamp when the first byte
                of the hardware-triggered rolling-buffer dump arrived
            trigger_timestamp: Host epoch timestamp of the inferred hardware trigger
            trigger_timestamp_source: Method used to infer trigger_timestamp
            clock_sync_offset_s: Host epoch minus OPS radar clock, when available
            post_trigger_duration_ms: Duration of the capture after trigger
        """
        if not self.enabled:
            return

        trigger_offset_ms = (trigger_time - sample_time) * 1000
        impact_offset_from_trigger_ms = (
            impact_timestamp_ms - trigger_offset_ms if impact_timestamp_ms is not None else None
        )

        self._write_entry(
            "rolling_buffer_capture",
            {
                "shot_number": shot_number,
                "capture_id": capture_id,
                "trigger_type": trigger_type,
                "sample_time": sample_time,
                "trigger_time": trigger_time,
                "trigger_offset_ms": trigger_offset_ms,
                "sample_count": len(i_samples),
                "i_samples": i_samples,
                "q_samples": q_samples,
                "ball_speed_mph": ball_speed_mph,
                "club_speed_mph": club_speed_mph,
                "ball_timestamp_ms": ball_timestamp_ms,
                "club_timestamp_ms": club_timestamp_ms,
                "impact_timestamp_ms": impact_timestamp_ms,
                "impact_offset_from_trigger_ms": impact_offset_from_trigger_ms,
                "impact_source": impact_source,
                "impact_reason": impact_reason,
                "impact_speed_delta_mph": impact_speed_delta_mph,
                "impact_transition_gap_ms": impact_transition_gap_ms,
                "impact_last_club_speed_mph": impact_last_club_speed_mph,
                "impact_last_club_timestamp_ms": impact_last_club_timestamp_ms,
                "impact_last_club_center_ms": impact_last_club_center_ms,
                "impact_first_ball_speed_mph": impact_first_ball_speed_mph,
                "impact_first_ball_timestamp_ms": impact_first_ball_timestamp_ms,
                "impact_first_ball_center_ms": impact_first_ball_center_ms,
                "impact_min_transition_delta_mph": impact_min_transition_delta_mph,
                "trigger_latency_ms": trigger_latency_ms,
                "stage_timing": stage_timing,
                "first_byte_timestamp": first_byte_timestamp,
                "trigger_timestamp": trigger_timestamp,
                "trigger_timestamp_source": trigger_timestamp_source,
                "trigger_timestamp_from_first_byte": (
                    first_byte_timestamp - (post_trigger_duration_ms / 1000.0)
                    if first_byte_timestamp is not None and post_trigger_duration_ms is not None
                    else None
                ),
                "trigger_timestamp_delta_from_first_byte_ms": (
                    (trigger_timestamp - (first_byte_timestamp - post_trigger_duration_ms / 1000.0))
                    * 1000.0
                    if trigger_timestamp is not None
                    and first_byte_timestamp is not None
                    and post_trigger_duration_ms is not None
                    else None
                ),
                "clock_sync_offset_s": clock_sync_offset_s,
                "post_trigger_duration_ms": post_trigger_duration_ms,
                "processor_config": processor_config,
                "processor_config_sha256": (
                    processor_config.get("sha256") if isinstance(processor_config, dict) else None
                ),
                "smash_factor": smash_factor,
                "spin_rpm": spin_rpm,
                "spin_confidence": spin_confidence,
                "spin_method": spin_method,
                "spin_quality": spin_quality,
                "spin_multipath_fade_hz": spin_multipath_fade_hz,
                "spin_snr": spin_snr,
                "spin_modulation_depth": spin_modulation_depth,
                "spin_peak_freq_hz": spin_peak_freq_hz,
                "spin_candidate_rpm": (
                    round(spin_peak_freq_hz * 60) if spin_peak_freq_hz is not None else None
                ),
                "spin_seam_cycles": spin_seam_cycles,
                "spin_at_lower_rail": spin_at_lower_rail,
                "spin_at_upper_rail": spin_at_upper_rail,
                "spin_candidates": spin_candidates,
                "spin_phase_method": spin_phase_method,
                "spin_phase_rpm": spin_phase_rpm,
                "spin_phase_snr": spin_phase_snr,
                "spin_phase_agreement_pct": spin_phase_agreement_pct,
                "spin_phase_confirmed": spin_phase_confirmed,
                "spin_rejection_reason": spin_rejection_reason,
            },
        )

    def log_error(self, error: str, context: Optional[Dict] = None):
        """Log an error."""
        if not self.enabled:
            return

        self._stats["errors"] += 1

        self._write_entry(
            "error",
            {
                "error": error,
                "context": context or {},
            },
        )

    @property
    def session_path(self) -> Optional[Path]:
        """Get the current session log file path."""
        return self._session_path

    @property
    def raw_path(self) -> Optional[Path]:
        """Get the current raw radar log file path."""
        return self._raw_path

    @property
    def session_id(self) -> Optional[str]:
        """Get the current session ID."""
        return self._session_id

    @property
    def stats(self) -> Dict[str, int]:
        """Get current session statistics."""
        return self._stats.copy()


# Global session logger instance
_session_logger: Optional[SessionLogger] = None


def get_session_logger() -> Optional[SessionLogger]:
    """Get the global session logger instance."""
    return _session_logger


def log_session_error(
    error: str,
    *,
    context: Optional[Dict[str, Any]] = None,
    component: Optional[str] = None,
    exc: Optional[BaseException] = None,
) -> None:
    """Write an error entry to the active session JSONL log, if any."""
    session = get_session_logger()
    if session is None:
        return

    ctx: Dict[str, Any] = dict(context or {})
    if component:
        ctx["component"] = component
    if exc is not None:
        ctx["exception_type"] = type(exc).__name__
        ctx["exception_message"] = str(exc)

    session.log_error(error, context=ctx)


def init_session_logger(
    log_dir: Optional[Path] = None, location: str = "range", enabled: bool = True
) -> SessionLogger:
    """
    Initialize and return the global session logger.

    Args:
        log_dir: Directory for log files
        location: Location identifier
        enabled: Whether logging is enabled

    Returns:
        SessionLogger instance
    """
    global _session_logger
    _session_logger = SessionLogger(log_dir=log_dir, location=location, enabled=enabled)
    return _session_logger
