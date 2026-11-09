"""Bounded same-owner OFS1 capture, without a device or package admission."""

import json
import struct
import threading
import zlib
from contextlib import nullcontext
from dataclasses import asdict
from types import SimpleNamespace

import pytest
from normal_slot_clock_capture import CAPABILITY, collect_slot_clock, package_capability

from openflight.iwr6843.normal_clock import ExpectedCapture, parse_normal_slot_clock
from tests.test_normal_slot_clock import packet, wire_fixture


class Port:
    def __init__(self, reply, chunk):
        self.reply, self.chunk, self.pending, self.writes = reply, chunk, b"", []

    @property
    def in_waiting(self):
        return min(len(self.pending), self.chunk)

    def write(self, data):
        self.writes.append(data)
        self.pending = self.reply
        return len(data)

    def read(self, size):
        result, self.pending = self.pending[:size], self.pending[size:]
        return result


def owner(tmp_path, *, manual=False, chunk=17):
    words, rows, raw, result, expected = wire_fixture(manual=manual)
    data = packet(words, rows)
    port = Port(data + b"\nDone\nl3dump:/>", chunk)
    (tmp_path / "iwr-dump.bin").write_bytes(raw)
    if result is not None:
        (tmp_path / "iwr-result.bin").write_bytes(result)
    ticks = iter(range(0, 10_000_000_000, 1_000_000))
    collector = SimpleNamespace(
        port=port,
        failed=False,
        generation=6,
        normal_slot_dump_sequence=1,
        normal_slot_binding={
            "source_fingerprint": expected.build,
            "boot": expected.boot,
            "capability": CAPABILITY,
        },
        normal_slot_pending={
            "expected": asdict(expected),
            "post_dump_generation": 6,
            "raw_sha256": __import__("hashlib").sha256(raw).hexdigest(),
        },
        build=expected.build,
        context=SimpleNamespace(build=expected.build, boot=expected.boot, tick_hz=expected.tick_hz),
        state={"stop_verified": True},
        seen=set(),
        sequence=3,
        nonce=lambda: expected.nonce,
        now=lambda: next(ticks),
        rows=[],
    )
    return collector, data, raw


@pytest.mark.parametrize("manual,chunk", [(False, 1), (False, 1000), (True, 17)])
def test_actual_bounded_exchange_saves_original_packet_after_verified_stop(tmp_path, manual, chunk):
    collector, data, raw = owner(tmp_path, manual=manual, chunk=chunk)
    record = collect_slot_clock(collector, tmp_path, manual=manual)
    assert record["eligible"] is True
    assert (tmp_path / "iwr-slot-clock.bin").read_bytes() == data
    assert (tmp_path / "iwr-dump.bin").read_bytes() == raw
    assert collector.port.writes == [b"triggerLog slotClock 11223344 55667788 00000003\n"]
    journal = [
        json.loads(row) for row in (tmp_path / "iwr-slot-clock-uart.jsonl").read_text().splitlines()
    ]
    assert journal[0]["type"] == "write"
    assert any(row["type"] == "read" for row in journal)
    saved = json.loads((tmp_path / "iwr-slot-clock.json").read_text())
    original_result = None if manual else (tmp_path / "iwr-result.bin").read_bytes()
    replay = parse_normal_slot_clock(
        (tmp_path / "iwr-slot-clock.bin").read_bytes(),
        (tmp_path / "iwr-dump.bin").read_bytes(),
        ExpectedCapture(**saved["expected_capture"]),
        result=original_result,
    )
    assert replay["raw_sha256"] == saved["raw_sha256"] and replay["eligible"]


@pytest.mark.parametrize("fault", ["crc", "raw_association", "row_order"])
def test_complete_semantically_refused_diagnostic_keeps_owner_and_measurement_raw(tmp_path, fault):
    collector, data, raw = owner(tmp_path)
    words, rows, _raw, _result, _expected = wire_fixture()
    if fault == "crc":
        data = data[:-1] + bytes([data[-1] ^ 1])
    elif fault == "raw_association":
        words[14] ^= 1
        data = packet(words, rows)
    else:
        rows[0][5], rows[1][5] = rows[1][5], rows[0][5]
        rows[0][6], rows[1][6] = rows[1][6], rows[0][6]
        data = packet(words, rows)
    collector.port.reply = data + b"\nDone\nl3dump:/>"
    record = collect_slot_clock(collector, tmp_path, manual=False)
    assert not collector.failed and record["eligible"] is False
    assert (
        record["uart_framing_verified"] is True
        and record["request_identity_verified"] is True
        and record["diagnostic_refusal"]
    )
    assert (tmp_path / "iwr-slot-clock.bin").read_bytes() == data
    assert (tmp_path / "iwr-dump.bin").read_bytes() == raw
    assert len(collector.port.writes) == 1 and collector.port.in_waiting == 0
    assert collector.normal_slot_pending is None


@pytest.mark.parametrize(
    "prefix", [b"dsp detect latched to mss\n", b"dsp detect latched to mss\r\n" * 2]
)
def test_complete_known_information_before_diagnostic_is_retained_without_trigger_claim(
    tmp_path, prefix
):
    collector, data, _raw = owner(tmp_path, chunk=1)
    collector.port.reply = prefix + data + b"\nDone\nl3dump:/>"
    record = collect_slot_clock(collector, tmp_path, manual=False)
    assert record["eligible"] and record["uart_framing_verified"]
    assert record["informational_lines"] == ["dsp detect latched to mss"] * prefix.count(b"\n")
    assert not collector.failed
    assert (tmp_path / "iwr-slot-clock-uart.bin").read_bytes() == collector.port.reply


@pytest.mark.parametrize(
    "fault", ["legacy", "failed", "stop", "generation", "partial_raw", "runtime"]
)
def test_no_adjunct_write_on_unavailable_or_uncertain_context(tmp_path, fault):
    collector, _data, raw = owner(tmp_path)
    if fault == "legacy":
        collector.normal_slot_binding = None
        assert collect_slot_clock(collector, tmp_path, manual=False) is None
    else:
        if fault == "failed":
            collector.failed = True
        elif fault == "stop":
            collector.state["stop_verified"] = False
        elif fault == "generation":
            collector.generation += 1
        elif fault == "partial_raw":
            (tmp_path / "iwr-dump.bin").write_bytes(raw[:-1])
        elif fault == "runtime":
            collector.context.boot = "b" * 16
        with pytest.raises(ValueError):
            collect_slot_clock(collector, tmp_path, manual=False)
    assert not collector.port.writes


@pytest.mark.parametrize(
    "fault",
    [
        "partial",
        "completion",
        "wrong_nonce",
        "wrong_sequence",
        "wrong_boot",
        "unknown_info",
        "partial_info",
        "reversed_echo_prompt",
        "short_write",
        "trailing_bytes",
    ],
)
def test_refused_reply_keeps_raw_and_exact_uart_bytes_and_poisoned_owner(tmp_path, fault):
    collector, data, raw = owner(tmp_path)
    reply = data + b"\nDone\nl3dump:/>"
    if fault == "partial":
        reply = data[:100]
    elif fault == "completion":
        reply = data + b"\nError -1\nl3dump:/>"
    elif fault in {"wrong_nonce", "wrong_sequence", "wrong_boot"}:
        forged = bytearray(data)
        struct.pack_into(
            "<I", forged, {"wrong_nonce": 12, "wrong_sequence": 20, "wrong_boot": 24}[fault], 0
        )
        struct.pack_into("<I", forged, len(forged) - 4, zlib.crc32(forged[:-4]))
        reply = bytes(forged) + b"\nDone\nl3dump:/>"
    elif fault == "unknown_info":
        reply = b"arbitrary information\n" + reply
    elif fault == "partial_info":
        reply = b"dsp detect latched to mss" + reply
    elif fault == "reversed_echo_prompt":
        reply = b"triggerLog slotClock 11223344 55667788 00000003\nl3dump:/>" + reply
    elif fault == "short_write":
        original = collector.port.write
        collector.port.write = lambda data: original(data) - 1
    elif fault == "trailing_bytes":
        reply += b"unknown trailing bytes"
    collector.port.reply = reply
    with pytest.raises((ValueError, TimeoutError)):
        collect_slot_clock(collector, tmp_path, manual=False)
    assert collector.failed
    assert (tmp_path / "iwr-dump.bin").read_bytes() == raw
    received = (tmp_path / "iwr-slot-clock-uart.bin").read_bytes()
    assert reply.startswith(received)
    journal = [
        json.loads(row) for row in (tmp_path / "iwr-slot-clock-uart.jsonl").read_text().splitlines()
    ]
    import base64

    assert (
        b"".join(base64.b64decode(row["bytes_base64"]) for row in journal if row["type"] == "read")
        == received
    )
    assert len(collector.port.writes) == 1
    refused = tmp_path / "refused-next"
    refused.mkdir()
    with pytest.raises(ValueError):
        collect_slot_clock(collector, refused, manual=False)
    assert len(collector.port.writes) == 1
    saved = json.loads((tmp_path / "iwr-slot-clock.json").read_text())
    assert saved["eligible"] is False
    assert saved["expected_capture"]["nonce"] == "1122334455667788"
    assert saved["expected_capture"]["generation"] == 5
    assert saved["package_binding"] == collector.normal_slot_binding


def test_optin_requires_exact_capability_from_already_verified_manifest(tmp_path):
    manifest = {"source_fingerprint": "a" * 64, "normal_slot_clock": CAPABILITY}
    (tmp_path / "MANIFEST.json").write_text(json.dumps(manifest))
    helper = SimpleNamespace(verify_package=lambda: {"source_fingerprint": "a" * 64})
    assert package_capability(tmp_path, helper)["source_fingerprint"] == "a" * 64
    manifest["normal_slot_clock"] = {**CAPABILITY, "schema_version": 2}
    (tmp_path / "MANIFEST.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError):
        package_capability(tmp_path, helper)


@pytest.mark.parametrize("manual", [False, True])
@pytest.mark.parametrize("diagnostic_refusal", [False, True])
def test_real_collector_and_attempt_cleanup_save_bound_adjunct_only_after_stop(
    tmp_path, monkeypatch, manual, diagnostic_refusal
):
    import joint_clock_rig
    import tester_sync_session as session
    from manual_sensor_control import manual_attempt
    from test_joint_shot_clock import dump_reader, wire
    from test_ops_camera_control import FakeRig

    collector, port = wire()
    dump_reader(port, monkeypatch)
    collector.normal_slot_binding = {
        "capability": CAPABILITY,
        "source_fingerprint": collector.build,
        "boot": collector.context.boot,
    }
    raw = struct.pack("<4sHHHBBHBBHH", b"ILD1", 6, 3, 36, 3, 4, 53, 4, 0, 0, 3000)
    raw += struct.pack("<BBHBBHBBH", 20, 53, 0, 20, 53, 3, 47, 53, 3)
    raw += bytes(3 * 36 * 4 * 53 * 4)
    port.dump_payload, port.dump_reply = raw, raw + b"Done\nl3dump:/>"
    original_write = port.write
    observed = []

    def write(data):
        if not data.startswith(b"triggerLog slotClock "):
            return original_write(data)
        assert collector.state["stop_verified"] and not port.active
        observed.append("slot-clock-after-stop")
        words, rows, _raw, _result, _expected = wire_fixture(manual=manual)
        nonce_hi, nonce_lo, sequence = [int(value, 16) for value in data.decode().split()[2:]]
        words[1:4] = [nonce_hi, nonce_lo, sequence]
        words[4:6] = [int(collector.context.boot[:8], 16), int(collector.context.boot[8:], 16)]
        words[7] = collector.generation - 1
        words[8], words[15] = (0, 0) if manual else (1, zlib.crc32(port.result))
        words[12:15] = [len(raw), len(raw), zlib.crc32(raw)]
        words[19], words[22], words[40] = 0, 1, 9
        for index, row in enumerate(rows):
            row[1] = index if index < 2 else 9
            row[3], row[4] = 32 + index * 30528, 30528
        port.writes.append(data)
        response = packet(words, rows)
        if diagnostic_refusal:
            response = response[:-1] + bytes([response[-1] ^ 1])
        port.pending = response + b"\nDone\nl3dump:/>"
        return len(data)

    monkeypatch.setattr(port, "write", write)
    folder = tmp_path / "attempt-001"
    files = session.SessionFiles(tmp_path / "session", cooperative=manual)
    if manual:
        result = manual_attempt(
            collector, files, folder, rig=FakeRig(folder / "ops-camera"), sleep=lambda _: None
        )
        assert result["captured_shot"] is False
        assert not (folder / "iwr-result.bin").exists()
    else:

        class Rig:
            arm_id, boot_id, native_capture, trace_attempt_id = (
                "arm",
                "boot",
                False,
                "clock-fixture",
            )

            def __init__(self, **_kwargs):
                self.stop = threading.Event()

            def prepare(self):
                pass

            def start_wait(self):
                port.active, port.held = False, True

            def close(self):
                pass

        monkeypatch.setattr(joint_clock_rig, "RigControl", Rig)
        camera = SimpleNamespace(output_dir=tmp_path / "camera-source/camera")
        result = session.attempt(collector, files, folder, camera=camera)
    assert observed == ["slot-clock-after-stop"]
    assert result["iwr_slot_clock"]["eligible"] is (not diagnostic_refusal)
    assert not collector.failed and collector.state["stop_verified"]
    if diagnostic_refusal:
        assert result["iwr_slot_clock"]["diagnostic_refusal"]
        assert result["iwr_slot_clock"]["request_identity_verified"]
        if not manual:
            assert result["slot_clock_diagnostic_refusal"]["eligible"] is False
            assert files.state["attempts"][-1]["slot_clock_diagnostic_refusal"]["reason"]
        assert "slot_clock_error" not in result and "companion_error" not in result
    assert (folder / "iwr-dump.bin").read_bytes() == raw
    saved = json.loads((folder / "iwr-slot-clock.json").read_text())
    assert saved["expected_capture"]["generation"] == 1
    if not diagnostic_refusal:
        assert saved["capture_generation"] == 1
    from openflight.native_timing_coverage import native_attempt_coverage

    pilot = native_attempt_coverage(folder, run_root=tmp_path)
    for key in (
        "D",
        "N",
        "H",
        "software_request_to_gpio",
        "history_before_ball_ms",
        "iwr_impact_slot",
    ):
        field = pilot["timing_chain"][key]
        assert "status" in field
        if field["status"] in {"unavailable", "refused"}:
            assert field["reason"]
    assert pilot["physical_timing_qualified"] is False


def test_unsupported_optin_refuses_before_ownership_or_uart_open(tmp_path, monkeypatch):
    import tester_sync_session as session

    helper = SimpleNamespace(verify_package=lambda: {"source_fingerprint": "a" * 64})
    (tmp_path / "MANIFEST.json").write_text(json.dumps({"source_fingerprint": "a" * 64}))
    monkeypatch.setattr(session, "load_package", lambda *_args, **_kwargs: helper)
    monkeypatch.setattr(
        session,
        "resource_ownership",
        lambda: pytest.fail("ownership checked before capability refusal"),
    )
    files = session.SessionFiles(tmp_path / "session")
    with pytest.raises(ValueError, match="capability"):
        with session.open_runtime(tmp_path, files, normal_slot_clocks=True):
            pytest.fail("unsupported package yielded runtime")


def test_mock_verified_candidate_enables_only_its_live_runtime(tmp_path, monkeypatch):
    import sys

    import tester_sync_session as session
    from test_joint_shot_clock import wire

    collector, _port = wire()
    monkeypatch.setattr(collector, "establish_fresh_runtime", lambda: None)
    helper = SimpleNamespace(
        verify_package=lambda: {"source_fingerprint": collector.build},
        require_unowned=lambda: None,
        enhanced_port=lambda: "fake-owned-port",
        IWR6843DeviceLock=lambda _port: nullcontext(),
        open_serial=lambda _port: nullcontext(SimpleNamespace()),
        RamOnlyLoader=lambda _port: SimpleNamespace(load_ram=lambda _raw: None),
        startup=lambda _port: b"synthetic",
        boot_identity=lambda: "host",
    )
    monkeypatch.setattr(session, "load_package", lambda *_args, **_kwargs: helper)
    monkeypatch.setattr(session, "resource_ownership", lambda: {"resources_released": True})
    monkeypatch.setitem(
        sys.modules,
        "joint_shot_clock",
        SimpleNamespace(ShotCollector=lambda *_args, **_kwargs: collector),
    )
    manifest = {"source_fingerprint": collector.build, "normal_slot_clock": CAPABILITY}
    (tmp_path / "MANIFEST.json").write_text(json.dumps(manifest))
    (tmp_path / "clock.ram.bin").write_bytes(b"synthetic")
    files = session.SessionFiles(tmp_path / "session")
    monkeypatch.setattr(files, "wait", lambda _phase: None)
    with session.open_runtime(tmp_path, files, normal_slot_clocks=True) as owner:
        assert owner.normal_slot_binding["boot"] == collector.context.boot
        assert owner.normal_slot_binding["source_fingerprint"] == collector.build


def test_real_legacy_package_refuses_optin_before_devices(tmp_path, monkeypatch):
    import os
    import sys

    import tester_sync_session as session

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "tester",
            "--clock-package",
            os.environ["OPENFLIGHT_CLOCK_PACKAGE"],
            "--normal-slot-clocks",
        ],
    )
    monkeypatch.setattr(
        session, "resource_ownership", lambda: pytest.fail("device ownership touched")
    )
    with pytest.raises(ValueError, match="capability"):
        session.main()


@pytest.mark.parametrize("framing", ["prompt", "prompt_echo", "binary_prompt"])
def test_fragmented_allowed_prefix_and_binary_prompt_bytes_do_not_end_packet(tmp_path, framing):
    collector, data, _raw = owner(tmp_path, chunk=1)
    command = b"triggerLog slotClock 11223344 55667788 00000003\n"
    if framing == "binary_prompt":
        changed = bytearray(data)
        changed[140:149] = b"l3dump:/>"
        struct.pack_into("<I", changed, len(changed) - 4, zlib.crc32(changed[:-4]))
        data = bytes(changed)
        collector.port.chunk = 149
        prefix = b""
    else:
        prefix = b"l3dump:/>" + (command if framing == "prompt_echo" else b"")
    collector.port.reply = prefix + data + b"\nDone\nl3dump:/>"
    record = collect_slot_clock(collector, tmp_path, manual=False)
    assert record["eligible"] and not collector.failed
    assert (tmp_path / "iwr-slot-clock.bin").read_bytes() == data
