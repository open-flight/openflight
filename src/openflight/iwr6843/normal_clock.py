"""Authenticate normal OFS1 software-boundary evidence without changing sample timing."""

import hashlib
import struct
import zlib
from dataclasses import dataclass

from openflight.iwr6843.dump import parse_header, payload_nbytes

HEADER = struct.Struct("<4sHH42I")
ROW = struct.Struct("<14I")
MAX_PACKET_BYTES = HEADER.size + 64 * ROW.size + 4
HEADER_FIELDS = (
    "packet_bytes request_nonce_hi request_nonce_lo request_sequence boot_hi boot_lo "
    "dump_sequence capture_generation shot_id capture_kind tick_hz snapshot_tick "
    "raw_expected_bytes raw_emitted_bytes raw_crc32 result_crc32 flags pre_count "
    "post_count oldest_pre_slot row_count row_bytes post_stride missed_frame_starts "
    "overwritten_slots store_overruns event_sequence event_flags mss_fired_observed_tick "
    "freeze_latch_tick notice_enqueue_tick notice_write_enter_tick notice_write_return_tick "
    "notice_dropped_before notice_dropped_after raw_stream_begin_tick raw_stream_end_tick "
    "crc_compute_ticks raw_write_errors first_raw_write_error pre_capacity reserved"
).split()
ROW_FIELDS = (
    "wire_index raw_slot ring_byte_offset wire_payload_offset payload_bytes "
    "frame_isr_sequence completion_epoch frame_start_isr_tick output_dma_done_tick "
    "retained_store_commit_tick flags missed_at_start missed_at_done slot_replacement_count"
).split()


@dataclass(frozen=True)
class ExpectedCapture:
    """Caller-owned context from the verified runtime, configuration and dump request."""

    build: str
    boot: str
    nonce: str
    request_sequence: int
    dump_sequence: int
    generation: int
    capture_kind: int
    pre_capacity: int
    post_stride: int
    geometry: tuple[int, int, int]
    tick_hz: int


def _forward(later, earlier, *, positive=False):
    delta = (later - earlier) % (1 << 32)
    if delta >= 1 << 31 or (positive and not delta):
        raise ValueError("reversed or half-range ambiguous software counter span")


def _validate_context(expected):
    for value, length in ((expected.build, 64), (expected.boot, 16), (expected.nonce, 16)):
        if (
            not isinstance(value, str)
            or len(value) != length
            or any(char not in "0123456789abcdef" for char in value)
            or not int(value, 16)
        ):
            raise ValueError("owned build/runtime/request identity required")
    for name in (
        "request_sequence",
        "dump_sequence",
        "generation",
        "capture_kind",
        "pre_capacity",
        "post_stride",
        "tick_hz",
    ):
        value = getattr(expected, name)
        if type(value) is not int or not 0 <= value < 1 << 32:
            raise ValueError("invalid owned capture context")
    if (
        expected.capture_kind not in (1, 2)
        or not 1 <= expected.pre_capacity <= 64
        or not 1 <= expected.post_stride <= 16
        or not expected.tick_hz
        or len(expected.geometry) != 3
        or any(type(value) is not int or value <= 0 for value in expected.geometry)
    ):
        raise ValueError("invalid owned capture configuration")


def _raw_spans(raw, header, expected):
    meta = parse_header(raw)
    size = meta["header_nbytes"] + payload_nbytes(meta, raw)
    if (
        size != len(raw)
        or meta["n_frames"] != header["row_count"]
        or tuple(meta[key] for key in ("chirps_per_frame", "n_tx", "n_rx"))
        != tuple(expected.geometry)
        or not 0 <= meta["trigger_frame"] < meta["n_frames"]
    ):
        raise ValueError("raw geometry/length does not match frozen slot table")
    widths = meta.get("range_bin_counts", (meta["n_samples"],) * meta["n_frames"])
    component_bytes = 2 if meta["sample_fmt"] == 5 else 4
    offset = meta["header_nbytes"] + meta["frame_metadata_nbytes"]
    spans = []
    for width in widths:
        count = width * meta["chirps_per_frame"] * meta["n_rx"] * component_bytes
        spans.append((offset, count))
        offset += count
    return spans


def _result_binding(header, result):
    native = header["capture_kind"] == 1
    present = bool(header["flags"] & 8)
    if not native:
        if (
            not header["flags"] & 16
            or present
            or result is not None
            or any(
                header[key] for key in ("shot_id", "result_crc32", "event_sequence", "event_flags")
            )
        ):
            raise ValueError("manual evidence cannot borrow a native event or held result")
        return
    if header["flags"] & 16 or header["event_flags"] & 3 != 3:
        raise ValueError("native capture requires its own fired/latch event")
    if not header["event_sequence"] and not header["flags"] & 0x1000:
        raise ValueError("native event sequence missing without explicit wrap")
    if present:
        if (
            not isinstance(result, bytes)
            or len(result) != 164
            or struct.unpack_from("<II", result) != (2, header["shot_id"])
            or not header["shot_id"]
            or zlib.crc32(result) != header["result_crc32"]
        ):
            raise ValueError("original held result does not match native snapshot")
    elif result is not None or header["shot_id"] or header["result_crc32"]:
        raise ValueError("absent held result cannot acquire invented shot identity")


def parse_normal_slot_clock(packet, raw, expected, *, result=None):
    """Decode diagnostics; qualify structural association only, never a host-time map."""
    _validate_context(expected)
    if not isinstance(packet, bytes) or not HEADER.size + 4 <= len(packet) <= MAX_PACKET_BYTES:
        raise ValueError("incomplete or oversized OFS1 packet")
    magic, version, header_bytes, *words = HEADER.unpack_from(packet)
    if (magic, version, header_bytes) != (b"OFS1", 1, HEADER.size):
        raise ValueError("unsupported normal slot clock schema")
    header = dict(zip(HEADER_FIELDS, words, strict=True))
    count = header["row_count"]
    if (
        not 0 <= count <= 64
        or header["row_bytes"] != ROW.size
        or header["packet_bytes"] != len(packet)
        or len(packet) != HEADER.size + count * ROW.size + 4
        or header["reserved"]
        or header["flags"] & ~0x1FFF
        or header["event_flags"] & ~0x3F
        or zlib.crc32(packet[:-4]) != struct.unpack_from("<I", packet, len(packet) - 4)[0]
    ):
        raise ValueError("invalid framing, reserved flags or packet CRC")
    actual = (
        f"{header['boot_hi']:08x}{header['boot_lo']:08x}",
        f"{header['request_nonce_hi']:08x}{header['request_nonce_lo']:08x}",
        header["request_sequence"],
        header["dump_sequence"],
        header["capture_generation"],
        header["capture_kind"],
        header["pre_capacity"],
        header["post_stride"],
        header["tick_hz"],
    )
    wanted = (
        expected.boot,
        expected.nonce,
        expected.request_sequence,
        expected.dump_sequence,
        expected.generation,
        expected.capture_kind,
        expected.pre_capacity,
        expected.post_stride,
        expected.tick_hz,
    )
    if actual != wanted:
        raise ValueError("foreign request/runtime/frozen capture context")
    if (
        not header["dump_sequence"]
        and not header["flags"] & 0x400
        or not header["capture_generation"]
        and not header["flags"] & 0x200
    ):
        raise ValueError("zero capture counter missing explicit wrap evidence")
    if (
        header["pre_count"] > expected.pre_capacity
        or header["pre_count"] + header["post_count"] != count
        or expected.pre_capacity + header["post_count"] > 64
        or (header["pre_count"] and header["oldest_pre_slot"] >= expected.pre_capacity)
        or (header["pre_count"] < expected.pre_capacity and header["oldest_pre_slot"] != 0)
    ):
        raise ValueError("invalid frozen retention counts/rotation")
    if (
        not isinstance(raw, bytes)
        or len(raw) != header["raw_emitted_bytes"]
        or zlib.crc32(raw) != header["raw_crc32"]
        or not len(raw) <= header["raw_expected_bytes"] < 1 << 31
    ):
        raise ValueError("original emitted raw bytes/CRC mismatch")
    _result_binding(header, result)
    reasons = []
    if header["flags"] & 7 != 7 or header["flags"] & 0xFC0 or header["raw_write_errors"]:
        reasons.append("frozen/raw transfer/counter evidence is incomplete or flagged")
    if header["flags"] & 2 and (
        header["raw_emitted_bytes"] != header["raw_expected_bytes"]
        or header["raw_write_errors"]
        or header["flags"] & 0xC0
    ):
        raise ValueError("complete-stream claim contradicts transfer evidence")
    if not count:
        reasons.append("no retained rows")
    try:
        spans = _raw_spans(raw, header, expected)
    except ValueError:
        if header["flags"] & 2:
            raise
        spans = None
        reasons.append("incomplete raw body cannot authenticate retained byte spans")
    rows = []
    previous = None
    for index in range(count):
        row = dict(
            zip(ROW_FIELDS, ROW.unpack_from(packet, HEADER.size + index * ROW.size), strict=True)
        )
        post = index >= header["pre_count"]
        slot = (
            expected.pre_capacity + index - header["pre_count"]
            if post
            else (header["oldest_pre_slot"] + index) % expected.pre_capacity
        )
        if (
            row["wire_index"] != index
            or row["raw_slot"] != slot
            or bool(row["flags"] & 16) != post
            or row["flags"] & ~0x3FF
            or not row["payload_bytes"]
            or (
                spans is not None
                and (row["wire_payload_offset"], row["payload_bytes"]) != spans[index]
            )
        ):
            raise ValueError("slot order, flags or original raw byte span mismatch")
        valid = row["flags"] & 15 == 15 and not row["flags"] & 0x3C0
        if row["flags"] & 15 == 15 and row["flags"] & 0x3C0:
            raise ValueError("valid row contradicts explicit lost/overrun/ambiguous evidence")
        if header["flags"] & 32 and not valid:
            raise ValueError("all-associated header contradicts retained row flags")
        if valid:
            _forward(row["output_dma_done_tick"], row["frame_start_isr_tick"])
            _forward(row["retained_store_commit_tick"], row["output_dma_done_tick"])
            _forward(header["snapshot_tick"], row["retained_store_commit_tick"])
            if row["missed_at_start"] != row["missed_at_done"]:
                raise ValueError("associated row crosses a missed start")
            if previous is not None:
                _forward(row["frame_isr_sequence"], previous["frame_isr_sequence"], positive=True)
                _forward(row["completion_epoch"], previous["completion_epoch"], positive=True)
            previous = row
        else:
            reasons.append(f"wire row {index} has unavailable/unassociated software clocks")
        row["eligible"] = valid and spans is not None
        row["raw_byte_span_verified"] = spans is not None
        rows.append(row)
    event_ticks = [
        header[key]
        for bit, key in enumerate(
            (
                "mss_fired_observed_tick",
                "freeze_latch_tick",
                "notice_enqueue_tick",
                "notice_write_enter_tick",
                "notice_write_return_tick",
            )
        )
        if header["event_flags"] & (1 << bit)
    ]
    if (
        header["event_flags"] & 0x10
        and not header["event_flags"] & 8
        or header["event_flags"] & 8
        and not header["event_flags"] & 4
    ):
        raise ValueError("notice write stage missing its preceding software boundary")
    if header["event_flags"] & 0x20 and header["event_flags"] & 0x1C:
        raise ValueError("dropped notice contradicts enqueue/write stages")
    for earlier, later in zip(event_ticks, event_ticks[1:]):
        _forward(later, earlier)
    if header["flags"] & 2:
        _forward(header["raw_stream_end_tick"], header["raw_stream_begin_tick"])
    return {
        **header,
        "schema": "openflight.normal-slot-clock.v1",
        "rows": rows,
        "build": expected.build,
        "eligible": not reasons,
        "reasons": reasons,
        "packet_sha256": hashlib.sha256(packet).hexdigest(),
        "raw_sha256": hashlib.sha256(raw).hexdigest(),
        "result_sha256": hashlib.sha256(result).hexdigest() if result is not None else None,
        "physical_timing_qualified": False,
        "host_time_mapping": None,
        "counter_ordering_assumption": (
            "Conditional on actual compared spans being less than 2^31 device ticks; "
            "modular deltas cannot exclude whole wraps."
        ),
        "ring_byte_offset_verification": (
            "device-declared provenance; not independently checked against memory layout"
        ),
    }
