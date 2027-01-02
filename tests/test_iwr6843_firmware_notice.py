"""The CLI notice queue: "Triggered" goes out first (#386 step 9).

firmware/iwr6843/l3_notice.c, built on the host, and how l3_dump.c uses it:
the notice is pushed urgent (ahead of debug lines already waiting, never
dropped for them), and the polled replies (ball status, stats) yield to the
notice task before each line so a notice waits for at most one line.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from openflight.iwr6843 import firmware_host as fw

FIRMWARE_DIR = Path(__file__).parents[1] / "firmware" / "iwr6843"
SOURCE = (FIRMWARE_DIR / "l3_dump.c").read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def lib(tmp_path_factory):
    if fw.host_compiler() is None:
        pytest.skip("no C compiler for the firmware modules")
    return fw.build_firmware_library(tmp_path_factory.mktemp("l3_notice"))


def _queue(lib) -> fw.NoticeQueue:
    queue = fw.NoticeQueue()
    lib.l3_notice_init(queue)
    return queue


def _push(lib, queue, text: str, urgent: bool = False) -> int:
    return lib.l3_notice_push(queue, text.encode(), 1 if urgent else 0)


def _drain(lib, queue) -> list[str]:
    out = []
    buffer = (fw.ctypes.c_char * fw.NOTICE_LINE_BYTES)()
    while lib.l3_notice_pop(queue, buffer, fw.NOTICE_LINE_BYTES):
        out.append(buffer.value.decode())
    return out


def test_ordinary_lines_keep_their_order(lib):
    queue = _queue(lib)
    for line in ("a\n", "b\n", "c\n"):
        assert _push(lib, queue, line) == 1
    assert _drain(lib, queue) == ["a\n", "b\n", "c\n"]
    assert _drain(lib, queue) == []


def test_triggered_goes_ahead_of_debug_lines_already_waiting(lib):
    queue = _queue(lib)
    _push(lib, queue, "trig phase=watching\n")
    _push(lib, queue, "trig phase=toward\n")
    assert _push(lib, queue, "Triggered\n", urgent=True) == 1
    _push(lib, queue, "trig phase=fired\n")
    assert _drain(lib, queue) == [
        "Triggered\n",
        "trig phase=watching\n",
        "trig phase=toward\n",
        "trig phase=fired\n",
    ]
    assert (queue.urgent, queue.dropped) == (1, 0)


def test_a_full_queue_drops_debug_lines_but_never_triggered(lib):
    queue = _queue(lib)
    for index in range(fw.NOTICE_LINES):
        assert _push(lib, queue, f"debug {index}\n") == 1
    assert _push(lib, queue, "debug lost\n") == 0
    assert queue.dropped == 1
    assert _push(lib, queue, "Triggered\n", urgent=True) == 1
    # The newest debug line made room.
    assert _drain(lib, queue) == ["Triggered\n", "debug 0\n", "debug 1\n", "debug 2\n"]
    assert queue.dropped == 2


def test_the_ring_wraps_with_urgent_lines_at_any_head(lib):
    queue = _queue(lib)
    for round_ in range(7):
        _push(lib, queue, f"d{round_}\n")
        _push(lib, queue, f"T{round_}\n", urgent=True)
        assert _drain(lib, queue) == [f"T{round_}\n", f"d{round_}\n"]
    assert queue.count == 0 and queue.urgent == 7


def test_a_long_line_is_cut_and_terminated(lib):
    queue = _queue(lib)
    _push(lib, queue, "x" * 400)
    (line,) = _drain(lib, queue)
    assert line == "x" * (fw.NOTICE_LINE_BYTES - 1)


def test_pop_never_writes_past_a_small_buffer(lib):
    queue = _queue(lib)
    _push(lib, queue, "Triggered\n")
    small = (fw.ctypes.c_char * 5)()
    assert lib.l3_notice_pop(queue, small, 5) == 1
    assert small.value == b"Trig"


# --- how l3_dump.c uses it -------------------------------------------------------------


def body(name: str) -> str:
    # The definition, not the prototype: the parameter list closes before "{".
    start = re.search(rf"^static \w+ \*?{name}\([^;{{]*\)\n\{{", SOURCE, re.M).start()
    return SOURCE[start : SOURCE.index("\n}\n", start)]


def test_triggered_is_queued_urgent_and_debug_lines_are_not():
    assert 'l3_queueNoticeLine("Triggered\\n", 1U);' in SOURCE
    assert 'l3_queueNotice("Triggered' not in SOURCE
    assert "l3_queueNoticeLine(text, 0U);" in body("l3_queueNotice")


def test_the_notice_task_pops_under_the_interrupt_lock_and_writes_a_copy():
    task = body("l3_noticeTask")
    pop = task.index("l3_notice_pop(&gNotices, line, sizeof(line));")
    assert task.rindex("Hwi_disable();", 0, pop) < pop < task.index("Hwi_restore(key);", pop)
    assert 'CLI_write("%s", line);' in task


def test_the_polled_replies_yield_before_every_line():
    assert "Task_yield();" in body("l3_cliLetNoticesOut")
    ball = body("l3_cli_ball")
    status = ball[: ball.index('if (argc == 4 && strcmp(argv[1], "scan") == 0)')]
    writes = status.count("CLI_write(")
    assert writes == 4 and status.count("l3_cliLetNoticesOut();") == writes
    stats = body("l3_cli_stats")
    counters = stats[stats.index('CLI_write("Error: stats [version|rf]\\n");') :]
    counters = counters[counters.index("return -1;") :]
    assert counters.count("CLI_write(") == counters.count("l3_cliLetNoticesOut();") > 5


def test_the_dropped_count_still_reaches_stats():
    assert "(unsigned)gNotices.dropped," in body("l3_cli_stats")


def test_the_notice_module_is_built_on_the_board_and_the_host():
    makefile = (FIRMWARE_DIR / "makefile").read_text(encoding="utf-8")
    assert " l3_notice.c" in makefile
    assert "l3_notice.c" in fw.HOST_SOURCES
    assert '#include "l3_notice.h"' in SOURCE
