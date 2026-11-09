"""Offline, attempt-local software timing witnesses; never physical sensor phase."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import struct
import zipfile
import zlib
from dataclasses import fields
from decimal import Decimal
from math import isfinite
from pathlib import Path

import numpy as np

from openflight.iwr6843.normal_clock import ExpectedCapture, parse_normal_slot_clock
from openflight.native_timing_chain import attempt_chain, chain_detail, iwr_chain
from openflight.ops_sync import analyze_recording
from openflight.raw_radar_replay import locate_recorded_capture, read_recorded_iwr


def _state(status, reason, **facts):
    return {"status": status, "reason": reason, **facts}


class _Evidence:
    def __init__(self, folder, root):
        self.folder, self.root, self.digests = folder, root, {}

    def read(self, name):
        path = self.folder / name
        if not path.resolve().is_relative_to(self.root) or any(
            parent.is_symlink() for parent in (path, *path.parents) if parent != self.root
        ):
            raise ValueError("evidence outside snapshot or symlink")
        if not path.is_file():
            raise FileNotFoundError(name)
        raw = path.read_bytes()
        self.digests[path.relative_to(self.root).as_posix()] = hashlib.sha256(raw).hexdigest()
        return raw

    def json(self, name):
        value = json.loads(self.read(name))
        if not isinstance(value, dict):
            raise ValueError(f"{name} is not an object")
        return value

    def rows(self, name):
        rows = [json.loads(line) for line in self.read(name).decode().splitlines()]
        if any(not isinstance(row, dict) for row in rows):
            raise ValueError(f"{name} contains nonobject rows")
        return rows


def _component(reader, action):
    try:
        return action(reader)
    except FileNotFoundError as error:
        return _state("unavailable", f"missing:{error}")
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        IndexError,
        EOFError,
        struct.error,
        ArithmeticError,
        zipfile.BadZipFile,
    ) as error:
        return _state("refused", str(error))


def _iwr(reader, result, manual, association):
    raw = reader.read("iwr-dump.bin")
    claim = result["iwr_raw"]
    if len(raw) != claim["bytes"] or hashlib.sha256(raw).hexdigest() != claim["sha256"]:
        raise ValueError("IWR raw size/digest mismatch")
    saved = reader.json("iwr-slot-clock.json")
    expected = ExpectedCapture(
        **{field.name: saved["expected_capture"][field.name] for field in fields(ExpectedCapture)}
    )
    binding = saved["package_binding"]
    if binding["source_fingerprint"] != expected.build or binding["boot"] != expected.boot:
        raise ValueError("slot clock package/runtime mismatch")
    if expected.capture_kind != (2 if manual else 1):
        raise ValueError("slot clock acquisition kind mismatch")
    original = None if manual else reader.read("iwr-result.bin")
    decoded = parse_normal_slot_clock(
        reader.read("iwr-slot-clock.bin"), raw, expected, result=original
    )
    if not manual:
        held = reader.json("iwr-held.json")
        record = held["record"]
        if association and (
            held["host_boot"] != association["host_boot"]
            or record["shot_id"] != association["iwr_shot_id"]
            or record["generation"] != association["iwr_generation"]
            or association.get("iwr_raw_sha256", claim["sha256"]) != claim["sha256"]
        ):
            raise ValueError("IWR association runtime/shot/raw mismatch")
        notice = result["iwr_trigger_observation"]
        if any(
            record[key] != result[f"iwr_{key}"] or record[key] != notice[f"expected_{key}"]
            for key in ("shot_id", "generation")
        ):
            raise ValueError("held/notice/result identity mismatch")
        if record["shot_id"] != decoded["shot_id"] or record["generation"] != expected.generation:
            raise ValueError("slot clock held identity mismatch")
        clock = reader.read("iwr-clock.bin")
        if base64.b64decode(held["packet_b64"], validate=True) != clock:
            raise ValueError("decision packet differs from held bytes")
        if base64.b64decode(held["result_b64"], validate=True) != original:
            raise ValueError("result differs from held bytes")
        decision = _decision_clock(clock, original, record, expected)
        timing_chain = iwr_chain(decoded, decision["record"], held, result)
    else:
        decision = _state("unavailable", "manual_control_has_no_native_decision")
        timing_chain = {}
    return _state(
        "available" if decoded["eligible"] else "partial",
        "validated_software_counter_coordinates_only",
        slot_clock=decoded,
        decision_clock=decision,
        timing_chain=timing_chain,
        transfer_timing=result["iwr_raw"].get("transfer_timing"),
        adc_aperture=None,
        host_time_mapping=None,
        host_time_mapping_meaning="no physical acquisition mapping; conditional ISR intervals, when witnessed, are in timing_chain",
        physical_timing_qualified=False,
    )


def _decision_clock(packet, result, record, expected):
    # OFR1 is the frozen result_clock.py wire contract; all coordinates remain device ticks.
    names = (
        "request_hi request_lo boot_hi boot_lo sequence shot_id generation impact_us "
        "impact_frame anchor_epoch anchor_us frame_sequence start_tick done_tick "
        "snapshot_tick tick_hz flags missed_starts result_crc32"
    ).split()
    if (
        len(packet) != 84
        or packet[:4] != b"OFR1"
        or zlib.crc32(packet[:-4]) != struct.unpack_from("<I", packet, 80)[0]
    ):
        raise ValueError("decision clock framing/CRC mismatch")
    decoded = dict(zip(names, struct.unpack_from("<19I", packet, 4), strict=True))
    if (
        decoded["shot_id"] != record["shot_id"]
        or decoded["generation"] != expected.generation
        or decoded["result_crc32"] != zlib.crc32(result)
        or decoded["impact_us"] != struct.unpack_from("<I", result, 88)[0]
        or f"{decoded['boot_hi']:08x}{decoded['boot_lo']:08x}" != expected.boot
        or decoded["tick_hz"] != expected.tick_hz
        or any(decoded[key] != record[key] for key in names)
    ):
        raise ValueError("decision clock runtime/result/record mismatch")
    if (
        decoded["flags"] != 7
        or decoded["missed_starts"]
        or not decoded["anchor_epoch"]
        or decoded["anchor_epoch"] != decoded["impact_frame"]
    ):
        raise ValueError("decision clock unassociated or missed frame")
    if any(
        (decoded[later] - decoded[earlier]) % (1 << 32) >= 1 << 31
        for later, earlier in (("done_tick", "start_tick"), ("snapshot_tick", "done_tick"))
    ):
        raise ValueError("ambiguous decision counter span")
    return _state("available", "device_software_boundaries_not_ADC_or_contact", record=decoded)


def _request(reader, association, manual):
    routes = reader.rows("ops-camera/routing.jsonl")
    dispatched = [row["request"] for row in routes if row.get("status") == "dispatched"]
    if len(routes) != 1 or len(dispatched) != 1:
        raise ValueError("one exact routed event required")
    request = dispatched[0]
    for key, request_key in (
        ("event_id", "event_id"),
        ("arm_id", "arm_id"),
        ("host_boot", "boot_id"),
    ):
        if not request.get(request_key) or (
            not manual and request[request_key] != association[key]
        ):
            raise ValueError("routed event/arm/boot mismatch")
    return request


def _ops(reader, association, manual):
    request = _request(reader, association, manual)
    raw = reader.read("ops-camera/ops-response.raw")
    evidence = reader.rows("ops-camera/ops.jsonl")
    if len(evidence) != 1:
        raise ValueError("one OPS raw witness required")
    witness = evidence[0]
    digest = hashlib.sha256(raw).hexdigest()
    if (
        witness["raw_sha256"] != digest
        or witness["raw_bytes_received"] != len(raw)
        or base64.b64decode(witness["raw_capture_base64"], validate=True) != raw
        or witness["boot_id"] != request["boot_id"]
    ):
        raise ValueError("OPS raw witness digest/boot mismatch")
    gpio = reader.rows("ops-camera/gpio.jsonl")
    summary = reader.rows("ops-camera/ops-summary.jsonl")
    if len(summary) != 1 or summary[0]["raw_sha256"] != digest:
        raise ValueError("OPS sample summary raw digest mismatch")
    values = {}
    for line in raw.decode("ascii").splitlines():
        if line.strip().startswith("{"):
            for key, value in json.loads(line, object_pairs_hook=list, parse_float=Decimal):
                if key in {"I", "Q", "sample_time", "trigger_time"}:
                    if key in values:
                        raise ValueError("duplicate OPS capture field")
                    values[key] = value
    for key in ("I", "Q"):
        if (
            not isinstance(values.get(key), list)
            or len(values[key]) != 4096
            or any(type(value) is not int or not 0 <= value <= 4095 for value in values[key])
        ):
            raise ValueError("incomplete OPS sample pairs")
    if summary[0]["sample_count"] != 4096 or any(
        Decimal(str(values[key])) != Decimal(summary[0][key + "_text"])
        for key in ("sample_time", "trigger_time")
    ):
        raise ValueError("OPS summary differs from actual sample coordinates")
    stamps = [Decimal(str(values[key])) for key in ("sample_time", "trigger_time")]
    if any(not stamp.is_finite() or stamp < 0 for stamp in stamps) or stamps[1] < stamps[0]:
        raise ValueError("invalid OPS device timestamp coordinates")
    rate = summary[0].get("sample_rate_hz_configured")
    if rate is not None and (type(rate) not in (int, float) or not isfinite(rate) or rate <= 0):
        raise ValueError("invalid declared OPS sample rate")
    audit = analyze_recording(gpio, [{**witness, **summary[0], "dump_complete": True}])
    if audit["stream_issues"] or audit["boot_id"] != request["boot_id"]:
        raise ValueError("OPS GPIO recording invalid or wrong boot")
    if audit["captures"][0]["status"] != "associated_unqualified":
        raise ValueError("OPS raw capture has no unique own GPIO pulse")
    controls = reader.rows("ops-camera/ops-control.jsonl")
    if not any(row.get("arm_id") == request["arm_id"] for row in controls):
        raise ValueError("OPS command arm identity unavailable")
    coverage = (
        reader.json("ops-coverage.json") if (reader.folder / "ops-coverage.json").exists() else None
    )
    serial = (
        reader.rows("ops-camera/ops-serial.jsonl")
        if (reader.folder / "ops-camera/ops-serial.jsonl").exists()
        else []
    )
    software_writes = [
        row
        for row in serial
        if row.get("type") == "write"
        and base64.b64decode(row["bytes_base64"], validate=True) == b"S!\r"
    ]
    command = witness.get("software_trigger_command") or {}
    write_join = _state("unavailable", "own serial write and command-contained timing unavailable")
    if len(software_writes) == 1 and software_writes[0].get("written_bytes") == 3:
        serial_write = software_writes[0]
        marks = [
            command.get("started_mono_ns"),
            serial_write.get("before_ns"),
            serial_write.get("after_ns"),
            command.get("write_return_mono_ns"),
            command.get("flush_return_mono_ns"),
        ]
        if all(type(value) is int and value >= 0 for value in marks):
            write_join = _state(
                "available"
                if marks == sorted(marks)
                and command.get("bytes_written") == 3
                and command.get("error") is None
                else "refused",
                "serial write enclosed by own command start/write-return/flush marks",
            )
    return _state(
        "available" if rate else "partial",
        "sample_relative_support_not_physical_sample_phase",
        request=request,
        raw_sha256=digest,
        gpio=gpio,
        gpio_audit=audit,
        commands=controls,
        software_trigger_command=witness.get("software_trigger_command"),
        software_write_verified=write_join["status"] == "available",
        software_write_timing_join=write_join,
        sample_summary=summary[0],
        selected_sample_support=coverage,
        sample_to_gpio_phase=None,
        physical_timing_qualified=False,
    )


def _camera(reader, result, association, manual):
    from openflight.timing_coverage import camera_coverage  # noqa: PLC0415

    payload = result.get("ops_camera_control", {}) if manual else result
    clips = payload.get("camera_evidence" if manual else "camera", {}).get("clips", [])
    if len(clips) != 1:
        return _state("unavailable", "one_own_camera_clip_unavailable")
    if manual:
        path = reader.folder / "ops-camera" / clips[0]["metadata"]
    else:
        recorded = str(Path(result["camera_root"]) / clips[0]["metadata"])
        path, _ = locate_recorded_capture(recorded, reader.root)
    if path.is_symlink() or not path.resolve().is_relative_to(reader.root):
        raise ValueError("camera outside snapshot")
    if manual and not path.resolve().is_relative_to((reader.folder / "ops-camera").resolve()):
        raise ValueError("manual camera outside own attempt")
    camera_reader = _Evidence(path.parent, reader.root)
    metadata = camera_reader.json("metadata.json")
    request = _request(reader, association, manual)
    if metadata["trigger_clocks"]["capture_request"] != request:
        raise ValueError("camera request differs from exact own event")
    raw = camera_reader.read("frames.npz")
    digest = hashlib.sha256(raw).hexdigest()
    if not manual and digest != association["camera_capture_sha256"]:
        raise ValueError("camera archive association digest mismatch")
    with np.load(io.BytesIO(raw), allow_pickle=False) as arrays:
        archive = dict(arrays)
    camera = camera_coverage(archive)
    count = len(archive["frames"])
    if archive["frames"].ndim != 3 or not count:
        raise ValueError("empty or malformed camera frame array")
    controls = {}
    for key in ("host_timestamp_ns", "sensor_timestamp_ns", "exposure_us", "analogue_gain"):
        values = np.asarray(archive[key])
        if values.shape != (count,) or not np.all(np.isfinite(values)):
            raise ValueError(f"invalid camera {key}")
        controls[key] = values.tolist()
        if key in {"exposure_us", "analogue_gain"} and np.any(values <= 0):
            raise ValueError(f"nonpositive camera {key}")
        if key.endswith("timestamp_ns") and (
            values.dtype.kind not in "iu" or np.any(values < 0) or np.any(values[1:] <= values[:-1])
        ):
            raise ValueError(f"invalid camera {key} ordering")
    reader.digests.update(camera_reader.digests)
    return _state(
        "available" if camera["retained"]["status"] == "available" else "partial",
        "saved_frame_coordinates_exposure_phase_unknown",
        archive_sha256=digest,
        clocks_and_controls=controls,
        cadence={
            "sensor_intervals_ns": np.diff(archive["sensor_timestamp_ns"]).tolist(),
            "recorded_gap_count": metadata.get("gap_count"),
            "meaning": "actual selected timestamp intervals; no dropped frames inferred from an invented cadence",
        },
        metadata=metadata,
        coverage=camera,
        optical_exposure_phase=None,
        physical_timing_qualified=False,
    )


def native_attempt_coverage(attempt_folder, *, run_root):
    """Inspect only this attempt and its explicitly routed clip, never nearest evidence."""
    root, folder = Path(run_root).resolve(), Path(attempt_folder)
    if folder.is_symlink() or not folder.resolve().is_relative_to(root):
        return _state("refused", "attempt_outside_snapshot")
    reader = _Evidence(folder.resolve(), root)
    try:
        result = reader.json("RESULT.json")
    except (OSError, ValueError) as error:
        return _state("refused", f"attempt_result:{error}", attempt=folder.name)
    manual = result.get("control_type") == "manual_forced_snapshot"
    association = {}
    if not manual and (folder / "fusion-association.json").exists():
        try:
            association = reader.json("fusion-association.json")
        except (OSError, ValueError) as error:
            return _state("refused", f"association:{error}", attempt=folder.name)
    components = {
        "iwr": _component(reader, lambda r: _iwr(r, result, manual, association)),
        "ops": _component(reader, lambda r: _ops(r, association, manual)),
        "camera": _component(reader, lambda r: _camera(r, result, association, manual)),
    }
    return {
        "attempt": folder.relative_to(root).as_posix(),
        "status": "reported",
        "acquisition_kind": "manual_forced_snapshot" if manual else "native_detection",
        "identity": association,
        "timing_chain": attempt_chain(result, components),
        "components": components,
        "input_sha256": reader.digests,
        "useful_precontact_coverage": _state(
            "unavailable", "requires_own_fresh_contact_head_and_flight_support"
        ),
        "physical_impact_epoch": None,
        "cross_sensor_offset_ns": None,
        "physical_timing_qualified": False,
    }


def native_run_coverage(run_root):
    """JSON-safe report for an immutable extracted run; runs no metric producer."""
    root = Path(run_root).resolve()
    attempts = [
        native_attempt_coverage(folder, run_root=root)
        for folder in sorted(root.glob("native-sync/*/attempt-*"))
        if folder.is_dir()
    ]
    sections = []
    for attempt in attempts:
        if attempt["status"] == "refused":
            sections.append(
                {"label": attempt["attempt"], "status": "refused", "detail": attempt["reason"]}
            )
        if "timing_chain" in attempt:
            sections.append(
                {
                    "label": f"{attempt['attempt']}: timing chain",
                    "status": "partial",
                    "detail": chain_detail(attempt["timing_chain"]),
                }
            )
        for name, component in attempt.get("components", {}).items():
            sections.append(
                {
                    "label": f"{attempt['attempt']}: {name}",
                    "status": {"available": "supported", "unavailable": "unknown"}.get(
                        component["status"], component["status"]
                    ),
                    "detail": _component_detail(name, component),
                }
            )
    return {
        "schema": "openflight.native-timing-coverage.v1",
        "status": "reported",
        "attempts": attempts,
        "sections": sections,
        "needed_actions": [
            "Physical ADC/sample-to-GPIO/exposure phase remains unqualified.",
            "Retained counter coverage does not establish useful pre-contact observations.",
        ],
        "physical_timing_qualified": False,
    }


def _component_detail(name, component):
    if component["status"] not in {"available", "partial"}:
        return component["reason"].replace("_", " ")
    if name == "iwr":
        clock = component["slot_clock"]
        return (
            f"{len(clock['rows'])} retained IWR rows ({clock['pre_count']} pre, "
            f"{clock['post_count']} post); device software counters at {clock['tick_hz']} Hz. "
            f"Slot evidence eligible: {clock['eligible']}; decision clock: "
            f"{component['decision_clock']['status']}. ADC aperture unknown; see conditional timing-chain host intervals."
        )
    if name == "ops":
        summary = component["sample_summary"]
        count, rate = summary["sample_count"], summary.get("sample_rate_hz_configured")
        span = (
            f"{(count - 1) / rate * 1000:.3f} ms nominal first-to-last"
            if rate
            else "nominal span unavailable"
        )
        return (
            f"{count} OPS samples; configured rate {rate or 'unknown'} Hz, {span}. "
            f"{component['gpio_audit']['edge_count']} GPIO edges with an own routed request. "
            f"Selected spectral support: {'recorded' if component['selected_sample_support'] else 'unavailable'}. "
            "Sample-to-GPIO phase unknown."
        )
    clocks = component["clocks_and_controls"]
    stamps, exposure = clocks["sensor_timestamp_ns"], clocks["exposure_us"]
    intervals = component["cadence"]["sensor_intervals_ns"]
    maximum = f"{max(intervals) / 1e6:.3f} ms" if intervals else "unavailable"
    return (
        f"{len(stamps)} camera frames; sensor timestamp span {(stamps[-1] - stamps[0]) / 1e6:.3f} ms, "
        f"maximum interval {maximum}; recorded gap count {component['cadence']['recorded_gap_count']}. "
        f"Exposure {min(exposure):g}..{max(exposure):g} us. Optical exposure phase unknown."
    )


def selected_native_coverage(events, report, run_root):
    """Require existing exact event/raw/candidate authentication before joining a shot."""
    number = report.get("shot_number")
    starts = [row for row in events if row.get("type") == "session_start"]
    if len(starts) != 1 or starts[0].get("session_uuid") != report.get("session_uuid"):
        return _state("refused", "session_identity_mismatch")
    selected = [
        row
        for row in events
        if row.get("type") == "iwr6843_capture" and row.get("shot_number") == number
    ]
    if len(selected) != 1:
        return _state("unavailable", "one_own_native_capture_event_unavailable")
    try:
        path, _, _ = read_recorded_iwr(selected[0], events, Path(run_root).resolve())
        if path.name != "iwr-dump.bin" or "native-sync" not in path.parts:
            return _state("unavailable", "selected_capture_is_not_native_attempt")
        ledger = native_attempt_coverage(path.parent, run_root=run_root)
        ledger["selected_session_uuid"] = report.get("session_uuid")
        ledger["selected_shot_number"] = number
        ledger["selected_event_canonical_json_sha256"] = hashlib.sha256(
            json.dumps(selected[0], sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        return ledger
    except (OSError, ValueError, KeyError, TypeError, StopIteration) as error:
        return _state("refused", str(error))
