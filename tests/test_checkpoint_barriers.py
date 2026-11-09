"""Checkpoint barriers cover actual retained log writes and late impact publication."""

import logging
import threading
import time
from types import SimpleNamespace

import pytest

from openflight.camera.impact_live import Dispatcher, _OpenJob
from openflight.session_logger import SessionLogger


def test_logger_barrier_freezes_json_and_raw_without_closing_owner(tmp_path):
    session = SessionLogger(tmp_path, provenance_collector=lambda *_a: {})
    session.start_session()
    session_uuid = session.active_session_uuid
    entered, finished = threading.Event(), threading.Event()

    def write():
        entered.set()
        session.log_event("background", {"retained": True})
        logging.getLogger("ops243.raw").debug("raw-after-snapshot")
        finished.set()

    try:
        with session.frozen_evidence():
            before = {p.name: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()}
            writer = threading.Thread(target=write)
            writer.start()
            assert entered.wait(1) and not finished.wait(0.05)
            assert {p.name: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()} == before
            assert session_uuid
        writer.join(2)
        assert finished.is_set()
        assert "raw-after-snapshot" in session._raw_path.read_text()
        assert '"background"' in session._session_path.read_text()
    finally:
        session.end_session()


def test_raw_handler_alone_cannot_write_through_barrier(tmp_path):
    session = SessionLogger(tmp_path, provenance_collector=lambda *_a: {})
    session.start_session()
    done = threading.Event()
    try:
        with session.frozen_evidence():
            writer = threading.Thread(
                target=lambda: (logging.getLogger("ops243.raw").debug("raw-race"), done.set())
            )
            writer.start()
            assert not done.wait(0.05)
        writer.join(2)
        assert done.is_set()
    finally:
        session.end_session()


@pytest.mark.parametrize("fail", [False, True])
def test_impact_guard_refuses_callback_after_open_job_was_removed(fail):
    entered, release = threading.Event(), threading.Event()

    def publish(*_args):
        entered.set()
        assert release.wait(2)
        if fail:
            raise ValueError("publication failure")

    dispatcher = Dispatcher(lambda *_a: None, publish, lambda *_a: None)
    dispatcher._open[1] = _OpenJob(SimpleNamespace(shot_number=1), "session", time.monotonic())
    dispatcher._active_id = 1
    thread = threading.Thread(target=lambda: dispatcher._finish(1, {}, dispatch=False))
    thread.start()
    assert entered.wait(1) and not dispatcher._open
    with pytest.raises(RuntimeError, match="Impact"):
        with dispatcher.checkpoint_guard():
            pytest.fail("a removed open job was incorrectly considered complete")
    release.set()
    thread.join(2)
    assert not thread.is_alive()
    with dispatcher.checkpoint_guard():
        assert dispatcher._publishing == 0


@pytest.mark.parametrize("kind", ["session", "raw", "impact"])
def test_busy_writer_lock_is_refused_without_waiting_or_leaking_locks(tmp_path, kind):
    session = SessionLogger(tmp_path, provenance_collector=lambda *_a: {})
    session.start_session()
    dispatcher = Dispatcher(lambda *_a: None, lambda *_a: None, lambda *_a: None)
    lock = (
        dispatcher._lock
        if kind == "impact"
        else session._write_lock
        if kind == "session"
        else session._raw_logger.handlers[0].lock
    )
    entered, release = threading.Event(), threading.Event()

    def hold():
        with lock:
            entered.set()
            assert release.wait(2)

    thread = threading.Thread(target=hold)
    thread.start()
    assert entered.wait(1)
    try:
        start = time.monotonic()
        with pytest.raises(RuntimeError, match="busy"):
            with dispatcher.checkpoint_guard() if kind == "impact" else session.frozen_evidence():
                pytest.fail("busy lock admitted")
        assert time.monotonic() - start < 0.5
    finally:
        release.set()
        thread.join(2)
    with session.frozen_evidence(), dispatcher.checkpoint_guard():
        pass
    session.end_session()
