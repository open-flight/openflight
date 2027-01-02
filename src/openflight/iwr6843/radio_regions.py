"""Which radio settings the IWR6843 runs with, by country.

The IWR6843 is a 60 GHz transmitter and each country sets its own limits for
that band. ``config/radio_regions.toml`` records, per country, which rule text
was read and which settings profile is configured for it. At every start the
kiosk takes the country from ``--iwr6843-country`` or, without the flag, from
the Raspberry Pi's Wi-Fi country, and looks it up here.

OpenFlight stores no country of its own. To run in another country, change
the Pi's Wi-Fi country; Wi-Fi and the radar then follow the same setting.

There is no default country, and nothing here skips the lookup: without a
country, with a country that is not in the file, or with a blocked one, the
IWR6843 is not started and the OPS243 keeps working.

Nothing in this module measures anything. A radar that runs is configured for
the limits of its country's group, no more.
"""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger("openflight")

RULES_PATH = Path(__file__).resolve().parents[3] / "config" / "radio_regions.toml"
DOCS_URL = "https://open-flight.github.io/openflight/iwr6843/radio-rules/"

STATUS_OK = "ok"
STATUS_UNVERIFIED = "unverified"
STATUS_PENDING = "pending"
STATUS_BLOCKED = "blocked"
STATUSES = (STATUS_OK, STATUS_UNVERIFIED, STATUS_PENDING, STATUS_BLOCKED)

# Decisions of 2027-01-02, kept as named values so that changing one is one
# line and one test.
#
# TX back-off the kiosk sets unless --iwr6843-tx-backoff-db says 6.
DEFAULT_TX_BACKOFF_DB = 3
TX_BACKOFF_DB_CHOICES = (3, 6)
# An unverified country (listed under a shared rule, national text not read):
# the radar runs, with a notice.
UNVERIFIED_TRANSMITS = True
# A pending country (rule read, it needs the paused profile): until that
# profile can be used the radar runs on this one, with a notice.
PENDING_TRANSMITS = True
PENDING_FALLBACK_PROFILE = "wide"
# Profiles the firmware and the host can run today. "paused" is checked by the
# firmware, but the trackers still assume the wide sweep's range bins.
USABLE_PROFILES = ("wide",)

# Where the country came from.
SOURCE_FLAG = "flag"
SOURCE_WIFI = "wifi"
SOURCE_NONE = "none"

# Notice codes for the kiosk; None when there is nothing to say.
NOTICE_UNVERIFIED = "unverified"
NOTICE_PENDING = "pending"
NOTICE_BLOCKED = "blocked"
NOTICE_UNKNOWN = "unknown_country"
NOTICE_NO_COUNTRY = "no_country"

_COUNTRY_CODE = re.compile(r"^[A-Z]{2}$")
_IW_COUNTRY = re.compile(r"^country ([A-Z]{2}):", re.MULTILINE)

WIFI_COUNTRY_HINT = "sudo raspi-config nonint do_wifi_country <CODE>"


# The profileCfg TX power field: one byte per transmitter, 1 dB a step.
PROFILE_CFG_BACKOFF_FIELD = 6


def backoff_code(backoff_db: int) -> int:
    """The ``profileCfg`` TX power field for the same back-off on every transmitter."""
    if not 0 <= backoff_db <= 0xFF:
        raise ValueError(f"TX back-off must be 0..255 dB, got {backoff_db}")
    return backoff_db | (backoff_db << 8) | (backoff_db << 16)


def with_backoff(lines: Iterable[str], backoff_db: int) -> list[str]:
    """The cfg lines with every ``profileCfg`` set to ``backoff_db`` on all transmitters.

    The file on disk is not touched: the host sets the value on the way to
    the board. Raises ValueError for a ``profileCfg`` too short to hold it.
    """
    code = str(backoff_code(backoff_db))
    rewritten = []
    for line in lines:
        fields = line.split()
        if fields and fields[0] == "profileCfg":
            if len(fields) <= PROFILE_CFG_BACKOFF_FIELD:
                raise ValueError(f"profileCfg has no TX power field: {line!r}")
            fields[PROFILE_CFG_BACKOFF_FIELD] = code
            line = " ".join(fields)
        rewritten.append(line)
    return rewritten


def parse_rf_stats(text: str) -> dict[str, str]:
    """The ``key=value`` fields of the board's ``stats rf`` line; empty without one."""
    for line in text.splitlines():
        if "profile=" in line:
            pairs = (field.split("=", 1) for field in line.split() if "=" in field)
            return dict(pairs)
    return {}


class RadioRulesError(ValueError):
    """The rules file is missing something the lookup needs."""


@dataclass(frozen=True)
class Country:
    """One country's row in the rules file."""

    code: str
    name: str
    status: str
    group: str | None
    source: str
    checked: str
    url: str | None = None
    note: str | None = None


@dataclass(frozen=True)
class RadioRules:
    """The parsed rules file."""

    version: str
    profiles: dict[str, dict]
    groups: dict[str, dict]
    countries: dict[str, Country]


@dataclass(frozen=True)
class RadioDecision:
    """What the kiosk does with the IWR6843 for one country."""

    country: str | None
    name: str | None
    source: str
    status: str
    group: str | None
    profile: str | None  # the profile sent to the board; None when the radar stays off
    transmit: bool
    notice: str | None
    reason: str
    rules_version: str

    def as_dict(self) -> dict:
        """For the session log, the capture manifest and the kiosk."""
        return {
            "country": self.country,
            "name": self.name,
            "source": self.source,
            "status": self.status,
            "group": self.group,
            "profile": self.profile,
            "transmit": self.transmit,
            "notice": self.notice,
            "reason": self.reason,
            "rules_version": self.rules_version,
            "docs_url": DOCS_URL,
        }


def normalize_country(text: str | None) -> str | None:
    """An ISO 3166-1 alpha-2 code in capitals, or None when ``text`` is not one."""
    if text is None:
        return None
    code = text.strip().upper()
    return code if _COUNTRY_CODE.match(code) else None


def country_argument(text: str) -> str:
    """argparse type for ``--iwr6843-country``."""
    code = normalize_country(text)
    if code is None:
        raise ValueError(f"not a two-letter country code: {text!r}")
    return code


def load_rules(path: str | Path = RULES_PATH) -> RadioRules:
    """Read and check the rules file. Raises RadioRulesError on a row that cannot be used."""
    with Path(path).open("rb") as handle:
        raw = tomllib.load(handle)
    version = raw.get("rules_version")
    if not isinstance(version, str) or not version:
        raise RadioRulesError("radio rules: rules_version is missing")
    profiles = dict(raw.get("profiles", {}))
    groups = dict(raw.get("groups", {}))
    for name, group in groups.items():
        if group.get("profile") not in profiles:
            raise RadioRulesError(f"radio rules: group {name} names no known profile")
    countries: dict[str, Country] = {}
    for code, row in raw.get("countries", {}).items():
        if normalize_country(code) != code:
            raise RadioRulesError(f"radio rules: {code!r} is not a two-letter country code")
        status = row.get("status")
        if status not in STATUSES:
            raise RadioRulesError(f"radio rules: {code} has status {status!r}")
        group = row.get("group")
        if status != STATUS_BLOCKED and group not in groups:
            raise RadioRulesError(f"radio rules: {code} is {status} but names no known group")
        if not row.get("source") or not row.get("checked"):
            raise RadioRulesError(f"radio rules: {code} needs a source and the date it was read")
        countries[code] = Country(
            code=code,
            name=str(row.get("name", code)),
            status=status,
            group=group,
            source=str(row["source"]),
            checked=str(row["checked"]),
            url=row.get("url"),
            note=row.get("note"),
        )
    return RadioRules(version=version, profiles=profiles, groups=groups, countries=countries)


def _off(rules: RadioRules, country, source, notice, reason, name=None) -> RadioDecision:
    return RadioDecision(
        country=country,
        name=name,
        source=source,
        status=STATUS_BLOCKED,
        group=None,
        profile=None,
        transmit=False,
        notice=notice,
        reason=reason,
        rules_version=rules.version,
    )


def decide(rules: RadioRules, country: str | None, source: str) -> RadioDecision:
    """What to do with the IWR6843 in ``country`` (an alpha-2 code or None)."""
    code = normalize_country(country)
    if code is None:
        return _off(
            rules,
            None,
            SOURCE_NONE,
            NOTICE_NO_COUNTRY,
            "no country: set the Raspberry Pi's Wi-Fi country "
            f"({WIFI_COUNTRY_HINT}) or start with --iwr6843-country",
        )
    row = rules.countries.get(code)
    if row is None:
        return _off(
            rules,
            code,
            source,
            NOTICE_UNKNOWN,
            f"{code} is not in the radio rules file, so its rule has not been read",
        )
    if row.status == STATUS_BLOCKED:
        return _off(
            rules,
            code,
            source,
            NOTICE_BLOCKED,
            f"{row.name}: {row.note or 'no settings profile fits the rule'}",
            name=row.name,
        )
    profile = rules.groups[row.group]["profile"]
    notice = None
    transmit = True
    reason = f"configured for the limits of {row.name}; not measured"
    if row.status == STATUS_UNVERIFIED:
        notice = NOTICE_UNVERIFIED
        transmit = UNVERIFIED_TRANSMITS
        reason = (
            f"configured for the shared rule {row.name} is listed under; "
            "its national text has not been read; not measured"
        )
    if row.status == STATUS_PENDING or profile not in USABLE_PROFILES:
        notice = NOTICE_PENDING
        transmit = PENDING_TRANSMITS
        reason = (
            f"{row.name} needs the {profile} settings, which cannot be used yet; "
            f"running the {PENDING_FALLBACK_PROFILE} settings, which do not fit its rule"
        )
        profile = PENDING_FALLBACK_PROFILE
    if not transmit:
        return _off(rules, code, source, notice, reason, name=row.name)
    return RadioDecision(
        country=code,
        name=row.name,
        source=source,
        status=row.status,
        group=row.group,
        profile=profile,
        transmit=True,
        notice=notice,
        reason=reason,
        rules_version=rules.version,
    )


def _run(command: list[str]) -> str | None:
    """A command's stdout, or None when it is missing, fails or hangs."""
    if shutil.which(command[0]) is None:
        return None
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=5.0, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def wifi_country(run=_run) -> str | None:
    """The Wi-Fi country the operating system is set to, or None when it has none.

    Asks ``raspi-config`` first, then the kernel's regulatory domain
    (``iw reg get``). "00", the world domain of a Pi with no country set, is
    not a country.
    """
    text = run(["raspi-config", "nonint", "get_wifi_country"])
    code = normalize_country(text)
    if code is not None:
        return code
    text = run(["iw", "reg", "get"])
    if text:
        match = _IW_COUNTRY.search(text)
        if match:
            return match.group(1)
    return None


def host_decision(
    flag_country: str | None = None, *, rules: RadioRules | None = None, wifi=None
) -> RadioDecision:
    """The decision for this machine: the flag's country, else the Wi-Fi country."""
    rules = rules or load_rules()
    if flag_country is not None:
        return decide(rules, flag_country, SOURCE_FLAG)
    return decide(rules, (wifi or wifi_country)(), SOURCE_WIFI)


@dataclass(frozen=True)
class RadioSetup:
    """What the driver applies to every cfg it sends: the profile and the TX back-off."""

    profile: str
    backoff_db: int = DEFAULT_TX_BACKOFF_DB

    def __post_init__(self) -> None:
        if self.profile not in USABLE_PROFILES:
            raise ValueError(f"radio profile {self.profile!r} cannot be used yet")
        if self.backoff_db not in TX_BACKOFF_DB_CHOICES:
            raise ValueError(f"TX back-off must be one of {TX_BACKOFF_DB_CHOICES} dB")


def radio_setup(decision: RadioDecision, backoff_db: int = DEFAULT_TX_BACKOFF_DB) -> RadioSetup:
    """The driver's setup for a decision that transmits. Raises ValueError for one that does not."""
    if not decision.transmit or decision.profile is None:
        raise ValueError(f"the IWR6843 stays off: {decision.reason}")
    return RadioSetup(profile=decision.profile, backoff_db=backoff_db)
