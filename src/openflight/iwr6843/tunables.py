"""Firmware config constants a sweep may override, and how they reach the C configs.

Each entry names a field of one of the ``*_cfg_t`` structs the replay builds
from the C ``*_cfg_defaults()``. The defaults are never copied here: they are
read from the firmware (``read_defaults``), so the C stays the one source.
"""

from __future__ import annotations

import ctypes
import math
from collections.abc import Mapping
from dataclasses import dataclass

from openflight.iwr6843 import firmware_host as fw


@dataclass(frozen=True)
class Tunable:
    """One overridable constant and the box a sweep may search."""

    root: str  # "trig", "club", "fit", "impact", "leave", "ball" or "scan": its config
    path: str  # dotted field path inside that config
    kind: str  # "int" or "float"
    low: float
    high: float
    step: float
    # One line for the docs table (docs/reference/constants.md); every
    # registered constant has one (test_every_tunable_has_a_one_line_doc).
    doc: str = ""

    @property
    def name(self) -> str:
        """``root.path``: how overrides and reports name it."""
        return f"{self.root}.{self.path}"


# One registry row, positional so the table below reads as columns.
def _t(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    root: str, path: str, kind: str, low: float, high: float, step: float, doc: str
) -> Tunable:
    return Tunable(root, path, kind, low, high, step, doc)


# fmt: off
TUNABLES: tuple[Tunable, ...] = (
    _t("trig", "approachBins", "int", 4, 24, 2,
       "Bins short of the aim the self-trigger watches for the club coming in."),
    _t("trig", "pastBins", "int", 1, 8, 1,
       "Bins past the aim it also watches."),
    _t("club", "gateBins", "float", 1.0, 6.0, 0.5,
       "Club track: association gate around the predicted bin."),
    _t("club", "maxMisses", "int", 0, 5, 1,
       "Club track: frames coasted on the prediction before the track is dropped."),
    _t("club", "minConfidence", "float", 0.0, 0.8, 0.1,
       "Club track: least confidence a target needs to start a track."),
    _t("club", "minAcquireDopplerMps", "float", 0.0, 4.0, 0.5,
       "Acquisition prefers a target whose aliased Doppler reads at least this; a body standing "
       "in the lane reads under 1 m/s. 0: no preference."),
    _t("club", "maxSameBinPoints", "int", 1, 5, 1,
       "After impact, one consecutive point more than this in one bin releases the track: a hand "
       "or body, not the club. 0: off."),
    _t("club", "approachMaxSameBinPoints", "int", 1, 5, 1,
       "Before impact the same rule, stricter: the club never holds a bin for two points. 0: off."),
    _t("club", "standingFrames", "int", 0, 6, 1,
       "A return that has stood in its bin this many frames is never a club candidate. 0: off."),
    # The club "kf.*" constants affect only the replay/viewer reconstruction; the board
    # does not run the club filter.
    _t("club", "kf.accelSigmaMps2", "float", 100.0, 5000.0, 100.0,
       "Club reconstruction (replay and viewer only, not run on the board): acceleration process "
       "noise."),
    _t("club", "kf.rangeSigmaM", "float", 0.005, 0.1, 0.005,
       "Club reconstruction: one range measurement's error."),
    _t("club", "kf.angleSigmaRad", "float", 0.02, 0.6, 0.02,
       "Club reconstruction: one angle's error at full angle confidence."),
    _t("club", "kf.chi2Gate", "float", 2.0, 20.0, 1.0,
       "Club reconstruction: gate on an angle pair's innovation (2 degrees of freedom)."),
    _t("club", "acquireMinStepBins", "float", 0.25, 2.0, 0.25,
       "Candidate acquisition: a track starts only when a later target steps on from a candidate "
       "by at least this many bins a frame ..."),
    _t("club", "acquireMaxStepBins", "float", 0.0, 6.0, 0.5,
       "... and at most this many. 0 (off): take the best target of one frame."),
    _t("club", "acquireDopplerTolMps", "float", 1.0, 9.0, 1.0,
       "... with an aliased Doppler this close to the candidate's. 9, half the alias span: any."),
    _t("club", "acquireMinConfidence", "float", 0.0, 0.4, 0.05,
       "... from a candidate at least this confident."),
    _t("club", "acquireExpectedStepBins", "float", 1.0, 3.5, 0.25,
       "Of several confirming pairs, the one whose step per frame is nearest this."),
    _t("ball", "minDepartureMps", "float", 5.0, 25.0, 2.5,
       "Ball track: range rate the second point must show, and the speed the stall rule expects."),
    _t("ball", "originGateBins", "float", 2.0, 16.0, 2.0,
       "Ball track: acquire within this many bins beyond the ball's origin ..."),
    _t("ball", "minDepartureBins", "float", 0.5, 3.0, 0.5,
       "... and at least this many beyond it: the impact echo and the resting club sit at the "
       "origin."),
    _t("ball", "launchPoints", "int", 3, 10, 1,
       "Earliest ball points fitted for the launch speed."),
    # #429: a confirmed track that stops moving away is a still return (0: off).
    _t("ball", "stallFrames", "int", 0, 4, 1,
       "A confirmed ball track whose newest point is not a ball's distance beyond the point this "
       "many back is a still return and is dropped (#429). 0: off."),
    _t("ball", "stallToleranceBins", "float", 0.0, 1.5, 0.25,
       "Slack on that distance."),
    _t("ball", "launchHeadTolBins", "float", 0.0, 3.0, 0.25,
       "The launch speed skips the track's oldest points while each is more than this many "
       "bins off the line through the next launchPoints points, and the track drops such a "
       "point once all launchPoints follow it. 0: off."),
    _t("ball", "core.gateBins", "float", 2.0, 12.0, 1.0,
       "Ball track: association gate around the predicted bin."),
    _t("ball", "core.maxMisses", "int", 0, 4, 1,
       "Ball track: frames coasted before the track is lost."),
    _t("ball", "hyps.spawnBehindM", "float", 0.0, 0.2, 0.025,
       "Ball hypotheses: a hypothesis may start from the origin less this ..."),
    _t("ball", "hyps.spawnBeyondM", "float", 0.2, 0.75, 0.05,
       "... to the origin plus this (plus the top speed times the time since the gate)."),
    _t("ball", "hyps.gateM", "float", 0.025, 0.15, 0.025,
       "Ball hypotheses: association half-width at zero elapsed time ..."),
    _t("ball", "hyps.gateMps", "float", 2.0, 16.0, 2.0,
       "... growing by this speed uncertainty over the gap."),
    _t("ball", "hyps.coastUs", "int", 0, 12000, 3000,
       "Ball hypotheses: longest a hypothesis goes without a point ..."),
    _t("ball", "hyps.impactCoastUs", "int", 6000, 30000, 3000,
       "... or this long while its newest point is near the tee, where the club hides the ball."),
    _t("ball", "hyps.classifyPoints", "int", 2, 8, 1,
       "Ball hypotheses: points before a hypothesis may be the ball."),
    _t("ball", "hyps.maxResidualBins", "float", 0.25, 2.5, 0.25,
       "Ball hypotheses: largest RMS about the fitted line."),
    _t("ball", "hyps.dopplerToleranceMps", "float", 1.0, 6.0, 0.5,
       "Ball hypotheses: a point agrees when its Doppler is this close to the line's rate."),
    _t("ball", "hyps.fastSupportFraction", "float", 0.3, 0.9, 0.05,
       "Fastest-credible rule: a faster hypothesis with at least this fraction of the best one's "
       "points beats a slow winner."),
    _t("ball", "fit.angleSigmaRad", "float", 0.02, 0.6, 0.02,
       "Ball fit: one point's angle scatter."),
    _t("ball", "fit.gateK", "float", 1.0, 5.0, 0.25,
       "Ball fit: a point further than gateK times angleSigmaRad from the fitted direction is "
       "rejected."),
    _t("ball", "fit.minAccepted", "int", 3, 8, 1,
       "Ball fit: fewer kept angles gives no direction (the firmware clamps it to at least 3)."),
    _t("ball", "fit.maxAngleSigmaRad", "float", 0.01, 0.2, 0.01,
       "Ball fit: a VLA 1-sigma beyond this is uncertain, no direction; the HLA is reported "
       "only when its own 1-sigma is inside it too."),
    _t("ball", "fit.maxRmsRad", "float", 0.05, 0.6, 0.05,
       "Ball fit: kept points' RMS beyond this is scatter, no direction."),
    _t("ball", "fit.vlaMinRad", "float", -0.2, 0.0, 0.01,
       "Ball fit: the lowest vertical launch searched, just under level. A steeper dive puts "
       "the ball under the floor, where its mirror image fits a low launch better than the "
       "launch itself."),
    # The firmware's trackCfg fitGeom limits (L3_FIT_GEOM_MIN_M/MAX_M): a
    # recessed antenna sits ~0.05 m up, a ball on the floor 0.021 m.
    _t("ball", "fit.radarHeightM", "float", 0.02, 0.6, 0.01,
       "Ball fit: antenna centre above the floor. The board takes it at runtime (`trackCfg "
       "fitGeom`)."),
    _t("ball", "fit.teeBallHeightM", "float", 0.02, 0.6, 0.01,
       "Ball fit: ball centre above the floor at rest (`trackCfg fitGeom`)."),
    _t("fit", "fitPoints", "int", 3, 8, 1,
       "Impact fit: points nearest the tee band fitted per track."),
    _t("fit", "minPoints", "int", 2, 5, 1,
       "Impact fit: fewer points and that track gives no estimate."),
    _t("fit", "ballMinMps", "float", 5.0, 30.0, 2.5,
       "Impact fit: slowest ball-out line accepted."),
    _t("fit", "clutterSigmas", "float", 0.0, 8.0, 0.5,
       "Before impact, drop a club target that does not beat its bin's clutter by this many "
       "spreads. 0: off."),
    # #426: what the two fire rules need before they fire.
    _t("impact", "minPoints", "int", 3, 6, 1,
       "Range rules (crossing and end): club points the club-in line needs before either may "
       "fire. The board takes it at runtime (`trackCfg impact`)."),
    _t("leave", "confirmFrames", "int", 0, 6, 1,
       "Leave rule: frames after the ball's first step in which it must be seen again on its "
       "line. 0: fire on the step."),
    _t("leave", "confirmHits", "int", 0, 2, 1,
       "... in this many of them."),
    _t("leave", "confirmBins", "float", 0.5, 3.0, 0.25,
       "... within this many bins of the line."),
    _t("leave", "confirmSnr", "float", 2.0, 8.0, 0.5,
       "Leave rule: on those frames a return counts at this many times the median beyond the "
       "band (6 for the first two)."),
    # The scan plan with the tee band on (l3_scan.h): the bins a post-impact
    # frame scores. Each bin costs R4F time (~73 us on 2026-09-30's triggerLog).
    _t("scan", "postBins", "int", 4, 48, 2,
       "After impact, bins scored following the ball (each costs about 73 µs of R4F time)."),
    _t("scan", "postBehindBins", "int", 0, 8, 1,
       "The ball's window starts this many bins short of it."),
    _t("scan", "postClubBins", "int", 0, 16, 2,
       "After impact, bins scored following the club."),
)
# fmt: on
BY_NAME: dict[str, Tunable] = {t.name: t for t in TUNABLES}

_DEFAULTS_FN = {
    "trig": ("l3_trig_cfg_defaults", fw.TrigCfg),
    "club": ("l3_track_cfg_defaults", fw.TrackCfg),
    "fit": ("l3_impact_fit_cfg_defaults", fw.ImpactFitCfg),
    "impact": ("l3_impact_cfg_defaults", fw.ImpactCfg),
    "leave": ("l3_leave_cfg_defaults", fw.LeaveCfg),
    "ball": ("l3_ball_track_cfg_defaults", fw.BallTrackCfg),
    "scan": ("l3_scan_cfg_defaults", fw.ScanCfg),
}


def check_overrides(overrides: Mapping[str, float]) -> None:
    """Refuse unknown constants and values outside the registry's bounds."""
    unknown = sorted(set(overrides) - set(BY_NAME))
    if unknown:
        raise ValueError(f"unknown constants {unknown}; known: {sorted(BY_NAME)}")
    for name, value in overrides.items():
        t = BY_NAME[name]
        if not (isinstance(value, (int, float)) and math.isfinite(value)):
            raise ValueError(f"{name}: {value!r} is not a finite number")
        if not t.low <= value <= t.high:
            raise ValueError(f"{name}: {value} outside {t.low}..{t.high}")


def _field_owner(cfg: ctypes.Structure, path: str) -> tuple[ctypes.Structure, str]:
    *parents, leaf = path.split(".")
    for name in parents:
        cfg = getattr(cfg, name)
    return cfg, leaf


def apply_overrides(overrides: Mapping[str, float], root: str, cfg: ctypes.Structure) -> None:
    """Write the overrides that belong to ``root`` into ``cfg``; integer fields round."""
    for name, value in overrides.items():
        t = BY_NAME.get(name)
        if t is None or t.root != root:
            continue
        owner, leaf = _field_owner(cfg, t.path)
        setattr(owner, leaf, int(round(value)) if t.kind == "int" else float(value))


def read_defaults(lib: ctypes.CDLL) -> dict[str, float]:
    """Every registered constant's firmware default, read from the C ``*_cfg_defaults``."""
    configs = {}
    for root, (function, struct) in _DEFAULTS_FN.items():
        cfg = struct()
        getattr(lib, function)(ctypes.byref(cfg))
        configs[root] = cfg
    out = {}
    for t in TUNABLES:
        owner, leaf = _field_owner(configs[t.root], t.path)
        out[t.name] = float(getattr(owner, leaf))
    return out


DOCS_BEGIN = "<!-- tunables:begin (uv run python -m openflight.iwr6843.tunables --docs) -->"
DOCS_END = "<!-- tunables:end -->"
_ROOT_TITLES = {
    "trig": "Self-trigger (`l3_trigger`)",
    "club": "Club track (`l3_club_track`)",
    "ball": "Ball track, hypotheses and fit (`l3_ball_track`, `l3_ball_hyp`, `l3_ball_fit`)",
    "fit": "Impact fit (`l3_impact_fit`)",
    "impact": "Range rules (`l3_impact`)",
    "leave": "Leave rule (`l3_leave`)",
    "scan": "Post-impact scan (`l3_scan`)",
}


def _number(value: float, kind: str) -> str:
    return str(int(round(value))) if kind == "int" else f"{value:.4g}"


def _default_text(t: Tunable, value: float) -> str:
    text = _number(value, t.kind)
    if t.path.endswith("Rad"):
        text += f" ({math.degrees(value):.4g}°)"
    return text


def docs_table(defaults: Mapping[str, float]) -> str:
    """The docs table, one per config, from the registry and the firmware's defaults."""
    out = []
    for root, title in _ROOT_TITLES.items():
        out += [
            f"### {title}",
            "",
            "| Constant | Default | Sweep | What it does |",
            "| --- | --- | --- | --- |",
        ]
        for t in TUNABLES:
            if t.root != root:
                continue
            low, high, step = (_number(v, t.kind) for v in (t.low, t.high, t.step))
            sweep = f"{low}–{high}, step {step}"
            out.append(f"| `{t.name}` | {_default_text(t, defaults[t.name])} | {sweep} | {t.doc} |")
        out.append("")
    return "\n".join(out)


def replace_docs_block(text: str, table: str) -> str:
    """``text`` with the block between DOCS_BEGIN and DOCS_END set to ``table``."""
    head, sep, rest = text.partition(DOCS_BEGIN)
    if not sep or DOCS_END not in rest:
        raise ValueError("the tunables markers are missing")
    return head + DOCS_BEGIN + "\n\n" + table + "\n" + DOCS_END + rest.partition(DOCS_END)[2]


def main(argv: list[str] | None = None) -> int:
    """``--docs``: rewrite the table in docs/reference/constants.md from the firmware."""
    import argparse  # pylint: disable=import-outside-toplevel
    from pathlib import Path  # pylint: disable=import-outside-toplevel

    from openflight.iwr6843 import firmware_replay  # pylint: disable=import-outside-toplevel

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--docs", action="store_true", help="rewrite the docs table")
    args = parser.parse_args(argv)
    table = docs_table(read_defaults(firmware_replay._default_library()))  # pylint: disable=protected-access
    if not args.docs:
        print(table)
        return 0
    path = Path(__file__).resolve().parents[3] / "docs" / "reference" / "constants.md"
    path.write_bytes(replace_docs_block(path.read_text(encoding="utf-8"), table).encode("utf-8"))
    print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
