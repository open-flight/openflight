"""No-device CLI wiring for the opt-in image-plane guard."""

import logging
from types import SimpleNamespace

import pytest

from openflight.camera import tester_server as ts


@pytest.mark.parametrize(
    "coordinates",
    [
        ["0", "0", "640", "400"],
        ["-1", "0", "20", "20"],
        ["0", "0", "641", "20"],
        ["0", "20", "20", "0"],
        ["0", "0", "1.5", "20"],
        ["0", "0", "20"],
    ],
)
def test_invalid_cli_box_fails_before_resource_initialization(tmp_path, monkeypatch, coordinates):
    monkeypatch.setattr(
        ts, "configure_ball_search_workers", lambda *_a, **_kw: pytest.fail("workers started")
    )
    output = tmp_path / "not-created"
    with pytest.raises(SystemExit):
        ts.main(
            ["--sessions-root", str(output), "--internal-sync-stationary-ball-box", *coordinates]
        )
    assert not output.exists()


@pytest.mark.parametrize("box", [None, (10, 20, 90, 120)])
def test_cli_passes_optional_box_to_existing_app(tmp_path, monkeypatch, box):
    captured = {}
    app = SimpleNamespace(
        extensions={"openflight_ready_light": SimpleNamespace(start=lambda: None)},
        run=lambda **_kw: None,
    )

    def create_app(**kwargs):
        captured.update(kwargs)
        return app

    monkeypatch.setattr(ts, "create_app", create_app)
    monkeypatch.setattr(ts, "configure_ball_search_workers", lambda *_a, **_kw: None)
    monkeypatch.setattr(ts, "EnclosureTilt", lambda *_a, **_kw: SimpleNamespace(stop=lambda: None))
    monkeypatch.setattr(ts, "staged_clock_package", lambda *_a: None)
    handler, logger = logging.NullHandler(), logging.getLogger()
    old_level = logger.level
    monkeypatch.setattr(ts, "RotatingFileHandler", lambda *_a, **_kw: handler)
    args = ["--sessions-root", str(tmp_path), "--no-inclinometer"]
    if box is not None:
        args.extend(["--internal-sync-stationary-ball-box", *map(str, box)])
    try:
        assert ts.main(args) == 0
        assert captured["internal_sync_stationary_ball_box"] == box
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)
