"""The no-ball verdict in firmware C (l3_outward.c, #425) against its replay
prototype, openflight.iwr6843.outward_line: the same lines, the same scores
(to the grid's hundredths of a dB) and the same verdicts."""

from __future__ import annotations

import ctypes
from pathlib import Path

import numpy as np
import pytest

from openflight.iwr6843 import firmware_host as fw
from openflight.iwr6843.dump import parse_dump
from openflight.iwr6843.dump_viewer import bin_width_m, frame_maps
from openflight.iwr6843.outward_line import (
    OutwardLineCfg,
    best_outward_line,
    firmware_verdict,
    no_ball,
)

BIN_M = 6.0 / 128
PERIOD_US = 2000
TEE = 34
BIN0 = 20
N_FRAMES, N_BINS = 24, 60
FLOOR_DB = 60.0
RECORDINGS = Path(__file__).parent / "radar" / "recordings"
# Scores agree to the grid's quantisation: hundredths of a dB, a floor held
# to the hundredth below.
SCORE_TOL_DB = 0.02


@pytest.fixture(scope="module")
def lib(tmp_path_factory):
    if fw.host_compiler() is None:
        pytest.skip("no C compiler for the firmware modules")
    return fw.build_firmware_library(tmp_path_factory.mktemp("l3_outward"))


def _defaults(lib):
    cfg = fw.OutwardCfg()
    lib.l3_outward_cfg_defaults(ctypes.byref(cfg))
    return cfg


def c_search(lib, grid_db, bin0=BIN0, tee=TEE, cfg=None, period_us=PERIOD_US):
    """Push a dB grid (frames x bins from bin0, NaN = no return) row by row,
    as the board pushes its frozen frames, and search it."""
    cfg = cfg or _defaults(lib)
    state = fw.Outward()
    lib.l3_outward_reset(ctypes.byref(state), ctypes.byref(cfg), tee)
    n_bins = grid_db.shape[1]
    for row in grid_db:
        first = ctypes.c_uint32()
        span = lib.l3_outward_span(ctypes.byref(state), bin0, n_bins, ctypes.byref(first))
        local = row[first.value - bin0 : first.value - bin0 + span]
        energy = np.where(np.isfinite(local), 10.0 ** (local / 10.0), 0.0).astype(np.float32)
        assert lib.l3_outward_push(
            ctypes.byref(state),
            bin0,
            n_bins,
            first.value,
            energy.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
            span,
        ) == 0
    line = fw.OutwardLineC()
    verdict = bool(lib.l3_outward_search(ctypes.byref(state), period_us, ctypes.byref(line)))
    return verdict, line


def py_search(grid_db, bin0=BIN0, tee=TEE, cfg=None):
    found = best_outward_line(grid_db, bin0, tee, PERIOD_US * 1e-6, BIN_M, cfg)
    return no_ball(found, cfg), found


def assert_same(c, py):
    (c_no, c_line), (py_no, py_line) = c, py
    assert c_no == py_no
    assert bool(c_line.found) == py_line.found
    if py_line.found:
        assert c_line.scoreDb == pytest.approx(py_line.score_db, abs=SCORE_TOL_DB)


def scene(seed=0):
    rng = np.random.default_rng(seed)
    return FLOOR_DB + rng.normal(0.0, 0.5, (N_FRAMES, N_BINS))


def draw(grid, first_frame, start_bin, bins_per_frame, db, last_bin=None):
    for frame in range(first_frame, N_FRAMES):
        b = int(round(start_bin + bins_per_frame * (frame - first_frame)))
        if last_bin is not None and b > last_bin:
            b = last_bin
        if 0 <= b - BIN0 < N_BINS:
            grid[frame, b - BIN0] = FLOOR_DB + db


def _ball(seed):
    grid = scene(seed)
    draw(grid, 10, TEE + 3, 45.0 * PERIOD_US * 1e-6 / BIN_M, 8.0)
    return grid


def _follow_through(seed):
    grid = scene(seed)
    draw(grid, 8, TEE + 1, 1.2, 9.0, last_bin=TEE + 12)
    return grid


def _slow(seed):
    grid = scene(seed)
    draw(grid, 2, TEE + 2, 0.2, 9.0)
    return grid


def _weak(seed):
    grid = scene(seed)
    draw(grid, 6, TEE + 2, 2.0, 2.0)
    return grid


def _windowed(seed):
    grid = _ball(seed)
    grid[:8, 30:] = np.nan  # pre frames whose window stops short
    grid[15:, :5] = np.nan
    return grid


SCENES = {
    "ball": _ball,
    "still": scene,
    "follow-through": _follow_through,
    "slow": _slow,
    "weak": _weak,
    "windowed": _windowed,
}


@pytest.mark.parametrize("seed", [0, 1, 2])
@pytest.mark.parametrize("name", sorted(SCENES))
def test_c_matches_the_prototype_on_synthetic_scenes(lib, name, seed):
    grid = SCENES[name](seed)
    assert_same(c_search(lib, grid), py_search(grid))


def test_a_ball_is_found_where_the_prototype_finds_it(lib):
    grid = _ball(0)
    c_no, c_line = c_search(lib, grid)
    _, py_line = py_search(grid)
    assert not c_no
    assert (c_line.firstFrame, c_line.startBin) == (py_line.first_frame, py_line.start_bin)
    assert c_line.binsPerFrame == pytest.approx(py_line.bins_per_frame, abs=1e-6)
    assert c_line.points == py_line.points


@pytest.mark.parametrize("name", ["still", "follow-through", "slow", "weak"])
def test_no_ball_scenes_are_no_ball_in_c(lib, name):
    assert c_search(lib, SCENES[name](0))[0]


def test_the_cfg_defaults_are_the_prototypes(lib):
    c = _defaults(lib)
    py = OutwardLineCfg()
    assert (c.minMps, c.maxMps, c.reachM, c.thresholdDb) == (
        py.min_mps,
        py.max_mps,
        py.reach_m,
        py.threshold_db,
    )
    assert c.stepBinsPerFrame == pytest.approx(py.step_bins_per_frame)
    assert (c.startMinBins, c.startMaxBins, c.minPoints) == (
        py.start_min_bins,
        py.start_max_bins,
        py.min_points,
    )
    assert c.binWidthM == pytest.approx(bin_width_m())


def test_the_threshold_is_the_cfgs(lib):
    cfg = _defaults(lib)
    _, line = c_search(lib, _ball(0), cfg=cfg)
    cfg.thresholdDb = line.scoreDb + 0.5
    assert c_search(lib, _ball(0), cfg=cfg)[0]


@pytest.mark.parametrize(
    "grid, period",
    [(np.full((N_FRAMES, N_BINS), np.nan), PERIOD_US), (scene(), 0)],
    ids=["empty", "no-period"],
)
def test_nothing_to_search_is_no_ball_with_no_line(lib, grid, period):
    no, line = c_search(lib, grid, period_us=period)
    assert no and not line.found and line.scoreDb < -1e29


def test_the_grid_holds_forty_frames_and_refuses_more(lib):
    cfg = _defaults(lib)
    state = fw.Outward()
    lib.l3_outward_reset(ctypes.byref(state), ctypes.byref(cfg), TEE)
    energy = (ctypes.c_float * 1)(1000.0)
    for _ in range(fw.OUTWARD_MAX_FRAMES):
        assert lib.l3_outward_push(ctypes.byref(state), TEE, 1, TEE, energy, 1) == 0
    assert lib.l3_outward_push(ctypes.byref(state), TEE, 1, TEE, energy, 1) == -1


@pytest.mark.parametrize(
    "window, want",
    [
        ((20, 60), (TEE, 46)),  # from the tee to the window's end
        ((40, 20), (40, 20)),  # a window wholly past the tee
        ((10, 20), (TEE, 0)),  # a window short of the tee
        ((20, 200), (TEE, fw.OUTWARD_BINS)),  # capped at the grid's columns
    ],
)
def test_the_span_is_the_window_from_the_tee_outward(lib, window, want):
    cfg = _defaults(lib)
    state = fw.Outward()
    lib.l3_outward_reset(ctypes.byref(state), ctypes.byref(cfg), TEE)
    first = ctypes.c_uint32()
    count = lib.l3_outward_span(ctypes.byref(state), *window, ctypes.byref(first))
    assert count == want[1]
    if count:
        assert first.value == want[0]


def test_the_cli_line(lib):
    _, line = c_search(lib, _ball(0))
    buf = ctypes.create_string_buffer(128)
    lib.l3_outward_format(ctypes.byref(line), 0, buf, 128)
    text = buf.value.decode()
    assert text.startswith("outward no_ball=0 score=")
    assert f" frame={line.firstFrame} bin={line.startBin} " in text
    assert text.endswith(f" points={line.points}")
    lib.l3_outward_format(ctypes.byref(fw.OutwardLineC()), 1, buf, 128)
    assert buf.value.decode() == "outward no_ball=1 score=none"


def test_the_host_parses_the_boards_own_line(lib):
    """The C formatter's line, as the CLI sends it, reads back to the line."""
    from openflight.iwr6843.outward_line import parse_outward_reply

    for grid, no in ((_ball(0), False), (scene(0), True)):
        c_no, line = c_search(lib, grid)
        assert c_no is no
        buf = ctypes.create_string_buffer(128)
        lib.l3_outward_format(ctypes.byref(line), int(c_no), buf, 128)
        reply = f"triggerLog outward\n{buf.value.decode()} ready=1 shot=4 us=41000\nDone\n"
        verdict = parse_outward_reply(reply)
        assert verdict.ready and verdict.no_ball is no and verdict.shot_id == 4
        if line.found:
            assert verdict.score_db == pytest.approx(line.scoreDb, abs=0.005)
            assert (verdict.first_frame, verdict.start_bin, verdict.points) == (
                line.firstFrame,
                line.startBin,
                line.points,
            )
        else:
            assert verdict.score_db is None


# --- recorded swings -------------------------------------------------------------------

_DUMPS = sorted(RECORDINGS.rglob("*.l3dump"))


@pytest.mark.parametrize("path", _DUMPS, ids=[p.relative_to(RECORDINGS).as_posix() for p in _DUMPS])
def test_c_matches_the_prototype_on_every_recording(lib, path):
    """The board's verdict, scored from the frames as its ring holds them,
    is the prototype's on the viewer's MTI map."""
    meta, cube = parse_dump(path.read_bytes())
    maps = frame_maps(meta, cube)
    py_line = best_outward_line(
        np.array(maps["mti_db"], dtype=float),
        int(maps["bin0"]),
        TEE,
        float(meta["frame_period_us"]) * 1e-6,
        bin_width_m(),
    )
    assert_same(firmware_verdict(lib, meta, cube, TEE), (no_ball(py_line), py_line))


# --- the board's "triggerLog outward" (l3_dump.c, not host-built) ----------------------

_L3_DUMP = Path(__file__).parents[1] / "firmware" / "iwr6843" / "l3_dump.c"


def _outward_run_source() -> str:
    source = _L3_DUMP.read_text(encoding="utf-8")
    start = source.index("static const char *l3_outwardRun(void)\n{")
    return source[start : source.index("\n}\n", start)]


def test_the_board_scores_the_frozen_ring_without_touching_the_capture():
    """The readback that follows owns the freeze: the verdict must not take
    the freeze semaphore, stop the capture or rearm the ring, or the
    readback finds nothing to read."""
    body = _outward_run_source()
    for forbidden in (
        "Semaphore_pend",
        "l3_awaitFrozenRing",
        "l3_sparseFreeze",
        "l3_sparseRearm",
        "l3_stopCaptureAtBoundary",
        "l3_finishCaptureStop",
        "gSelfTriggerLatched = ",
    ):
        assert forbidden not in body, forbidden
    assert "Semaphore_getCount(gHwaFreezeSemaphore) == 0" in body
    assert 'return "result";' in body and 'return "freeze";' in body


def test_the_board_scores_at_the_configured_tee_from_the_ring_and_caches_per_shot():
    body = _outward_run_source()
    assert "l3_outward_reset(&gOutward, &cfg, gTrigCfg.teeBin);" in body
    assert "l3_ringFrameOf(gOutwardWindow.slots[frame])" in body
    assert "l3_verticalResidual(&ringFrame" in body
    assert "gOutwardShotId == gShotId" in body and "gOutwardShotId = gShotId;" in body
    assert "l3_outward_search(&gOutward, gFramePeriodUs, &gOutwardLine)" in body


def test_the_boards_grid_lives_in_hs_ram():
    """DATA_RAM has a few hundred bytes left; the 7.7 KB grid and the
    request's buffers go where the other MSS-only buffers do."""
    source = _L3_DUMP.read_text(encoding="utf-8")
    for decl in (
        "static l3_outward_t       gOutward L3_HSRAM_DIAG;",
        "static l3_sparse_window_t gOutwardWindow L3_HSRAM_DIAG;",
        "static float              gOutwardEnergy[L3_OUTWARD_BINS] L3_HSRAM_DIAG;",
    ):
        assert decl in source
    assert ctypes.sizeof(fw.Outward) < 8 * 1024


def test_the_cli_answers_and_lists_outward():
    source = _L3_DUMP.read_text(encoding="utf-8")
    assert 'strcmp(argv[1], "outward") == 0' in source
    assert r'CLI_write("outward ready=0 why=%s\n", why);' in source
    assert r'CLI_write("%s ready=1 shot=%u us=%u\n"' in source
    assert source.count("triggerLog [trace|track|shot|fire|nearmiss|result|outward|perf|") == 2
