#!/usr/bin/env python3
"""Score the #425 no-ball verdict (openflight.iwr6843.outward_line) on recorded dumps.

    uv run python scripts/analysis/no_ball_replay.py DIR [DIR ...] [--threshold DB] [--list]

Truth per dump, the first that exists:
  label   a reviewed ``.labels.json`` with ball points (real shot) or without;
  log     the session log's OPS shot for the dump (a shot), or no shot at all.
A ``no_ball`` from the radar keeps the shot when the OPS ball speed fits its
club speed (smash 1.0-2.4) or is under 15 m/s, as the kiosk would. Prints counts; changes nothing.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

import numpy as np

from openflight.iwr6843.dump import parse_dump
from openflight.iwr6843.dump_viewer import (
    ViewerOptions,
    bin_width_m,
    frame_maps,
    session_context,
    tee_bin_for,
)
from openflight.iwr6843.outward_line import (
    OutwardLineCfg,
    best_outward_line,
    no_ball,
    ops_ball_fits,
)

MPH = 0.44704


def truth(path: Path, ctx: dict) -> tuple[str | None, str]:
    """(``ball`` / ``no_ball`` / None, its source)."""
    label = path.with_name(path.name + ".labels.json")
    if label.exists():
        data = json.loads(label.read_text(encoding="utf-8"))
        return ("ball" if (data.get("ball") or {}).get("points") else "no_ball"), "label"
    if not ctx.get("session_file"):
        return None, "none"
    return ("no_ball" if ctx.get("ball_speed_mph") is None else "ball"), "log"


def score(path: Path, cfg: OutwardLineCfg) -> dict:
    """One dump: the radar's verdict, the OPS fallback and the truth."""
    ctx = session_context(path) or {}
    tee = tee_bin_for(ViewerOptions.from_mapping(ctx.get("defaults") or {}))
    meta, cube = parse_dump(path.read_bytes())
    maps = frame_maps(meta, cube)
    period_s = float(meta.get("frame_period_us") or 0) * 1e-6
    line = best_outward_line(
        np.array(maps["mti_db"], dtype=float), int(maps["bin0"]), tee, period_s, bin_width_m(), cfg
    )
    shot = ctx.get("shot") or {}
    ball = ctx.get("ball_speed_mph")
    club = shot.get("club_speed_mph")
    radar_no_ball = no_ball(line, cfg)
    ops_fits = ops_ball_fits(ball and ball * MPH, club and club * MPH)
    want, source = truth(path, ctx)
    return {
        "dump": path.name,
        "truth": want,
        "source": source,
        "score_db": line.score_db,
        "radar": "no_ball" if radar_no_ball else "ball",
        "kiosk": "no_ball" if radar_no_ball and not ops_fits else "ball",
        "ops_mps": None if ball is None else ball * MPH,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument("dirs", nargs="+", type=Path)
    parser.add_argument("--threshold", type=float, default=OutwardLineCfg().threshold_db)
    parser.add_argument("--list", action="store_true", help="list each real shot called no_ball")
    args = parser.parse_args(argv)
    cfg = OutwardLineCfg(threshold_db=args.threshold)
    for directory in args.dirs:
        rows = [score(p, cfg) for p in sorted(directory.rglob("*.l3dump"))]
        counts = Counter((r["source"], r["truth"], r["radar"], r["kiosk"]) for r in rows)
        print(f"== {directory.name} ({len(rows)} dumps, threshold {cfg.threshold_db} dB)")
        for (source, want, radar, kiosk), n in sorted(counts.items(), key=str):
            print(f"  truth {want!s:8s} ({source:5s})  radar {radar:8s} kiosk {kiosk:8s} {n:4d}")
        if args.list:
            for r in rows:
                if r["truth"] == "ball" and r["kiosk"] == "no_ball":
                    ops = "-" if r["ops_mps"] is None else f"{r['ops_mps']:.1f} m/s"
                    print(
                        f"    real shot called no_ball: {r['dump']} ({r['source']}, OPS {ops}, score {r['score_db']:.2f})"
                    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
