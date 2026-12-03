"""The self-trigger's fire log, read from the board after each fire (#399)."""

from __future__ import annotations

import json

import pytest

from openflight.iwr6843 import fire_log as fl
from openflight.iwr6843.driver import UnsupportedCommand

TRIGGER_LOG = (
    "trig frames=812 floor=41.50 thr=249.00 traced=3\n"
    "trigcfg tee=34 snr=6.00 approach=2 past=1 stat=energy\n"
    "Done\n"
)
CLUB_TRACK = (
    "clubtrack active=0 why=fired count=7 total=9 misses=0 bin=36.20 dest=36 speed=31.2\n"
    "delivery ok=1 speed=31.20\n"
    " angle ok=0 estimates=0\n"
    "range impact fired=1 why=fired cause=crossing offsetms=1.75 t=41918 pending=0 passed=0 "
    "fired_n=1 armed=1\n"
    "leave fired=0 why=none start=- speed=- t=0 fired_n=0\n"
    "impactfit verdict=single_track t=41918\n"
    "p frame=101 bin=30.1\n"
    "p frame=102 bin=31.4\n"
    "Done\n"
)
SHOT = "shot state=result since=23 impact=41918 source=range\nDone\n"
TRACE = "trigtrace stat=energy floor=41.5 bar=6.00x frames=40 region=28+12 entries=2\nDone\n"


class FireLogRadar:
    """The four triggerLog reads, in the order they are called."""

    def __init__(self, **errors):
        self.calls: list[str] = []
        self.errors = errors

    def _reply(self, name, text):
        self.calls.append(name)
        if name in self.errors:
            raise self.errors[name]
        return text

    def trigger_log(self):
        return self._reply("trigger_log", TRIGGER_LOG)

    def club_track(self):
        return self._reply("club_track", CLUB_TRACK)

    def shot_status(self):
        return self._reply("shot_status", SHOT)

    def trigger_trace(self):
        return self._reply("trigger_trace", TRACE)


def test_the_four_replies_are_read_and_kept_as_text():
    radar = FireLogRadar()
    log = fl.read_fire_log(radar)

    assert radar.calls == ["trigger_log", "club_track", "shot_status", "trigger_trace"]
    assert log.texts == {
        "trigger_log": TRIGGER_LOG.replace("Done\n", "").strip(),
        "club_track": CLUB_TRACK.replace("Done\n", "").strip(),
        "shot_status": SHOT.replace("Done\n", "").strip(),
        "trigger_trace": TRACE.replace("Done\n", "").strip(),
    }
    assert log.errors == {}
    assert log.read_s >= 0.0


def test_the_values_that_explain_a_fire_are_parsed():
    summary = fl.read_fire_log(FireLogRadar()).summary

    assert summary == {
        "cause": "crossing",
        "fired": True,
        "offset_ms": pytest.approx(1.75),
        "impact_us": 41918,
        "floor": pytest.approx(41.5),
        "threshold": pytest.approx(249.0),
        "snr": pytest.approx(6.0),
        "tee_bin": 34,
        "destination_bin": 36,
        "club_points": 7,
        "leave_fired": False,
        "shot_state": "result",
    }


def test_a_reply_the_firmware_refuses_is_recorded_and_the_rest_still_read():
    radar = FireLogRadar(trigger_trace=UnsupportedCommand("no triggerLog trace"))
    log = fl.read_fire_log(radar)

    assert radar.calls == ["trigger_log", "club_track", "shot_status", "trigger_trace"]
    assert "trigger_trace" not in log.texts
    assert log.errors == {"trigger_trace": "no triggerLog trace"}
    assert log.summary["cause"] == "crossing"


def test_a_radar_without_a_read_records_it_as_unsupported():
    class OldRadar:
        def trigger_log(self):
            return TRIGGER_LOG

    log = fl.read_fire_log(OldRadar())
    assert set(log.errors) == {"club_track", "shot_status", "trigger_trace"}
    assert log.summary["floor"] == pytest.approx(41.5)
    assert log.summary["cause"] is None


def test_missing_or_odd_values_become_none_not_errors():
    log = fl.FireLog(
        texts={"club_track": "range impact fired=x cause= offsetms=- t=\nclubtrack count=?"},
        errors={},
        read_s=0.0,
    )
    summary = log.summary
    assert summary["fired"] is None
    assert summary["cause"] is None
    assert summary["offset_ms"] is None
    assert summary["club_points"] is None
    assert summary["floor"] is None


def test_the_log_is_json_ready_for_the_session_file():
    log = fl.read_fire_log(FireLogRadar(shot_status=TimeoutError("slow")))
    data = json.loads(json.dumps(log.to_dict()))
    assert data["summary"]["cause"] == "crossing"
    assert data["errors"] == {"shot_status": "slow"}
    assert set(data["texts"]) == {"trigger_log", "club_track", "trigger_trace"}
    assert data["read_s"] >= 0.0


def test_parse_lines_keeps_the_first_line_of_each_tag():
    parsed = fl.parse_lines("p frame=1 bin=2\np frame=3 bin=4\nrange impact cause=end\n")
    assert parsed["p"] == {"frame": "1", "bin": "2"}
    assert parsed["range"] == {"cause": "end"}
