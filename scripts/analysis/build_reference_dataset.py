#!/usr/bin/env python3
"""Turn a shared session and its TrackMan export into a labelled dataset.

Pairs every OpenFlight shot with its TrackMan shot (see
``openflight.iwr6843.reference_build``) and writes one capture and one
sidecar per paired shot, ready for ``reference_validation.py``.

Usage::

    uv run python scripts/analysis/build_reference_dataset.py \\
        --sessions session_20261210_*.jsonl --dumps ./l3dumps \\
        --trackman swingsync-2026-12-10.csv --manifest manifest_20261210_200314.json \\
        --out ~/datasets/swisscanuck_2026-12-10
    uv run python scripts/analysis/reference_validation.py ~/datasets/swisscanuck_2026-12-10 --logged

Older logs (firmware 1.0.3 and before) have no manifest: leave ``--manifest``
out and name the image with ``--firmware``.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from openflight.iwr6843 import reference_build as rb


def main(argv: list[str] | None = None) -> int:
    """Build the dataset and print how the pairing went; 1 if nothing was written."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", maxsplit=1)[0])
    parser.add_argument(
        "--sessions", nargs="+", required=True, type=Path, help="session JSONL logs"
    )
    parser.add_argument(
        "--dumps", required=True, type=Path, help="folder holding the .l3dump files"
    )
    parser.add_argument("--trackman", required=True, type=Path, help="SwingSync TrackMan CSV")
    parser.add_argument("--out", required=True, type=Path, help="dataset folder to write")
    parser.add_argument("--manifest", type=Path, help="the kiosk's setup manifest JSON")
    parser.add_argument("--firmware", default="unknown", help="firmware image, if no manifest")
    parser.add_argument("--source", default="", help="where the session came from, for the notes")
    parser.add_argument("--match-window-s", type=float, default=rb.DEFAULT_MATCH_WINDOW_S)
    args = parser.parse_args(argv)

    setup = None
    if args.manifest is not None:
        setup = rb.Setup.from_manifest(json.loads(args.manifest.read_text(encoding="utf-8")))
    report = rb.build_dataset(
        args.sessions,
        args.dumps,
        args.trackman,
        args.out,
        setup=setup,
        firmware=args.firmware,
        source=args.source or args.out.name,
        match_window_s=args.match_window_s,
    )
    pairing = report.pairing
    print(
        f"{len(pairing.pairs)} shots paired (clock offset {pairing.offset_s:+.1f} s); "
        f"{len(report.written)} written to {args.out}"
    )
    print(
        f"unpaired: {len(pairing.unpaired_session)} OpenFlight, "
        f"{len(pairing.unpaired_trackman)} TrackMan; {len(report.no_capture)} paired without a dump"
    )
    return 0 if report.written else 1


if __name__ == "__main__":
    sys.exit(main())
