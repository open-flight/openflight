"""Runtime boundary joining TI capture to the LCMF estimator."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import time
from copy import deepcopy
from dataclasses import asdict, dataclass, field, replace

from openflight.horizontal_frame import frame_for, to_reported_deg
from openflight.iwr6843.calibration import Calibration
from openflight.iwr6843.club import ClubPathResult, ClubWindowPolicy, estimate_club_path
from openflight.iwr6843.launch_range import (
    CAMERA_PRIOR_SOURCE,
    LaunchRangeEstimate,
    LaunchRangePrior,
    ShotBallRange,
    choose_range_prior,
    estimate_launch_range,
    shot_ball_range,
)
from openflight.iwr6843.lcmf import (
    CHANNEL_SPREAD_MAX_DEG,
    LCMFResult,
    PreparedLCMFCapture,
    estimate_lcmf_v1,
    prepare_lcmf_capture,
)
from openflight.iwr6843.monitor import IWR6843Capture, IWR6843CaptureMonitor
from openflight.iwr6843.partial_dump import (
    PARTIAL_LABEL,
    PartialDumpRecovery,
    recover_partial_dump,
)
from openflight.iwr6843.recovery import (
    RecoveryCandidate,
    find_recovery_candidates,
)

logger = logging.getLogger(__name__)

# The ball estimate's measured tdm_sign_used takes priority; this only
# resolves the TDM sign for the club-path fallback when it is unavailable.
# "auto" has no fixed sign of its own, so it defaults to positive, same as
# this module's own tdm_sign_policy default.
_TDM_SIGN_BY_POLICY = {"positive": 1, "negative": -1, "auto": 1}

# TrackMan holdout tracks centered almost exactly on OPS speed. A larger
# disagreement is unusual enough to justify a bounded alternate-track pass,
# but not enough by itself to choose an angle.
OPS_TRACK_SPEED_TOLERANCE_FRAC = 0.15
OPS_GUIDED_MAX_CANDIDATES = 8
OPS_GUIDED_MIN_LAUNCH_DEG = 2.0
# A launch angle on a range walk the tracker could not separate from a different walk,
# when the OPS-guided pass found no replacement.
TRACK_AMBIGUOUS_STATUS = "accepted_track_ambiguous"
HORIZONTAL_CONFIDENCE_CEILING = 0.95


def horizontal_confidence_from(coherence: float | None) -> float:
    """Normalize HLCMF coherence exactly once for live and replay consumers."""
    if coherence is None:
        return 0.0
    return round(min(HORIZONTAL_CONFIDENCE_CEILING, max(0.0, float(coherence))), 3)


LOW_COHERENCE_HORIZONTAL = "hlcmf_v2_low_coherence"
# Recorded sessions carry the superseded late-flight bearing's label.
LOW_COHERENCE_HORIZONTAL_STATUSES = frozenset(
    {"hlcmf_v1_low_coherence", LOW_COHERENCE_HORIZONTAL, "hlcmf_v3_low_motion_coherence"}
)


def camera_horizontal_input(measurement) -> tuple[float | None, float | None]:
    """Only explicitly accepted, finite horizontal measurements enter camera fusion."""
    if measurement is None or not getattr(measurement, "accepted", False):
        return None, None
    horizontal = getattr(measurement, "horizontal_deg", None)
    confidence = getattr(measurement, "horizontal_confidence", None)
    if (
        horizontal is None
        or confidence is None
        or not math.isfinite(horizontal)
        or not math.isfinite(confidence)
        or getattr(measurement, "horizontal_status", None)
        not in {"hlcmf_v1_accepted", "hlcmf_v2_accepted", "hlcmf_v3_accepted"}
    ):
        return None, None
    return horizontal, horizontal_confidence_from(confidence)


def _ops_candidate_rank(candidate: RecoveryCandidate) -> tuple[float, int, float]:
    """Rank truth-free range walks before the more expensive LCMF pass."""
    return (
        abs(candidate.speed_ratio - 1.0),
        -candidate.track.n_inliers,
        candidate.track.rms_bins,
    )


def _credible_ops_candidates(
    candidates: list[RecoveryCandidate],
) -> list[RecoveryCandidate]:
    """Return a small, deduplicated set of OPS-compatible range walks."""
    credible = [
        candidate
        for candidate in candidates
        if abs(candidate.speed_ratio - 1.0) <= OPS_TRACK_SPEED_TOLERANCE_FRAC
        and candidate.track.n_inliers >= 12
        and candidate.track.rms_bins <= 0.48
        and candidate.track.t_last - candidate.track.t_first >= 0.009
    ]
    credible.sort(key=_ops_candidate_rank)
    selected: list[RecoveryCandidate] = []
    seen: set[tuple[int, int]] = set()
    for candidate in credible:
        # The candidate search emits many nearly identical lines. Keep one representative
        # per approximately 1 mph / 1.5 ms speed-impact cell.
        key = (
            round(candidate.track.speed_mph),
            round(candidate.impact_s / 0.0015),
        )
        if key in seen:
            continue
        seen.add(key)
        selected.append(candidate)
        if len(selected) >= OPS_GUIDED_MAX_CANDIDATES:
            break
    return selected


def _recovery_result_rank(
    candidate: RecoveryCandidate,
    result: LCMFResult,
) -> tuple[bool, float, float, int, float]:
    """Combine OPS agreement with independent spatial-estimator evidence."""
    # A single channel can still be useful (shot 6 on 2026-08-14), but must
    # beat a corroborated candidate by a meaningful OPS-speed margin.
    single_channel_penalty = 0.03 if result.single_channel else 0.0
    spread = float(result.component_std_deg or 0.0)
    return (
        result.single_channel,
        abs(candidate.speed_ratio - 1.0) + single_channel_penalty + 0.01 * min(spread, 8.0),
        candidate.track.rms_bins,
        -result.n_frames,
        -candidate.track.n_inliers,
    )


def _checked_ops_recovery(
    recoveries: list[tuple[RecoveryCandidate, LCMFResult]],
) -> LCMFResult:
    """Withhold when equally corroborated recovery tracks disagree on launch."""
    _candidate, selected = min(recoveries, key=lambda item: _recovery_result_rank(item[0], item[1]))
    peers = [
        (candidate, result)
        for candidate, result in recoveries
        if result.single_channel == selected.single_channel
    ]
    angles = [result.angle_deg for _candidate, result in peers]
    spread = max(angles) - min(angles)
    if spread > CHANNEL_SPREAD_MAX_DEG:
        status = "rejected_ops_guided_angle_ambiguous"
        evidence = selected.range_evidence
        return replace(
            selected,
            status=status,
            angle_deg=None,
            horizontal_deg=None,
            horizontal_raw_deg=None,
            horizontal_confidence=None,
            horizontal_status=None,
            impact_t_s=None,
            range_evidence=replace(evidence, status=status) if evidence is not None else None,
            track_ambiguity={
                "reason": "OPS-compatible tracks give conflicting launch angles",
                "angle_spread_deg": spread,
                "max_spread_deg": CHANNEL_SPREAD_MAX_DEG,
                "candidates": [
                    {
                        "launch_angle_deg": result.angle_deg,
                        "track_speed_mph": result.track_speed_mph,
                        "impact_t_s": result.impact_t_s,
                        "single_channel": result.single_channel,
                        "n_frames": result.n_frames,
                        "scope": candidate.scope,
                        "speed_ratio": candidate.speed_ratio,
                    }
                    for candidate, result in peers
                ],
            },
        )
    status = (
        "accepted_ops_guided_single_channel" if selected.single_channel else "accepted_ops_guided"
    )
    return replace(selected, status=status)


def ops_guided_measurement(
    raw: bytes,
    calibration: Calibration,
    *,
    ball_speed_mph: float,
    club: str | None,
    baseline: LCMFResult,
    prepared: PreparedLCMFCapture,
    net_range_m: float | None,
    tx_order: str,
    tdm_sign_policy: str,
    horizontal_phase_reference_rad: float | None,
) -> LCMFResult:
    """Apply the production OPS-guided alternate-track selection without hardware."""
    if baseline is None or not hasattr(baseline, "track_speed_mph"):
        return baseline
    speed = baseline.track_speed_mph
    sound = baseline.accepted and baseline.tracker_quality != "reject"
    if sound and speed is None:
        return replace(baseline, status="accepted_track_speed_warning")
    speed_error = (
        abs(speed / ball_speed_mph - 1.0)
        if speed is not None and ball_speed_mph > 0.0
        else float("inf")
    )
    # a track the IWR could not tell from a different walk is settled by the OPS speed
    ambiguous = getattr(baseline, "track_ambiguity", None) is not None
    channel_ambiguous = (
        baseline.status == "rejected_channel_ambiguous" and baseline.tracker_quality != "reject"
    )
    if (
        (sound or channel_ambiguous)
        and speed_error <= OPS_TRACK_SPEED_TOLERANCE_FRAC
        and not ambiguous
    ):
        return baseline
    unresolved = (
        TRACK_AMBIGUOUS_STATUS
        if sound and speed_error <= OPS_TRACK_SPEED_TOLERANCE_FRAC
        else "accepted_track_speed_warning"
    )
    try:
        candidates = _credible_ops_candidates(
            find_recovery_candidates(
                raw,
                calibration,
                ball_speed_mph=ball_speed_mph,
                net_range_m=net_range_m,
                prepared=prepared.vertical,
            )
        )
    except Exception as error:  # pylint: disable=broad-exception-caught
        logger.warning("[IWR6843] OPS-guided track search failed: %s", error)
        return replace(baseline, status=unresolved) if sound else baseline
    recoveries: list[tuple[RecoveryCandidate, LCMFResult]] = []
    for candidate in candidates:
        result = estimate_lcmf_v1(
            raw,
            calibration,
            ball_speed_mph=ball_speed_mph,
            club=club,
            net_range_m=net_range_m,
            tx_order=tx_order,
            tdm_sign_policy=tdm_sign_policy,
            horizontal_phase_reference_rad=horizontal_phase_reference_rad,
            track_override=candidate.track,
            track_override_scope=candidate.scope,
            prepared=prepared,
        )
        if (
            result.accepted
            and result.n_frames >= 4
            and result.angle_deg is not None
            and result.angle_deg >= OPS_GUIDED_MIN_LAUNCH_DEG
        ):
            recoveries.append((candidate, result))
    if recoveries:
        return _checked_ops_recovery(recoveries)
    return replace(baseline, status=unresolved) if sound else baseline


@dataclass(frozen=True)
class IWR6843ShotResult:
    """Capture transport result and optional angle measurement."""

    capture: IWR6843Capture | None
    measurement: LCMFResult | None
    club_path: ClubPathResult | None = None
    withheld_reason: str | None = None
    capture_wait_duration_ns: int | None = None
    estimator_analysis_duration_ns: int | None = None
    aggregate_duration_ns: int | None = None
    launch_range: LaunchRangeEstimate | None = None
    ball_range: ShotBallRange | None = None
    # set when the transfer lost bytes: what ``partial_dump`` recovered and what was missing
    partial_recovery: dict | None = None


def _capture_bytes(capture) -> tuple[bytes | None, PartialDumpRecovery | None]:
    """The dump to measure: the whole capture's, else the frames a failed transfer kept."""
    if capture is None:
        return None, None
    if capture.valid and capture.raw is not None:
        return capture.raw, None
    partial_raw = getattr(capture, "partial_raw", None)
    if not partial_raw:
        return None, None
    recovery = recover_partial_dump(partial_raw)
    if recovery.usable:
        logger.info(
            "[IWR6843] Partial capture #%s: %s", capture.sequence, recovery.missing_summary()
        )
        return recovery.raw, recovery
    logger.info("[IWR6843] Partial capture #%s not decoded: %s", capture.sequence, recovery.reason)
    return None, recovery


def _from_partial(estimate: LaunchRangeEstimate, partial: dict | None) -> LaunchRangeEstimate:
    """A launch range made from a partial dump carries its record (and so its label)."""
    return replace(estimate, partial=partial) if partial is not None else estimate


def _labelled_partial(result, partial: PartialDumpRecovery | None):
    """An estimator result from a partial dump says so in its status."""
    if partial is None or result is None or not getattr(result, "status", None):
        return result
    return replace(result, status=f"{result.status}_{PARTIAL_LABEL}")


def process_raw_capture(  # pylint: disable=too-many-arguments,too-many-locals
    raw: bytes,
    calibration: Calibration,
    *,
    ball_speed_mph: float,
    club: str | None,
    club_speed_mph: float | None,
    net_range_m: float | None,
    tx_order: str,
    tdm_sign_policy: str,
    azimuth_offset_deg: float | None,
    horizontal_phase_reference_rad: float | None,
    club_window_policy: ClubWindowPolicy,
    club_impact_correction_s: float,
    prepared: PreparedLCMFCapture | None = None,
) -> tuple[LCMFResult, ClubPathResult | None]:
    """Run the complete production ball and club estimator on frozen bytes."""
    if prepared is None:
        prepared = prepare_lcmf_capture(raw)
    measurement = estimate_lcmf_v1(
        raw,
        calibration,
        ball_speed_mph=ball_speed_mph,
        club=club,
        net_range_m=net_range_m,
        tx_order=tx_order,
        tdm_sign_policy=tdm_sign_policy,
        horizontal_phase_reference_rad=horizontal_phase_reference_rad,
        prepared=prepared,
    )
    measurement = ops_guided_measurement(
        raw,
        calibration,
        ball_speed_mph=ball_speed_mph,
        club=club,
        baseline=measurement,
        prepared=prepared,
        net_range_m=net_range_m,
        tx_order=tx_order,
        tdm_sign_policy=tdm_sign_policy,
        horizontal_phase_reference_rad=horizontal_phase_reference_rad,
    )
    if measurement is not None and getattr(measurement, "horizontal_deg", None) is not None:
        measurement = replace(
            measurement,
            horizontal_deg=float(to_reported_deg(measurement.horizontal_deg, azimuth_offset_deg)),
            horizontal_raw_deg=measurement.horizontal_deg,
            horizontal_frame=frame_for(azimuth_offset_deg),
        )
    if not club_speed_mph:
        return measurement, None
    ball_sign = getattr(measurement, "tdm_sign_used", None)
    fallback = ball_sign not in (-1, 1)
    impact_t_s = getattr(measurement, "impact_t_s", None)
    if impact_t_s is not None:
        impact_t_s += club_impact_correction_s
    policy_sign = _TDM_SIGN_BY_POLICY.get(tdm_sign_policy, 1)
    club_path = estimate_club_path(
        raw,
        calibration,
        ops_club_speed_mph=club_speed_mph,
        impact_t_s=impact_t_s,
        aim_offset_deg=azimuth_offset_deg,
        phase_reference_rad=horizontal_phase_reference_rad,
        tdm_sign=policy_sign if fallback else ball_sign,
        window_policy=club_window_policy,
    )
    club_path.club_anchor_alignment = (
        {"status": "applied", "shift_s": club_impact_correction_s}
        if impact_t_s is not None
        else {"status": "not_applied", "reason": "model impact anchor unavailable"}
    )
    if fallback:
        club_path.status = f"{club_path.status}_tdm_sign_fallback"
    return measurement, club_path


@dataclass
class IWR6843Runtime:
    """Configured TI hardware and estimator state for the server."""

    capture_monitor: IWR6843CaptureMonitor
    calibration: Calibration
    net_range_m: float | None
    tx_order: str = "normal"
    capture_timeout_s: float = 12.0
    # -(target yaw), + when the boresight points right of the target line.
    azimuth_offset_deg: float | None = None
    horizontal_phase_reference_rad: float | None = None
    tdm_sign_policy: str = "positive"
    club_window_policy: ClubWindowPolicy = field(default_factory=ClubWindowPolicy)
    # The ball-derived impact anchor runs ~2 ms late: on the 2026-08-07
    # 55-shot session, the club track's tee-contact error minimized at -2 ms
    # (0.026 m vs 0.035 m uncorrected), independently matching the camera's
    # ball-departure timing. Applied to the club estimators only; the ball
    # pipeline keeps its own anchor.
    club_impact_correction_s: float = -0.002
    calibration_provenance: dict | None = None
    radar_config_provenance: dict | None = None
    # The camera's coarse resting-ball range: a prior only, labelled where used.
    range_prior: LaunchRangePrior | None = None

    def replay_config_snapshot(
        self,
        *,
        ball_speed_mph: float | None = None,
        club: str | None = None,
        club_speed_mph: float | None = None,
        effective_tilt_deg: float | None = None,
        effective_roll_deg: float | None = None,
        tee_range_m: float | None = None,
        ball_at_address: dict | None = None,
        range_prior: LaunchRangePrior | None = None,
        range_prior_rejection: str | None = None,
        ball_reference: dict | None = None,
    ) -> dict:
        """Freeze every primitive needed by the hardware-free estimator."""
        choice = choose_range_prior(range_prior, self.range_prior)
        payload = {
            "range_prior": self.range_prior.to_dict() if self.range_prior else None,
            "schema_version": 1,
            "tee_range_status": (
                "unresolved"
                if getattr(self.calibration, "tee_range_m", None) is None
                else "configured"
            ),
            "net_range_m": self.net_range_m,
            "tx_order": self.tx_order,
            "tdm_sign_policy": self.tdm_sign_policy,
            "azimuth_offset_deg": self.azimuth_offset_deg,
            "horizontal_phase_reference_rad": self.horizontal_phase_reference_rad,
            "club_window_policy": asdict(self.club_window_policy),
            "club_impact_correction_s": self.club_impact_correction_s,
            "source_revision_status": "captured_separately_in_session_runtime_provenance",
            "calibration": self.calibration_provenance,
            "radar_config": self.radar_config_provenance,
            "per_shot_inputs": {
                "ball_speed_mph": ball_speed_mph,
                "club": club,
                "club_speed_mph": club_speed_mph,
                "effective_tilt_deg": effective_tilt_deg,
                "effective_roll_deg": effective_roll_deg,
                "tee_range_m": tee_range_m,
                "ball_at_address": ball_at_address,
                "range_prior": choice.prior.to_dict()
                if choice.prior is not None and not range_prior_rejection
                else None,
            },
        }
        if choice.rejection:
            payload["per_shot_inputs"]["range_prior_choice"] = choice.to_dict()
        if range_prior_rejection:
            payload["per_shot_inputs"]["range_prior_rejection"] = range_prior_rejection
        if ball_reference is not None:
            payload["per_shot_inputs"]["ball_reference"] = ball_reference
        payload = deepcopy(payload)
        encoded = json.dumps(
            payload, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
        return {**payload, "sha256": hashlib.sha256(encoded).hexdigest()}

    def _ops_guided_measurement(  # pylint: disable=too-many-return-statements
        self,
        raw: bytes,
        calibration: Calibration,
        *,
        ball_speed_mph: float,
        club: str | None,
        baseline: LCMFResult,
        prepared: PreparedLCMFCapture,
    ) -> LCMFResult:
        """Replace a suspicious TI range walk with an OPS-compatible one."""
        return ops_guided_measurement(
            raw,
            calibration,
            ball_speed_mph=ball_speed_mph,
            club=club,
            baseline=baseline,
            prepared=prepared,
            net_range_m=self.net_range_m,
            tx_order=self.tx_order,
            tdm_sign_policy=self.tdm_sign_policy,
            horizontal_phase_reference_rad=self.horizontal_phase_reference_rad,
        )

    def process_shot(  # pylint: disable=too-many-arguments
        self,
        *,
        impact_timestamp: float | None,
        ball_speed_mph: float,
        club: str | None,
        club_speed_mph: float | None = None,
        tilt_deg: float | None = None,
        tee_range_m: float | None = None,
        range_prior: LaunchRangePrior | None = None,
        range_prior_rejection: str | None = None,
        roll_deg: float | None = None,
        calibration: Calibration | None = None,
    ) -> IWR6843ShotResult:
        """Match one OPS shot to TI data, range its launch point, and run LCMF.

        Range: the shot's own launch point, else the labelled camera prior, else none.
        The prior is ``range_prior`` (the shot's own look) only when it agrees with the
        setup's ``self.range_prior`` (``launch_range.choose_range_prior``).
        ``roll_deg`` (the unit's verified roll) turns the board about its boresight.
        ``calibration`` is the shot's own (its radar and ball heights, from where its own
        ball was found); the session's stands in when a shot brings none and is never
        rewritten by a shot.
        """
        process_started_ns = time.monotonic_ns()
        capture = self.capture_monitor.capture_for_shot(
            impact_timestamp,
            timeout_s=self.capture_timeout_s,
        )
        capture_returned_ns = time.monotonic_ns()
        raw, partial = _capture_bytes(capture)
        partial_record = partial.to_dict() if partial is not None else None

        launch_range: LaunchRangeEstimate | None = None
        ball_range: ShotBallRange | None = None

        def result(
            *,
            measurement: LCMFResult | None,
            club_path: ClubPathResult | None = None,
            withheld_reason: str | None = None,
            estimator_analysis_duration_ns: int | None = None,
        ) -> IWR6843ShotResult:
            return IWR6843ShotResult(
                capture=capture,
                measurement=measurement,
                club_path=club_path,
                withheld_reason=withheld_reason,
                capture_wait_duration_ns=capture_returned_ns - process_started_ns,
                estimator_analysis_duration_ns=estimator_analysis_duration_ns,
                aggregate_duration_ns=time.monotonic_ns() - process_started_ns,
                launch_range=launch_range,
                ball_range=ball_range,
                partial_recovery=partial_record,
            )

        if raw is None:
            return result(measurement=None)
        shot_calibration = calibration if calibration is not None else self.calibration
        if tilt_deg is not None:
            shot_calibration = replace(shot_calibration, tilt_rad=math.radians(tilt_deg))
        if roll_deg is not None:
            shot_calibration = replace(shot_calibration, roll_rad=math.radians(roll_deg))
        if tee_range_m is not None:
            shot_calibration = replace(shot_calibration, tee_range_m=float(tee_range_m))
        prepared = None
        if hasattr(shot_calibration, "tee_range_m"):
            # the shot's own look only when it agrees with the setup prior
            choice = choose_range_prior(range_prior, self.range_prior)
            prior = None if range_prior_rejection else choice.prior
            try:
                prepared = prepare_lcmf_capture(raw)
            except (ValueError, IndexError) as error:
                launch_range = LaunchRangeEstimate(
                    status="not_measured",
                    reason=f"the capture could not be decoded: {error}",
                    prior=prior,
                )
            else:
                launch_range = _from_partial(
                    self._launch_range(
                        prepared,
                        shot_calibration,
                        ball_speed_mph=ball_speed_mph,
                        club_speed_mph=club_speed_mph,
                        prior=prior,
                    ),
                    partial_record,
                )
            if range_prior_rejection:
                launch_range = replace(
                    launch_range,
                    reason="; ".join(filter(None, (launch_range.reason, range_prior_rejection))),
                )
            configured = shot_calibration.tee_range_m
            if configured is not None:
                ball_range = ShotBallRange(
                    range_m=float(configured),
                    uncertainty_m=float(getattr(shot_calibration, "tee_range_uncertainty_m", 0.0)),
                    source="configured_tee",
                    label="measured",
                    reason="a fixed range set in code (not used by the kiosk)",
                )
            else:
                ball_range = shot_ball_range(launch_range, prior)
                if choice.rejection and ball_range.source == CAMERA_PRIOR_SOURCE:
                    ball_range = replace(ball_range, reason=f"{ball_range.reason}; {choice.reason}")
                if ball_range.range_m is not None:
                    shot_calibration = replace(
                        shot_calibration,
                        tee_range_m=float(ball_range.range_m),
                        tee_range_uncertainty_m=float(ball_range.uncertainty_m or 0.0),
                    )
        if getattr(shot_calibration, "tee_range_m", 1.0) is None:
            return result(
                measurement=None,
                withheld_reason="tee_range_unresolved",
            )
        analysis_started_ns = time.monotonic_ns()
        measurement, club_path = process_raw_capture(
            raw,
            shot_calibration,
            ball_speed_mph=ball_speed_mph,
            club=club,
            club_speed_mph=club_speed_mph,
            net_range_m=self.net_range_m,
            tx_order=self.tx_order,
            tdm_sign_policy=self.tdm_sign_policy,
            azimuth_offset_deg=self.azimuth_offset_deg,
            horizontal_phase_reference_rad=self.horizontal_phase_reference_rad,
            club_window_policy=self.club_window_policy,
            club_impact_correction_s=self.club_impact_correction_s,
            prepared=prepared,
        )
        analysis_completed_ns = time.monotonic_ns()
        return result(
            measurement=_labelled_partial(measurement, partial),
            club_path=_labelled_partial(club_path, partial),
            estimator_analysis_duration_ns=analysis_completed_ns - analysis_started_ns,
        )

    def _launch_range(
        self,
        prepared: PreparedLCMFCapture,
        calibration: Calibration,
        *,
        ball_speed_mph: float,
        club_speed_mph: float | None,
        prior: LaunchRangePrior | None,
    ) -> LaunchRangeEstimate:
        """This shot's launch point; an estimator failure is a reason, never a lost shot."""
        try:
            return estimate_launch_range(
                prepared.vertical,
                ball_speed_mph=ball_speed_mph,
                club_speed_mph=club_speed_mph,
                prior=prior,
                net_range_m=self.net_range_m,
                range_bias_m=float(getattr(calibration, "range_bias_m", 0.0) or 0.0),
            )
        except Exception as error:  # pylint: disable=broad-exception-caught
            logger.warning("[IWR6843] launch-point range failed: %s", error)
            return LaunchRangeEstimate(
                status="not_measured",
                reason=f"the launch-point estimator failed: {error}",
                prior=prior,
            )

    def stop(self) -> None:
        """Release TI hardware."""
        self.capture_monitor.stop()


__all__ = [
    "IWR6843Runtime",
    "IWR6843ShotResult",
    "ops_guided_measurement",
    "process_raw_capture",
    "horizontal_confidence_from",
    "camera_horizontal_input",
]
