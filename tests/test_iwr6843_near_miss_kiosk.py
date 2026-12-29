"""The kiosk's side of the self-trigger's near-miss log (#427): the driver's
command, the runtime's queued read, the session-log entry, and the read a shot
without an IWR capture starts."""

from __future__ import annotations

import inspect
import json
import threading
from datetime import datetime
from types import SimpleNamespace

import pytest
from iwr6843_fakes import FakeIWRRuntime

from openflight import server as server_module
from openflight.clubs import ClubType
from openflight.iwr6843.driver import IWR6843Radar, UnsupportedCommand
from openflight.iwr6843.near_miss import NearMissReport, new_since, parse_near_miss_reply
from openflight.iwr6843.runtime import IWR6843Runtime
from openflight.launch_monitor import Shot
from openflight.session_logger import SessionLogger

REPLY = (
    "triggerLog nearmiss\n"
    "nearmiss n=3 held=2\n"
    "nearmiss i=0 open=1 agems=46 rule=leave\n"
    "nearrange i=0 why=few_points fit=ok points=3 bin=39.67 snr=5.20 need=2.00 "
    "mps=31.20 offsetms=0.00\n"
    "nearleave i=0 why=unconfirmed points=2 hits=0 bin=43.70 snr=7.70 need=4.00 mps=25.10\n"
    "nearmiss i=1 open=0 agems=8120 rule=range\n"
    "nearrange i=1 why=pending fit=ok points=5 bin=36.10 snr=9.00 need=2.00 "
    "mps=38.40 offsetms=4.30\n"
    "nearleave i=1 why=none points=0 hits=0 bin=0.00 snr=0.00 need=0.00 mps=0.00\n"
    "Done\n"
)


# --- the driver ------------------------------------------------------------------------------


def test_the_driver_asks_the_board_and_reads_its_records(monkeypatch):
    radar = IWR6843Radar.__new__(IWR6843Radar)
    calls = []

    def fake_cmd(command, window):
        calls.append(command)
        return REPLY

    monkeypatch.setattr(radar, "cmd", fake_cmd)
    report = radar.near_misses()
    assert calls == ["triggerLog nearmiss"]
    assert report.count == 3 and len(report.records) == 2
    first, second = report.records
    assert (first.open, first.age_ms, first.rule) == (True, 46.0, "leave")
    assert (first.range_why, first.club_points, first.club_bin) == ("few_points", 3, 39.67)
    assert (first.leave_why, first.ball_points, first.ball_snr) == ("unconfirmed", 2, 7.7)
    assert (second.open, second.range_why, second.offset_ms) == (False, "pending", 4.3)
    assert second.leave_why == "none" and first.frame is None
    assert report.within(1000.0) == (first,)


@pytest.mark.parametrize(
    "reply",
    [
        "triggerLog nearmiss\nError: triggerLog "
        "[trace|track|shot|fire|result|outward|perf|timing|frames|cal|clear]\n",
        "'triggerLog' is not recognized as a CLI command\n",
    ],
    ids=["older-image", "no-triggerlog"],
)
def test_an_image_without_the_command_is_unsupported(monkeypatch, reply):
    radar = IWR6843Radar.__new__(IWR6843Radar)
    monkeypatch.setattr(radar, "cmd", lambda *_a, **_k: reply)
    with pytest.raises(UnsupportedCommand, match="triggerLog nearmiss"):
        radar.near_misses()


# --- the runtime -----------------------------------------------------------------------------


class _Monitor:
    """Capture monitor double that runs submitted jobs on a thread."""

    def __init__(self, radar, *, running=True, watch_self_trigger=True):
        self.radar = radar
        self.running = running
        self.watch_self_trigger = watch_self_trigger
        self.submitted: list[str] = []
        self.seen: list[int] = []
        self.thread: threading.Thread | None = None

    def mark_near_misses_seen(self, recorded):
        self.seen.append(recorded)

    def submit(self, name, job):
        if not self.running:
            return False
        self.submitted.append(name)
        self.thread = threading.Thread(target=job, args=(self.radar,))
        self.thread.start()
        return True


def _runtime(monitor) -> IWR6843Runtime:
    return IWR6843Runtime(
        capture_monitor=monitor,
        calibration=SimpleNamespace(tee_range_m=1.5),
        net_range_m=4.6,
        flight_mode="net",
    )


def test_the_runtime_reads_the_log_on_the_capture_worker():
    report = parse_near_miss_reply(REPLY)
    monitor = _Monitor(SimpleNamespace(near_misses=lambda: report))
    seen = []

    assert _runtime(monitor).read_near_misses(seen.append) is True
    monitor.thread.join(1.0)

    assert monitor.submitted == ["near-miss"]
    assert seen == [report]


def test_the_runtime_does_not_ask_a_radar_that_is_not_self_triggering():
    """With the sound gate starting captures there is no armed trigger to ask."""
    monitor = _Monitor(SimpleNamespace(), watch_self_trigger=False)
    assert _runtime(monitor).read_near_misses(print) is False
    assert monitor.submitted == []


def test_the_runtime_reports_a_stopped_worker():
    monitor = _Monitor(SimpleNamespace(), running=False)
    assert _runtime(monitor).read_near_misses(print) is False


@pytest.mark.parametrize(
    "error", [UnsupportedCommand("no triggerLog nearmiss"), TimeoutError("no reply")]
)
def test_a_read_that_fails_reports_nothing(error):
    def near_misses():
        raise error

    monitor = _Monitor(SimpleNamespace(near_misses=near_misses))
    seen = []

    assert _runtime(monitor).read_near_misses(seen.append) is True
    monitor.thread.join(1.0)

    assert seen == []


# --- the session log -------------------------------------------------------------------------


def test_the_session_log_keeps_the_records(tmp_path):
    session = SessionLogger(log_dir=tmp_path, enabled=True)
    session.start_session(mode="rolling-buffer", trigger_type="sound")
    report = parse_near_miss_reply(REPLY)

    session.log_iwr6843_near_miss(
        shot_number=7, recorded=report.count, records=[r.as_dict() for r in report.records]
    )

    entry = json.loads(session.session_path.read_text().strip().splitlines()[-1])
    assert entry["type"] == "iwr6843_near_miss"
    assert (entry["shot_number"], entry["recorded"]) == (7, 3)
    assert [r["rule"] for r in entry["records"]] == ["leave", "range"]
    assert entry["records"][0]["ball_snr"] == 7.7 and entry["records"][0]["open"] is True


def test_a_disabled_session_log_writes_nothing(tmp_path):
    session = SessionLogger(log_dir=tmp_path, enabled=False)
    session.log_iwr6843_near_miss(shot_number=1, recorded=0, records=[])
    assert list(tmp_path.iterdir()) == []


# --- the server ------------------------------------------------------------------------------


def _shot(**kwargs) -> Shot:
    return Shot(ball_speed_mph=100.0, timestamp=datetime.now(), club=ClubType.IRON_9, **kwargs)


def _server(monkeypatch, runtime, session_log=None):
    monkeypatch.setattr(server_module, "iwr6843_runtime", runtime)
    monkeypatch.setattr(server_module, "get_session_logger", lambda: session_log)
    monkeypatch.setattr(server_module.socketio, "emit", lambda *_a, **_k: None)


def test_a_shot_without_a_capture_asks_for_the_near_misses(monkeypatch):
    logged = []
    runtime = FakeIWRRuntime(
        process_shot=lambda **kwargs: SimpleNamespace(capture=None, measurement=None)
    )
    session_log = SimpleNamespace(
        stats={"shots_detected": 4},
        log_iwr6843_near_miss=lambda **kwargs: logged.append(kwargs),
        log_iwr6843_capture=lambda **kwargs: None,
    )
    _server(monkeypatch, runtime, session_log)

    server_module._process_iwr6843_angle(_shot(shot_number=12))

    (on_read,) = runtime.near_miss_requests
    assert logged == [], "the shot does not wait for the read"
    report = parse_near_miss_reply(REPLY)
    on_read(report)
    assert logged == [
        {
            "shot_number": 12,
            "recorded": 3,
            "records": [record.as_dict() for record in report.records],
        }
    ]


def test_an_empty_log_is_written_too(monkeypatch):
    """No candidate at all is the finding: the radar saw nothing to fire on."""
    logged = []
    runtime = FakeIWRRuntime(
        process_shot=lambda **kwargs: SimpleNamespace(capture=None, measurement=None)
    )
    session_log = SimpleNamespace(
        stats={"shots_detected": 0},
        log_iwr6843_near_miss=lambda **kwargs: logged.append(kwargs),
        log_iwr6843_capture=lambda **kwargs: None,
    )
    _server(monkeypatch, runtime, session_log)

    server_module._process_iwr6843_angle(_shot())
    runtime.near_miss_requests[0](NearMissReport(count=0, records=()))

    assert logged == [{"shot_number": 1, "recorded": 0, "records": []}]


def test_a_read_without_a_session_log_is_only_logged(monkeypatch, caplog):
    runtime = FakeIWRRuntime(
        process_shot=lambda **kwargs: SimpleNamespace(capture=None, measurement=None)
    )
    _server(monkeypatch, runtime)

    server_module._process_iwr6843_angle(_shot(shot_number=3))
    with caplog.at_level("INFO"):
        runtime.near_miss_requests[0](parse_near_miss_reply(REPLY))

    assert "Shot 3 near miss: 46 ms ago (still going on); range few_points" in caplog.text


# --- after every capture and at stop (#492) --------------------------------------------------


def test_new_since_keeps_the_recorded_swings_an_earlier_read_did_not_have():
    report = parse_near_miss_reply(REPLY)  # 3 recorded since boot; one going on, one recorded held
    going_on, recorded = report.records

    assert new_since(report, None) == (recorded,), "no earlier read: every recorded swing"
    assert new_since(report, 2) == (recorded,)
    assert new_since(report, 3) == ()
    assert new_since(report, 0) == (recorded,), "more new than held: what is held"
    assert new_since(report, 7) == (recorded,), "the board started over"
    assert going_on not in new_since(report, None), "not missed yet"


def test_the_runtimes_read_tells_the_monitor_what_it_reported():
    report = parse_near_miss_reply(REPLY)
    monitor = _Monitor(SimpleNamespace(near_misses=lambda: report))

    _runtime(monitor).read_near_misses(lambda _report: None)
    monitor.thread.join(1.0)

    assert monitor.seen == [3]


def test_the_session_log_says_what_asked_the_board(tmp_path):
    session = SessionLogger(log_dir=tmp_path, enabled=True)
    session.start_session(mode="rolling-buffer", trigger_type="sound")
    report = parse_near_miss_reply(REPLY)
    records = [r.as_dict() for r in report.records]

    session.log_iwr6843_near_miss(shot_number=7, recorded=3, records=records)
    session.log_iwr6843_near_miss(
        shot_number=None, recorded=3, records=records[1:], source="capture", capture_sequence=12
    )

    shot, capture = (
        json.loads(line) for line in session.session_path.read_text().strip().splitlines()[-2:]
    )
    assert (shot["source"], shot["shot_number"], shot["capture_sequence"]) == ("shot", 7, None)
    assert (capture["source"], capture["shot_number"]) == ("capture", None)
    assert capture["capture_sequence"] == 12 and len(capture["records"]) == 1


@pytest.mark.parametrize("sequence, source", [(12, "capture"), (None, "stop")])
def test_swings_without_a_fire_go_to_the_session_log(monkeypatch, caplog, sequence, source):
    logged = []
    session_log = SimpleNamespace(log_iwr6843_near_miss=lambda **kwargs: logged.append(kwargs))
    _server(monkeypatch, None, session_log)
    report = parse_near_miss_reply(REPLY)
    records = report.records[1:]

    with caplog.at_level("INFO"):
        server_module.on_iwr6843_near_misses(records, report.count, sequence)

    assert logged == [
        {
            "shot_number": None,
            "recorded": 3,
            "records": [record.as_dict() for record in records],
            "source": source,
            "capture_sequence": sequence,
        }
    ]
    where = "at stop" if sequence is None else "before capture #12"
    assert f"Swing without a fire {where}: 8120 ms ago; range pending" in caplog.text


def test_the_monitor_is_given_the_near_miss_observer():
    source = inspect.getsource(server_module.init_iwr6843)
    assert "near_miss_observers=[on_iwr6843_near_misses]" in source
