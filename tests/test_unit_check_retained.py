"""Retained unit checks require genuine health and never use the legacy CLI."""

from pathlib import Path

import pytest

from openflight import unit_check as uc
from tests.test_enclosure_handoff import prepared as prepared_fixture


@pytest.fixture
def prepared(tmp_path):
    return prepared_fixture.__wrapped__(tmp_path)


def arguments(prepared, tmp_path):
    return [
        "--out",
        str(tmp_path / "unit-check.json"),
        "--retained-iwr-receipt",
        str(prepared[0]),
        "--clock-package",
        str(tmp_path / "package"),
        "--retained-iwr-output",
        str(prepared[1].parent),
        "--retained-iwr-plan",
        "default",
    ]


@pytest.mark.parametrize("ops_ok", [False, True])
@pytest.mark.parametrize("reset", [None, "not-pressed"])
def test_real_health_dispatch_preserves_ops_camera_and_never_calls_cli(
    prepared, tmp_path, monkeypatch, ops_ok, reset
):
    calls = []

    def result(sensor, okay=True):
        return uc._result(sensor, okay, "fixture")

    monkeypatch.setattr(
        uc, "check_ops", lambda _port: calls.append("OPS") or result("ops243", ops_ok)
    )
    monkeypatch.setattr(uc, "check_camera", lambda: calls.append("camera") or result("camera"))
    monkeypatch.setattr(uc, "check_iwr", lambda *_args: pytest.fail("legacy IWR CLI touched"))

    def run(command):
        assert "enclosure_preflight.py" in str(command[2])
        assert "--source-root" in command and str(uc.REPO_ROOT) in command
        calls.append("retained worker")
        return 0, "retained pristine health"

    monkeypatch.setattr(uc, "_run", run)
    package = tmp_path / "package"
    package.mkdir()
    # Actual health binds a reviewed digest; patch only package-file digest boundary.
    from openflight.camera import enclosure_startup

    original_digest = enclosure_startup.digest
    monkeypatch.setattr(
        enclosure_startup,
        "digest",
        lambda path: "21f9d6c4d14b44b9d5ea0dbd23a8ba885dd1f49e52bcae04f92b4aab715d2573"
        if Path(path) == package / "MANIFEST.json"
        else original_digest(path),
    )
    argv = arguments(prepared, tmp_path)
    if reset:
        argv += ["--operator-reset", reset]
    assert uc.main(argv) == (0 if ops_ok else 1)
    saved = uc.read_result(tmp_path / "unit-check.json")
    assert saved["sensors"]["iwr6843"]["ok"] is True
    assert saved["sensors"]["iwr6843"]["health_receipt"] == str(prepared[1])
    assert calls == ["OPS", "camera", "retained worker"]


@pytest.mark.parametrize("fault", ["no_receipt", "worker_failure", "tampered_receipt"])
def test_worker_success_alone_cannot_mark_retained_iwr_ready(
    prepared, tmp_path, monkeypatch, fault
):
    if fault == "no_receipt":
        prepared[1].unlink()
    elif fault == "tampered_receipt":
        prepared[1].write_text("{}")

    def run(_command):
        return (1 if fault == "worker_failure" else 0, "worker detail")

    result = uc.check_retained_iwr(
        prepared[0], tmp_path / "package", prepared[1].parent, "default", run
    )
    assert result["ok"] is False and "RESET" not in result["remedy"]


@pytest.mark.parametrize("extra", [[], ["--operator-reset", "pressed"]])
def test_partial_or_reset_retained_mode_refuses_before_any_device(tmp_path, monkeypatch, extra):
    monkeypatch.setattr(uc, "run_checks", lambda **_kwargs: pytest.fail("device checks started"))
    base = ["--out", str(tmp_path / "out"), "--retained-iwr-receipt", str(tmp_path / "prior")]
    if extra:
        base += [
            "--clock-package",
            str(tmp_path),
            "--retained-iwr-output",
            str(tmp_path / "health"),
            "--retained-iwr-plan",
            "default",
        ]
    with pytest.raises(SystemExit):
        uc.main(base + extra)


def test_unknown_retained_plan_refuses_before_any_device(prepared, tmp_path, monkeypatch):
    monkeypatch.setattr(uc, "run_checks", lambda **_kwargs: pytest.fail("device checks started"))
    argv = arguments(prepared, tmp_path)
    argv[-1] = "unknown-plan"
    with pytest.raises(SystemExit):
        uc.main(argv)
