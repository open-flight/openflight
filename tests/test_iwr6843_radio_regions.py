"""Which radio settings the IWR6843 runs with, by country (radio_regions.py).

The country is ``--iwr6843-country`` or the Raspberry Pi's Wi-Fi country.
OpenFlight stores none of its own. Nothing here measures a board.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from openflight.iwr6843 import firmware_host as fw, radio_regions as rr
from openflight.iwr6843.rf_limits import check_config

REPO = Path(__file__).resolve().parents[1]
HEADER = (REPO / "firmware" / "iwr6843" / "l3_rf_limits.h").read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def rules():
    return rr.load_rules()


def header_value(name: str) -> int:
    match = re.search(rf"#define {name}\s+(\d+)U", HEADER)
    assert match, name
    return int(match.group(1))


# --- the rules file ----------------------------------------------------------


def test_the_shipped_rules_file_loads(rules):
    assert rules.version == "2027-01-02"
    assert len(rules.countries) == 61
    counts = {status: 0 for status in rr.STATUSES}
    for country in rules.countries.values():
        counts[country.status] += 1
    assert counts == {"ok": 40, "unverified": 9, "pending": 4, "blocked": 8}


def test_every_country_names_a_source_and_the_date_it_was_read(rules):
    for country in rules.countries.values():
        assert country.source and re.fullmatch(r"\d{4}-\d{2}-\d{2}", country.checked), country.code


def test_sweden_is_an_ordinary_eu_row(rules):
    sweden, germany = rules.countries["SE"], rules.countries["DE"]

    assert (sweden.status, sweden.group, sweden.source) == ("ok", germany.group, germany.source)


def test_the_profiles_match_the_firmware_header(rules):
    """The board checks against the header; the host reads the same limits here."""
    wide, paused = rules.profiles["wide"], rules.profiles["paused"]

    assert [int(ghz * 1000) for ghz in wide["band_ghz"]] == [
        header_value("L3_RF_WIDE_LOW_MHZ"),
        header_value("L3_RF_WIDE_HIGH_MHZ"),
    ]
    assert [int(round(ghz * 1000)) for ghz in paused["band_ghz"]] == [
        header_value("L3_RF_PAUSED_LOW_MHZ"),
        header_value("L3_RF_PAUSED_HIGH_MHZ"),
    ]
    assert (
        wide["min_backoff_db"] == paused["min_backoff_db"] == header_value("L3_RF_MIN_BACKOFF_DB")
    )
    assert paused["off_ms_per_33"] * 1000 == header_value("L3_RF_PAUSED_MIN_OFF_US")
    assert paused["min_off_ms"] * 1000 == header_value("L3_RF_OFF_MIN_GAP_US")
    assert header_value("L3_RF_OFF_WINDOW_US") == 33_000


def test_a_profile_stays_inside_the_rule_of_every_group_that_uses_it(rules):
    for name, group in rules.groups.items():
        profile = rules.profiles[group["profile"]]
        assert group["band_ghz"][0] <= profile["band_ghz"][0], name
        assert profile["band_ghz"][1] <= group["band_ghz"][1], name
        if "off_ms_per_33" in group:
            assert profile["off_ms_per_33"] >= group["off_ms_per_33"], name
            assert profile["min_off_ms"] >= group["min_off_ms"], name


def test_the_host_choices_match_the_profiles(rules):
    assert min(rr.TX_BACKOFF_DB_CHOICES) >= rules.profiles["wide"]["min_backoff_db"]
    assert rr.DEFAULT_TX_BACKOFF_DB in rr.TX_BACKOFF_DB_CHOICES
    assert set(rr.USABLE_PROFILES) <= set(fw.RF_PROFILE_NAMES)


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        (lambda text: text.replace('rules_version = "2027-01-02"', ""), "rules_version"),
        (lambda text: text.replace('status = "ok"', 'status = "fine"', 1), "status"),
        (
            lambda text: text.replace(
                'group = "srd_20dbm_10dbm"\nstatus = "ok"', 'status = "ok"', 1
            ),
            "group",
        ),
        (lambda text: text.replace("[countries.AT]", "[countries.at]"), "two-letter"),
        (lambda text: text.replace('profile = "paused"', 'profile = "narrow"'), "profile"),
    ],
)
def test_a_row_that_cannot_be_used_is_refused(tmp_path, edit, message):
    path = tmp_path / "rules.toml"
    path.write_text(edit(rr.RULES_PATH.read_text(encoding="utf-8")), encoding="utf-8")

    with pytest.raises(rr.RadioRulesError, match=message):
        rr.load_rules(path)


def test_a_country_needs_a_source(tmp_path):
    text = rr.RULES_PATH.read_text(encoding="utf-8")
    text = re.sub(r'(\[countries\.AT\][^\[]*?)source = "[^"]*"\n', r"\1", text)
    path = tmp_path / "rules.toml"
    path.write_text(text, encoding="utf-8")

    with pytest.raises(rr.RadioRulesError, match="source"):
        rr.load_rules(path)


# --- the decision ------------------------------------------------------------


def test_an_ok_country_runs_without_a_notice(rules):
    decision = rr.decide(rules, "SE", rr.SOURCE_WIFI)

    assert decision.transmit and decision.profile == "wide" and decision.notice is None
    assert decision.reason == "configured for the limits of Sweden; not measured"
    assert (decision.country, decision.name, decision.source) == ("SE", "Sweden", "wifi")


def test_an_unverified_country_runs_with_a_notice(rules):
    decision = rr.decide(rules, "HR", rr.SOURCE_FLAG)

    assert decision.transmit and decision.profile == "wide"
    assert decision.notice == rr.NOTICE_UNVERIFIED
    assert "national text has not been read" in decision.reason


def test_a_pending_country_runs_the_wide_settings_with_a_notice(rules):
    """The decision of 2027-01-02, until the paused settings can be used."""
    decision = rr.decide(rules, "US", rr.SOURCE_WIFI)

    assert decision.transmit and decision.profile == rr.PENDING_FALLBACK_PROFILE == "wide"
    assert decision.notice == rr.NOTICE_PENDING and decision.status == "pending"
    assert "do not fit its rule" in decision.reason


def test_a_pending_country_stays_off_when_that_decision_is_reversed(rules, monkeypatch):
    monkeypatch.setattr(rr, "PENDING_TRANSMITS", False)

    decision = rr.decide(rules, "CA", rr.SOURCE_WIFI)

    assert not decision.transmit and decision.profile is None
    assert decision.notice == rr.NOTICE_PENDING


@pytest.mark.parametrize(
    ("country", "notice"),
    [
        ("JP", rr.NOTICE_BLOCKED),
        ("ZZ", rr.NOTICE_UNKNOWN),
        (None, rr.NOTICE_NO_COUNTRY),
        ("", rr.NOTICE_NO_COUNTRY),
        ("00", rr.NOTICE_NO_COUNTRY),
        ("Sweden", rr.NOTICE_NO_COUNTRY),
    ],
)
def test_the_radar_stays_off_without_a_country_that_fits(rules, country, notice):
    decision = rr.decide(rules, country, rr.SOURCE_WIFI)

    assert not decision.transmit and decision.profile is None
    assert decision.notice == notice and decision.status == "blocked"
    with pytest.raises(ValueError, match="stays off"):
        rr.radio_setup(decision)


def test_no_country_says_how_to_set_one(rules):
    reason = rr.decide(rules, None, rr.SOURCE_WIFI).reason

    assert "raspi-config nonint do_wifi_country" in reason and "--iwr6843-country" in reason


def test_no_decision_claims_more_than_configured(rules):
    for code in [*rules.countries, "ZZ", None]:
        reason = rr.decide(rules, code, rr.SOURCE_WIFI).reason.lower()
        assert "compliant" not in reason and "certified" not in reason, code


def test_lower_case_is_the_same_country(rules):
    assert rr.decide(rules, "se", rr.SOURCE_FLAG).country == "SE"


def test_the_decision_for_the_log(rules):
    entry = rr.decide(rules, "SE", rr.SOURCE_WIFI).as_dict()

    assert entry["country"] == "SE" and entry["profile"] == "wide"
    assert entry["rules_version"] == "2027-01-02" and entry["group"] == "srd_20dbm_10dbm"
    assert entry["docs_url"].endswith("/iwr6843/radio-rules/")


# --- where the country comes from --------------------------------------------


def runner(replies):
    calls = []

    def run(command):
        calls.append(command)
        return replies.get(command[0])

    run.calls = calls
    return run


def test_the_wifi_country_comes_from_raspi_config():
    run = runner({"raspi-config": "SE\n"})

    assert REAL_WIFI_COUNTRY(run) == "SE"
    assert run.calls[0] == ["raspi-config", "nonint", "get_wifi_country"]


def test_the_wifi_country_falls_back_to_the_kernels_domain():
    run = runner({"iw": "global\ncountry SE: DFS-ETSI\n\t(2400 - 2483 @ 40), (N/A, 20), (N/A)\n"})

    assert REAL_WIFI_COUNTRY(run) == "SE"


@pytest.mark.parametrize(
    "replies",
    [
        {},
        {"raspi-config": "\n"},
        {"iw": "global\ncountry 00: DFS-UNSET\n"},
        {"raspi-config": "not set", "iw": "phy#0\n"},
    ],
)
def test_no_wifi_country_is_none(replies):
    assert REAL_WIFI_COUNTRY(runner(replies)) is None


def test_the_flag_wins_over_the_wifi_country(rules):
    decision = rr.host_decision("DE", rules=rules, wifi=lambda: "SE")

    assert (decision.country, decision.source) == ("DE", rr.SOURCE_FLAG)


def test_without_the_flag_the_wifi_country_is_used(rules):
    decision = rr.host_decision(None, rules=rules, wifi=lambda: "SE")

    assert (decision.country, decision.source) == ("SE", rr.SOURCE_WIFI)


def test_no_flag_and_no_wifi_country_keeps_the_radar_off(rules):
    decision = rr.host_decision(None, rules=rules, wifi=lambda: None)

    assert not decision.transmit and decision.notice == rr.NOTICE_NO_COUNTRY


def test_there_is_no_default_country_and_no_stored_one():
    source = Path(rr.__file__).read_text(encoding="utf-8")

    assert "environ" not in source and "getenv" not in source
    assert "write_text" not in source and "json" not in source


@pytest.mark.parametrize("text", ["SE", "se", " se "])
def test_the_country_flag_takes_a_two_letter_code(text):
    assert rr.country_argument(text) == "SE"


@pytest.mark.parametrize("text", ["SWE", "S", "12", ""])
def test_the_country_flag_refuses_anything_else(text):
    with pytest.raises(ValueError):
        rr.country_argument(text)


# --- what the driver applies -------------------------------------------------


def test_the_setup_carries_the_profile_and_the_back_off(rules):
    setup = rr.radio_setup(rr.decide(rules, "SE", rr.SOURCE_WIFI))

    assert setup == rr.RadioSetup(profile="wide", backoff_db=3)
    assert rr.radio_setup(rr.decide(rules, "SE", rr.SOURCE_WIFI), 6).backoff_db == 6


@pytest.mark.parametrize("backoff_db", [0, 1, 4, 9])
def test_the_setup_takes_only_the_offered_back_offs(backoff_db):
    with pytest.raises(ValueError, match="back-off"):
        rr.RadioSetup(profile="wide", backoff_db=backoff_db)


def test_the_paused_profile_cannot_be_set_up_yet():
    with pytest.raises(ValueError, match="cannot be used yet"):
        rr.RadioSetup(profile="paused")


def test_the_default_cfg_passes_the_boards_check_with_the_hosts_setup(rules):
    if fw.host_compiler() is None:
        pytest.skip("no C compiler for the firmware modules")
    lib = fw.build_firmware_library()
    setup = rr.radio_setup(rr.decide(rules, "SE", rr.SOURCE_WIFI))
    config = REPO / "config" / "iwr6843_l3dump_wide_24f2ms_53bin_iq16_window_hann.cfg"

    assert check_config(lib, config, setup.profile, backoff_db=setup.backoff_db).fits


# The autouse fixture in conftest.py replaces radio_regions.wifi_country for
# every test; this is the real one, captured at import.
REAL_WIFI_COUNTRY = rr.wifi_country
