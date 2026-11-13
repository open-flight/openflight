#!/usr/bin/env python3
"""EXPERIMENTAL impact location, heel-toe and height, over a saved session. Unqualified.

Runs after a session on its recorded clips (a tester session folder, an unzipped
bundle or a bundle ``.zip``) with ``openflight.camera.impact_session``, and writes

  impact_location.csv / .json   one row per clip: impact_offset_mm (+ toe),
                                impact_height_mm (+ up), both 1-sigma
                                uncertainties, the label experimental_unqualified,
                                and the reason whenever a shot or an axis is refused
  overlays/<clip>.png           the analysed frames with mask, placed outline and
                                the reading -- LOOK AT THESE FIRST

With ``--placement`` it runs the D-plane-constrained placement instead
(``openflight.camera.impact_placement``: the category's population-average club at the
shot's face angle and loft, or their labelled priors, placed on the bracket frames by
its toe and sole edges) and writes impact_placement.csv / .json and
overlays/placement_<clip>.png. Same labels, same refusals-by-name, same ``--truth``.

With ``--truth`` (CSV: ``shot_id`` and ``impact_offset_mm`` and/or ``impact_height_mm``,
measured on face photos) it adds agreement per axis: bias, RMS, SD after bias, n,
and how many truths fall inside the reported 1- and 2-sigma.

    uv run python scripts/analysis/impact_location.py SESSION --out OUT_DIR \\
        [--anchors face_centre_anchors.json] [--handedness right|left] [--truth marks.csv]
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from openflight.camera import (  # noqa: E402
    impact_location as il,
    impact_placement as placement,
    impact_session as session,
)

AXES = ("impact_offset_mm", "impact_height_mm")
SIGMAS = {
    "impact_offset_mm": "impact_offset_sigma_mm",
    "impact_height_mm": "impact_height_sigma_mm",
}


def read_truth(path: Path) -> dict[str, dict[str, float]]:
    """``shot_id`` -> {axis: mm} from a CSV with either or both axis columns."""
    truth: dict[str, dict[str, float]] = {}
    with path.open(newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            key = (row.get("shot_id") or "").strip()
            values = {}
            for axis in AXES:
                text = (row.get(axis) or "").strip()
                try:
                    values[axis] = float(text)
                except ValueError:
                    continue
            if key and values:
                truth[key] = values
    return truth


def agreement(
    predicted: list[float], sigmas: list[float | None], truths: list[float]
) -> dict[str, Any]:
    """Nominal agreement; uncertainty_n counts only known sigmas for coverage."""
    count = len(predicted)
    if count == 0:
        return {"n": 0}
    error = np.asarray(predicted) - np.asarray(truths)
    known = np.asarray([s is not None and math.isfinite(s) and s >= 0.0 for s in sigmas])
    known_sigmas = np.asarray([s for s, use in zip(sigmas, known) if use])
    z = np.abs(error[known]) / np.maximum(known_sigmas, 1e-9)
    return {
        "n": count,
        "bias_mm": float(np.mean(error)),
        "rmse_mm": float(np.sqrt(np.mean(error**2))),
        "sd_after_bias_mm": float(np.std(error, ddof=1)) if count > 1 else math.nan,
        "uncertainty_n": int(np.sum(known)),
        "within_1_sigma": float(np.mean(z <= 1.0)) if z.size else None,
        "within_2_sigma": float(np.mean(z <= 2.0)) if z.size else None,
    }


def score(rows: list[dict[str, Any]], truth: dict[str, dict[str, float]]) -> dict[str, Any]:
    """Agreement per axis over the rows that read that axis and have its truth."""
    result: dict[str, Any] = {}
    for axis in AXES:
        status = "status" if axis == "impact_offset_mm" else "height_status"
        paired = [r for r in rows if r.get(status) == "ok" and axis in truth.get(r["shot_id"], {})]
        result[axis] = agreement(
            [r[axis] for r in paired],
            [r[SIGMAS[axis]] for r in paired],
            [truth[r["shot_id"]][axis] for r in paired],
        )
    result["truth_unmatched"] = sorted(set(truth) - {r["shot_id"] for r in rows})
    return result


def build_parser() -> argparse.ArgumentParser:
    """Command-line interface."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("session", type=Path, help="session folder, unzipped bundle or .zip")
    parser.add_argument("--out", type=Path, default=Path("impact_location_out"))
    parser.add_argument("--anchors", type=Path, default=None, help=session.ANCHOR_SCHEMA)
    parser.add_argument("--truth", type=Path, default=None)
    parser.add_argument("--handedness", choices=il.HANDEDNESS, default=None)
    parser.add_argument("--club", default=None, help="override the club for every clip")
    parser.add_argument(
        "--lens-id",
        default=None,
        help="config/lenses.json lens when the session has no lens record",
    )
    parser.add_argument("--club-speed-mps", type=float, default=None)
    parser.add_argument(
        "--range-m", type=float, default=None, help="IWR slant range when the session has none"
    )
    parser.add_argument("--contact-fraction", type=float, default=None)
    parser.add_argument("--ball", type=float, nargs=3, metavar=("X", "Y", "DIAMETER"), default=None)
    parser.add_argument(
        "--face-centre-from-toe-mm",
        type=float,
        default=None,
        help="research override: the heel-toe face centre this far heel-ward of the toe",
    )
    parser.add_argument("--template-scope", choices=("club", "session"), default="club")
    parser.add_argument("--shot", action="append", default=[])
    parser.add_argument("--no-overlays", action="store_true")
    parser.add_argument(
        "--placement",
        action="store_true",
        help="run the D-plane-constrained club placement (impact_placement) instead",
    )
    parser.add_argument(
        "--multiframe-comparison",
        action="store_true",
        help="Include conditional model-clock comparison diagnostics (requires --placement)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Read every clip on both axes, write the report, score it against truth."""
    args = build_parser().parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    root = session.resolve_root(args.session, args.out)
    options = session.Options(
        handedness=args.handedness,
        club=args.club,
        club_speed_mps=args.club_speed_mps,
        range_m=args.range_m,
        contact_fraction=args.contact_fraction,
        ball=tuple(args.ball) if args.ball else None,
        anchors=session.read_anchors(args.anchors),
        face_centre_from_toe_mm=args.face_centre_from_toe_mm,
        shots=tuple(args.shot),
        template_scope=args.template_scope,
        lens_id=args.lens_id,
    )
    overlays = None if args.no_overlays else args.out / "overlays"
    route = placement if args.placement else session
    if args.multiframe_comparison and not args.placement:
        raise ValueError("--multiframe-comparison requires --placement")
    comparison = {"multiframe_comparison": True} if args.multiframe_comparison else {}
    report = route.analyse_session(root, options, overlays=overlays, **comparison)
    if not report["rows"]:
        print(f"no camera clips (frames.npz) under {root}")
        return 1
    if args.truth:
        report["agreement"] = score(report["rows"], read_truth(args.truth))
    written = route.write_report(report, args.out)
    for line in session.summary_lines(report):
        print(line)
    for axis, stats in (report.get("agreement") or {}).items():
        if isinstance(stats, dict) and stats.get("n"):
            coverage = (
                f"{stats['within_1_sigma']:.0%}/{stats['within_2_sigma']:.0%}"
                if stats["uncertainty_n"]
                else "unavailable"
            )
            print(
                f"  {axis}: n={stats['n']} bias {stats['bias_mm']:+.1f} mm "
                f"RMSE {stats['rmse_mm']:.1f} mm, within 1/2 sigma "
                f"{coverage} (uncertainty n={stats['uncertainty_n']})"
            )
    print(f"wrote {written[0]} and {written[1].name}")
    print(json.dumps({"label": il.EXPERIMENTAL_LABEL}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
