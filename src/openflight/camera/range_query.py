"""Checked camera depth queries against declared range evidence support."""

import math
from numbers import Integral

from openflight.iwr6843.club import ClubRangeEvidence
from openflight.iwr6843.lcmf import BallRangeEvidence
from openflight.iwr6843.tracking import BallTrack, Geometry, accepted_range_evidence


class CameraRangeQuery:
    """Keep capture support separate from fitted support and contact-relative models."""

    def __init__(self, evidence):
        self.evidence = evidence
        self.diagnostics = {"queries": []}

    def relative(self, offset_s):
        """Map a camera contact-relative time without trusting the evidence anchor."""
        try:
            time_s = float(self.evidence.impact_t_s) + float(offset_s)
        except (ValueError, TypeError, AttributeError, OverflowError):
            time_s = float("nan")
        return self(time_s)

    def __call__(self, time_s):
        # Local import avoids ball_flight's contact-helper dependency on club_delivery.
        from openflight.camera.ball_flight import LocatedTeeRangeEvidence

        row = {}
        try:
            query = float(time_s)
            if not math.isfinite(query):
                raise ValueError("nonfinite range query")
            row["time_s"] = query
            evidence = self.evidence
            if accepted_range_evidence(evidence) is None:
                raise ValueError("range evidence is not accepted")
            if not isinstance(evidence.track, BallTrack):
                raise ValueError("range evidence has no fitted track")
            if isinstance(evidence, LocatedTeeRangeEvidence):
                row["support"] = "located_tee_model"
            elif isinstance(evidence, (BallRangeEvidence, ClubRangeEvidence)) and isinstance(
                evidence.geometry, Geometry
            ):
                geometry = evidence.geometry
                if isinstance(geometry.n_frames, bool) or not isinstance(
                    geometry.n_frames, Integral
                ):
                    raise ValueError("invalid range frame count")
                period = float(geometry.frame_period_s)
                offsets = geometry.frame_time_offsets_s
                if offsets is not None and (
                    len(offsets) != geometry.n_frames
                    or not all(math.isfinite(float(v)) for v in offsets)
                    or offsets[0] != 0
                    or any(b <= a for a, b in zip(offsets, offsets[1:]))
                ):
                    raise ValueError("malformed range frame offsets")
                duration = float(geometry.capture_duration_s)
                first, last = float(evidence.track.t_first), float(evidence.track.t_last)
                if not all(math.isfinite(v) for v in (duration, period, first, last)) or not (
                    duration > 0
                    and period > 0
                    and evidence.geometry.n_frames > 0
                    and 0 <= first <= last <= duration
                ):
                    raise ValueError("malformed range support")
                self.diagnostics["capture_support_s"] = [0.0, duration]
                self.diagnostics["fit_support_s"] = [first, last]
                if not 0 <= query <= duration:
                    raise ValueError("range query outside declared IWR capture")
                row["support"] = "within_fit" if first <= query <= last else "capture_extrapolation"
            else:
                raise ValueError("range evidence has no declared capture support")
            resolution = float(evidence.geometry.range_res_m)
            if not math.isfinite(resolution) or resolution <= 0:
                raise ValueError("invalid range resolution")
            # the walk's own range is apparent; the true range is less by the board's
            # range bias (a located tee's evidence is true already and carries none)
            bias = float(getattr(evidence, "range_bias_m", 0.0) or 0.0)
            row["range_bias_m"] = bias
            value = float(evidence.track.range_at(query, resolution)) - bias
            if not math.isfinite(value) or value <= 0:
                raise ValueError("invalid range result")
        except (ValueError, TypeError, AttributeError, ArithmeticError, IndexError) as exc:
            row["refusal"] = str(exc)
            value = None
        if row not in self.diagnostics["queries"]:
            self.diagnostics["queries"].append(row)
        return value
