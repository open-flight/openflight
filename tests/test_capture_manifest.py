"""The setup manifest written next to each session's IWR6843 dumps (#383)."""

from __future__ import annotations

import json
import subprocess

import pytest

from openflight import capture_manifest as cm

IWR = {
    "enabled": True,
    "tee_slant_range_m": 1.8,
    "net_range_m": 4.6,
    "array_depth_m": 0.03,
    "array_depth_source": "calibration",
    "radar_height_m": 0.0525,
    "ball_height_m": 0.061,
    "tilt_deg": 11.75,
    "tilt_source": "ios_companion",
    "self_trigger": "triggerCfg 1 0.004 ...",
    "firmware": {"version": "1.0.5", "git": "abc123", "variant": "hybrid", "built": "2026-12-03"},
    "config": "iwr.cfg",
    "calibration": "cal.json",
    "raw_dump_saved": True,
    "output_dir": "/home/pi/openflight_sessions/iwr6843",
}


def _manifest(tmp_path, **overrides):
    (tmp_path / "cal.json").write_text(json.dumps({"tilt_deg": 10.4}), encoding="utf-8")
    (tmp_path / "iwr.cfg").write_text("sensorStop\nsensorStart\n", encoding="utf-8")
    iwr = dict(IWR, config=str(tmp_path / "iwr.cfg"), calibration=str(tmp_path / "cal.json"))
    kwargs = {
        "session_id": "20261203_101500",
        "session_log": tmp_path / "session_20261203_101500_studio.jsonl",
        "app_version": "0.2.0",
        "git_commit": "0123abcd",
        "argv": ["openflight-server", "--iwr6843", "--debug"],
        "iwr6843": iwr,
        "ops": {"firmware": "1.2.3", "baud": 115200},
    }
    kwargs.update(overrides)
    return cm.build_capture_manifest(**kwargs)


def test_the_manifest_holds_the_setup_needed_to_replay_a_dump(tmp_path):
    manifest = _manifest(tmp_path)

    assert manifest["schema_version"] == cm.SCHEMA_VERSION
    assert manifest["session_id"] == "20261203_101500"
    assert manifest["session_log"].endswith("session_20261203_101500_studio.jsonl")
    assert manifest["openflight"] == {
        "version": "0.2.0",
        "git_commit": "0123abcd",
        "argv": ["openflight-server", "--iwr6843", "--debug"],
    }
    geometry = manifest["geometry"]
    assert geometry["tee_slant_range_m"] == 1.8
    assert geometry["radar_height_m"] == 0.0525
    assert geometry["ball_height_m"] == 0.061
    assert (geometry["tilt_deg"], geometry["tilt_source"]) == (11.75, "ios_companion")
    assert manifest["iwr6843"]["firmware"]["version"] == "1.0.5"
    assert manifest["iwr6843"]["self_trigger"] == "triggerCfg 1 0.004 ..."
    assert manifest["ops243"] == {"firmware": "1.2.3", "baud": 115200}


def test_the_calibration_and_cfg_are_copied_in_because_the_files_change_later(tmp_path):
    manifest = _manifest(tmp_path)
    assert manifest["calibration_file"] == {"tilt_deg": 10.4}
    assert manifest["iwr6843_cfg"] == "sensorStop\nsensorStart\n"


def test_an_unreadable_calibration_or_cfg_is_recorded_not_raised(tmp_path):
    iwr = dict(IWR, calibration=str(tmp_path / "gone.json"), config=None)
    manifest = _manifest(tmp_path, iwr6843=iwr)
    assert manifest["calibration_file"] is None
    assert manifest["iwr6843_cfg"] is None
    assert "calibration_file" in manifest["unreadable"]


def test_defaults_that_were_never_measured_are_listed(tmp_path):
    manifest = _manifest(
        tmp_path,
        iwr6843=dict(
            IWR,
            array_depth_source="default",
            tilt_source="calibration_file",
            radar_height_m=None,
        ),
    )
    assert set(manifest["not_measured"]) == {"array_depth_m", "tilt_deg", "radar_height_m"}


def test_a_fully_measured_setup_lists_nothing(tmp_path):
    assert _manifest(tmp_path)["not_measured"] == []


def test_the_manifest_is_written_next_to_the_dumps_atomically(tmp_path):
    manifest = _manifest(tmp_path)
    dumps = tmp_path / "iwr6843"

    path = cm.write_capture_manifest(dumps, manifest)

    assert path == dumps / "manifest_20261203_101500.json"
    assert json.loads(path.read_text(encoding="utf-8")) == manifest
    assert [p.name for p in dumps.iterdir()] == [path.name]  # no temp file left


def test_the_git_commit_is_read_from_the_checkout(monkeypatch):
    monkeypatch.setattr(
        cm.subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout="0123abcd\n", stderr=""),
    )
    assert cm.git_commit() == "0123abcd"


@pytest.mark.parametrize(
    "error", [FileNotFoundError("git"), subprocess.TimeoutExpired("git", 2), OSError("no")]
)
def test_no_git_gives_no_commit_rather_than_an_error(monkeypatch, error):
    def fail(*_a, **_k):
        raise error

    monkeypatch.setattr(cm.subprocess, "run", fail)
    assert cm.git_commit() is None


def test_a_failed_git_command_gives_no_commit(monkeypatch):
    monkeypatch.setattr(
        cm.subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(a, 128, stdout="", stderr="not a repo"),
    )
    assert cm.git_commit() is None
