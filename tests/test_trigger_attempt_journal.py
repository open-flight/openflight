"""The real shared collector preserves policy and partials across stop and timeout."""

import base64
import importlib
import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from openflight.camera.trigger_policy import snapshot


@pytest.mark.parametrize("stop_during_prepare", [False, True])
def test_actual_producer_prepares_cold_companions_before_rf_and_candidate_selection(
    tmp_path, monkeypatch, stop_during_prepare
):
    import joint_clock_rig
    import tester_sync_session as module
    from joint_shot_clock import NoTriggerTimeout
    from test_joint_shot_clock import wire

    collector, port = wire()
    events = []
    original_begin = collector.begin

    def begin():
        events.append("rf_background")
        original_begin()

    monkeypatch.setattr(collector, "begin", begin)

    class Rig:
        native_capture = False
        trace_attempt_id = None

        def __init__(self, **kwargs):
            self.folder = kwargs["folder"]
            self.stop = threading.Event()

        def prepare(self):
            events.append("companions")
            # Recorded control had 4.848s cold preparation after a selected lock.
            collector.sleep(4.848)
            assert not port.active and collector.observed_ball is None
            if stop_during_prepare:
                (files.folder / "commands.jsonl").write_text(
                    json.dumps(
                        {
                            "command": "stop",
                            "phase_token": files.state["phase_token"],
                            "attempt_number": 1,
                        }
                    )
                    + "\n"
                )

        def start_wait(self):
            events.append("armed_wait")

        def close(self):
            events.append("closed")

    monkeypatch.setattr(joint_clock_rig, "RigControl", Rig)

    def no_event(*_a, **_kw):
        raise NoTriggerTimeout("armed", "no fake shot")

    monkeypatch.setattr(collector, "wait_result", no_event)
    monkeypatch.setattr(
        module,
        "camera_evidence",
        lambda *_a, **_kw: {"status": "missing_or_ambiguous", "clips": []},
    )
    files = module.SessionFiles(tmp_path / "control", cooperative=stop_during_prepare)
    files.publish("preparing_attempt", attempt_number=1)
    result = module.attempt(
        collector,
        files,
        files.folder / "attempt-001",
        camera=SimpleNamespace(output_dir=tmp_path / "camera"),
        radar=object(),
    )
    if stop_during_prepare:
        assert events == ["companions", "closed"]
        assert result["aborted"] and result["pause_requested"]
        assert b"sensorStart\n" not in port.writes
    else:
        assert events == ["companions", "rf_background", "armed_wait", "closed"]
        assert result["expected_no_trigger"] == "armed" and collector.state["stop_verified"]


@pytest.mark.parametrize("outcome", ["complete", "timeout", "cancel"])
def test_shared_collector_journals_partial_attempts_without_new_acquisition(
    tmp_path, monkeypatch, outcome
):
    scripts = Path(__file__).parents[1] / "scripts/hardware-test"
    monkeypatch.syspath_prepend(str(scripts))
    module = importlib.import_module("tester_sync_session")
    calls = []

    class Rig:
        def __init__(self, **kwargs):
            self.folder = kwargs["folder"]
            self.arm_id, self.boot_id = "owned-arm", "boot"
            self.native_capture = True
            self.trace_attempt_id = "trace-owned"
            self.stop = threading.Event()
            assert kwargs["keep_camera"] and kwargs["keep_radar"]

        def prepare(self):
            self.folder.mkdir()
            (self.folder / "ops-response.raw").write_bytes(b"owned raw OPS")
            calls.append("rig_prepare")

        def start_wait(self):
            calls.append("rig_wait")

        def close(self):
            calls.append("rig_closed")

    monkeypatch.setitem(sys.modules, "joint_clock_rig", SimpleNamespace(RigControl=Rig))
    monkeypatch.setattr(
        module, "camera_evidence", lambda *_a, **_k: {"status": "missing_or_ambiguous", "clips": []}
    )

    class Collector:
        notice_rows = []
        rows = []
        failed = False
        state = {}
        port = object()
        host_boot = "boot"
        context = SimpleNamespace(boot="runtime")
        build = "a" * 64
        generation, next_shot = 2, 2
        capture_plan = {
            "name": "default",
            "commands": ["phaseCaptureCfg 20 53 9 32 53 7 47 53 47 8 1"],
        }

        def begin(self):
            calls.append("iwr_begin")

        def wait_ball(self, publish, _cancelled):
            publish("learning_background", {"ball": {"state": "building"}})
            publish("place_ball", {"ball": {"state": "locked"}})
            return 32, {"ball": {"state": "locked"}}

        def arm(self, index):
            assert index == 32
            calls.append("iwr_arm")

        def wait_result(self, publish, _cancelled, *, on_trigger=None):
            publish("armed", {"trigger": {"latched": "0"}})
            if outcome == "timeout":
                from joint_shot_clock import NoTriggerTimeout

                raise NoTriggerTimeout("armed", "no IWR detection")
            if outcome == "cancel":
                raise InterruptedError("session stopped")
            on_trigger(
                {
                    "capture_active_in_status": True,
                    "host_received_mono_ns": 1,
                    "device_timestamp": None,
                    "physical_timing_qualified": False,
                }
            )
            return {
                "result_b64": base64.b64encode(b"result").decode(),
                "packet_b64": base64.b64encode(b"clock").decode(),
                "record": {"shot_id": 1, "generation": 2},
            }

        def snapshot(self):
            assert outcome == "complete" and calls[-1] == "rig_wait"
            return {"capture": {"active": "0", "freeze_req": "1"}, "trigger": {"latched": "1"}}

        def command(self, command):
            assert command == "triggerLog track" and outcome == "complete"
            raw = (
                b"clubtrack count=0\ndelivery points=0\n angle valid=none\n"
                b"range impact fired=0 cause=none\nleave fired=0\nimpactfit verdict=unavailable\n"
                b"Done\nDone\nl3dump:/>"
            )
            self.rows.append({"command": command, "received_b64": base64.b64encode(raw).decode()})
            return raw

        def read_raw_dump(self, _radar):
            return b"owned raw IWR", {"bytes": 13}

        def finish(self):
            calls.append("iwr_finish")

    files = module.SessionFiles(tmp_path / "control")
    files.state["trigger_policy"] = snapshot("hybrid")
    folder = files.folder / "attempt-001"
    camera = SimpleNamespace(output_dir=tmp_path / "camera")
    if outcome == "cancel":
        with pytest.raises(InterruptedError):
            module.attempt(Collector(), files, folder, camera=camera, radar=object())
    else:
        module.attempt(Collector(), files, folder, camera=camera, radar=object())
    result = json.loads((folder / "RESULT.json").read_text())
    assert result["status"] == "partial" and result["ops_capture_observed"]
    assert result["sound_gpio_used"] is False and result["iwr_forced_capture"] is False
    assert (folder / "ops-camera/ops-response.raw").read_bytes() == b"owned raw OPS"
    assert json.loads((folder / "trigger-policy.json").read_text()) == snapshot("hybrid")
    observations = [
        json.loads(line) for line in (folder / "iwr-observations.jsonl").read_text().splitlines()
    ]
    assert len(observations) == 3
    assert all(row["device_timestamp"] is None for row in observations)
    assert calls == ["rig_prepare", "iwr_begin", "iwr_arm", "rig_wait", "iwr_finish", "rig_closed"]
    assert (folder / "iwr-dump.bin").exists() == (outcome == "complete")
    assert (folder / "iwr-trigger-observation.json").exists() == (outcome == "complete")
    assert files.state["attempts"][0]["name"] == "attempt-001"


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "extra",
        "native",
        "duplicate",
        "partial",
        "gpio",
        "camera",
        "prepare",
        "prearm",
        "during_arm",
        "late_prearm",
        "late_delivery",
    ],
)
def test_real_rig_guard_retains_preparation_activity_without_rf_or_fallback(
    tmp_path, monkeypatch, fault
):
    import joint_clock_rig
    import tester_sync_session as module
    from joint_shot_clock import NoTriggerTimeout
    from test_joint_shot_clock import wire

    collector, port = wire()
    ack = b'{"PowerMode":"Active Continuously"}\r\n'
    payload = {
        "extra": ack + b"unknown",
        "native": b'{"trigger_velocity_detected":1}\r\n',
        "duplicate": ack + ack,
        "partial": ack[:-1],
    }.get(fault, ack)

    class Queue:
        is_open = True

        def __init__(self):
            self.data = payload if fault not in {"prearm", "prepare"} else b""

        @property
        def in_waiting(self):
            return len(self.data)

        def read(self, count):
            raw, self.data = self.data[:count], self.data[count:]
            return raw

    commands = []
    radar = SimpleNamespace(
        serial=Queue(),
        capture_evidence_callback=None,
        _send_command=lambda command: commands.append(command) or "idle",
    )
    camera = SimpleNamespace(
        output_dir=tmp_path / "camera",
        ready_snapshot=lambda: {"saved_captures": int(fault == "camera")},
        notify_capture_request=lambda _request: {"status": "accepted"},
    )
    actual_rig = joint_clock_rig.RigControl
    rigs = []

    class Rig(actual_rig):
        def prepare(self):
            rigs.append(self)
            self.folder.mkdir()
            self.camera_started = self.ops_connected = True
            self.arm_id = self.router.arm(self.now())
            self.rearm_ack_pending = True
            if fault == "prepare":
                raise RuntimeError("companion preparation failed")
            if fault == "gpio":
                self.observe_gpio(
                    {
                        "type": "edge",
                        "edge": "rising",
                        "timestamp_ns": self.now(),
                        "received_mono_ns": self.now(),
                    }
                )

        def start_wait(self):
            if fault == "late_delivery":
                self.observe_gpio(
                    {
                        "type": "edge",
                        "edge": "rising",
                        "timestamp_ns": self.iwr_arm_requested_mono_ns - 1,
                        "received_mono_ns": self.now(),
                    }
                )
            raise NoTriggerTimeout("armed", "fake no event")

    monkeypatch.setattr(joint_clock_rig, "RigControl", Rig)
    original_write = port.write

    def write(raw):
        count = original_write(raw)
        if (
            fault in {"during_arm", "late_prearm"}
            and raw.startswith(b"triggerCfg")
            and raw.endswith(b" 1\n")
        ):
            rig = rigs[0]
            rig.observe_gpio(
                {
                    "type": "edge",
                    "edge": "rising",
                    "timestamp_ns": rig.iwr_arm_requested_mono_ns
                    + (1 if fault == "during_arm" else -1),
                    "received_mono_ns": max(rig.now(), rig.iwr_arm_requested_mono_ns + 2),
                }
            )
        return count

    monkeypatch.setattr(port, "write", write)
    original_wait = collector.wait_ball

    def wait(*args):
        result = original_wait(*args)
        if fault == "prearm":
            radar.serial.data = b"unexpected before arm"
        return result

    monkeypatch.setattr(collector, "wait_ball", wait)
    monkeypatch.setattr(
        module,
        "camera_evidence",
        lambda *_a, **_kw: {
            "status": "captured" if fault == "gpio" else "missing_or_ambiguous",
            "clips": [],
        },
    )
    files = module.SessionFiles(tmp_path / "control")
    folder = files.folder / "attempt-001"
    if fault and fault != "during_arm":
        with pytest.raises(RuntimeError):
            module.attempt(collector, files, folder, camera=camera, radar=radar)
    else:
        result = module.attempt(collector, files, folder, camera=camera, radar=radar)
        assert result["expected_no_trigger"] == "armed"
    result = json.loads((folder / "RESULT.json").read_text())
    assert result["status"] != "captured_unqualified" and "iwr_raw" not in result
    assert rigs and rigs[0].requests_closed
    assert port.writes.count(b"sensorStart\n") == int(
        fault in {None, "prearm", "during_arm", "late_prearm", "late_delivery"}
    )
    if fault not in {None, "prepare", "during_arm"}:
        assert commands == [] and not rigs[0].idle_command_completed
    if fault in {None, "extra", "native", "duplicate", "partial", "prearm"}:
        retained = (folder / "ops-camera/ops-prearm-uart.raw").read_bytes()
        assert retained == (b"unexpected before arm" if fault == "prearm" else payload)
    if fault and fault not in {"during_arm", "late_prearm", "late_delivery"}:
        assert not any(
            raw.startswith(b"triggerCfg") and raw.endswith(b" 1\n") for raw in port.writes
        )
