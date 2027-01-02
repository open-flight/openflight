"""What a cfg's chirps put on the air, and the range scale that follows.

Every profile up to firmware 1.1.0 sweeps 60.0-63.8 GHz at full power, which
gives the 6 m range span the host assumed everywhere. A profile for a country
with a narrower band sweeps less, so its range bins are wider, and the board
and the host must both be told.

The numbers here come from the cfg text. Nothing is measured: a profile that
fits a set of limits is configured for them, no more.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from openflight.iwr6843.tracking import RANGE_SPAN_M

SPEED_OF_LIGHT_M_S = 299_792_458.0
# span_m = 600 / slope_MHz_per_us at 4 Msps: c / 2 * rate / slope, with c
# rounded to 3e8 as the host and the firmware always have. It keeps the
# 100 MHz/us profiles at exactly 6.0 m (late_window uses the same relation).
_SPAN_M_PER_SLOPE_AT_4_MSPS = 600.0
_REFERENCE_ADC_RATE_KSPS = 4000.0
# 47 CFR 15.255(c)(2)(ii), RSS-210 J.3.2, Ato 14158 17.2.2.2 and IFT Tabla 1
# count transmitter off-times of at least 2 ms inside any 33 ms.
OFF_TIME_WINDOW_S = 33e-3
OFF_TIME_MIN_GAP_S = 2e-3
_WINDOW_STARTS = 4000


@dataclass(frozen=True)
class Sweep:
    """One cfg's ``profileCfg``, chirps and frame, as transmitted."""

    start_ghz: float
    slope_mhz_per_us: float
    idle_us: float
    adc_start_us: float
    ramp_end_us: float
    adc_samples: int
    adc_rate_ksps: float
    # Back-off from full power in dB for TX1, TX2 and TX3.
    tx_backoff_db: tuple[int, int, int]
    chirps_per_loop: int
    loops: int
    frame_period_s: float

    @property
    def end_ghz(self) -> float:
        """Where the ramp ends; the ADC samples only part of it."""
        return self.start_ghz + self.slope_mhz_per_us * self.ramp_end_us / 1000.0

    @property
    def range_span_m(self) -> float:
        """Unambiguous range of the range FFT: bin width times FFT size."""
        return (
            _SPAN_M_PER_SLOPE_AT_4_MSPS
            / self.slope_mhz_per_us
            * (self.adc_rate_ksps / _REFERENCE_ADC_RATE_KSPS)
        )

    @property
    def wavelength_m(self) -> float:
        """Wavelength at the centre of the sampled part of the ramp."""
        sampled_us = self.adc_samples / self.adc_rate_ksps * 1000.0
        centre_ghz = (
            self.start_ghz + self.slope_mhz_per_us * (self.adc_start_us + sampled_us / 2.0) / 1000.0
        )
        return SPEED_OF_LIGHT_M_S / (centre_ghz * 1e9)

    @property
    def burst_s(self) -> float:
        """From a frame's first chirp to the end of its last."""
        chirps = self.chirps_per_loop * self.loops
        return chirps * (self.idle_us + self.ramp_end_us) * 1e-6

    @property
    def gap_s(self) -> float:
        """The pause between one frame's burst and the next."""
        return self.frame_period_s - self.burst_s

    def off_time_s(self) -> float:
        """Countable off-time in the worst 33 ms (countable_off_time_s)."""
        return countable_off_time_s(self.burst_s, self.frame_period_s)

    def describe(self) -> str:
        """One line for the log."""
        return (
            f"sweep {self.start_ghz:.2f}-{self.end_ghz:.2f} GHz, TX back-off "
            f"{min(self.tx_backoff_db)} dB, a {self.burst_s * 1e3:.2f} ms burst every "
            f"{self.frame_period_s * 1e3:g} ms ({self.off_time_s() * 1e3:.2f} ms off per 33 ms "
            f"in pauses of 2 ms or more), range bin "
            f"{self.range_span_m / self.adc_samples * 100:.1f} cm; from the cfg, not measured"
        )


def countable_off_time_s(
    burst_s: float,
    period_s: float,
    window_s: float = OFF_TIME_WINDOW_S,
    min_gap_s: float = OFF_TIME_MIN_GAP_S,
) -> float:
    """Off-time in the worst ``window_s``, counting only pauses of ``min_gap_s`` or more.

    The transmitter is on for ``burst_s`` at the start of every ``period_s``.
    A pause the window cuts short counts only if what is left inside the
    window is still ``min_gap_s`` long. The window start is stepped over one
    period in 4000 steps, so the result is the worst case to within a
    microsecond for millisecond periods.
    """
    gap_s = period_s - burst_s
    if gap_s < min_gap_s - 1e-12:
        return 0.0
    if burst_s <= 0.0:
        return window_s
    worst = window_s
    periods = int(window_s / period_s) + 2
    for step in range(_WINDOW_STARTS):
        start = period_s * step / _WINDOW_STARTS
        end = start + window_s
        total = 0.0
        for index in range(-1, periods):
            gap_start = max(start, index * period_s + burst_s)
            gap_end = min(end, (index + 1) * period_s)
            if gap_end - gap_start >= min_gap_s - 1e-12:
                total += gap_end - gap_start
        worst = min(worst, total)
    return worst


def read_sweep(config_path: str | Path) -> Sweep:
    """The sweep a cfg file asks for. ValueError without a profile, chirps and frame."""
    profile: list[str] | None = None
    frame: list[str] | None = None
    chirps = 0
    with Path(config_path).open(encoding="utf-8") as handle:
        for raw_line in handle:
            fields = raw_line.split()
            if not fields:
                continue
            if fields[0] == "profileCfg":
                profile = fields
            elif fields[0] == "chirpCfg":
                chirps += 1
            elif fields[0] == "frameCfg":
                frame = fields
    if profile is None or frame is None or not chirps:
        raise ValueError(f"{config_path} needs a profileCfg, a chirpCfg and a frameCfg")
    if len(profile) < 12 or len(frame) < 6:
        raise ValueError(f"{config_path} has a short profileCfg or frameCfg")
    # profileCfg <id> <startFreq GHz> <idle us> <adcStart us> <rampEnd us>
    # <txOutPower> <txPhaseShifter> <slope MHz/us> <txStart us> <adcSamples>
    # <sampleRate ksps> ...
    code = int(profile[6])
    return Sweep(
        start_ghz=float(profile[2]),
        slope_mhz_per_us=float(profile[8]),
        idle_us=float(profile[3]),
        adc_start_us=float(profile[4]),
        ramp_end_us=float(profile[5]),
        adc_samples=int(profile[10]),
        adc_rate_ksps=float(profile[11]),
        # One byte per transmitter, 1 dB a step (mmWaveLink rlProfileCfg_t
        # txOutPowerBackoffCode).
        tx_backoff_db=(code & 0xFF, (code >> 8) & 0xFF, (code >> 16) & 0xFF),
        chirps_per_loop=chirps,
        loops=int(frame[3]),
        frame_period_s=float(frame[5]) * 1e-3,
    )


def range_span_m(config_path: str | Path) -> float:
    """The cfg's range span: 6.0 m for every profile that sweeps 100 MHz/us.

    Read from the ``profileCfg`` line alone, so a cfg fragment without
    chirps or a frame still has a range scale. Without a ``profileCfg``
    it is the full-band 6 m.
    """
    with Path(config_path).open(encoding="utf-8") as handle:
        for raw_line in handle:
            fields = raw_line.split()
            if fields and fields[0] == "profileCfg" and len(fields) >= 12:
                return (
                    _SPAN_M_PER_SLOPE_AT_4_MSPS
                    / float(fields[8])
                    * (float(fields[11]) / _REFERENCE_ADC_RATE_KSPS)
                )
    return RANGE_SPAN_M


@dataclass(frozen=True)
class RadioFit:
    """The limits one group of countries puts on the sweep."""

    name: str
    low_ghz: float
    high_ghz: float
    min_backoff_db: int
    # Countable off-time needed in any 33 ms; 0 where none is asked for.
    min_off_time_s: float


# 57-64 GHz at 100 mW e.i.r.p. and 10 dBm transmit power (EU band 74a and the
# countries that follow it). The chip's typical 12 dBm needs 3 dB of back-off.
WIDE = RadioFit("wide", 57.0, 64.0, 3, 0.0)
# 57.0-61.56 GHz at 20 dBm e.i.r.p. when the transmitter is off for 16.5 ms of
# any 33 ms (United States, Canada, Brazil, Mexico).
PAUSED = RadioFit("paused", 57.0, 61.56, 3, 16.5e-3)


def fit_problems(sweep: Sweep, fit: RadioFit) -> list[str]:
    """Why ``sweep`` does not fit ``fit``; empty when it does.

    An empty list says the cfg is configured for these limits. It is not a
    measurement of what the board transmits.
    """
    problems = []
    if sweep.start_ghz < fit.low_ghz:
        problems.append(f"the sweep starts at {sweep.start_ghz:.2f} GHz, below {fit.low_ghz:g}")
    if sweep.end_ghz > fit.high_ghz:
        problems.append(f"the sweep ends at {sweep.end_ghz:.2f} GHz, above {fit.high_ghz:g}")
    if min(sweep.tx_backoff_db) < fit.min_backoff_db:
        problems.append(
            f"TX back-off is {min(sweep.tx_backoff_db)} dB on at least one transmitter, "
            f"under {fit.min_backoff_db} dB"
        )
    off_s = sweep.off_time_s()
    if off_s < fit.min_off_time_s:
        problems.append(
            f"{off_s * 1e3:.2f} ms off per 33 ms in pauses of 2 ms or more, "
            f"under {fit.min_off_time_s * 1e3:g} ms"
        )
    return problems
