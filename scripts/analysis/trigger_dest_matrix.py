#!/usr/bin/env python3
"""Replay every dump with the self-trigger aimed at candidate bins (#386).

Each setting is a column: a function from one dump to the ``ReplayConfig``
the firmware replay (``openflight.iwr6843.firmware_replay``) runs it with.
Part A's columns aim the trigger relative to where the radar sees the ball:

* ``kiosk``: the bin the kiosk sent (the session's ``triggerCfg``), or, with
  no tape on record, tape bin + 2 (lead 2, offset 0.2 m = 4 bins) from the
  ball less the measured range offset (``--range-offset-bins``, step 1);
* ``ball-2``, ``ball-1``: the radar's ball less 2 or 1 bins, offset 0;
* ``ball+0``: the ball itself, what ``--iwr6843-ball-detector follow`` aims
  at today.

Corpora (``--corpus``), each with the bias it brings:

* ``recordings``: the repo's labelled dumps (``tests/radar/recordings``,
  ``golfer_2026-09``). Sound-frozen: they show misses, never a false fire on
  a shot; the golfer folder's empty captures are the non-shots. The ball is
  the first labelled ball point (the launch), as the replay test takes it:
  up to a bin past the resting ball.
* ``--session NAME=DIR[@TAPE_M]``: live self-trigger sessions (folders of
  dumps beside their session log), e.g. Max's 2026-12-03 and Mathijs's
  2026-12-04 range sessions. Only shots the live setting fired on, starting
  ~18 ms before that fire. A dump the log tied to an accepted shot is a
  shot; the rest are "no OPS shot" (non-shots, and any ball the OPS
  missed). The ball is step 1's estimate per dump, else the session median,
  else tape bin + the range offset.
* ``studio``: Hugo's 2026-11-01 studio session (``raw/iwr6843`` and the
  report's ``captures_20261101.json``). Live fires, and most dumps start
  13-29 ms after impact, so an early fire cannot show; no resting ball, so
  the ball is tape bin + the range offset (assumed, not measured).

No dump has a 1.0.5 fire record yet, so every replay starts cold.

Metrics per setting: fired, fire minus the refined impact (the impact fit's
fusion after the fire), within +/-2 ms, early (< -2 ms), late (> +2 ms), the
rule that fired (crossing, end, leave), and on non-shots whether it fired.
On labelled dumps, fire minus the labelled launch frame too.

Usage::

    uv run python scripts/analysis/trigger_dest_matrix.py --corpus recordings
    uv run python scripts/analysis/trigger_dest_matrix.py \\
        --session max=~/dumps1203 --session mathijs-170=~/m170@1.70 --json out.json
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import statistics
import sys
from collections import Counter
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Callable

import numpy as np

from openflight.iwr6843 import firmware_host as fw, firmware_replay as fr, label_scoring as ls
from openflight.iwr6843.dump import parse_dump
from openflight.iwr6843.monitor import SELF_TRIGGER_DEFAULT_OFFSET_M, SELF_TRIGGER_TEE_LEAD_BINS
from openflight.iwr6843.self_trigger import FIRMWARE_TRIGGER_DEFAULT_SNR, TEE_BAND_DEFAULT_BINS
from openflight.iwr6843.tracking import RANGE_SPAN_M

BIN_M = RANGE_SPAN_M / fr.DEFAULT_FFT_SIZE
OFFSET_BINS = round(SELF_TRIGGER_DEFAULT_OFFSET_M / BIN_M)
# Step 1 (tee_range_offset.py on Max's 2026-12-03 session): the resting ball
# sits a median 0.096 m (2.1 bins) past tape + array depth.
DEFAULT_RANGE_OFFSET_BINS = 2
ON_TIME_MS = 2.0
SHOT, NONSHOT, EARLY_SHOT = "shot", "nonshot", "early"
# A live fire the OPS did not turn into a shot: a non-shot, or a real ball
# the OPS missed (Mathijs's 2026-12-04 notes: at least one).
NO_OPS_SHOT = "no-ops-shot"


def _load_tee_range_offset():
    path = Path(__file__).with_name("tee_range_offset.py")
    spec = importlib.util.spec_from_file_location("tee_range_offset", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@dataclass(frozen=True)
class Item:
    """One dump and what the settings need to aim at it."""

    corpus: str
    path: Path
    kind: str  # SHOT, NONSHOT, NO_OPS_SHOT or EARLY_SHOT (fired live before impact)
    ball_bin: int
    ball_source: str
    kiosk_bin: int
    base: fr.ReplayConfig
    launch_frame: int | None = None  # the first labelled ball point's frame
    # tape + array depth + the board's range bias, in bins, offset and lead 0
    # (#386 decisions 1A + 2A); None without a tape on record.
    tape_bias_bin: int | None = None


@dataclass(frozen=True)
class Setting:
    """A column: a name and the trigger bin it aims at for an item."""

    name: str
    tee_bin: Callable[[Item], int | None]  # None: the setting cannot aim at this item
    snr: float | None = None  # None keeps the item's own (the live triggerCfg's)
    overrides: tuple[tuple[str, float], ...] = ()  # tunables, e.g. club.minConfidence

    def config(self, item: Item) -> fr.ReplayConfig:
        config = replace(item.base, tee_bin=self.tee_bin(item), dest_bin=None)
        if self.snr is not None:
            config = replace(config, snr=self.snr)
        if self.overrides:
            config = replace(config, overrides={**config.overrides, **dict(self.overrides)})
        return config


SETTINGS = (
    Setting("kiosk", lambda item: item.kiosk_bin),
    Setting("ball-2", lambda item: item.ball_bin - 2),
    Setting("ball-1", lambda item: item.ball_bin - 1),
    Setting("ball+0", lambda item: item.ball_bin),
    Setting("1A+2A", lambda item: item.tape_bias_bin),
)

# Part B step 6 (#386): the trigger threshold at the kiosk's bin. SNR 1 is
# FIRMWARE_TRIGGER_DEFAULT_SNR; club.minConfidence 0.4 is the one pairing the
# 2026-11-30 replay found worth a field block.
SNR_STEPS = (1.0, 2.0, 3.0, 5.0, 7.0)
MIN_CONFIDENCE = 0.4
SNR_SETTINGS = tuple(
    Setting(
        f"snr{snr:g}" + (f" conf{confidence:g}" if confidence else ""),
        lambda item: item.kiosk_bin,
        snr=snr,
        overrides=(("club.minConfidence", confidence),) if confidence else (),
    )
    for confidence in (0.0, MIN_CONFIDENCE)
    for snr in SNR_STEPS
)
SETTING_SETS = {"aim": SETTINGS, "snr": SNR_SETTINGS}


def tape_bias_bin(tape_m: float, array_depth_m: float, range_bias_m: float) -> int:
    """The trigger bin of #386's 1A + 2A: the tape moved onto the radar's raw
    range by the array depth and the board's range bias, no lead, no offset."""
    return int(round((tape_m + array_depth_m + range_bias_m) / BIN_M))


@dataclass(frozen=True)
class Outcome:
    """One dump under one setting."""

    corpus: str
    name: str
    kind: str
    setting: str
    tee_bin: int
    ball_bin: int
    ball_source: str
    fired_frame: int | None
    rule: str  # none, crossing, end, leave
    fire_minus_refined_ms: float | None  # against this setting's own impact fit
    fire_minus_launch_ms: float | None
    fire_us: int | None = None
    refined_impact_us: float | None = None
    # Against the dump's median refined impact over every setting that fired:
    # the fit runs on the tracks each setting produced, so its own impact
    # moves with the setting; this reference does not.
    fire_minus_common_ms: float | None = None


def fire_rule(result: fr.ReplayResult) -> str:
    """Which rule froze the capture: the ball-leave fallback or the range impact's cause."""
    if result.fired_frame is None:
        return "none"
    if result.leave_frame is not None and result.leave_frame == result.fired_frame:
        return "leave"
    cause = int(result.impact.cause)
    return fw.IMPACT_CAUSE_NAMES[cause] if 0 <= cause < len(fw.IMPACT_CAUSE_NAMES) else str(cause)


def replay(item: Item, setting: Setting, lib) -> Outcome:
    raw = item.path.read_bytes()
    config = setting.config(item)
    result = fr.replay_dump(raw, config, lib=lib)
    stamps = fr.frame_timestamps_us(parse_dump(raw)[0])
    fired = result.fired_frame
    refined = None
    launch = None
    refined_us = None
    if fired is not None:
        fit = result.impact_fit
        if fit is not None and fit.impact_us is not None:
            refined_us = float(fit.impact_us)
            refined = (stamps[fired] - refined_us) / 1000.0
        if item.launch_frame is not None:
            launch = (stamps[fired] - stamps[item.launch_frame]) / 1000.0
    return Outcome(
        corpus=item.corpus,
        name=item.path.name,
        kind=item.kind,
        setting=setting.name,
        tee_bin=config.tee_bin,
        ball_bin=item.ball_bin,
        ball_source=item.ball_source,
        fired_frame=fired,
        rule=fire_rule(result),
        fire_minus_refined_ms=refined,
        fire_minus_launch_ms=launch,
        fire_us=None if fired is None else int(stamps[fired]),
        refined_impact_us=refined_us,
    )


def with_common_reference(outcomes: list[Outcome]) -> list[Outcome]:
    """One dump's outcomes, each timed against their median refined impact."""
    impacts = [o.refined_impact_us for o in outcomes if o.refined_impact_us is not None]
    if not impacts:
        return outcomes
    common = statistics.median(impacts)
    return [
        o if o.fire_us is None else replace(o, fire_minus_common_ms=(o.fire_us - common) / 1000.0)
        for o in outcomes
    ]


# --- corpora ----------------------------------------------------------------


def _kiosk_from_ball(ball_bin: int, range_offset_bins: int) -> int:
    """The kiosk's bin for a rig whose tape was right: the tape bin (the ball
    less the range offset), less the lead, plus the default offset."""
    return ball_bin - range_offset_bins - SELF_TRIGGER_TEE_LEAD_BINS + OFFSET_BINS


def _kiosk_base(config: fr.ReplayConfig) -> fr.ReplayConfig:
    """What the kiosk sends besides the bin: the default snr and band, no
    forced impact, no manifest overrides (``_kiosk_config`` in the replay test)."""
    return replace(
        config,
        snr=FIRMWARE_TRIGGER_DEFAULT_SNR,
        band_bins=TEE_BAND_DEFAULT_BINS,
        post_from_frame=None,
        overrides={},
    )


def recordings_items(directories: list[Path], range_offset_bins: int) -> list[Item]:
    """The labelled recordings: swings by their labelled launch, empty
    captures at their session's median ball."""
    items = []
    for directory in directories:
        reviewed = ls.reviewed_recordings(directory) if directory.exists() else []
        swings = [labels for _, _, labels in reviewed if labels.ball]
        median_ball = (
            int(round(float(np.median([labels.ball[0].range_bin for labels in swings]))))
            if swings
            else None
        )
        for path, config, labels in reviewed:
            if labels.ball:
                ball = int(round(labels.ball[0].range_bin))
                kind, source, launch = SHOT, "labelled launch", labels.ball[0].frame
            elif not labels.club and median_ball is not None:
                ball, kind, source, launch = median_ball, NONSHOT, "session median", None
            else:
                continue
            items.append(
                Item(
                    corpus=directory.name,
                    path=path,
                    kind=kind,
                    ball_bin=ball,
                    ball_source=source,
                    kiosk_bin=_kiosk_from_ball(ball, range_offset_bins),
                    base=_kiosk_base(config),
                    launch_frame=launch,
                )
            )
    return items


_TRIGGER_CFG = re.compile(r"triggerCfg (\d+) ([0-9.]+) 1")


def _captured_dumps(folder: Path) -> set[str]:
    """Dump names the session log tied to an accepted shot (``iwr6843_capture``)."""
    names = set()
    for log in folder.glob("session_*.jsonl"):
        with open(log, encoding="utf-8") as fh:
            for line in fh:
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if entry.get("type") == "iwr6843_capture" and entry.get("capture_path"):
                    names.add(Path(entry["capture_path"]).name)
    return names


def session_items(
    root: Path, corpus: str, range_offset_bins: int, lib, tape_m: float | None = None
) -> list[Item]:
    """Live self-trigger sessions: every folder under ``root`` holding dumps
    and a session log (its ``triggerCfg``, tape, array depth and board
    calibration). ``tape_m`` replaces the logged tape (Mathijs's ball sat at
    1.70 m while the kiosk was told 1.80 m). A dump is a shot when the log
    tied it to an accepted shot, else NO_OPS_SHOT."""
    tro = _load_tee_range_offset()

    class _Args:  # tee_range_offset's own defaults
        array_depth_m = calibration = None
        rest_skip = tro.DEFAULT_REST_SKIP
        gone_frames = tro.DEFAULT_GONE_FRAMES
        min_ratio = tro.DEFAULT_MIN_RATIO
        max_lateral_m = tro.DEFAULT_MAX_LATERAL_M
        max_height_m = tro.DEFAULT_MAX_HEIGHT_M

    _Args.tape_m = tape_m
    items = []
    for folder in sorted({p.parent for p in root.rglob("*.l3dump")}):
        start = tro._session_start(folder) or {}  # pylint: disable=protected-access
        iwr = (start.get("config") or {}).get("iwr6843") or {}
        match = _TRIGGER_CFG.search(iwr.get("self_trigger") or "")
        if match is None:
            print(f"skip {folder.name}: no triggerCfg in its session log", file=sys.stderr)
            continue
        live_bin, live_snr = int(match.group(1)), float(match.group(2))
        setup = tro.resolve_setup(folder, _Args)
        captured = _captured_dumps(folder)
        dumps = sorted(folder.glob("*.l3dump"))
        estimates = {d: tro.estimate_ball(d, setup, lib, _Args) for d in dumps}
        found = [e.bin for e in estimates.values() if e.bin is not None]
        median = int(round(statistics.median(found))) if found else None
        base = fr.ReplayConfig(
            tee_bin=live_bin,
            snr=live_snr,
            band_bins=float(iwr.get("tee_band_bins") or TEE_BAND_DEFAULT_BINS),
            **setup.board.replay_overrides(),
        )
        for dump in dumps:
            estimate = estimates[dump].bin
            if estimate is not None:
                ball, source = int(round(estimate)), "step 1, this dump"
            elif median is not None:
                ball, source = median, "step 1, session median"
            else:
                ball, source = setup.tape_bin + range_offset_bins, "tape + range offset"
            items.append(
                Item(
                    corpus,
                    dump,
                    SHOT if dump.name in captured else NO_OPS_SHOT,
                    ball,
                    source,
                    live_bin,
                    base,
                    tape_bias_bin=tape_bias_bin(
                        setup.tape_m, setup.array_depth_m, setup.board.range_bias_m
                    ),
                )
            )
    return items


def parse_session_arg(text: str) -> tuple[str, Path, float | None]:
    """``NAME=DIR`` or ``NAME=DIR@TAPE_M``."""
    name, sep, rest = text.partition("=")
    if not sep or not name or not rest:
        raise ValueError(f"--session takes NAME=DIR[@TAPE_M], got {text!r}")
    folder, at, tape = rest.rpartition("@")
    if not at:
        return name, Path(rest), None
    return name, Path(folder), float(tape)


_STUDIO_KIND = {
    "real shot, captured": SHOT,
    "real shot, speed x1.49": SHOT,
    "real shot, wrong OPS speed": SHOT,
    "real shot, OPS saw no ball": SHOT,
    "early trigger, real shot lost": EARLY_SHOT,
    "no-ball trigger": NONSHOT,
    "false shot": NONSHOT,
}
# 2026-11-01: --iwr6843-tee-m 1.57 (1.575 on two runs), default 27 mm array
# depth: tape bin 34, the kiosk watched 36 (the session's kiosk logs).
STUDIO_TAPE_M = 1.57
STUDIO_ARRAY_DEPTH_M = 0.027
STUDIO_TAPE_BIN = 34
STUDIO_KIOSK_BIN = 36


def studio_items(
    dump_dir: Path, captures: Path, range_offset_bins: int, calibration: Path
) -> list[Item]:
    from openflight.iwr6843.board_calibration import (  # pylint: disable=import-outside-toplevel
        BoardCalibration,
    )

    board = BoardCalibration.from_file(calibration)
    ball = STUDIO_TAPE_BIN + range_offset_bins
    items = []
    for capture in json.loads(captures.read_text(encoding="utf-8")):
        path = dump_dir / f"iwr6843_20261101_{capture['tag']}.l3dump"
        if not path.exists():
            continue
        base = fr.ReplayConfig(
            tee_bin=STUDIO_KIOSK_BIN,
            snr=float(capture["snr"]),
            band_bins=TEE_BAND_DEFAULT_BINS,
            **board.replay_overrides(),
        )
        kind = _STUDIO_KIND[capture["category"]]
        items.append(
            Item(
                "studio",
                path,
                kind,
                ball,
                "tape + range offset (assumed)",
                STUDIO_KIOSK_BIN,
                base,
                tape_bias_bin=tape_bias_bin(
                    STUDIO_TAPE_M, STUDIO_ARRAY_DEPTH_M, board.range_bias_m
                ),
            )
        )
    return items


# --- report ------------------------------------------------------------------


def summarise(outcomes: list[Outcome]) -> str:
    """One table per corpus: settings across, metrics down."""
    lines = []
    corpora = sorted({o.corpus for o in outcomes})
    settings = list(dict.fromkeys(o.setting for o in outcomes))
    for corpus in corpora:
        mine = [o for o in outcomes if o.corpus == corpus]
        shots = {s: [o for o in mine if o.setting == s and o.kind == SHOT] for s in settings}
        early = {s: [o for o in mine if o.setting == s and o.kind == EARLY_SHOT] for s in settings}
        non = {s: [o for o in mine if o.setting == s and o.kind == NONSHOT] for s in settings}
        no_ops = {
            s: [o for o in mine if o.setting == s and o.kind == NO_OPS_SHOT] for s in settings
        }
        sources = Counter(o.ball_source for o in mine if o.setting == settings[0])
        lines.append(f"\n### {corpus}  (ball from: {dict(sources)})\n")
        lines.append("| Metric | " + " | ".join(settings) + " |")
        lines.append("| --- |" + " --- |" * len(settings))

        def row(label: str, fn) -> None:
            lines.append(f"| {label} | " + " | ".join(fn(s) for s in settings) + " |")

        def timed(group: list[Outcome], key: str) -> list[float]:
            return [getattr(o, key) for o in group if getattr(o, key) is not None]

        n = len(shots[settings[0]])
        if n:
            row(
                f"Shots fired (of {n})",
                lambda s: str(sum(o.fired_frame is not None for o in shots[s])),
            )
            for key, label in (
                ("fire_minus_common_ms", "vs common refined impact"),
                ("fire_minus_refined_ms", "vs own refined impact"),
                ("fire_minus_launch_ms", "vs labelled launch"),
            ):
                if not any(timed(shots[s], key) for s in settings):
                    continue
                row(
                    f"{label}: within +/-{ON_TIME_MS:g} ms",
                    lambda s, k=key: str(sum(abs(v) <= ON_TIME_MS for v in timed(shots[s], k))),
                )
                row(
                    f"{label}: early",
                    lambda s, k=key: str(sum(v < -ON_TIME_MS for v in timed(shots[s], k))),
                )
                row(
                    f"{label}: late",
                    lambda s, k=key: str(sum(v > ON_TIME_MS for v in timed(shots[s], k))),
                )
                row(
                    f"{label}: median ms",
                    lambda s, k=key: (
                        f"{statistics.median(timed(shots[s], k)):+.1f}"
                        if timed(shots[s], k)
                        else "-"
                    ),
                )
            row(
                "Rule (crossing/end/leave)",
                lambda s: "/".join(
                    str(Counter(o.rule for o in shots[s])[r]) for r in ("crossing", "end", "leave")
                ),
            )
        m = len(early[settings[0]])
        if m:
            row(
                f"Fired early live, fires again (of {m})",
                lambda s: str(sum(o.fired_frame is not None for o in early[s])),
            )
        j = len(no_ops[settings[0]])
        if j:
            row(
                f"No-OPS-shot fires that fire again (of {j})",
                lambda s: str(sum(o.fired_frame is not None for o in no_ops[s])),
            )
        k = len(non[settings[0]])
        if k:
            row(
                f"Non-shots that fire (of {k})",
                lambda s: str(sum(o.fired_frame is not None for o in non[s])),
            )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--corpus", action="append", choices=("recordings", "studio"), default=[])
    parser.add_argument(
        "--session",
        action="append",
        default=[],
        help="NAME=DIR[@TAPE_M]: live sessions (dumps beside their session log); "
        "TAPE_M replaces the logged tape",
    )
    parser.add_argument("--studio-dir", type=Path, help="the studio release's raw/iwr6843 folder")
    parser.add_argument("--studio-captures", type=Path, help="the report's captures_20261101.json")
    parser.add_argument(
        "--calibration",
        type=Path,
        default=Path(__file__).resolve().parents[2]
        / "config"
        / "iwr6843_calibration_reference.json",
        help="board calibration for the studio dumps",
    )
    parser.add_argument("--range-offset-bins", type=int, default=DEFAULT_RANGE_OFFSET_BINS)
    parser.add_argument("--json", type=Path, help="write every outcome here")
    parser.add_argument(
        "--settings",
        choices=tuple(SETTING_SETS),
        default="aim",
        help="aim: where the trigger aims (Part A); snr: the threshold at the kiosk's bin",
    )
    args = parser.parse_args(argv)
    settings = SETTING_SETS[args.settings]

    lib = fr._default_library()  # pylint: disable=protected-access
    items: list[Item] = []
    if "recordings" in args.corpus:
        items += recordings_items(
            [fr.RECORDINGS_DIR, fr.RECORDINGS_DIR / "golfer_2026-09"], args.range_offset_bins
        )
    if not args.corpus and not args.session:
        parser.error("give --corpus and/or --session")
    for spec in args.session:
        name, folder, tape = parse_session_arg(spec)
        items += session_items(folder, name, args.range_offset_bins, lib, tape)
    if "studio" in args.corpus:
        if args.studio_dir is None or args.studio_captures is None:
            parser.error("--corpus studio needs --studio-dir and --studio-captures")
        items += studio_items(
            args.studio_dir, args.studio_captures, args.range_offset_bins, args.calibration
        )

    outcomes = []
    for index, item in enumerate(items, 1):
        outcomes += with_common_reference(
            [replay(item, s, lib) for s in settings if s.tee_bin(item) is not None]
        )
        if index % 20 == 0:
            print(f"... {index}/{len(items)}", file=sys.stderr)
    print(summarise(outcomes))
    if args.json is not None:
        args.json.write_text(
            json.dumps([asdict(o) for o in outcomes], indent=1, default=str), encoding="utf-8"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
