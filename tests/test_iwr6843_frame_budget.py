"""The frame-time comparison across the ball detector's modes (#488):
openflight.iwr6843.frame_budget's parsers, one mode's run against a stub
radar, the table and the verdict."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from openflight.iwr6843 import frame_budget as fb

REPO = Path(__file__).resolve().parents[1]

DETECT = (
    "detect core=dss active=dss latched=0 mss=4 dss=28000 verify=0 ineligible=4 "
    "failures=0 fallbacks=0 streak=0 latches=0 mismatches=0 "
    "dss_inv_us=4/9 dss_score_us=310/402\n"
)


def perf(total: int = 1400, detect_mean: int = 0, detect_n: int = 0) -> str:
    return (
        f"perf frames=30000 total={total}us clock=200\n"
        "perf residual n=30000 last=610 mean=600 max=900\n"
        "perf trigger n=30000 last=41 mean=40 max=75\n"
        "perf clubtrack n=412 last=118 mean=120+ max=260\n"
        f"perf balldetect n={detect_n} last={detect_mean} mean={detect_mean} max={detect_mean * 2}\n"
        "perf dspwait n=30000 last=350 mean=340 max=520\n"
        + DETECT
        + "angles queued=40 done=40 stale=0 failed=0 dropped=0 pending=0\nDone\n"
    )


def timing(over: int = 0, negative: int = 0) -> str:
    return (
        f"timing frames=30000 budget_us=2000 over_budget={over} depth_max=2 ring=24 "
        f"margin_last_us=41000 margin_min_us=38000 margin_negative={negative}\n"
        "timing service n=30000 last=900 min=600 mean=950 max=1900\n"
        "timing latency n=30000 last=950 min=620 mean=990 max=4000\n"
        "Done\n"
    )


def stats(dropped: int = 0, stale_read: int = 0) -> str:
    return (
        "frames=30000 wraps=0 active=1 hwa_missed=2\n"
        f"detect dropped={dropped} stale=0 notice_dropped=0 shed=0 stale_read={stale_read}\nDone\n"
    )


def a_reading(mode: str, **late) -> fb.ModeReading:
    return fb.reading(
        mode,
        perf=perf(),
        timing=timing(over=late.get("over", 0), negative=late.get("negative", 0)),
        stats=stats(dropped=late.get("dropped", 0), stale_read=late.get("stale_read", 0)),
    )


def test_the_stage_lines_are_read_with_their_counts_and_the_overflow_mark():
    stages = fb.parse_perf_stages(perf(detect_mean=210, detect_n=3750))
    assert stages["residual"] == fb.StageTime(count=30000, last_us=610, mean_us=600, max_us=900)
    assert stages["clubtrack"].mean_is_floor
    assert stages["balldetect"] == fb.StageTime(count=3750, last_us=210, mean_us=210, max_us=420)
    assert "frames" not in stages  # the summary line is not a stage


def test_the_stage_line_is_the_one_the_firmware_formats():
    source = (REPO / "firmware" / "iwr6843" / "l3_profile.c").read_text(encoding="utf-8")
    assert '"perf %s n=%u last=%u mean=%u%s max=%u"' in source
    assert '"perf frames=%u total=%uus clock=%u"' in source


def test_the_total_is_none_on_an_image_that_prints_none():
    assert fb.parse_perf_total(perf(total=1400)) == (30000, 1400)
    assert fb.parse_perf_total("perf frames=900\nDone\n") is None


def test_a_reading_holds_what_each_reply_said():
    result = fb.reading("on", perf=perf(total=1650), timing=timing(over=3), stats=stats(), fired=7)
    assert (result.mode, result.fired, result.frames, result.total_us) == ("on", 7, 30000, 1650)
    assert result.budget_us == 2000
    assert result.spare_us == 350
    assert result.hwa_missed == 2
    assert result.core.dss == 28000 and result.core.ineligible == 4
    assert result.late == 3


def test_a_reply_without_its_lines_leaves_the_fields_unknown():
    result = fb.reading("off", perf="Done\n", timing="Done\n", stats="frames=1\nDone\n")
    assert result.stages == {}
    assert result.timing is None and result.health is None and result.core is None
    assert result.total_us is None and result.spare_us is None and result.late is None


def test_late_counts_both_deadlines_and_the_frames_the_detect_task_lost():
    result = a_reading("follow", over=2, negative=1, dropped=4, stale_read=5)
    assert result.late == 12


@pytest.mark.parametrize(
    ("late", "code"),
    [
        ({"off": {}, "on": {}, "follow": {}}, "fits"),
        ({"off": {}, "on": {"over": 3}, "follow": {}}, "detector_takes_time"),
        ({"off": {}, "on": {}, "follow": {"stale_read": 1}}, "detector_takes_time"),
        ({"off": {"over": 2}, "on": {"over": 9}, "follow": {}}, "late_in_every_mode"),
    ],
)
def test_the_verdict_compares_the_detector_off_with_it_running(late, code):
    readings = [a_reading(mode, **late[mode]) for mode in fb.MODES]
    got, sentence = fb.verdict(readings)
    assert got == code
    assert all(mode in sentence for mode in fb.MODES)


def test_the_verdict_is_incomplete_without_all_three_modes_timed():
    assert fb.verdict([a_reading("off"), a_reading("on")])[0] == "incomplete"
    blank = fb.reading("follow", perf="Done\n", timing="Done\n", stats="Done\n")
    code, sentence = fb.verdict([a_reading("off"), a_reading("on"), blank])
    assert code == "incomplete" and "follow" in sentence


def test_the_table_has_a_column_a_mode_and_a_row_a_stage():
    readings = [
        fb.reading("off", perf=perf(total=1400), timing=timing(), stats=stats()),
        fb.reading(
            "on",
            perf=perf(total=1650, detect_mean=210, detect_n=3750),
            timing=timing(over=3),
            stats=stats(),
        ),
    ]
    lines = fb.format_table(readings)
    assert re.search(r"\boff\b.*\bon\b", lines[0])
    table = "\n".join(lines)
    assert re.search(r"left of the frame us\s+600\s+350", table)
    assert re.search(r"balldetect mean/max\s+-\s+210/420", table)  # never ran with it off
    assert re.search(r"clubtrack mean/max\s+120\+/260", table)
    assert re.search(r"late or lost frames\s+0\s+3", table)
    assert re.search(r"hwa_missed\s+2\s+2", table)
    assert fb.format_table([]) == ["no readings"]


class StubRadar:
    """Answers the three reads and records what the run asked of the board."""

    def __init__(self, stats_replies: list[str]):
        self.stats_replies = list(stats_replies)
        self.calls: list[str] = []

    def stats(self) -> str:
        self.calls.append("stats")
        return self.stats_replies.pop(0) if len(self.stats_replies) > 1 else self.stats_replies[0]

    def release_sparse_freeze(self) -> None:
        self.calls.append("release")

    def configure_ball(self, enable: bool, follow: bool) -> None:
        self.calls.append(f"ball {int(enable)} {int(follow)}")

    def cmd(self, line: str, _window: float) -> str:
        self.calls.append(line)
        return {"triggerLog perf": perf(), "triggerLog timing": timing(over=1)}[line]


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


@pytest.mark.parametrize(
    ("mode", "ball"), [("off", "ball 0 0"), ("on", "ball 1 0"), ("follow", "ball 1 1")]
)
def test_a_run_starts_the_sensor_sets_the_detector_then_reads_the_three_replies(mode, ball):
    radar = StubRadar([stats()])
    clock = Clock()
    radar_start = lambda: radar.calls.append("start")  # noqa: E731
    result, raw = fb.measure(radar, mode, 3.0, radar_start, sleep=clock.sleep, clock=clock)
    assert radar.calls[:2] == ["start", ball]
    assert radar.calls[-3:] == ["triggerLog perf", "triggerLog timing", "stats"]
    assert set(raw) == {"triggerLog perf", "triggerLog timing", "stats"}
    assert result.mode == mode and result.late == 1 and result.fired == 0


def test_a_run_releases_each_fire_and_restarts_a_board_found_stopped():
    fired = "frames=10 active=1 latched=1\nDone\n"
    stopped = "frames=10 active=0 latched=0\nDone\n"
    radar = StubRadar([fired, stopped, stats(), stats()])
    clock = Clock()
    radar_start = lambda: radar.calls.append("start")  # noqa: E731
    result, _raw = fb.measure(radar, "on", 3.0, radar_start, sleep=clock.sleep, clock=clock)
    assert (result.fired, result.restarts) == (1, 1)
    assert radar.calls.count("release") == 1
    # The restart arms the trigger again and sets the detector again.
    assert radar.calls.count("start") == 2 and radar.calls.count("ball 1 0") == 2


def test_an_unknown_mode_is_refused_before_the_board_is_touched():
    radar = StubRadar([stats()])
    with pytest.raises(ValueError, match="mode must be one of"):
        fb.measure(radar, "auto", 1.0, lambda: radar.calls.append("start"))
    assert radar.calls == []


def test_the_script_times_a_profile_that_exists():
    script = (REPO / "scripts" / "hardware-test" / "iwr6843_frame_budget.py").read_text(
        encoding="utf-8"
    )
    for path in re.findall(r"config/iwr6843_[a-z0-9_]+\.cfg", script):
        assert (REPO / path).is_file(), path
    assert "DEFAULT_CONFIG" in script and "frame_budget import" in script
