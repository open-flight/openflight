"""Checkpoint reports execute fresh producers off the live process and preserve inputs."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from openflight.checkpoint_report import generate_checkpoint_report
from tests.test_full_shot_replay import prepared_signals
from tests.test_native_timing_coverage import fixture


def hashes(root):
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in root.rglob("*")
        if path.is_file()
    }


def test_child_report_runs_from_output_directory_without_pytest_import_paths(tmp_path):
    run = tmp_path / "snapshot/run-01"
    fixture(run, manual=True)
    output = tmp_path / "reports"
    output.mkdir()
    before = hashes(run)
    repo = Path(__file__).parents[1]
    environment = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join((str(repo / "src"), str(repo))),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    command = "from openflight.checkpoint_report import generate_checkpoint_report; import sys; generate_checkpoint_report(sys.argv[1],sys.argv[2])"
    child = subprocess.run(
        [sys.executable, "-B", "-c", command, str(run), str(output)],
        cwd=output,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert child.returncode == 0, child.stderr
    report = json.loads((output / "checkpoint-report.json").read_text())
    assert report["native_coverage"]["attempts"][0]["acquisition_kind"] == "manual_forced_snapshot"
    assert report["fresh_replays"] == []
    assert report["replay_analysis_source_sha256"]["replay_raw_fusion.py"]
    assert hashes(run) == before == report["input_sha256"]
    assert report["physical_impact_epoch"] is None


def test_checkpoint_fresh_replay_preserves_inputs_and_does_not_seed_saved_metrics(tmp_path):
    root, session = prepared_signals(tmp_path)
    events = [json.loads(line) for line in session.read_text().splitlines()]
    recorded = next(row for row in events if row["type"] == "shot_detected")
    recorded["ball_speed"] = 987654321
    recorded["metrics"] = {"ball_speed": {"value": 987654321, "status": "measured"}}
    session.write_text("".join(json.dumps(row) + "\n" for row in events))
    before = hashes(session.parent)
    output = tmp_path / "reports"
    report = generate_checkpoint_report(session.parent, output)
    assert hashes(session.parent) == before
    assert report["fresh_replays"][0]["shot_number"] == 1
    replay = json.loads((output / report["fresh_replays"][0]["artifact"]).read_text())
    assert len(replay["stages"]["full_shot"]["metrics"]) == 37
    assert replay["stages"]["full_shot"]["metrics"]["ball_speed"]["value"] == pytest.approx(
        100.7, abs=0.3
    )
    assert replay["timing_coverage"]["physical_timing_qualified"] is False
    assert replay["timing_coverage"]["fresh_full_shot"]["origin"] == "fresh_full_shot_producers"


def test_report_output_must_not_contaminate_snapshot(tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    with pytest.raises(ValueError, match="separate"):
        generate_checkpoint_report(run, run / "analysis")
