"""GPIO-triggered IWR6843 L3 capture and OPS-shot correlation."""

from __future__ import annotations

import logging
import math
import queue
import re
import threading
import time
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from openflight.gpio_factory import ensure_lgpio_pin_factory
from openflight.iwr6843.board_calibration import BoardCalibration
from openflight.iwr6843.driver import IWR6843Radar, UnsupportedCommand
from openflight.iwr6843.dump import HEADER, parse_header, payload_nbytes
from openflight.iwr6843.firmware_version import FirmwareVersion, SemVer
from openflight.iwr6843.near_miss import NearMiss, new_since
from openflight.iwr6843.self_trigger import (
    FIRMWARE_TRIGGER_DEFAULT_BIN,
    FIRMWARE_TRIGGER_DEFAULT_SNR,
    FLOOR_PAUSE_S,
    FLOOR_SAMPLE_S,
    TEE_BAND_DEFAULT_BINS,
    check_ball_snr,
    check_club_min_points,
    check_leave_confirm,
    level_above_floor,
    tee_power_from_stats,
)
from openflight.iwr6843.sparse import OnboardTrack, SlicePlanner
from openflight.iwr6843.tracking import RANGE_SPAN_M, same_tx_loop_period_s
from openflight.iwr6843.trigger_aim import (
    AIM_BIN_FLAG,
    AIM_MEASURED,
    AIM_UNMEASURED,
    UNMEASURED_RANGE_CORRECTION_M,
    TriggerAim,
    tape_bin,
)

logger = logging.getLogger(__name__)

_GRACEFUL_DUMP_SHUTDOWN_S = 12.0
# Pause after a serial error in the self-trigger listener so a dead port
# logs a warning twice a second instead of spinning.
_LISTENER_ERROR_BACKOFF_S = 0.5
# Between attempts to rearm the board after a capture (l3release, else a restart).
_REARM_RETRY_BACKOFF_S = 0.5
# The self-triggered board reaches RESULT only once its post-impact tail has
# landed and been scored, frames after the Triggered notice a capture starts
# on, and ``triggerLog result`` answers ready=0 until then. The wait for it
# runs from the notice: twice the cfg's tail plus this margin, or the fallback
# when the cfg does not say how long its tail is (onboard_result_wait_s).
_RESULT_WAIT_MARGIN_S = 0.1
RESULT_WAIT_FALLBACK_S = 0.5
# What each firmware release added that the kiosk uses, as the warning
# words its absence.
FIRMWARE_FEATURES = (
    (SemVer(1, 0, 5), "no fire record in the dumps and no trackCfg fitGeom"),  # #387
    (SemVer(1, 0, 6), "no follow lead and no aim in the fire record"),  # #386
    (
        SemVer(1, 0, 7),
        "the self-trigger fires on three club points and on a ball it has not seen again",
    ),  # #426
    (
        SemVer(1, 1, 0),
        "the trigger rules cannot be relaxed from the kiosk "
        "(--iwr6843-club-min-points, --iwr6843-leave-confirm)",
    ),  # #491
    (
        SemVer(1, 1, 1),
        "the board's own launch angle, club path and angle of attack are computed from "
        "scrambled channels, and its club speed can be far off",
    ),  # #537
)
# The oldest firmware the kiosk is built for: the release firmware/VERSION
# names and firmware/releases/ ships. A feature past it is not asked for yet.
REQUIRED_FIRMWARE = SemVer(1, 1, 1)
# Between ``triggerLog result`` reads while the tail lands (a read is ~1 kB
# at 1 Mbaud, about 10 ms on the wire).
_RESULT_POLL_S = 0.005
# How long the no-ball verdict may wait for the self-trigger's freeze to land
# after the result (#425): the tail lands with RESULT, so this is a margin.
_OUTWARD_WAIT_S = 0.25
# The board's state in a ``stats`` reply: a capture running, the trigger latched.
_STATS_ACTIVE = re.compile(r"\bactive=(\d+)")
_STATS_LATCHED = re.compile(r"\blatched=(\d+)")
# The firmware's limit for "trackCfg impactFit" (L3_IMPACT_FIT_MAX_BAND_BINS).
TEE_BAND_MAX_BINS = 64.0


@dataclass(frozen=True)
class CaptureConfigSummary:
    """The few cfg fields the host needs outside the firmware."""

    chirp_tx_masks: tuple[str, ...]
    first_window_start: int | None
    first_window_bins: int | None
    chirp_period_s: float | None = None
    loops: int | None = None
    frame_period_s: float | None = None
    capture_format: str | None = None
    # phaseCaptureCfg: impact frames plus ball frames, and the ball stride.
    post_frames: int | None = None
    post_stride: int | None = None
    # phaseCaptureCfg: the frames kept from before the freeze.
    pre_frames: int | None = None

    @property
    def n_tx(self) -> int:
        """Transmitters the chirp sequence enables, one chirp each per loop."""
        return len(set(self.chirp_tx_masks))

    @property
    def loop_period_s(self) -> float | None:
        """Same-TX chirp interval, or None when the cfg has no profile or chirps."""
        if self.chirp_period_s is None or not self.n_tx:
            return None
        return same_tx_loop_period_s(self.n_tx, self.chirp_period_s)

    @property
    def post_tail_s(self) -> float | None:
        """How long the post-impact tail takes to land after the fire frame.

        An upper bound: the ball phase keeps its first acquisition, then every
        ``post_stride``-th, so every post frame is counted at the stride.
        None when the cfg has no frame period or no phased capture plan.
        """
        if self.frame_period_s is None or self.post_frames is None:
            return None
        return self.post_frames * (self.post_stride or 1) * self.frame_period_s


def read_capture_config(config_path: str | Path) -> CaptureConfigSummary:
    """Parse chirp TX masks, physical timing, storage format and the first saved window."""
    masks: list[str] = []
    window: tuple[int, int] | None = None
    chirp_period_s: float | None = None
    loops: int | None = None
    frame_period_s: float | None = None
    capture_format: str | None = None
    post_frames: int | None = None
    post_stride: int | None = None
    pre_frames: int | None = None
    with Path(config_path).open(encoding="utf-8") as handle:
        for raw_line in handle:
            line = raw_line.strip()
            fields = line.split()
            if line.startswith("chirpCfg"):
                masks.append(fields[-1])
            elif line.startswith("profileCfg"):
                # idleTime + rampEndTime, both in microseconds.
                chirp_period_s = (float(fields[3]) + float(fields[5])) * 1e-6
            elif line.startswith("frameCfg"):
                # numLoops, then framePeriodicity in milliseconds.
                loops = int(fields[3])
                frame_period_s = float(fields[5]) * 1e-3
            elif line.startswith("captureFormat"):
                capture_format = fields[1].lower()
            elif line.startswith("phaseCaptureCfg") and window is None:
                window = (int(fields[1]), int(fields[2]))
                # <preStart> <preBins> <preFrames> <impactStart> <impactBins>
                # <impactFrames> <postStart> <postBins> <lateStart>
                # <ballFrames> <ballStride>: the firmware's postFrames is
                # impactFrames + ballFrames (l3_cli_phaseCaptureCfg).
                if len(fields) >= 12:
                    pre_frames = int(fields[3])
                    post_frames = int(fields[6]) + int(fields[10])
                    post_stride = int(fields[11])
    return CaptureConfigSummary(
        chirp_tx_masks=tuple(masks),
        first_window_start=window[0] if window else None,
        first_window_bins=window[1] if window else None,
        chirp_period_s=chirp_period_s,
        loops=loops,
        frame_period_s=frame_period_s,
        capture_format=capture_format,
        post_frames=post_frames,
        post_stride=post_stride,
        pre_frames=pre_frames,
    )


def onboard_result_wait_s(config_path: str | Path) -> float:
    """How long after a self-trigger to wait for the board's RESULT.

    Twice the cfg's post-impact tail plus a margin: the detect task scores a
    post frame as it lands, and the result is built on the last one at the
    latest. The fallback when the cfg is unreadable or has no phased plan.
    """
    try:
        tail_s = read_capture_config(config_path).post_tail_s
    except (OSError, ValueError, IndexError):
        tail_s = None
    if tail_s is None:
        return RESULT_WAIT_FALLBACK_S
    return 2.0 * tail_s + _RESULT_WAIT_MARGIN_S


def tx_order_from_config(config_path: str | Path) -> str:
    """Infer the vertical physical TX order from chirp masks in a cfg."""
    masks = list(read_capture_config(config_path).chirp_tx_masks)
    if masks == ["1", "4"]:
        return "normal"
    if masks == ["4", "1"]:
        return "reversed"
    if masks == ["1", "2", "4"]:
        return "normal"
    raise ValueError(f"IWR6843 config must contain chirp TX masks 1/4, 4/1, or 1/2/4, got {masks}")


def tee_global_bin(tee_range_m: float, config_path: str | Path, fft_size: int = 128) -> int:
    """The tee's global range-FFT bin, checked to lie in the cfg's first window.

    ``tee_range_m`` is range from the antenna array. Raises when the tee falls
    outside the first capture window: the firmware would watch bins it never
    captures.
    """
    absolute = int(round(tee_range_m / (RANGE_SPAN_M / fft_size)))
    return check_first_window_bin(
        absolute, config_path, f"tee at {tee_range_m:.2f} m (bin {absolute})"
    )


def check_first_window_bin(global_bin: int, config_path: str | Path, what: str = "") -> int:
    """``global_bin`` when the cfg's first capture window holds it, else ValueError.

    A trigger aimed outside that window would watch bins it never captures.
    """
    summary = read_capture_config(config_path)
    if summary.first_window_start is None or summary.first_window_bins is None:
        raise ValueError(f"{config_path} has no phaseCaptureCfg")
    end = summary.first_window_start + summary.first_window_bins
    if not summary.first_window_start <= global_bin < end:
        raise ValueError(
            f"{what or f'bin {global_bin}'} is outside the first capture "
            f"window, bins {summary.first_window_start}-{end - 1}"
        )
    return global_bin


# Impact and ball windows start this many bins short of the tee, so the club's
# last approach and the ball leaving are both kept. l3_adaptive_cfg_defaults'
# marginBins: the firmware's lock-follow uses the same margin.
CAPTURE_MARGIN_BINS = 4
_PHASE_CAPTURE = "phaseCaptureCfg"
_ADAPTIVE_CAPTURE = "captureCfg adaptive"


def _window_start(start: int, width: int, fft_size: int) -> int:
    """A window start kept inside the FFT, as l3_adaptive_clip does."""
    return max(0, min(start, fft_size - width))


def tee_relative_config(lines: list[str], tee_bin: int, fft_size: int = 128) -> list[str]:
    """The cfg lines with the impact and ball windows placed on the tee.

    The shipped profiles hard-code those windows for one tee (bins 32/47 for
    1.57 m); a nearer tee falls short of the impact window and the capture
    keeps neither the club at impact nor the ball leaving. This mirrors
    l3_adaptive_windows for a ball on the tee: impact and post start
    CAPTURE_MARGIN_BINS short of it, late half a window further out. The pre
    window, widths, frame counts and stride stay as configured. Unless the
    cfg already sets it, ``captureCfg adaptive`` is added so a ball lock
    elsewhere moves the windows to the ball; its approach is the configured
    pre window's, so a lock on the tee changes nothing.

    Raises ValueError without exactly one well-formed phaseCaptureCfg, or
    when the tee is outside its pre window.
    """
    indices = [i for i, line in enumerate(lines) if line.strip().startswith(_PHASE_CAPTURE)]
    if len(indices) != 1:
        raise ValueError(f"expected one {_PHASE_CAPTURE} line, found {len(indices)}")
    index = indices[0]
    fields = lines[index].split()[1:]
    if len(fields) != 11:
        raise ValueError(f"{_PHASE_CAPTURE} needs 11 values, got {len(fields)}")
    values = [int(field) for field in fields]
    pre_start, pre_bins, impact_bins, post_bins = values[0], values[1], values[4], values[7]
    if not pre_start <= tee_bin < pre_start + pre_bins:
        raise ValueError(
            f"tee bin {tee_bin} is outside the pre-impact window, bins "
            f"{pre_start}-{pre_start + pre_bins - 1}"
        )
    near = tee_bin - CAPTURE_MARGIN_BINS
    post_start = _window_start(near, post_bins, fft_size)
    values[3] = _window_start(near, impact_bins, fft_size)
    values[6] = post_start
    values[8] = _window_start(post_start + post_bins // 2, post_bins, fft_size)
    rewritten = list(lines)
    rewritten[index] = " ".join([_PHASE_CAPTURE, *(str(value) for value in values)])
    if not any(line.strip().startswith(_ADAPTIVE_CAPTURE) for line in lines):
        rewritten.insert(
            index, f"{_ADAPTIVE_CAPTURE} 1 {tee_bin - pre_start} {CAPTURE_MARGIN_BINS}"
        )
    return rewritten


# A freeze the host asks for after the moment (host_freeze): the OPS243's own
# trigger reaches the Pi only when its dump starts, after impact, so the ring
# must hold what came BEFORE the freeze. The firmware needs at least one
# impact and one ball frame after it (capture_plan.c); every other frame of
# the cfg's plan becomes a pre frame.
HOST_FREEZE_POST_FRAMES = 2
# A freeze on the OPS243's trigger message comes BEFORE impact: the OPS fires
# on the downswing, 6-37 ms ahead (median 27 ms, 14 shots at a 50 mph
# threshold, 2027-01-02), and the message takes 12 of those. The cfg's own
# plan then ends, and moves its window out, too soon: it held the ball in 2
# frames (median; 4 or fewer on 13 of the 14), where this one would have held
# 12 or more on all 14. So nearly the whole ring goes after the freeze, and
# the freeze waits. What that buys is ball flight, which the launch angle needs
# all of: on 21 hits with 34 ms of it, hiding the last 4 ms left 9 angles
# within 3 degrees of the whole capture's.
HOST_FREEZE_EARLY_PRE_FRAMES = 2
HOST_FREEZE_EARLY_WAIT_S = 0.008
# The longest wait on offer. Past it the ring starts after impact on most
# shots: at 20 ms on 10 of the 14 measured ones.
HOST_FREEZE_EARLY_WAIT_MAX_S = 0.020
# Nearer the tee than the late plan's window: 42 of the 53 bins (2 m) for the ball.
HOST_FREEZE_EARLY_BEFORE_TEE_BINS = 10
# Where every frame's window starts, short of the tee: about 0.75 m of club
# approach, which leaves 37 of the wide profiles' 53 bins (1.7 m) for the
# ball. A choice, not a measurement.
HOST_FREEZE_BEFORE_TEE_BINS = 16
# The compact formats keep a narrow window where the board's trackers point,
# and those only run with the self-trigger.
_HOST_FREEZE_REFUSED_FORMATS = ("compact16", "adaptive16")


def check_host_freeze_wait(wait_s: float) -> float:
    """``wait_s`` if the host may wait that long before a freeze, else ValueError."""
    if not 0.0 <= wait_s <= HOST_FREEZE_EARLY_WAIT_MAX_S:  # NaN fails too
        raise ValueError(
            f"the wait must be 0-{HOST_FREEZE_EARLY_WAIT_MAX_S * 1000.0:g} ms, "
            f"got {wait_s * 1000.0:g}"
        )
    return float(wait_s)


def host_freeze_frames(total_frames: int, late: bool) -> tuple[int, int]:
    """(frames before, frames after) a host freeze, of a plan's total."""
    pre = total_frames - HOST_FREEZE_POST_FRAMES if late else HOST_FREEZE_EARLY_PRE_FRAMES
    if pre < 1 or total_frames - pre < HOST_FREEZE_POST_FRAMES:
        least = HOST_FREEZE_POST_FRAMES + (1 if late else HOST_FREEZE_EARLY_PRE_FRAMES)
        raise ValueError(
            f"{_PHASE_CAPTURE} holds {total_frames} frames; a host freeze needs at least {least}"
        )
    return pre, total_frames - pre


def host_freeze_reach_s(config_path: str | Path, late: bool) -> tuple[float, float] | None:
    """How far the ring reaches (back from, past) a host freeze, once
    host_freeze_config has rewritten the cfg's plan. None when the cfg has
    no frame period or no phased plan."""
    summary = read_capture_config(config_path)
    if summary.frame_period_s is None or None in (summary.pre_frames, summary.post_frames):
        return None
    pre, post = host_freeze_frames(summary.pre_frames + summary.post_frames, late)
    return pre * summary.frame_period_s, post * summary.frame_period_s


def host_freeze_config(
    lines: list[str], tee_bin: int, late: bool, fft_size: int = 128
) -> list[str]:
    """The cfg lines with the plan turned to what a host freeze can catch.

    The shipped plans keep most of the ring for after the freeze (the wide
    2 ms profile: 18 ms before, 30 ms after), which suits a freeze at
    impact. A ``late`` one (the OPS243's data) comes after the ball has
    left, so all but HOST_FREEZE_POST_FRAMES of the plan's frames become pre
    frames. Otherwise (its trigger message) it comes before impact, by a
    time that varies from swing to swing, so all but
    HOST_FREEZE_EARLY_PRE_FRAMES go after it. Either way every frame keeps
    the same window, from HOST_FREEZE_BEFORE_TEE_BINS (or
    HOST_FREEZE_EARLY_BEFORE_TEE_BINS) short of the tee outward: a window
    that moves out at a set time needs to know impact. The widths, the frame total and the frame
    period stay as configured. ``captureCfg adaptive`` is sent switched
    off, since the board keeps it from an earlier session and it would
    move the windows apart again.

    Raises ValueError without exactly one well-formed phaseCaptureCfg or
    with fewer frames than the firmware needs.
    """
    indices = [i for i, line in enumerate(lines) if line.strip().startswith(_PHASE_CAPTURE)]
    if len(indices) != 1:
        raise ValueError(f"expected one {_PHASE_CAPTURE} line, found {len(indices)}")
    index = indices[0]
    fields = lines[index].split()[1:]
    if len(fields) != 11:
        raise ValueError(f"{_PHASE_CAPTURE} needs 11 values, got {len(fields)}")
    values = [int(field) for field in fields]
    pre_bins, impact_bins, post_bins = values[1], values[4], values[7]
    total_frames = values[2] + values[5] + values[9]
    pre_frames, post_frames = host_freeze_frames(total_frames, late)
    before_tee = HOST_FREEZE_BEFORE_TEE_BINS if late else HOST_FREEZE_EARLY_BEFORE_TEE_BINS
    near = tee_bin - before_tee
    post_start = _window_start(near, post_bins, fft_size)
    rewritten_values = [
        _window_start(near, pre_bins, fft_size),
        pre_bins,
        pre_frames,
        _window_start(near, impact_bins, fft_size),
        impact_bins,
        post_frames - 1,
        post_start,
        post_bins,
        post_start,
        1,
        1,
    ]
    rewritten = [line for line in lines if not line.strip().startswith(_ADAPTIVE_CAPTURE)]
    index = next(i for i, line in enumerate(rewritten) if line.strip().startswith(_PHASE_CAPTURE))
    rewritten[index] = " ".join([_PHASE_CAPTURE, *(str(value) for value in rewritten_values)])
    rewritten.insert(index, f"{_ADAPTIVE_CAPTURE} 0 {before_tee} {CAPTURE_MARGIN_BINS}")
    return rewritten


def _monotonic() -> float:
    """Clock for the startup sample. Tests replace this so startup does not sleep."""
    return time.monotonic()


def _pause(seconds: float) -> None:
    """Wait between background samples, or before a host freeze. Tests replace this so
    startup does not sleep."""
    time.sleep(seconds)


# Default RF profile for the kiosk and live IWR scripts: the wide 53-bin IQ16
# profile at 2 ms frames with a Hann range window, the one the self-trigger
# was proven on at the rig (2026-10-01).
DEFAULT_IWR6843_CONFIG = "config/iwr6843_l3dump_wide_24f2ms_53bin_iq16_window_hann.cfg"
# A return short of the tee counts as a club target at this multiple of the
# firmware's running noise floor. The board's triggerLog trace shows the snr
# real swings and idle frames reach; tune from that.
SELF_TRIGGER_DEFAULT_SNR = FIRMWARE_TRIGGER_DEFAULT_SNR
# The bin the replay and the dump viewer start from. Without
# --iwr6843-self-trigger-bin the kiosk sends the tape bin instead (below).
SELF_TRIGGER_DEFAULT_BIN = FIRMWARE_TRIGGER_DEFAULT_BIN
# --iwr6843-self-trigger-offset-m's limit. The default aim is the tape bin
# (trigger_aim.tape_bin) with no offset.
SELF_TRIGGER_MAX_OFFSET_M = 1.0
# OPS rolling-buffer pre-trigger split when the self-trigger's S! dumps the
# OPS. The buffer is 4096 samples at 30 ksps (~137 ms) in 32 segments of
# ~4.27 ms: S#16 keeps 68 ms before S! and 68 ms after (S#24: 102/34 ms).
# The OPS needs ~34 ms before the first ball reading (rolling_buffer
# processor CLUB_BRANCH_HISTORY_MS = 30 plus one 128-sample FFT window);
# ball speed and spin only read after impact.
# Late chain: replaying the committed firmware at kiosk settings over the 71
# labelled swings fires -12..+15 ms from the labelled launch (median ~+4 ms;
# 14 never fired). The late tail (+6..+15 ms) is the ball-leave fallback, 2-5
# frames after launch. IWR fire -> Pi notice is ~1 ms (an estimate, not yet
# measured). S! -> OPS freeze, measured in hardware: 0.17 +/- 0.01 ms over
# 107 triggers (OPS J3 pin 1 -> Pi GPIO18 via gpiomon, studio session
# 2026-11-01, HuggeK/OpenFlight-Radar-Workbench
# docs/reports/studio-session-2026-11-01); real-time scheduling made no
# difference. The worst chain is ~15 + 1 + 0.17 = ~16 ms, so the pre-trigger
# must hold ~34 + 16 = ~50 ms: S#16 (68 ms) leaves ~18 ms of margin, S#12
# (51 ms) about none, and S#8 (34 ms) cuts the club history on ball-leave
# fires. The other side: in the same session 3 triggers fired 60-70 ms early,
# and S#24's 34 ms post window closed before impact; S#16's 68 ms post window
# covers more of those. S#24 dates from
# bf875361 (2026-09-25), with the old range gate (removed 2026-09-30) and a
# 50 ms notice poll.
# A lower split (S#12 or less) gives more ball and spin data, but only once
# the trigger is tuned (ball-leave firing earlier, or the club-track rule
# catching those swings) and range sessions confirm club speed survives it.
# Decide it then, from data.
SELF_TRIGGER_OPS_PRE_TRIGGER_SEGMENTS = 16
OPS_SEGMENT_MS = 128 / 30.0  # one S#n segment: 128 samples at 30 ksps, ~4.27 ms
# What the pre-trigger must hold under the self-trigger (above): ~34 ms of club
# before the ball plus the ~16 ms worst fire-to-freeze chain.
SELF_TRIGGER_PRE_TRIGGER_NEEDED_MS = 50.0


def self_trigger_pre_trigger_warning(segments: int) -> str | None:
    """A startup warning when the self-trigger runs below S#16 (#386 step 9).

    The chain from impact to the OPS freezing is not measured end to end yet
    (#388), so until it is, anything below the default is a guess.
    """
    if segments >= SELF_TRIGGER_OPS_PRE_TRIGGER_SEGMENTS:
        return None
    held = segments * OPS_SEGMENT_MS
    margin = held - SELF_TRIGGER_PRE_TRIGGER_NEEDED_MS
    return (
        f"--sound-pre-trigger {segments} with the IWR self-trigger keeps {held:.0f} ms "
        f"before S!, {margin:+.0f} ms against the ~{SELF_TRIGGER_PRE_TRIGGER_NEEDED_MS:.0f} ms "
        "it needs (34 ms of club before the ball plus a fire-to-freeze chain not yet "
        f"measured, #388). Keep {SELF_TRIGGER_OPS_PRE_TRIGGER_SEGMENTS} "
        f"({SELF_TRIGGER_OPS_PRE_TRIGGER_SEGMENTS * OPS_SEGMENT_MS:.0f} ms) until #388 has a number."
    )


def self_trigger_bin(
    tee_from_front_m: float,
    config_path: str | Path,
    fft_size: int = 128,
    offset_m: float = 0.0,
    array_depth_m: float | None = None,
    range_bias_m: float = 0.0,
    range_correction_m: float | None = None,
) -> int:
    """``triggerCfg`` bin for a tee tape from the enclosure front.

    The tape bin (trigger_aim.tape_bin): the tape plus the array depth
    (``array_depth_m``; None: ARRAY_DEPTH_M), the board's ``range_bias_m`` and
    the measured ``range_correction_m`` (None: UNMEASURED_RANGE_CORRECTION_M),
    which is where the radar sees the ball. ``offset_m`` moves it downrange in whole bins (negative:
    toward the radar). The board's every use of the bin moves with it: the
    impact, the tee band, the ball search and the retained cells.
    """
    from openflight.iwr6843.calibration import ARRAY_DEPTH_M, antenna_range_m

    if not math.isfinite(offset_m) or abs(offset_m) > SELF_TRIGGER_MAX_OFFSET_M:
        raise ValueError(
            f"self-trigger offset must be within +/-{SELF_TRIGGER_MAX_OFFSET_M:g} m, got {offset_m}"
        )
    depth_m = ARRAY_DEPTH_M if array_depth_m is None else array_depth_m
    tape = tape_bin(
        antenna_range_m(tee_from_front_m, depth_m), range_bias_m, range_correction_m, fft_size
    )
    watched = tape + int(round(offset_m / (RANGE_SPAN_M / fft_size)))
    return check_first_window_bin(
        watched,
        config_path,
        f"self-trigger bin {watched} (tee at {tee_from_front_m:.2f} m, tape bin {tape}, "
        f"{offset_m:+.2f} m offset)",
    )


@dataclass(frozen=True)
class SelfTriggerConfig:
    """Firmware ``triggerCfg``: freeze when the club track reaches the tee.

    ``triggerCfg`` turns the self-trigger on around ``tee_bin``: per frame the
    firmware extracts club targets of at least ``snr`` times its running noise
    floor from the bins short of it, the club track follows the club through
    them, and its range-only impact freezes the capture when the club's line
    is predicted to cross the tee's range. (The range gate that fired from its
    own short track was removed on 2026-09-30.) The watch depth keeps its
    firmware default; ``triggerLog track`` on the board reports the track.
    """

    tee_bin: int  # global range-FFT bin (tee_global_bin), not a window offset
    snr: float
    # How the bin was chosen (trigger_aim.py): recorded with every shot.
    aim: TriggerAim | None = field(default=None, compare=False)

    def __post_init__(self) -> None:
        if self.tee_bin < 0:
            raise ValueError(f"self-trigger bin must be >= 0, got {self.tee_bin}")
        if not math.isfinite(self.snr) or self.snr < 1.0:
            # Below the floor itself every frame would be a candidate.
            raise ValueError(f"self-trigger snr must be >= 1, got {self.snr}")

    @property
    def command(self) -> str:
        """CLI line that arms this trigger: ``<bin> <snr> <on>``."""
        return f"triggerCfg {self.tee_bin} {self.snr} 1"


def self_trigger_from_flags(
    *,
    enabled: bool,
    tee_from_front_m: float,
    config_path: str | Path,
    bin_index: int | None = None,
    offset_m: float | None = None,
    snr: float | None = None,
    flag: str = "--self-trigger",
    array_depth_m: float | None = None,
    range_bias_m: float = 0.0,
    range_correction_m: float | None = None,
    follow_lead_bins: int = 0,
) -> SelfTriggerConfig | None:
    """The firmware trigger a command line asks for, or None when it is off.

    One switch turns it on; ``bin_index``, ``offset_m`` and ``snr`` only tune
    it, and are named in errors as ``<flag>-bin``, ``<flag>-offset-m`` and
    ``<flag>-snr``. The kiosk and the calibration session both build their
    trigger here, so the same flags arm the same ``triggerCfg``.
    ``array_depth_m`` is the array's depth behind the enclosure front (None:
    ARRAY_DEPTH_M), which turns the tee tape into the range the bin is from.

    The bin is the tape bin (#386): tape + depth + the board's
    ``range_bias_m`` + the measured ``range_correction_m`` (None: not
    measured, UNMEASURED_RANGE_CORRECTION_M, which is logged once), with no
    offset unless ``offset_m`` asks. ``follow_lead_bins`` is only recorded here (``ball cfg`` sends it).

    Raises ValueError for tuning without the switch (a partial command line
    must not silently change which trigger drives the shot), for an offset
    combined with an explicit bin, and for a bin outside the first window.
    """
    tuning = [
        f"{flag}{suffix}"
        for suffix, value in (("-bin", bin_index), ("-snr", snr), ("-offset-m", offset_m))
        if value is not None
    ]
    if not enabled:
        if tuning:
            raise ValueError(f"{', '.join(tuning)} requires {flag}")
        return None
    from openflight.iwr6843.calibration import (  # pylint: disable=import-outside-toplevel
        ARRAY_DEPTH_M,
        antenna_range_m,
    )

    depth_m = ARRAY_DEPTH_M if array_depth_m is None else array_depth_m
    expected = tape_bin(
        antenna_range_m(tee_from_front_m, depth_m), range_bias_m, range_correction_m
    )
    if bin_index is not None and offset_m is not None:
        raise ValueError(
            f"{flag}-offset-m moves the default bin; it cannot be combined with {flag}-bin"
        )
    if bin_index is not None:
        check_first_window_bin(bin_index, config_path, f"self-trigger bin {bin_index}")
        source, offset = AIM_BIN_FLAG, 0.0
    else:
        source = AIM_UNMEASURED if range_correction_m is None else AIM_MEASURED
        offset = 0.0 if offset_m is None else offset_m
        bin_index = self_trigger_bin(
            tee_from_front_m,
            config_path,
            offset_m=offset,
            array_depth_m=array_depth_m,
            range_bias_m=range_bias_m,
            range_correction_m=range_correction_m,
        )
        if range_correction_m is None:
            logger.info(
                "[IWR6843] No range correction measured: the self-trigger watches bin %d, "
                "tape + array depth + the board's range bias (%.3f m) + the typical "
                "%.2f m correction, %+.2f m offset. Measure this rig's with "
                "scripts/analysis/tee_range_offset.py and set range_correction_m in the "
                "calibration JSON (#386)",
                bin_index,
                range_bias_m,
                UNMEASURED_RANGE_CORRECTION_M,
                offset,
            )
    aim = TriggerAim(
        source=source,
        trigger_bin=bin_index,
        tape_bin=expected,
        offset_m=offset,
        range_bias_m=range_bias_m,
        range_correction_m=range_correction_m,
        follow_lead_bins=follow_lead_bins,
    )
    return SelfTriggerConfig(
        tee_bin=bin_index,
        snr=SELF_TRIGGER_DEFAULT_SNR if snr is None else snr,
        aim=aim,
    )


# on=0 disables the firmware trigger (see l3_cli_triggerCfg).
SELF_TRIGGER_OFF_COMMAND = "triggerCfg 0 0 0"


def measure_trigger_level(
    radar: IWR6843Radar,
    tee_bin: int,
    *,
    snr: float = SELF_TRIGGER_DEFAULT_SNR,
    clock: Callable[[], float] | None = None,
    pause: Callable[[float], None] | None = None,
) -> tuple[float, float]:
    """Arm at ``snr`` over the firmware's floor and return ``(p95 floor, threshold)``.

    The firmware owns the noise floor: once armed its ``stats`` report it as
    ``tee=`` (in the detection statistic's units), so this samples that for
    two seconds and reports the p95 with the ``floor x snr`` threshold the
    detector applies. The arm is the real one, so the detector is left armed.
    The lane must stay empty: a latch during the sample is a failed startup,
    not a floor.
    """
    now = _monotonic if clock is None else clock
    wait = _pause if pause is None else pause
    probe = SelfTriggerConfig(tee_bin=tee_bin, snr=snr).command
    reply = radar.cmd(probe, 2.0)
    if "Error" in reply or "Done" not in reply:
        raise RuntimeError(f"IWR6843 background probe rejected: {reply.strip()}")
    samples: list[float] = []
    deadline = now() + FLOOR_SAMPLE_S
    while now() < deadline:
        health = radar.stats()
        if "latched=1" in health:
            raise RuntimeError(
                "background sample latched the trigger; keep the lane empty and retry"
            )
        tee = tee_power_from_stats(health)
        if tee is not None and tee > 0.0:
            samples.append(tee)
        wait(FLOOR_PAUSE_S)
    try:
        floor, _margin_level = level_above_floor(samples)
    except ValueError as exc:
        raise RuntimeError(f"IWR6843 background sample failed: {exc}") from exc
    return floor, floor * snr


@dataclass(frozen=True)
class _SerialJob:
    """Work that needs the radar serial port, run on the capture worker."""

    name: str
    run: Callable[[IWR6843Radar], None]


_STOP = object()


@dataclass(frozen=True)
class IWR6843Capture:
    """One GPIO edge and its completed L3 dump."""

    sequence: int
    trigger_timestamp: float
    completed_timestamp: float
    dump_duration_s: float
    raw: bytes | None
    path: Path | None
    error: str | None = None
    # When the worker began the readback command that freezes the ring;
    # None when no readback ran. The board stops a few frames later.
    freeze_timestamp: float | None = None
    temperature_report: dict[str, int] | None = None
    noise_power: float | None = None
    onboard_track: OnboardTrack | None = None
    # The firmware's own shot result (shot_result.ShotResultPacket), read before
    # the readback rearms the ring; None on firmware without it or without a
    # RESULT this shot.
    onboard_result: object | None = None
    # The board's result showed no ball flight, so the readback was skipped
    # (IWR6843CaptureMonitor.veto_no_ball).
    vetoed: bool = False
    # The monitor runs without readback (IWR6843CaptureMonitor.readback):
    # onboard_result is all this capture has, by design rather than failure.
    onboard_only: bool = False
    # The board's fire record from a version 11 dump (fire_record.parse_fire_record):
    # why the self-trigger fired. None for older dumps or a cleared record.
    fire_record: dict | None = None
    # The board's no-ball verdict (outward_line.OutwardVerdict, #425), read
    # after the result and before the readback; None on firmware without it,
    # without a self-trigger, or without a result this shot.
    outward: object | None = None

    @property
    def valid(self) -> bool:
        """Whether a complete dump was captured."""
        return self.raw is not None and self.error is None


def _valid_fire_record(metadata: dict | None) -> dict | None:
    """The dump header's fire record when it says the board fired, else None."""
    record = (metadata or {}).get("fire_record")
    return record if record is not None and record.get("valid") else None


class IWR6843CaptureMonitor:
    """Capture TI rolling-buffer dumps on the same sound edge used by OPS.

    The GPIO callback only timestamps and queues the edge. Serial transfer is
    handled on a dedicated thread because one 768 KiB dump takes several
    seconds at the firmware UART rate.

    That worker is the only code that touches the radar serial port once the
    monitor is running. Other serial work (the late-window retune) is queued
    with :meth:`submit` so it cannot interleave with a capture or with the
    self-trigger listener.
    """

    def __init__(
        self,
        *,
        config_path: str | Path,
        output_dir: str | Path,
        port: str | None = None,
        gpio_pin: int = 17,
        radar: IWR6843Radar | None = None,
        button_factory: Callable | None = None,
        match_tolerance_s: float = 0.75,
        save_dumps: bool = False,
        trigger_observers: list[Callable[[float], None]] | None = None,
        ready_observers: list[Callable[[IWR6843Capture], None]] | None = None,
        near_miss_observers: list[Callable[[tuple[NearMiss, ...], int, int | None], None]]
        | None = None,
        slice_planner: SlicePlanner | None = None,
        self_trigger: SelfTriggerConfig | None = None,
        onboard_tracking: bool = False,
        tee_range_m: float | None = None,
        tee_band_bins: float = TEE_BAND_DEFAULT_BINS,
        ball_snr: float | None = None,
        club_min_points: int | None = None,
        leave_confirm: Sequence[float] | None = None,
        board_calibration: BoardCalibration | None = None,
        veto_no_ball: bool = False,
        readback: bool = True,
        full_capture: bool = False,
        result_wait_s: float | None = None,
        host_freeze: bool = False,
        host_freeze_late: bool = True,
        host_freeze_wait_s: float = HOST_FREEZE_EARLY_WAIT_S,
    ):
        if host_freeze and self_trigger is not None:
            raise ValueError("host_freeze and the self-trigger cannot run together")
        if host_freeze and not readback:
            raise ValueError(
                "host_freeze needs the readback: without the self-trigger the board "
                "builds no result, so the ring is all a shot has"
            )
        if host_freeze and tee_range_m is None:
            raise ValueError("host_freeze needs the tee range to place the capture windows")
        # The freeze comes from the host, through notify_trigger: the trigger
        # pin is not opened, and the board is not asked for a result first,
        # which would only delay the freeze. Late means after the ball has
        # left (the OPS243's dump starting), otherwise before impact (its
        # trigger message); host_freeze_config turns the plan to either.
        self.host_freeze = host_freeze
        self.host_freeze_late = host_freeze_late
        self._host_freeze_wait_s = HOST_FREEZE_EARLY_WAIT_S
        self.host_freeze_wait_s = host_freeze_wait_s
        if save_dumps and not readback:
            raise ValueError("save_dumps needs the readback: without it there is no dump to save")
        if full_capture and not readback:
            raise ValueError("full_capture needs the readback: without it nothing is read")
        # Read the whole ring (l3dump) even when the firmware tracker or the
        # host planner could pick cells: the --debug diagnostic dump. The
        # tracker stays configured, since its limits feed the onboard result.
        self.full_capture = full_capture
        # Read the frozen ring back for the host pipeline. Off, the board's
        # own result is the shot's only IWR data and the ring is just
        # released: no l3track/l3sparse/l3dump traffic.
        self.readback = readback
        if veto_no_ball and self_trigger is None:
            raise ValueError(
                "veto_no_ball needs the self-trigger: only it reads the board's result"
            )
        # Skip the readback when the board's result shows no ball flight
        # (raking a ball over, a waggle). Off by default: the board's ball
        # tracker still misses real balls.
        self.veto_no_ball = veto_no_ball
        # Asked once per self-triggered shot; off for good on an image
        # without triggerLog outward (#425).
        self.outward_supported = True
        # "not <=" also refuses NaN.
        if not 0.0 <= tee_band_bins <= TEE_BAND_MAX_BINS:
            raise ValueError(
                f"tee band must be 0..{TEE_BAND_MAX_BINS:g} bins (0 = off), got {tee_band_bins}"
            )
        # Width in range bins of the band near the ball that the firmware's
        # club and ball trackers ignore (placed by the firmware on the
        # noisiest idle bins near the tee); 0 turns it off.
        self.tee_band_bins = float(tee_band_bins)
        # The ball tracker's extraction snr, apart from the trigger's; None
        # sends 0, the firmware's own default.
        self.ball_snr = None if ball_snr is None else check_ball_snr(ball_snr)
        # How strict the board's fire rules are (#491); None leaves each to
        # the firmware. Three club points and a leave confirmation of 0
        # frames are the rules before firmware 1.0.7.
        self.club_min_points = (
            None if club_min_points is None else check_club_min_points(club_min_points)
        )
        self.leave_confirm = None if leave_confirm is None else check_leave_confirm(leave_confirm)
        # What the board said is in force after the last setup
        # (IWR6843Radar.trigger_rules); {} before it and on older firmware.
        self.trigger_rules: dict[str, float] = {}
        # Sent to the board at every start (identity when None); False until
        # the firmware has acknowledged it.
        self.board_calibration = board_calibration or BoardCalibration.identity()
        self.calibration_applied = False
        self.config_path = Path(config_path)
        # How long a self-triggered capture waits for the board's RESULT,
        # from the trigger notice (see onboard_result_wait_s). The GPIO edge waits
        # for nothing: without triggerCfg the board's shot machine never runs.
        if result_wait_s is not None and not result_wait_s >= 0.0:
            raise ValueError(f"result_wait_s must be at least 0, got {result_wait_s}")
        self.result_wait_s = (
            onboard_result_wait_s(self.config_path)
            if result_wait_s is None
            else float(result_wait_s)
        )
        # With the tee known, the impact and ball windows are placed on it
        # (tee_relative_config) instead of the cfg's fixed ones.
        self.tee_range_m = tee_range_m
        self.output_dir = Path(output_dir).expanduser()
        self.gpio_pin = gpio_pin
        self.match_tolerance_s = match_tolerance_s
        self.save_dumps = save_dumps
        self.radar = radar or IWR6843Radar(port=port)
        self._button_factory = button_factory
        self._button = None
        self._running = False
        self._armed = False
        self._capture_active = False
        self._job_active = False
        self._edge_pending = False
        self._sequence = 0
        self._last_edge_timestamp = 0.0
        # Edges refused because the board was still on an earlier capture
        # (refused_as_busy).
        self._busy_edges: deque[float] = deque(maxlen=16)
        self._events: queue.Queue = queue.Queue()
        self._captures: deque[IWR6843Capture] = deque()
        self._condition = threading.Condition()
        self._worker: threading.Thread | None = None
        self._trigger_observers = list(trigger_observers or [])
        self.slice_planner = slice_planner
        self.self_trigger = self_trigger
        # Firmware picks the cells itself (l3track). Cleared if it cannot.
        self.onboard_tracking = onboard_tracking
        self._trigger_notice = b""
        # A frozen ring nobody will read. Retried until the release succeeds.
        self._release_pending = False
        # After every capture the board is left armed (_ensure_armed); edges
        # while that runs are refused as busy. A restart repeats start()'s
        # configuration (kept here) and then runs the restart hooks.
        self._rearming = False
        self._sensor_configured = False
        self._config_lines: list[str] | None = None
        self._onboard_track_config: str | None = None
        self._restart_hooks: list[Callable[[IWR6843Radar], None]] = []
        # Called on the worker with each capture once the board is armed again
        # after it, readback or not, good or failed (#474): the board sees no
        # swing between a trigger and this.
        self._ready_observers = list(ready_observers or [])
        # Called on the worker with the swings the self-trigger did not fire
        # on since the last read (#492): the records, the board's count of
        # swings recorded since boot, and the capture they were read after
        # (None at stop). Without an observer the board is not asked.
        self._near_miss_observers = list(near_miss_observers or [])
        # The board's count at the last read; None before the first.
        self._near_misses_seen: int | None = None
        # Off for good on an image without triggerLog nearmiss (before 1.0.7).
        self.near_miss_supported = True
        # Read once at start; None when the image predates ``stats version``.
        self.firmware_version: FirmwareVersion | None = None

    @property
    def host_freeze_wait_s(self) -> float:
        """How long after the OPS243's trigger message the freeze is sent. Read
        once per trigger, so a change counts from the next one."""
        return self._host_freeze_wait_s

    @host_freeze_wait_s.setter
    def host_freeze_wait_s(self, wait_s: float) -> None:
        self._host_freeze_wait_s = check_host_freeze_wait(wait_s)

    def _tee_relative_config_lines(self) -> list[str] | None:
        """The cfg with its windows on the tee, or None to send the file as it is."""
        if self.tee_range_m is None:
            return None
        tee_bin = tee_global_bin(self.tee_range_m, self.config_path)
        cfg_lines = self.config_path.read_text(encoding="utf-8").splitlines()
        if self.host_freeze:
            capture_format = read_capture_config(self.config_path).capture_format
            if capture_format in _HOST_FREEZE_REFUSED_FORMATS:
                raise ValueError(
                    f"a host freeze cannot use a {capture_format} profile: it keeps only "
                    "a narrow window where the board's trackers point, and they run "
                    "only with the self-trigger"
                )
        if self.host_freeze:
            lines = host_freeze_config(cfg_lines, tee_bin, self.host_freeze_late)
            logger.info(
                "[IWR6843] Host freeze: the plan keeps the frames %s the freeze (tee bin %d): %s",
                "before" if self.host_freeze_late else "after",
                tee_bin,
                next(line for line in lines if line.startswith(_PHASE_CAPTURE)),
            )
            return lines
        lines = tee_relative_config(cfg_lines, tee_bin)
        logger.info(
            "[IWR6843] Capture windows on the tee (bin %d): %s",
            tee_bin,
            next(line for line in lines if line.startswith(_PHASE_CAPTURE)),
        )
        return lines

    @property
    def watch_self_trigger(self) -> bool:
        """True when the firmware trigger replaces the GPIO edge."""
        return self.self_trigger is not None

    @property
    def _trigger_source(self) -> str:
        """What starts a capture, for the log."""
        if self.watch_self_trigger:
            return "firmware self-trigger"
        if self.host_freeze:
            return "the host's freeze (no pin)"
        return f"BCM{self.gpio_pin}"

    @property
    def port(self) -> str:
        """Connected TI serial port."""
        return self.radar.port

    def _log_firmware_version(self) -> None:
        """Record the flashed image; a failed query never blocks startup."""
        try:
            self.firmware_version = self.radar.firmware_version()
        except RuntimeError as exc:
            logger.warning("[IWR6843] Could not read firmware version: %s", exc)
            return
        if self.firmware_version is None:
            logger.warning(
                "[IWR6843] Flashed firmware predates stats version; "
                "reflash a versioned release from firmware/releases/"
            )
        else:
            logger.info("[IWR6843] Firmware %s", self.firmware_version)
            self._warn_if_firmware_is_too_old(self.firmware_version.version)

    @staticmethod
    def _warn_if_firmware_is_too_old(version: str) -> None:
        """Firmware before REQUIRED_FIRMWARE runs, without what the later
        releases added (FIRMWARE_FEATURES): the warning names only what this
        one lacks. A version that is not MAJOR.MINOR.PATCH (a local build) is
        left alone."""
        try:
            flashed = SemVer.parse(version)
        except ValueError:
            return
        missing = [
            what for since, what in FIRMWARE_FEATURES if flashed < since <= REQUIRED_FIRMWARE
        ]
        if missing:
            logger.warning(
                "[IWR6843] Firmware %s is older than %s: %s. "
                "Flash firmware/releases/openflight_iwr6843_v%s.bin",
                flashed,
                REQUIRED_FIRMWARE,
                "; ".join(missing),
                REQUIRED_FIRMWARE,
            )

    def start(self, *, armed: bool = True, onboard_track_config: str | None = None) -> None:
        """Configure the radar and GPIO, optionally arming trigger capture.

        ``onboard_track_config`` is the ``trackCfg`` line for the firmware
        tracker. It is sent here, before the worker thread owns the port,
        because a command from another thread would race the self-trigger
        listener's reads.
        """
        if self._running:
            return
        if not self.config_path.is_file():
            raise FileNotFoundError(f"IWR6843 config not found: {self.config_path}")
        config_lines = self._tee_relative_config_lines()
        if self.watch_self_trigger:
            # The detect path reads IQ8 rings too (int8 times the frame scale)
            # since the ring readers took a component width; older firmware
            # would score garbage, so say which format is in use.
            capture_format = read_capture_config(self.config_path).capture_format
            if capture_format == "iq8":
                logger.info("[IWR6843] Self-trigger on an IQ8 ring: needs firmware with IQ8 detect")
            elif capture_format in ("compact16", "adaptive16"):
                logger.info(
                    "[IWR6843] %s capture: the detect path reads the IQ16 scratch and L3 keeps "
                    "the retained windows; needs firmware with the compact formats",
                    capture_format,
                )
        if self.save_dumps:
            self.output_dir.mkdir(parents=True, exist_ok=True)
        self._log_firmware_version()
        self._config_lines = config_lines
        self._onboard_track_config = onboard_track_config
        self._sensor_configured = False
        try:
            # Before the worker starts: after that only the worker may talk
            # to the radar.
            self._configure_radar()
            # What the board already holds is from before this session.
            self._read_near_misses()

            # The self-trigger listens for the firmware line; the pin stays
            # free so a stray sound-gate edge cannot start a second capture.
            if not self.watch_self_trigger and not self.host_freeze:
                self._button = self._open_button()
            self._running = True
            self._worker = threading.Thread(
                target=self._capture_loop,
                name="iwr6843-capture",
                daemon=True,
            )
            self._worker.start()
            if armed:
                self.arm()
        except Exception:
            self._running = False
            if self._button is not None:
                self._button.close()
                self._button = None
            if self._sensor_configured:
                self._stop_sensor_and_close()
            else:
                self.radar.close()
            raise
        logger.info(
            "[IWR6843] Configured on %s using %s (%s%s%s)",
            self._trigger_source,
            self.port,
            self.config_path.name,
            ", armed" if self._armed else ", waiting for OPS",
            f", self-trigger {self.self_trigger.command!r}" if self.self_trigger else "",
        )

    def _configure_radar(self) -> None:
        """The radar as start() leaves it: the cfg, the tee band, the ball snr,
        the board calibration, the onboard tracker and the self-trigger.

        Also how _ensure_armed restarts a board a failed capture left stopped,
        so the two cannot drift apart. Raises on failure; _sensor_configured
        says whether the cfg got as far as starting the sensor (which then
        needs stopping).
        """
        self.radar.send_config(str(self.config_path), lines=self._config_lines)
        self._sensor_configured = True
        # Always sent, 0 included: the firmware keeps the band across
        # sensorStart, so a restart without the flag must clear it.
        if not self.radar.set_tee_band(self.tee_band_bins):
            logger.info(
                "[IWR6843] Firmware has no tee band (trackCfg impactFit); "
                "nothing to clear with the band off"
            )
        # Always sent, the default (0) included, for the same reason.
        if not self.radar.set_ball_snr(0.0 if self.ball_snr is None else self.ball_snr):
            logger.info(
                "[IWR6843] Firmware has no ball snr setting (trackCfg ballSnr); "
                "it uses its own default"
            )
        self._apply_trigger_rules()
        # Always sent, identity included: the firmware keeps it across
        # sensorStart. Sent before triggerCfg, which copies it into the tracks.
        board = self.board_calibration
        applied = self.radar.set_radar_cal(board.cal_args)
        applied = self.radar.set_elements(board.elem_phase_rad, board.elem_gain) and applied
        # Always sent, for the same reason: the board's ball fit otherwise
        # assumes a 0.152 m antenna and a 0.04 m ball.
        radar_height_m, tee_ball_height_m = board.ball_fit_heights
        if self.radar.set_ball_fit_heights(radar_height_m, tee_ball_height_m):
            logger.info(
                "[IWR6843] Ball fit heights: antenna %.3f m, ball %.3f m (trackCfg fitGeom; "
                "0 = firmware default)",
                radar_height_m,
                tee_ball_height_m,
            )
        else:
            # Old firmware already runs the defaults: refusing them loses nothing.
            quiet = board.ball_fit_heights_are_the_firmware_defaults
            log = logger.info if quiet else logger.warning
            log(
                "[IWR6843] Firmware has no trackCfg fitGeom (older than 1.0.5): the board's "
                "ball fit assumes a 0.152 m antenna and a 0.04 m ball, not %.3f / %.3f m",
                radar_height_m,
                tee_ball_height_m,
            )
        # Firmware without the sub-modes already runs the identity, so an
        # identity refusal loses nothing.
        self.calibration_applied = applied or board.is_identity
        if not self.calibration_applied:
            logger.warning(
                "[IWR6843] Firmware has no trackCfg cal/elem, so the calibration was not "
                "applied: onboard launch angles, club path and angle of attack are "
                "uncalibrated and will not be used this session"
            )
        if self._onboard_track_config is not None:
            self._configure_onboard_tracking(self._onboard_track_config)
        self._apply_self_trigger()

    def _apply_trigger_rules(self) -> None:
        """Send the fire rules' strictness and log what the board has in force.

        Always sent, the defaults included: the firmware keeps both across
        sensorStart, so a restart without the flags must restore them.
        Firmware before 1.1.0 refuses both; asked for its defaults that
        loses nothing, asked for anything else the driver raises.
        """
        points = self.radar.set_club_min_points(self.club_min_points)
        confirm = self.radar.set_leave_confirm(self.leave_confirm)
        self.trigger_rules = {}
        if not (points and confirm):
            logger.info(
                "[IWR6843] Firmware cannot change its trigger rules "
                "(trackCfg impact minPoints, trackCfg leave; older than 1.1.0): "
                "it runs its own"
            )
            return
        try:
            self.trigger_rules = self.radar.trigger_rules()
        except Exception as exc:  # pylint: disable=broad-exception-caught
            logger.warning("[IWR6843] Trigger rules in force unreadable: %s", exc)
            return
        changed = self.club_min_points is not None or self.leave_confirm is not None
        log = logger.warning if changed else logger.info
        log(
            "[IWR6843] Trigger rules in force%s: %s",
            " (changed from the firmware's by the kiosk flags)" if changed else "",
            " ".join(f"{name}={value:g}" for name, value in self.trigger_rules.items())
            or "not reported",
        )

    def add_restart_hook(self, hook: Callable[[IWR6843Radar], None]) -> None:
        """Run ``hook(radar)`` on the worker after a restart that rearmed the
        board: what was set after start (the ball detector's ``ball cfg``) is
        set again. A failing hook is logged and does not undo the rearm."""
        self._restart_hooks.append(hook)

    def _board_armed(self) -> bool:
        """A capture running and, with the self-trigger, not latched.

        Unreadable stats count as not armed. Firmware whose stats carry no
        ``active=`` field cannot say, and is left alone.
        """
        try:
            text = self.radar.stats()
        except Exception as exc:  # pylint: disable=broad-exception-caught
            logger.warning("[IWR6843] Board state unreadable after the capture: %s", exc)
            return False
        active = _STATS_ACTIVE.search(text)
        if active is None:
            return True
        latched = _STATS_LATCHED.search(text)
        frozen = self.watch_self_trigger and latched is not None and latched.group(1) == "1"
        return active.group(1) == "1" and not frozen

    def _restart_radar(self) -> None:
        """start()'s configuration again, then the restart hooks."""
        self._configure_radar()
        for hook in self._restart_hooks:
            try:
                hook(self.radar)
            except Exception:  # pylint: disable=broad-exception-caught
                logger.warning("[IWR6843] Restart hook failed", exc_info=True)
        logger.warning("[IWR6843] Radar restarted to rearm it after a capture")

    def _rearm(self) -> None:
        """l3release (it stops at a frame boundary and rearms), else a restart.

        The firmware refuses l3release with nothing frozen and nothing running
        (l3_awaitFrozenRing), which a readback that stopped the capture and
        then failed leaves behind; only a restart runs that board again.
        Raises when the restart fails.
        """
        try:
            self.radar.release_sparse_freeze()
        except Exception as exc:  # pylint: disable=broad-exception-caught
            logger.warning("[IWR6843] l3release refused (%s): restarting the radar", exc)
        else:
            if self._board_armed():
                logger.info("[IWR6843] Rearmed after the capture (l3release)")
                return
            logger.warning("[IWR6843] Still not armed after l3release: restarting the radar")
        self._restart_radar()

    def _ensure_armed(self) -> None:
        """Leave the board armed after a capture, whatever its readback did.

        2026-09-30: an l3dump that answered 18 bytes left the board frozen and
        nothing rearmed it, so no later swing fired. Retried until the board
        runs or the monitor stops; edges meanwhile are refused as busy.
        """
        if self._board_armed():
            return
        with self._condition:
            self._rearming = True
        try:
            while self._running:
                try:
                    self._rearm()
                    return
                except Exception:  # pylint: disable=broad-exception-caught
                    logger.warning("[IWR6843] Rearm failed; retrying", exc_info=True)
                    time.sleep(_REARM_RETRY_BACKOFF_S)
        finally:
            with self._condition:
                self._rearming = False

    def _open_button(self):
        """The trigger-pin input, from the injected factory or gpiozero."""
        button_factory = self._button_factory
        if button_factory is None:
            # Must precede the first gpiozero device: on a Pi 5 gpiozero's
            # own auto-detection fails outright. See gpio_factory.
            ensure_lgpio_pin_factory()

            from gpiozero import Button  # pylint: disable=import-error,import-outside-toplevel

            button_factory = Button
        # No gpiozero debounce: lgpio delays delivery by the debounce interval,
        # which previously cost the first 50 ms of ball flight.
        return button_factory(self.gpio_pin, pull_up=False, bounce_time=None)

    def _configure_onboard_tracking(self, command: str) -> bool:
        """Hand the rig limits to the firmware tracker; True when it accepts them.

        Optional: older firmware has no ``trackCfg``, and any failure here only
        means the host keeps planning cells over ``l3sparse``.
        """
        self.onboard_tracking = False
        try:
            reply = self.radar.cmd(command, 2.0)
        except Exception as error:  # pylint: disable=broad-exception-caught
            logger.warning("[IWR6843] trackCfg failed (%s); the host will plan cells", error)
            return False
        if "Error" in reply or "Done" not in reply:
            logger.info(
                "[IWR6843] Firmware has no on-chip tracker (%s); the host will plan cells",
                reply.strip() or "no reply",
            )
            return False
        self.onboard_tracking = True
        logger.info("[IWR6843] On-chip tracker armed: %s", command)
        return True

    def _apply_self_trigger(self) -> None:
        """Send ``triggerCfg`` for the configured self-trigger, if any."""
        if self.self_trigger is None:
            return
        reply = self.radar.cmd(self.self_trigger.command, 2.0)
        if "Error" in reply or "Done" not in reply:
            raise RuntimeError(f"IWR6843 self-trigger rejected: {reply.strip()}")

    def _disable_self_trigger(self) -> None:
        """Stop the firmware trigger before a profile it was not tuned for."""
        if self.self_trigger is None:
            return
        reply = self.radar.cmd(SELF_TRIGGER_OFF_COMMAND, 2.0)
        if "Error" in reply or "Done" not in reply:
            raise RuntimeError(f"IWR6843 self-trigger disable rejected: {reply.strip()}")

    def arm(self) -> None:
        """Accept triggers after the OPS trigger path is fully initialized."""
        if not self._running:
            raise RuntimeError("cannot arm an IWR6843 monitor that is not running")
        if self._armed:
            return
        # Attach while logically disarmed so a line already high from OPS
        # startup cannot synchronously create a false capture. The self-trigger
        # path listens for the firmware line instead of this pin; notices that
        # arrive while disarmed are consumed and released by the worker.
        if self._button is not None:
            self._button.when_pressed = self.notify_trigger
        self._armed = True
        logger.info("[IWR6843] Armed on %s", self._trigger_source)

    def add_trigger_observer(self, observer: Callable[[float], None]) -> None:
        """Notify one more listener when a trigger is accepted."""
        self._trigger_observers.append(observer)

    def _notify_ready(self, capture: IWR6843Capture) -> None:
        """Tell the ready observers the board takes the next swing.

        Not while stopping: _ensure_armed also returns when the monitor stops
        before the board ran again. A failing observer is logged: the worker
        goes back to listening either way.
        """
        if not self._running:
            return
        for observer in self._ready_observers:
            try:
                observer(capture)
            except Exception:  # pylint: disable=broad-exception-caught
                logger.warning("[IWR6843] Ready observer failed", exc_info=True)

    def submit(self, name: str, job: Callable[[IWR6843Radar], None]) -> bool:
        """Queue serial work behind any capture. False when not running.

        The job owns its own error reporting; the worker only logs what escapes.
        """
        if not self._running:
            return False
        self._events.put(_SerialJob(name=name, run=job))
        return True

    def run_on_other_profile(self, job: Callable[[IWR6843Radar], None]) -> None:
        """Run ``job`` (which retunes and restores the radar) with the trigger off.

        Call from a submitted job. The self-trigger is re-applied afterwards
        even when ``job`` fails, so the impact profile keeps its trigger.
        """
        self._disable_self_trigger()
        try:
            job(self.radar)
        finally:
            self._apply_self_trigger()

    def notify_trigger(self, timestamp: float | None = None) -> bool:
        """Queue a trigger edge without doing serial work in the callback."""
        if not self._running or not self._armed:
            return False
        edge_timestamp = time.time() if timestamp is None else float(timestamp)
        with self._condition:
            # Reject acoustic ringing, a second edge while the UART dump is in
            # flight, and any edge while another profile is loaded. The OPS
            # side makes the same shot wait.
            if (
                self._capture_active
                or self._job_active
                or self._edge_pending
                or self._rearming
                or edge_timestamp - self._last_edge_timestamp < 0.1
            ):
                logger.debug("[IWR6843] Ignoring duplicate/busy trigger edge")
                # Within 0.1 s it is the same swing's second edge.
                if edge_timestamp - self._last_edge_timestamp >= 0.1:
                    self._busy_edges.append(edge_timestamp)
                return False
            self._last_edge_timestamp = edge_timestamp
            self._edge_pending = True
            self._events.put_nowait(edge_timestamp)
            self._condition.notify_all()
        for observer in self._trigger_observers:
            try:
                observer(edge_timestamp)
            except Exception:  # pylint: disable=broad-exception-caught
                logger.warning("[IWR6843] Trigger observer failed", exc_info=True)
        return True

    def _validate_dump(self, raw: bytes) -> dict:
        if len(raw) < HEADER.size:
            raise ValueError(f"short IWR6843 dump: {len(raw)} bytes")
        metadata = parse_header(raw)
        expected = metadata["header_nbytes"] + payload_nbytes(metadata, raw)
        if len(raw) != expected:
            raise ValueError(f"short IWR6843 dump: {len(raw)} bytes, expected {expected}")
        return metadata

    def _capture_path(self, sequence: int, trigger_timestamp: float) -> Path:
        timestamp = datetime.fromtimestamp(trigger_timestamp).strftime("%Y%m%d_%H%M%S_%f")[:-3]
        return self.output_dir / f"iwr6843_{timestamp}_{sequence:03d}.l3dump"

    def _listen_for_self_trigger(self) -> None:
        """Block briefly on the CLI for the firmware's ``Triggered`` line.

        The read returns as soon as a byte arrives, so the trigger reaches the
        OPS within about a millisecond of the notice instead of a poll period.
        """
        if not self._release_pending:
            found, self._trigger_notice = self.radar.wait_trigger_notice(self._trigger_notice)
            if not found or self.notify_trigger():
                return
            # Disarmed, busy or a duplicate: the firmware froze its ring and
            # waits for l3sparse, but no capture will ask for it.
            logger.info("[IWR6843] Releasing an unaccepted self-trigger capture")
            self._release_pending = True
        # Raises on failure; the caller backs off and this retries next pass.
        self.radar.release_sparse_freeze()
        self._release_pending = False

    def _next_event(self):
        """Next queued edge/job/stop. Listens for the self-trigger while idle."""
        if not self.watch_self_trigger:
            return self._events.get()
        while self._running:
            try:
                return self._events.get_nowait()
            except queue.Empty:
                pass
            try:
                self._listen_for_self_trigger()
            except Exception:  # pylint: disable=broad-exception-caught
                # Keep the worker alive: it still owns captures and jobs.
                logger.warning("[IWR6843] Self-trigger listener error", exc_info=True)
                time.sleep(_LISTENER_ERROR_BACKOFF_S)
        return _STOP

    def _read_onboard_result(self, edge_timestamp: float):
        """The firmware's result packet for this shot, or None.

        Read before the readback because l3track/l3sparse rearm the ring at
        the end, which resets the result. A failure here never costs the
        capture: it is logged and the shot goes on without onboard metrics.

        A self-triggered board reaches RESULT only after its post-impact tail
        has landed, and ``triggerLog result`` answers ready=0 until then, so
        the read is repeated until the result is ready or ``result_wait_s``
        has passed since the trigger notice at ``edge_timestamp``. A GPIO edge
        reads once: without triggerCfg the board's shot machine never runs.
        """
        wait_s = self.result_wait_s if self.watch_self_trigger else 0.0
        deadline = edge_timestamp + wait_s
        reads = 0
        while True:
            reads += 1
            try:
                result = self.radar.shot_result()
            except UnsupportedCommand as exc:
                logger.info("[IWR6843] No onboard result: %s", exc)
                return None
            except Exception as exc:  # pylint: disable=broad-exception-caught
                logger.warning("[IWR6843] Onboard result unreadable: %s", exc)
                return None
            if result is not None or not self._running or time.time() >= deadline:
                break
            time.sleep(_RESULT_POLL_S)
        if result is None:
            if wait_s > 0.0:
                logger.warning(
                    "[IWR6843] No onboard result %.0f ms after the trigger (%d reads); %s",
                    (time.time() - edge_timestamp) * 1000.0,
                    reads,
                    self._shot_machine_line(),
                )
            return None
        if not self.calibration_applied:
            result = result.with_onboard_angles_doubted()
        logger.info(
            "[IWR6843] Onboard result: shot %d %s, %d club / %d ball points "
            "(%.0f ms after the trigger, %d reads)",
            result.shot_id,
            result.verdict,
            result.club_points,
            result.ball_points,
            (time.time() - edge_timestamp) * 1000.0,
            reads,
        )
        return result

    def _reread_onboard_result(self, previous):
        """The board's result again, after its ball search at RESULT replaced
        the launch (#389): the same shot, with the ball track the outward line
        gave it. A read that fails keeps ``previous``, the live tracker's
        result, and is logged: the capture goes on either way.
        """
        try:
            result = self.radar.shot_result()
        except Exception as exc:  # pylint: disable=broad-exception-caught
            logger.warning("[IWR6843] Result after the ball search unreadable: %s", exc)
            return previous
        if result is None:
            logger.warning("[IWR6843] No result after the ball search; keeping the first")
            return previous
        if not self.calibration_applied:
            result = result.with_onboard_angles_doubted()
        logger.info(
            "[IWR6843] Onboard result after the ball search: shot %d %s, %d ball points",
            result.shot_id,
            result.verdict,
            result.ball_points,
        )
        return result

    def _read_outward_verdict(self, onboard_result):
        """The board's no-ball verdict for this shot (#425), or None.

        Only for a self-triggered shot with a result: the board scores its
        frozen ring, which only the self-trigger's freeze holds still. Asked
        before the readback, which takes the freeze and rearms the ring. While
        the freeze has not landed (``why=freeze``) it asks again for up to
        _OUTWARD_WAIT_S. Never vetoes anything and never costs the capture: a
        failure is logged and the shot goes on without it.
        """
        if not (self.watch_self_trigger and self.outward_supported) or onboard_result is None:
            return None
        outward_verdict = getattr(self.radar, "outward_verdict", None)
        if outward_verdict is None:
            return None
        deadline = time.time() + _OUTWARD_WAIT_S
        while True:
            try:
                verdict = outward_verdict()
            except UnsupportedCommand as exc:
                logger.info("[IWR6843] No onboard no-ball verdict: %s", exc)
                self.outward_supported = False
                return None
            except Exception as exc:  # pylint: disable=broad-exception-caught
                logger.warning("[IWR6843] No-ball verdict unreadable: %s", exc)
                return None
            if verdict.ready or verdict.why != "freeze" or time.time() >= deadline:
                break
            time.sleep(_RESULT_POLL_S)
        if verdict.ready:
            logger.info(
                "[IWR6843] No-ball verdict: %s (score %s dB, %s us); ball search: %s",
                "no ball" if verdict.no_ball else "ball left the tee",
                "none" if verdict.score_db is None else f"{verdict.score_db:.2f}",
                verdict.cost_us,
                verdict.line_why or "not in this image",
            )
        else:
            logger.info("[IWR6843] No-ball verdict not ready: %s", verdict.why)
        return verdict

    def _shot_machine_line(self) -> str:
        """The first line of ``triggerLog shot`` (the machine's state), for a log."""
        shot_status = getattr(self.radar, "shot_status", None)
        if shot_status is None:
            return "shot machine state unknown"
        try:
            reply = shot_status()
        except Exception as exc:  # pylint: disable=broad-exception-caught
            return f"triggerLog shot failed: {exc}"
        for line in reply.splitlines():
            if line.startswith("shot "):
                return line.strip()
        return "no shot machine line"

    def _read_capture(self) -> tuple[bytes, float | None, OnboardTrack | None]:
        """Read one frozen capture, preferring the least serial traffic.

        Firmware-tracked cells (``l3track``), then host-planned cells
        (``l3sparse``), then the full ring (``l3dump``). Each step falls back
        only when the firmware refused before streaming. A full capture goes
        straight to the full ring.
        """
        if self.full_capture:
            return self.radar.read_dump(), None, None
        if self.onboard_tracking:
            try:
                tracked = self.radar.read_tracked()
            except UnsupportedCommand:
                logger.warning("[IWR6843] Firmware has no l3track; the host will plan cells")
                self.onboard_tracking = False
                tracked = None
            if tracked is not None:
                raw, noise_power, track = tracked
                logger.info(
                    "[IWR6843] Firmware track: %s",
                    f"{track.slope_bins:.0f} bins/s, {track.n_inliers} inliers"
                    if track.found
                    else "no ball",
                )
                if noise_power is not None and noise_power <= 0:
                    noise_power = None
                return raw, noise_power, track
        if self.slice_planner is not None:
            sparse = self.radar.read_sparse(self.slice_planner)
            if sparse is not None:
                if sparse.truncated:
                    logger.warning(
                        "[IWR6843] Sparse capture carried %d of %d planned cells",
                        sparse.sent_cells,
                        sparse.requested_cells,
                    )
                return sparse.raw, sparse.noise_power, None
        return self.radar.read_dump(), None, None

    def _read_near_misses(self) -> tuple[tuple[NearMiss, ...], int] | None:
        """Read the board's near-miss log (#427) and return the swings recorded
        since the last read with the board's count, or None when the board
        is not asked (no self-trigger, no observer, an image without the
        command) or the read failed. Only for the thread that owns the
        port: start() before the worker runs, the worker after, stop() once
        it has ended. Never raises.
        """
        if not (self.watch_self_trigger and self._near_miss_observers and self.near_miss_supported):
            return None
        try:
            report = self.radar.near_misses()
        except UnsupportedCommand:
            self.near_miss_supported = False
            logger.info("[IWR6843] Firmware has no triggerLog nearmiss (before 1.0.7)")
            return None
        except Exception as exc:  # pylint: disable=broad-exception-caught
            logger.warning("[IWR6843] Near-miss read failed: %s", exc)
            return None
        new = new_since(report, self._near_misses_seen)
        self._near_misses_seen = report.count
        return new, report.count

    def _report_near_misses(self, sequence: int | None) -> None:
        """Tell the observers of the swings the self-trigger did not fire on
        since the last read (#492): after every capture, and at stop. On a
        build without a sound detector nothing else delivers a shot the
        radar missed, so this is how its near miss reaches the session log.
        One CLI reply of under 1 KB (well under 0.1 s on the 115200 baud
        port) while the board is latched or stopping.
        """
        read = self._read_near_misses()
        if read is None or not read[0]:
            return
        records, recorded = read
        for observer in self._near_miss_observers:
            try:
                observer(records, recorded, sequence)
            except Exception:  # pylint: disable=broad-exception-caught
                logger.warning("[IWR6843] Near-miss observer failed", exc_info=True)

    def mark_near_misses_seen(self, recorded: int) -> None:
        """Another read of the log (a shot without a capture) already reported
        everything up to the board's count ``recorded``."""
        self._near_misses_seen = recorded

    def _capture_loop(self) -> None:
        while self._running:
            event = self._next_event()
            if event is None or event is _STOP or not self._running:
                break
            if isinstance(event, _SerialJob):
                self._run_job(event)
            else:
                self._capture(float(event))

    def _run_job(self, job: _SerialJob) -> None:
        with self._condition:
            self._job_active = True
        start = time.monotonic()
        try:
            job.run(self.radar)
        except Exception:  # pylint: disable=broad-exception-caught
            logger.warning("[IWR6843] Serial job %s failed", job.name, exc_info=True)
        finally:
            with self._condition:
                self._job_active = False
                self._condition.notify_all()
            logger.info(
                "[IWR6843] Serial job %s finished in %.2fs", job.name, time.monotonic() - start
            )

    def _capture(self, edge_timestamp: float) -> None:
        with self._condition:
            self._edge_pending = False
            self._capture_active = True
            self._sequence += 1
            sequence = self._sequence
        start = time.time()
        raw = None
        path = None
        error = None
        metadata = None
        noise_power = None
        onboard_track = None
        freeze_timestamp = None
        # Every edge, self-trigger or sound: the result carries the shot's angles.
        # Not a host freeze: the board has no result without the self-trigger,
        # and asking would hold the freeze back by a CLI round trip.
        onboard_result = None if self.host_freeze else self._read_onboard_result(edge_timestamp)
        # Before the readback: it takes the freeze the verdict reads under.
        outward = self._read_outward_verdict(onboard_result)
        if outward is not None and outward.launch_replaced:
            # The board's ball search gave the shot another ball track (#389).
            onboard_result = self._reread_onboard_result(onboard_result)
        # No result (not ready, unreadable) never vetoes: the capture is kept.
        vetoed = self.veto_no_ball and onboard_result is not None and not onboard_result.ball_flight
        if vetoed:
            error = "vetoed: no ball flight"
            logger.info("[IWR6843] Trigger #%d: no ball flight, readback skipped", sequence)
        elif not self.readback:
            logger.info("[IWR6843] Trigger #%d: onboard result only, no readback", sequence)
        else:
            try:
                logger.info("[IWR6843] Trigger #%d: reading track samples", sequence)
                if self.host_freeze and not self.host_freeze_late:
                    _pause(max(0.0, edge_timestamp + self.host_freeze_wait_s - time.time()))
                freeze_timestamp = time.time()
                raw, noise_power, onboard_track = self._read_capture()
                metadata = self._validate_dump(raw)
                if self.save_dumps:
                    path = self._capture_path(sequence, edge_timestamp)
                    path.write_bytes(raw)
            except Exception as exc:  # pylint: disable=broad-exception-caught
                error = str(exc)
                raw = None
                logger.warning("[IWR6843] Capture #%d failed: %s", sequence, exc, exc_info=True)
        completed = time.time()
        capture = IWR6843Capture(
            sequence=sequence,
            trigger_timestamp=edge_timestamp,
            completed_timestamp=completed,
            dump_duration_s=completed - start,
            raw=raw,
            path=path,
            error=error,
            freeze_timestamp=freeze_timestamp,
            temperature_report=(
                metadata.get("temperature_report") if metadata is not None else None
            ),
            fire_record=_valid_fire_record(metadata),
            noise_power=noise_power,
            onboard_track=onboard_track,
            onboard_result=onboard_result,
            vetoed=vetoed,
            onboard_only=not self.readback,
            outward=outward,
        )
        with self._condition:
            self._capture_active = False
            self._captures.append(capture)
            self._condition.notify_all()
        logger.info(
            "[IWR6843] Capture #%d complete: %s in %.2fs",
            sequence,
            f"{len(raw)} bytes" if raw is not None else (error or "onboard result only"),
            capture.dump_duration_s,
        )
        # Before the rearm: the board is latched, so no fire notice can land
        # in the reply.
        self._report_near_misses(sequence)
        # Always, success or not: a readback that failed can leave the ring
        # frozen or the capture stopped, and then nothing fires again.
        self._ensure_armed()
        self._notify_ready(capture)

    def refused_as_busy(self, impact_timestamp: float | None) -> bool:
        """True when this shot's trigger came while the board was still reading
        an earlier capture back: it froze nothing, so no capture will come."""
        if impact_timestamp is None:
            return False
        with self._condition:
            return any(
                abs(edge - impact_timestamp) <= self.match_tolerance_s for edge in self._busy_edges
            )

    def capture_for_shot(
        self,
        impact_timestamp: float | None,
        *,
        timeout_s: float = 12.0,
    ) -> IWR6843Capture | None:
        """Consume the capture nearest an OPS impact timestamp."""
        deadline = time.monotonic() + timeout_s
        with self._condition:
            while True:
                if impact_timestamp is None and self._captures:
                    return self._captures.popleft()

                if impact_timestamp is not None:
                    cutoff = impact_timestamp - self.match_tolerance_s
                    while self._captures and self._captures[0].trigger_timestamp < cutoff:
                        stale = self._captures.popleft()
                        logger.warning(
                            "[IWR6843] Discarding unmatched capture #%d (edge %.3f, shot %.3f)",
                            stale.sequence,
                            stale.trigger_timestamp,
                            impact_timestamp,
                        )
                    matches = [
                        capture
                        for capture in self._captures
                        if abs(capture.trigger_timestamp - impact_timestamp)
                        <= self.match_tolerance_s
                    ]
                    if matches:
                        selected = min(
                            matches,
                            key=lambda capture: abs(capture.trigger_timestamp - impact_timestamp),
                        )
                        self._captures.remove(selected)
                        return selected

                    matching_capture_active = abs(
                        self._last_edge_timestamp - impact_timestamp
                    ) <= self.match_tolerance_s and (self._capture_active or self._edge_pending)
                    if (
                        time.time() > impact_timestamp + self.match_tolerance_s
                        and not matching_capture_active
                    ):
                        return None

                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._condition.wait(remaining)

    def stop(self) -> None:
        """Drain active capture, stop firmware, then release host resources."""
        if not self._running:
            return
        self._armed = False
        self._running = False
        if self._button is not None:
            self._button.when_pressed = None
            self._button.close()
            self._button = None
        self._events.put_nowait(None)
        if self._worker is not None:
            # Preserve a complete debug dump and its trailing CLI prompt before
            # issuing sensorStop. Closing early strands firmware mid-transfer.
            self._worker.join(timeout=_GRACEFUL_DUMP_SHUTDOWN_S)
            if self._worker.is_alive():
                logger.warning(
                    "[IWR6843] Active dump did not finish within %.1fs; "
                    "forcing serial close (board reset may be required)",
                    _GRACEFUL_DUMP_SHUTDOWN_S,
                )
                self.radar.close()
                self._worker.join(timeout=2.0)
            else:
                # The swings since the last capture: nothing else reads them.
                self._report_near_misses(None)
                self._stop_sensor_and_close()
            self._worker = None
        else:
            self._stop_sensor_and_close()
        logger.info("[IWR6843] Capture monitor stopped")

    def _stop_sensor_and_close(self) -> None:
        """Best-effort firmware stop that never leaks the serial descriptor."""
        try:
            self.radar.stop_sensor()
            logger.info("[IWR6843] Firmware capture stopped and verified inactive")
        except Exception:  # pylint: disable=broad-exception-caught
            logger.warning(
                "[IWR6843] Firmware did not stop cleanly; board reset may be required",
                exc_info=True,
            )
        finally:
            self.radar.close()


__all__ = [
    "FIRMWARE_FEATURES",
    "REQUIRED_FIRMWARE",
    "SELF_TRIGGER_DEFAULT_BIN",
    "DEFAULT_IWR6843_CONFIG",
    "SELF_TRIGGER_DEFAULT_SNR",
    "TEE_BAND_DEFAULT_BINS",
    "TEE_BAND_MAX_BINS",
    "SELF_TRIGGER_OFF_COMMAND",
    "CaptureConfigSummary",
    "IWR6843Capture",
    "IWR6843CaptureMonitor",
    "SelfTriggerConfig",
    "check_first_window_bin",
    "check_host_freeze_wait",
    "host_freeze_config",
    "host_freeze_reach_s",
    "measure_trigger_level",
    "read_capture_config",
    "self_trigger_bin",
    "tee_global_bin",
    "tx_order_from_config",
]
