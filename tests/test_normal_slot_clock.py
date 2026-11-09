"""Independent OFS1 wire fixtures; software boundaries are never physical timing."""

import json
import struct
import zlib
from dataclasses import replace
from pathlib import Path

import pytest

from openflight.iwr6843.normal_clock import ExpectedCapture, parse_normal_slot_clock


def wire_fixture(*, manual=False, wrap=False):
    raw = struct.pack("<4sHHHBBHBBHH", b"ILD1", 6, 3, 2, 1, 1, 2, 4, 0, 0, 3000)
    raw += struct.pack("<BBHBBHBBH", 20, 2, 0, 20, 2, 3, 47, 2, 12)
    raw += bytes(range(48))
    result = bytearray(164)
    struct.pack_into("<II", result, 0, 2, 7)
    struct.pack_into("<I", result, 88, 123)
    result = None if manual else bytes(result)
    words = [
        348,
        0x11223344,
        0x55667788,
        3,
        0xAABBCCDD,
        0xEEFF0011,
        1,
        5,
        0 if manual else 7,
        2 if manual else 1,
        200_000_000,
        800,
        len(raw),
        len(raw),
        zlib.crc32(raw),
        0 if manual else zlib.crc32(result),
        0x37 if manual else 0x2F,
        2,
        1,
        1,
        3,
        56,
        4,
        0,
        0,
        0,
        0 if manual else 1,
        0 if manual else 31,
        0 if manual else 220,
        0 if manual else 250,
        0 if manual else 300,
        0 if manual else 310,
        0 if manual else 320,
        0,
        0,
        900,
        1000,
        8,
        0,
        0,
        2,
        0,
    ]
    rows = [
        [0, 1, 16, 32, 16, 90, 300, 100, 120, 125, 47, 0, 0, 1],
        [1, 0, 0, 48, 16, 91, 301, 200, 220, 225, 47, 0, 0, 1],
        [2, 2, 32, 64, 16, 95, 305, 600, 620, 625, 31, 0, 0, 0],
    ]
    if wrap:
        shift = (1 << 32) - 100
        for index in (11, 35, 36):
            words[index] = (words[index] + shift) % (1 << 32)
        if not manual:
            for index in range(28, 33):
                words[index] = (words[index] + shift) % (1 << 32)
        for row in rows:
            for index in (7, 8, 9):
                row[index] = (row[index] + shift) % (1 << 32)
    expected = ExpectedCapture(
        build="a" * 64,
        boot="aabbccddeeff0011",
        nonce="1122334455667788",
        request_sequence=3,
        dump_sequence=1,
        generation=5,
        capture_kind=2 if manual else 1,
        pre_capacity=2,
        post_stride=4,
        geometry=(2, 1, 1),
        tick_hz=200_000_000,
    )
    return words, rows, raw, result, expected


def packet(words, rows):
    body = struct.pack("<4sHH42I", b"OFS1", 1, 176, *words)
    body += b"".join(struct.pack("<14I", *row) for row in rows)
    return body + struct.pack("<I", zlib.crc32(body))


@pytest.mark.parametrize("manual,wrap", [(False, False), (True, False), (False, True)])
def test_independent_wire_golden_preserves_raw_order_and_tick_zero(manual, wrap):
    words, rows, raw, result, expected = wire_fixture(manual=manual, wrap=wrap)
    record = parse_normal_slot_clock(packet(words, rows), raw, expected, result=result)
    assert record["eligible"] is True
    assert record["physical_timing_qualified"] is False
    assert [row["raw_slot"] for row in record["rows"]] == [1, 0, 2]
    assert [row["frame_isr_sequence"] for row in record["rows"]] == [90, 91, 95]
    assert record["rows"][0]["frame_start_isr_tick"] == (0 if wrap else 100)
    assert record["capture_kind"] == (2 if manual else 1)
    assert record["result_sha256"] is None if manual else record["result_sha256"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("boot", "b" * 16),
        ("nonce", "c" * 16),
        ("generation", 6),
        ("dump_sequence", 2),
        ("pre_capacity", 3),
        ("post_stride", 5),
    ],
)
def test_foreign_owned_context_refuses_whole_association(field, value):
    words, rows, raw, result, expected = wire_fixture()
    with pytest.raises(ValueError):
        parse_normal_slot_clock(
            packet(words, rows), raw, replace(expected, **{field: value}), result=result
        )


@pytest.mark.parametrize(
    "fault",
    [
        "crc",
        "raw",
        "result",
        "unknown_flags",
        "reserved",
        "wire_index",
        "raw_slot",
        "payload_span",
        "contradictory_valid",
    ],
)
def test_corruption_and_contradictory_validity_refuse(fault):
    words, rows, raw, result, expected = wire_fixture()
    if fault == "raw":
        raw = raw[:-1] + bytes([raw[-1] ^ 1])
    elif fault == "result":
        result = result[:-1] + b"x"
    elif fault == "unknown_flags":
        words[16] |= 0x80000000
    elif fault == "reserved":
        words[41] = 1
    elif fault == "wire_index":
        rows[1][0] = 0
    elif fault == "raw_slot":
        rows[1][1] = 1
    elif fault == "payload_span":
        rows[1][3] += 1
    elif fault == "contradictory_valid":
        rows[1][10] |= 0x40
    data = packet(words, rows)
    if fault == "crc":
        data = data[:-1] + bytes([data[-1] ^ 1])
    with pytest.raises(ValueError):
        parse_normal_slot_clock(data, raw, expected, result=result)


def test_declared_row_loss_is_retained_and_ineligible_without_nominal_fill():
    words, rows, raw, result, expected = wire_fixture()
    words[16] &= ~0x20
    rows[1][10] = 0x40
    rows[1][7:10] = [0, 0, 0]
    record = parse_normal_slot_clock(packet(words, rows), raw, expected, result=result)
    assert record["eligible"] is False
    assert len(record["rows"]) == 3
    assert record["rows"][1]["eligible"] is False
    assert record["rows"][1]["frame_start_isr_tick"] == 0
    assert record["reasons"]


def test_manual_never_borrows_native_result():
    words, rows, raw, _result, expected = wire_fixture(manual=True)
    with pytest.raises(ValueError):
        parse_normal_slot_clock(packet(words, rows), raw, expected, result=bytes(164))


@pytest.mark.parametrize("field", [5, 6])
def test_distinct_rows_cannot_reuse_frame_identity(field):
    words, rows, raw, result, expected = wire_fixture()
    rows[1][field] = rows[0][field]
    with pytest.raises(ValueError):
        parse_normal_slot_clock(packet(words, rows), raw, expected, result=result)


@pytest.mark.parametrize("event_flags", [0x13, 0x0B])
def test_notice_write_stages_require_preceding_stages(event_flags):
    words, rows, raw, result, expected = wire_fixture()
    words[27] = event_flags
    with pytest.raises(ValueError):
        parse_normal_slot_clock(packet(words, rows), raw, expected, result=result)


def test_flagged_header_still_requires_correct_complete_raw_byte_spans():
    words, rows, raw, result, expected = wire_fixture()
    words[16] |= 0x100
    rows[1][3] += 1
    with pytest.raises(ValueError):
        parse_normal_slot_clock(packet(words, rows), raw, expected, result=result)


def test_partial_raw_never_claims_bound_rows_despite_valid_clock_flags():
    words, rows, raw, result, expected = wire_fixture()
    raw = raw[:-5]
    words[13], words[14] = len(raw), zlib.crc32(raw)
    words[16] = (words[16] & ~2) | 0x40
    record = parse_normal_slot_clock(packet(words, rows), raw, expected, result=result)
    assert record["eligible"] is False
    assert all(not row["eligible"] for row in record["rows"])


@pytest.mark.parametrize("index,field", [(6, "dump_sequence"), (7, "generation")])
def test_zero_owned_counters_need_their_explicit_wrap_flag(index, field):
    words, rows, raw, result, expected = wire_fixture()
    words[index] = 0
    with pytest.raises(ValueError):
        parse_normal_slot_clock(
            packet(words, rows), raw, replace(expected, **{field: 0}), result=result
        )


@pytest.mark.parametrize("manual", [False, True])
def test_actual_c_serialized_golden_accepts_and_changed_byte_refuses(manual):
    fixture = json.loads((Path(__file__).parent / "fixtures/normal_slot_clock_v1.json").read_text())
    words, rows, raw, result, expected = wire_fixture(manual=manual)
    data = bytes.fromhex(fixture["manual_hex" if manual else "native_hex"])
    assert data == packet(words, rows)
    assert raw == bytes.fromhex(fixture["raw_hex"])
    if not manual:
        assert result == bytes.fromhex(fixture["result_hex"])
    record = parse_normal_slot_clock(data, raw, expected, result=result)
    assert record["eligible"] and not record["physical_timing_qualified"]
    corrupt = data[:-1] + bytes([data[-1] ^ 1])
    with pytest.raises(ValueError, match="CRC"):
        parse_normal_slot_clock(corrupt, raw, expected, result=result)
