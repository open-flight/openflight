"""The radio country from start to board: the driver, the monitor and the server.

The country is ``--iwr6843-country`` or the Raspberry Pi's Wi-Fi country. The
kiosk sends its profile and a TX back-off with every cfg; without a country
that fits, the IWR6843 is not started and the OPS243 keeps working.
"""

from __future__ import annotations

import argparse
import json
import sys
from types import SimpleNamespace

import pytest

from openflight import server
from openflight.capture_manifest import _IWR6843_KEYS
from openflight.iwr6843 import radio_regions as rr
from openflight.iwr6843.driver import IWR6843Radar
from openflight.iwr6843.late_window import long_range_cfg
from openflight.iwr6843.monitor import IWR6843CaptureMonitor

CFG = [
    "profileCfg 0 60.0 7 3 38 0 0 100 1 128 4000 0 0 30",
    "chirpCfg 0 0 0 0 0 0 0 1",
    "frameCfg 0 2 12 0 2 1 0",
    "sensorStart",
]
STATS_RF = (
    "profile=wide start_mhz=60000 end_mhz=63799 backoff_db=3,3,3 tx_masks=1,2,4 "
    "frame_us=2000 burst_us=1620 off_us_per_33ms=0\n"
)


def board(monkeypatch, *, firmware_checks=True):
    """A driver on a fake CLI; returns it and the lines it was sent."""
    commands = []
    radar = IWR6843Radar.__new__(IWR6843Radar)

    def cmd(line, *_args, **_kwargs):
        commands.append(line)
        if line.startswith("captureCfg rf") and not firmware_checks:
            return "Error: captureCfg needs 6 or 7 values\n"
        if line == "stats rf":
            return STATS_RF if firmware_checks else "Error: stats [version]\n"
        return "active=1\nDone\n"

    monkeypatch.setattr(radar, "drain_stale_output", lambda: 0)
    monkeypatch.setattr(radar, "cmd", cmd)
    return radar, commands


# --- the driver --------------------------------------------------------------


def test_without_a_setup_the_cfg_is_sent_as_it_is(monkeypatch):
    radar, commands = board(monkeypatch)

    radar.send_config("radar.cfg", lines=CFG)

    assert CFG[0] in commands
    assert not any(line.startswith("captureCfg rf") for line in commands)
    assert radar.radio_checked is None


@pytest.mark.parametrize(("backoff_db", "code"), [(3, 197379), (6, 394758)])
def test_the_profile_is_named_before_the_cfg_and_the_back_off_is_set(monkeypatch, backoff_db, code):
    radar, commands = board(monkeypatch)
    radar.radio = rr.RadioSetup(profile="wide", backoff_db=backoff_db)

    radar.send_config("radar.cfg", lines=CFG)

    assert commands == [
        "debugCfg 0",
        "sensorStop",
        "flushCfg",
        "captureCfg rf wide",
        f"profileCfg 0 60.0 7 3 38 {code} 0 100 1 128 4000 0 0 30",
        "chirpCfg 0 0 0 0 0 0 0 1",
        "frameCfg 0 2 12 0 2 1 0",
        "sensorStart",
        "stats",
    ]
    assert radar.radio_checked is True
    assert radar.radio_stats()["backoff_db"] == "3,3,3"


def test_the_cfg_file_on_disk_is_not_edited(monkeypatch, tmp_path):
    config = tmp_path / "radar.cfg"
    config.write_text("\n".join(CFG) + "\n", encoding="utf-8")
    radar, commands = board(monkeypatch)
    radar.radio = rr.RadioSetup(profile="wide")

    radar.send_config(str(config))

    assert "profileCfg 0 60.0 7 3 38 197379 0 100 1 128 4000 0 0 30" in commands
    assert config.read_text(encoding="utf-8") == "\n".join(CFG) + "\n"


def test_older_firmware_still_gets_the_back_off_and_a_warning(monkeypatch, caplog):
    radar, commands = board(monkeypatch, firmware_checks=False)
    radar.radio = rr.RadioSetup(profile="wide")

    with caplog.at_level("WARNING"):
        radar.send_config("radar.cfg", lines=CFG)

    assert "profileCfg 0 60.0 7 3 38 197379 0 100 1 128 4000 0 0 30" in commands
    assert radar.radio_checked is False
    assert "cannot check the radio profile" in caplog.text
    assert radar.radio_stats() == {}


def test_the_late_window_cfg_goes_out_with_the_back_off_too(monkeypatch):
    """late_window builds its own profileCfg; the driver rewrites every cfg it sends."""
    plan = SimpleNamespace(looks=[SimpleNamespace(slant_range_m=8.0)], period_s=0.004)
    monkeypatch.setattr("openflight.iwr6843.late_window.late_period_s", lambda _plan: 0.004)
    lines = long_range_cfg(plan).splitlines()
    assert next(line for line in lines if line.startswith("profileCfg")).split()[6] == "0"
    radar, commands = board(monkeypatch)
    radar.radio = rr.RadioSetup(profile="wide", backoff_db=6)

    radar.send_config("late.cfg", lines=lines)

    sent = next(line for line in commands if line.startswith("profileCfg"))
    assert sent.split()[6] == "394758"
    assert commands.index("captureCfg rf wide") < commands.index(sent)


# --- the monitor -------------------------------------------------------------


class _Radar:
    """What the monitor's _configure_radar needs up to the radio read-back."""

    port = "fake"

    def __init__(self, checked=True):
        self.radio = None
        self.radio_checked = None
        self._checked = checked
        self.sent = []

    def send_config(self, path, lines=None):
        self.sent.append((path, lines))
        self.radio_checked = self._checked if self.radio is not None else None

    def radio_stats(self):
        return rr.parse_rf_stats(STATS_RF)


def monitor_with(radar, radio):
    monitor = IWR6843CaptureMonitor.__new__(IWR6843CaptureMonitor)
    monitor.radar = radar
    monitor.radio = radio
    monitor.radio_checked = None
    monitor.radio_stats = {}
    return monitor


def test_the_monitor_hands_its_setup_to_the_driver_and_logs_what_the_board_says(caplog):
    radar = _Radar()
    monitor = monitor_with(radar, rr.RadioSetup(profile="wide"))
    radar.radio = monitor.radio
    radar.send_config("radar.cfg")

    with caplog.at_level("INFO"):
        monitor._log_radio()

    assert monitor.radio_checked is True
    assert monitor.radio_stats["profile"] == "wide"
    assert "from the cfg, not measured" in caplog.text


def test_the_monitor_warns_when_the_board_cannot_check(caplog):
    radar = _Radar(checked=False)
    monitor = monitor_with(radar, rr.RadioSetup(profile="wide"))
    radar.radio = monitor.radio
    radar.send_config("radar.cfg")

    with caplog.at_level("WARNING"):
        monitor._log_radio()

    assert monitor.radio_checked is False and monitor.radio_stats == {}
    assert "not checked by the board" in caplog.text


def test_a_monitor_without_a_setup_asks_the_board_nothing():
    radar = _Radar()
    radar.radio_stats = None  # would raise if called
    monitor = monitor_with(radar, None)

    monitor._log_radio()

    assert monitor.radio_checked is None and monitor.radio_stats == {}


# --- the server --------------------------------------------------------------


def parse(*argv):
    parser = argparse.ArgumentParser()
    server._add_iwr6843_radio_arguments(parser)
    return parser.parse_args(list(argv))


def test_the_flags_default_to_the_wifi_country_and_3_db():
    args = parse()

    assert args.iwr6843_country is None and args.iwr6843_tx_backoff_db == 3


def test_the_flags_take_a_country_and_6_db():
    args = parse("--iwr6843-country", "se", "--iwr6843-tx-backoff-db", "6")

    assert (args.iwr6843_country, args.iwr6843_tx_backoff_db) == ("SE", 6)


@pytest.mark.parametrize(
    "flags",
    [
        ["--iwr6843-country", "Sweden"],
        ["--iwr6843-tx-backoff-db", "0"],
        ["--iwr6843-tx-backoff-db", "4"],
    ],
)
def test_a_value_that_is_not_offered_is_a_usage_error(flags, capsys):
    with pytest.raises(SystemExit) as exit_info:
        parse(*flags)

    assert exit_info.value.code == 2
    assert flags[0] in capsys.readouterr().err


def test_no_flag_skips_the_country():
    """The hand-off's rule: nothing turns the lookup or the board's check off."""
    parser = argparse.ArgumentParser()
    server._add_iwr6843_radio_arguments(parser)
    flags = [option for action in parser._actions for option in action.option_strings]

    assert sorted(flag for flag in flags if flag.startswith("--iwr6843")) == [
        "--iwr6843-country",
        "--iwr6843-tx-backoff-db",
    ]


def session_args(**overrides):
    fields = dict(
        iwr6843=True,
        iwr6843_country=None,
        iwr6843_self_trigger=True,
        inclinometer=True,
        trigger="sound",
    )
    fields.update(overrides)
    return SimpleNamespace(**fields)


def test_the_decision_uses_the_wifi_country_without_the_flag(monkeypatch):
    monkeypatch.setattr(rr, "wifi_country", lambda run=None: "SE")

    decision = server._iwr6843_radio_decision(session_args())

    assert (decision.country, decision.source, decision.transmit) == ("SE", "wifi", True)


def test_the_flag_wins(monkeypatch):
    monkeypatch.setattr(rr, "wifi_country", lambda run=None: "SE")

    decision = server._iwr6843_radio_decision(session_args(iwr6843_country="NO"))

    assert (decision.country, decision.source) == ("NO", "flag")


def test_without_a_country_the_session_runs_as_an_ops_only_build(monkeypatch, caplog):
    monkeypatch.setattr(rr, "wifi_country", lambda run=None: None)
    monkeypatch.setattr(server, "iwr6843_runtime_config", {"enabled": False})
    args = session_args()
    decision = server._iwr6843_radio_decision(args)

    with caplog.at_level("WARNING"):
        server._run_without_iwr6843(args, decision)

    assert args.iwr6843 is False and args.iwr6843_self_trigger is False
    assert args.inclinometer is False
    assert args.trigger == server.RADIO_OFF_OPS_TRIGGER == "speed"
    config = server.iwr6843_runtime_config
    assert config["enabled"] is False and config["radio"]["notice"] == "no_country"
    assert "IWR6843 not started" in config["error"]
    assert "no IWR6843 to fire it" in caplog.text


@pytest.mark.parametrize(("self_trigger", "trigger"), [(False, "sound"), (True, "hardware")])
def test_a_session_with_its_own_ops_trigger_keeps_it(monkeypatch, self_trigger, trigger):
    monkeypatch.setattr(server, "iwr6843_runtime_config", {"enabled": False})
    args = session_args(iwr6843_self_trigger=self_trigger, trigger=trigger, iwr6843_country="JP")

    server._run_without_iwr6843(args, server._iwr6843_radio_decision(args))

    assert args.trigger == trigger and args.iwr6843 is False
    assert args.iwr6843_self_trigger is False
    assert server.iwr6843_runtime_config["radio"]["notice"] == "blocked"


def test_the_radio_entry_for_the_session_log():
    decision = rr.decide(rr.load_rules(), "SE", rr.SOURCE_WIFI)
    monitor = SimpleNamespace(radio_checked=True, radio_stats=rr.parse_rf_stats(STATS_RF))

    entry = server._iwr6843_radio_entry(decision, 3, monitor)

    assert entry["country"] == "SE" and entry["group"] == "srd_20dbm_10dbm"
    assert entry["status"] == "ok" and entry["profile"] == "wide"
    assert entry["rules_version"] == "2027-01-02" and entry["tx_backoff_db"] == 3
    assert entry["board_checked"] is True and entry["board"]["end_mhz"] == "63799"
    json.dumps(entry)


def test_the_capture_manifest_carries_the_radio_entry():
    assert "radio" in _IWR6843_KEYS


def test_the_setup_is_none_until_a_country_was_resolved():
    assert server._iwr6843_radio_setup(None, 3) is None
    decision = rr.decide(rr.load_rules(), "SE", rr.SOURCE_FLAG)
    assert server._iwr6843_radio_setup(decision, 6) == rr.RadioSetup("wide", 6)


@pytest.mark.parametrize(
    ("wifi", "flag", "ti_state", "init_called"),
    [(None, None, "skipped", False), ("JP", None, "skipped", False), ("JP", "SE", "ready", True)],
)
def test_main_skips_the_iwr6843_and_keeps_the_ops243(
    tmp_path, monkeypatch, wifi, flag, ti_state, init_called
):
    status_path = tmp_path / "status.json"
    argv = [
        "openflight-server",
        "--no-logging",
        "--iwr6843",
        "--startup-status-file",
        str(status_path),
    ]
    if flag:
        argv += ["--iwr6843-country", flag]
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(rr, "wifi_country", lambda run=None: wifi)
    monkeypatch.setattr(server, "init_session_logger", lambda **_kwargs: None)
    monkeypatch.setattr(server, "iwr6843_runtime_config", {"enabled": False})
    calls = []

    def init_iwr6843(**kwargs):
        calls.append(kwargs)
        calibration = SimpleNamespace(tee_ball_height_m=0.04, radar_height_m=0.15)
        monkeypatch.setattr(
            server, "iwr6843_runtime", SimpleNamespace(calibration=calibration, tx_order="normal")
        )
        return True

    monkeypatch.setattr(server, "init_iwr6843", init_iwr6843)
    monkeypatch.setattr(server, "start_monitor", lambda **kwargs: calls.append(("monitor", kwargs)))
    monkeypatch.setattr(server.socketio, "run", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(server, "_cleanup_hardware_for_shutdown", lambda: None)

    server.main()

    payload = json.loads(status_path.read_text(encoding="utf-8"))
    states = {component["id"]: component["state"] for component in payload["components"]}
    assert states["ti"] == ti_state and states["ops"] == "ready"
    started = [call for call in calls if isinstance(call, dict)]
    assert bool(started) is init_called
    if init_called:
        assert started[0]["radio_decision"].country == "SE"
        assert started[0]["tx_backoff_db"] == 3
    else:
        assert server.iwr6843_runtime_config["radio"]["transmit"] is False
