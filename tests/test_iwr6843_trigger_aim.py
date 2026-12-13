"""The self-trigger's follow lead in the replay (#386): ReplayConfig.follow_lead_bins
aims the trigger short of a locked ball through the firmware's own
l3_trig_destination, while the ball itself stays at dest_bin."""

from __future__ import annotations

import pytest

from openflight.iwr6843 import firmware_host as fw
from openflight.iwr6843 import firmware_replay as replay

GOLFER_DUMP = replay.RECORDINGS_DIR / "golfer_2026-09" / "iwr6843_20260919_190111_221_017.l3dump"


@pytest.fixture(scope="module")
def lib(tmp_path_factory):
    if fw.host_compiler() is None:
        pytest.skip("no C compiler for the firmware modules")
    return fw.build_firmware_library(tmp_path_factory.mktemp("l3_aim"))


@pytest.mark.parametrize(
    ("dest_bin", "lead", "expected"),
    [
        (None, 0, (52, fw.TRIG_DEST_TEE)),
        (None, 4, (52, fw.TRIG_DEST_TEE)),  # no lock: the lead is ignored
        (52, 0, (52, fw.TRIG_DEST_BALL)),
        (55, 3, (52, fw.TRIG_DEST_BALL)),
        (55, 20, (47, fw.TRIG_DEST_BALL)),  # clamped to the firmware's maximum
    ],
)
def test_the_replay_aims_where_the_firmware_would(lib, dest_bin, lead, expected):
    config = replay.ReplayConfig(tee_bin=52, dest_bin=dest_bin, follow_lead_bins=lead)
    dest = replay.aim_bin(lib, config)
    assert (dest.bin, dest.source) == expected
    # The ball stays where it was placed, whatever the lead.
    assert config.destination == (52 if dest_bin is None else dest_bin)


@pytest.fixture(scope="module")
def golfer() -> bytes:
    if not GOLFER_DUMP.exists():
        pytest.skip("the golfer recording is not in this checkout")
    return GOLFER_DUMP.read_bytes()


def _replay(lib, raw, **overrides):
    config = replay.ReplayConfig(tee_bin=52, band_bins=6.0, snr=1.0, **overrides)
    return replay.replay_dump(raw, config, lib=lib)


def test_lead_0_on_a_ball_at_the_tee_replays_as_before(lib, golfer):
    tee = _replay(lib, golfer)
    ball = _replay(lib, golfer, dest_bin=52, follow_lead_bins=0)
    assert ball.fired_frame == tee.fired_frame is not None
    assert ball.impact_fit.impact_us == pytest.approx(tee.impact_fit.impact_us)


def test_a_lead_without_a_lock_changes_nothing(lib, golfer):
    assert _replay(lib, golfer, follow_lead_bins=8).fired_frame == _replay(lib, golfer).fired_frame


def test_aiming_short_of_the_ball_fires_no_later(lib, golfer):
    """Measured on this recording: lead 0 fires at frame 7, lead 8 (bin 44) at 4."""
    fired = [
        _replay(lib, golfer, dest_bin=52, follow_lead_bins=lead).fired_frame
        for lead in (0, 2, 4, 8)
    ]
    assert None not in fired
    assert fired == sorted(fired, reverse=True)
    assert fired[-1] < fired[0]
