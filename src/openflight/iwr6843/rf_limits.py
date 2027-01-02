"""The firmware's radio-profile check, run on the host.

``firmware/iwr6843/l3_rf_limits.c`` refuses a cfg that does not fit the radio
profile the host named with ``captureCfg rf`` (firmware 1.2.0). This module
turns cfg text into the SDK codes the board's CLI parser would produce, so the
same C check can be run on a cfg before it is sent.

Nothing here is a measurement: a cfg that passes is configured for the
profile's limits, no more.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from openflight.iwr6843 import firmware_host as fw

# The SDK CLI's conversions for a 60 GHz device (ti/utils/cli/src/cli_mmwave.c):
# frequency codes are in units of 2.7 GHz / 2^26, slope codes in units of
# 2.7e3 * 900 / 2^26 MHz/us, times in 10 ns and the frame period in 5 ns.
_FREQ_SCALE_GHZ = 2.7
_SLOPE_SCALE = 2.7e3 * 900.0
_CODE_ONE = 1 << 26

# Back-off codes carry one byte per transmitter, 1 dB a step.
BACKOFF_DB_CHOICES = (3, 6)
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


def sdk_cfg(lines: Iterable[str]) -> fw.RfCfg:
    """The cfg as the board's CLI parser hands it to the check.

    Casts truncate, as the SDK's do. The chirps are the frame's, in order.
    Raises ValueError without a ``profileCfg`` and a ``frameCfg``.
    """
    profile: list[str] | None = None
    frame: list[str] | None = None
    chirps: dict[int, list[str]] = {}
    for line in lines:
        fields = line.split()
        if not fields:
            continue
        if fields[0] == "profileCfg":
            profile = fields
        elif fields[0] == "frameCfg":
            frame = fields
        elif fields[0] == "chirpCfg" and len(fields) >= 9:
            for index in range(int(fields[1]), int(fields[2]) + 1):
                chirps[index] = fields
    if profile is None or frame is None or len(profile) < 12 or len(frame) < 6:
        raise ValueError("the cfg needs a profileCfg and a frameCfg")
    cfg = fw.RfCfg()
    cfg.startFreqConst = int(float(profile[2]) * _CODE_ONE / _FREQ_SCALE_GHZ)
    cfg.idleTimeConst = int(float(profile[3]) * 1000.0 / 10.0)
    cfg.adcStartTimeConst = int(float(profile[4]) * 1000.0 / 10.0)
    cfg.rampEndTime = int(float(profile[5]) * 1000.0 / 10.0)
    cfg.txOutPowerBackoffCode = int(profile[6])
    cfg.freqSlopeConst = int(float(profile[8]) * _CODE_ONE / _SLOPE_SCALE)
    cfg.numAdcSamples = int(profile[10])
    cfg.digOutSampleRate = int(profile[11])
    cfg.framePeriodicity = int(float(frame[5]) * 1_000_000.0 / 5.0)
    cfg.numLoops = int(frame[3])
    first, last = int(frame[1]), int(frame[2])
    cfg.chirpCount = last - first + 1
    for slot, index in enumerate(range(first, last + 1)):
        chirp = chirps.get(index)
        if chirp is None:
            continue  # no chirpCfg covers it: the mask stays 0 and the check refuses
        if slot < fw.RF_MAX_CHIRPS:
            cfg.chirpTxEnable[slot] = int(chirp[8])
        # Another profile, or a start, slope, idle or ADC-start variation.
        if int(chirp[3]) != int(profile[1]) or any(float(v) != 0.0 for v in chirp[4:8]):
            cfg.chirpVariation = 1
    return cfg


def parse_rf_stats(text: str) -> dict[str, str]:
    """The ``key=value`` fields of the board's ``stats rf`` line; empty without one."""
    for line in text.splitlines():
        if "profile=" in line:
            pairs = (field.split("=", 1) for field in line.split() if "=" in field)
            return dict(pairs)
    return {}


@dataclass(frozen=True)
class RfVerdict:
    """What the firmware's check says about one cfg under one profile."""

    profile: str
    error: int
    reason: str
    line: str  # the board's "stats rf" line for this cfg

    @property
    def fits(self) -> bool:
        """Whether the board would start this cfg under the profile."""
        return self.error == fw.RF_OK


def check_lines(lib, lines: Iterable[str], profile: str) -> RfVerdict:
    """Run the firmware's check on cfg lines. ``lib`` is the host-built firmware."""
    import ctypes  # pylint: disable=import-outside-toplevel

    if profile not in fw.RF_PROFILE_NAMES:
        raise ValueError(f"radio profile must be one of {fw.RF_PROFILE_NAMES}, got {profile!r}")
    index = fw.RF_PROFILE_NAMES.index(profile)
    cfg = sdk_cfg(lines)
    report = fw.RfReport()
    lib.l3_rf_describe(ctypes.byref(cfg), ctypes.byref(report))
    error = lib.l3_rf_check(index, ctypes.byref(report))
    text = ctypes.create_string_buffer(256)
    lib.l3_rf_format(index, ctypes.byref(report), text, len(text))
    return RfVerdict(
        profile=profile,
        error=error,
        reason=lib.l3_rf_error_text(error).decode("ascii"),
        line=text.value.decode("ascii"),
    )


def check_config(lib, config_path: str | Path, profile: str, backoff_db: int | None = None):
    """``check_lines`` for a cfg file, with the host's back-off applied when given."""
    lines = Path(config_path).read_text(encoding="utf-8").splitlines()
    if backoff_db is not None:
        lines = with_backoff(lines, backoff_db)
    return check_lines(lib, lines, profile)
