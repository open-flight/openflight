"""Spool-and-retry mechanics — the session directory *is* the queue.

State lives in sidecar files next to each ``session_*.jsonl`` so it survives
crashes with no database:

- ``<session>.jsonl.pushed`` — present once accepted by the server (terminal).
- ``<session>.jsonl.parked`` — present once given up on (terminal).
- ``<session>.jsonl.state`` — JSON attempt counter + last error for in-flight
  retries; removed on success.

With raw uploads on, the ``.pushed`` marker also carries the session's raw
capture queue (``captures_pending`` / ``captures_parked``): each shot's L3 dump
uploads after the session itself, so a pushed session may still have dumps
waiting. Keeping that queue in the marker means the (large) session file is
never re-read just to find its dumps.

Originals are never moved or modified. One exception: retention. Once a
session is fully uploaded (server accepted it, ``.pushed`` marker present, and
its raw capture queue drained), ``prune_pushed`` deletes the local copy after
``PUSHED_RETENTION_DAYS`` (30) so the spool stays bounded. Default filtered
uploads do not store the excluded raw entries in the cloud — back those up
before the retention window expires if you still need them.
"""

import contextlib
import json
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

PUSHED_SUFFIX = ".pushed"
PARKED_SUFFIX = ".parked"
STATE_SUFFIX = ".state"

SESSION_GLOB = "session_*.jsonl"

# After this many failures, park the file and report via ``status`` instead of
# retrying forever.
MAX_ATTEMPTS = 20

# How long to defer a session after a quota (402) rejection — retry daily
# rather than every timer tick.
QUOTA_COOLDOWN_S = 24 * 60 * 60

# Local copies of sessions the server already accepted are pruned after this
# long. Unattended kiosks would otherwise grow the spool forever until ENOSPC
# breaks shot recording itself. Parked/pending sessions are never pruned (the
# server may not have them), and a pushed session whose raw capture queue is
# not drained is kept until those uploads finish.
PUSHED_RETENTION_DAYS = 30
PUSHED_RETENTION_S = PUSHED_RETENTION_DAYS * 24 * 60 * 60

# Cross-process lock guarding every spool mutation (see ``spool_lock``).
SPOOL_LOCK_NAME = ".spool.lock"


@contextlib.contextmanager
def spool_lock(log_dir: Path):
    """Cross-process exclusion for the spool's read-modify-write sequences.

    Pushes run as separate processes (CLI, server push thread, systemd timer)
    and can overlap. A retry clears markers and re-queues a session's capture
    queue while a concurrent prune pass deletes old sessions; without one
    shared exclusion a prune can delete a marker the retry just wrote — and
    the session file it points at — stranding the queued captures.

    Callers must hold the lock across their whole sequence (``cmd_push``
    does); the inner helpers (``mark_pushed``, ``save_capture_queue``,
    ``prune_pushed``) assume it is already held and never take it themselves.
    A crashed or killed process releases the lock when its handle closes, so
    no stale lock state can block later pushes.
    """
    log_dir = Path(log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    with open(log_dir / SPOOL_LOCK_NAME, "a+b") as handle:
        if os.name == "nt":  # pragma: no cover - Windows-only branch
            import msvcrt  # pylint: disable=import-outside-toplevel,import-error

            # LK_LOCK gives up after ~10 s; keep retrying so overlapping
            # pushes serialize instead of one of them failing.
            while True:
                try:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
                    break
                except OSError:
                    time.sleep(0.05)
        else:
            import fcntl  # pylint: disable=import-outside-toplevel

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            if os.name == "nt":  # pragma: no cover - Windows-only branch
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _sidecar(path: Path, suffix: str) -> Path:
    # Append (not replace) so "session_x.jsonl" -> "session_x.jsonl.pushed".
    return path.with_name(path.name + suffix)


def _now() -> str:
    return datetime.now().isoformat()


def session_files(log_dir: Path) -> List[Path]:
    """All session JSONL files in ``log_dir`` (sorted); empty if dir missing."""
    log_dir = Path(log_dir)
    if not log_dir.is_dir():
        return []
    return sorted(log_dir.glob(SESSION_GLOB))


def is_pushed(path: Path) -> bool:
    """True if a ``.pushed`` marker exists for this session."""
    return _sidecar(path, PUSHED_SUFFIX).exists()


def is_parked(path: Path) -> bool:
    """True if a ``.parked`` marker exists for this session."""
    return _sidecar(path, PARKED_SUFFIX).exists()


def pending_sessions(log_dir: Path) -> List[Path]:
    """Session files that are neither pushed nor parked."""
    return [p for p in session_files(log_dir) if not is_pushed(p) and not is_parked(p)]


def read_attempts(path: Path) -> int:
    """Number of recorded failed attempts for this session (0 if none)."""
    state_path = _sidecar(path, STATE_SUFFIX)
    if not state_path.exists():
        return 0
    try:
        return int(json.loads(state_path.read_text()).get("attempts", 0))
    except (json.JSONDecodeError, ValueError):
        return 0


def _write_json(path: Path, data: Dict[str, Any]) -> None:
    path.write_text(json.dumps(data, indent=2) + "\n")


def record_failure(path: Path, error: str) -> int:
    """Increment the attempt counter, store the error, and park if maxed out.

    Returns the new attempt count.
    """
    attempts = read_attempts(path) + 1
    _write_json(
        _sidecar(path, STATE_SUFFIX),
        {"attempts": attempts, "last_error": error, "last_attempt_at": _now()},
    )
    if attempts >= MAX_ATTEMPTS:
        mark_parked(path, reason="max_attempts", attempts=attempts, last_error=error)
    return attempts


def record_cooldown(path: Path, reason: str, seconds: float, now: Optional[float] = None) -> None:
    """Defer retries for this session until ``seconds`` from now (e.g. quota).

    Does not increment the failure counter or park — quota is not a client bug.
    """
    now = time.time() if now is None else now
    state_path = _sidecar(path, STATE_SUFFIX)
    state: Dict[str, Any] = {}
    if state_path.exists():
        try:
            state = json.loads(state_path.read_text())
        except (json.JSONDecodeError, ValueError):
            state = {}
    state.update(
        {"cooldown_until": now + seconds, "cooldown_reason": reason, "last_attempt_at": _now()}
    )
    _write_json(state_path, state)


def in_cooldown(path: Path, now: Optional[float] = None) -> bool:
    """True if this session is deferred (cooldown not yet elapsed)."""
    now = time.time() if now is None else now
    state_path = _sidecar(path, STATE_SUFFIX)
    if not state_path.exists():
        return False
    try:
        until = json.loads(state_path.read_text()).get("cooldown_until")
    except (json.JSONDecodeError, ValueError):
        return False
    return until is not None and now < until


def mark_pushed(
    path: Path,
    session_id: str,
    shot_count: Optional[int],
    captures: Optional[List[Dict[str, Any]]] = None,
    file_size: Optional[int] = None,
    file_mtime: Optional[float] = None,
) -> None:
    """Mark a session as successfully uploaded and clear retry state.

    ``captures`` (raw mode) queues the session's capture files for upload.

    ``file_size``/``file_mtime`` record the version of the session file the
    accepted upload covered, so ``prune_pushed`` retains a session whose
    contents grew after upload (a mid-session push, then more shots appended)
    instead of deleting the un-uploaded results. Callers that upload through
    ``cmd_push`` pass the version captured before the read; when omitted the
    file is stat'ed now (best effort for any other caller).
    """
    if file_size is None or file_mtime is None:
        try:
            stat = path.stat()
            file_size, file_mtime = stat.st_size, stat.st_mtime
        except OSError:
            file_size = file_mtime = None
    marker: Dict[str, Any] = {
        "session_id": session_id,
        "shot_count": shot_count,
        "pushed_at": _now(),
    }
    if file_size is not None and file_mtime is not None:
        marker["file_size"] = file_size
        marker["file_mtime"] = file_mtime
    if captures:
        marker["captures_pending"] = [dict(c, attempts=0) for c in captures]
        marker["captures_parked"] = []
    _write_json(_sidecar(path, PUSHED_SUFFIX), marker)
    state_path = _sidecar(path, STATE_SUFFIX)
    if state_path.exists():
        state_path.unlink()


def mark_parked(path: Path, reason: str, attempts: int, last_error: Optional[str]) -> None:
    """Mark a session as parked (given up on); reported via ``status``."""
    _write_json(
        _sidecar(path, PARKED_SUFFIX),
        {
            "reason": reason,
            "attempts": attempts,
            "last_error": last_error,
            "parked_at": _now(),
        },
    )


def clear_markers(path: Path, include_pushed: bool = False) -> List[str]:
    """Remove terminal/retry markers so a session becomes pending again.

    Clears ``.parked`` and ``.state`` (un-park + reset attempts/cooldown). With
    ``include_pushed`` also clears ``.pushed`` to force re-upload of a session
    the server already stored (idempotent server-side). Returns the suffixes
    actually removed.
    """
    suffixes = [PARKED_SUFFIX, STATE_SUFFIX]
    if include_pushed:
        suffixes.append(PUSHED_SUFFIX)
    cleared: List[str] = []
    for suffix in suffixes:
        marker = _sidecar(path, suffix)
        if marker.exists():
            marker.unlink()
            cleared.append(suffix)
    return cleared


def read_pushed(path: Path) -> Dict[str, Any]:
    """The ``.pushed`` marker contents ({} if absent or unreadable)."""
    try:
        data = json.loads(_sidecar(path, PUSHED_SUFFIX).read_text())
    except (json.JSONDecodeError, ValueError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def pending_captures(path: Path) -> List[Dict[str, Any]]:
    """Capture files still waiting to upload for a pushed session."""
    return list(read_pushed(path).get("captures_pending") or [])


def save_capture_queue(
    path: Path, pending: List[Dict[str, Any]], newly_parked: List[Dict[str, Any]]
) -> None:
    """Rewrite a pushed session's capture queue after an upload pass."""
    marker = read_pushed(path)
    if not marker:
        return
    marker["captures_pending"] = pending
    marker["captures_parked"] = list(marker.get("captures_parked") or []) + newly_parked
    _write_json(_sidecar(path, PUSHED_SUFFIX), marker)


def _marker_age_s(marker: Dict[str, Any], now: float) -> Optional[float]:
    """Seconds between a ``.pushed`` marker's ``pushed_at`` and ``now``.

    None when the timestamp is missing or unusable (then the session is kept).
    """
    pushed_at = marker.get("pushed_at")
    if not isinstance(pushed_at, str):
        return None
    try:
        return now - datetime.fromisoformat(pushed_at).timestamp()
    except ValueError:
        return None


def _upload_covers_file(path: Path, marker: Dict[str, Any]) -> bool:
    """True when the marker's recorded file version matches the file on disk.

    False when the marker records no version (coverage cannot be established)
    or the file changed since the accepted upload (size or mtime differs);
    ``prune_pushed`` retains both, so a session that grew after upload is never
    deleted with un-uploaded results still in it.
    """
    size = marker.get("file_size")
    mtime = marker.get("file_mtime")
    if size is None or mtime is None:
        return False
    try:
        stat = path.stat()
    except OSError:
        return False
    return stat.st_size == size and stat.st_mtime == mtime


def prune_pushed(
    log_dir: Path,
    retention_s: float = PUSHED_RETENTION_S,
    now: Optional[float] = None,
) -> List[str]:
    """Delete local copies of old, fully uploaded sessions. Returns removed names.

    A session is pruned only when the server accepted it (``.pushed``), its raw
    capture queue is drained, ``pushed_at`` is older than ``retention_s``, and
    the accepted upload provably covered the file as it stands now. Pending,
    parked, timestamp-unreadable, version-missing, and changed-since-upload
    sessions are never touched, so the server-side record stays the source of
    truth for anything not yet safely uploaded.
    """
    now = time.time() if now is None else now
    deleted: List[str] = []
    for path in session_files(log_dir):
        if not is_pushed(path):
            continue
        marker = read_pushed(path)
        # Parked captures are only reconstructable from this marker plus the
        # session JSONL; pruning the session would strand a targeted retry
        # that just un-parked them.
        if marker.get("captures_pending") or marker.get("captures_parked"):
            continue
        age_s = _marker_age_s(marker, now)
        if age_s is None or age_s < retention_s:
            continue
        # Only prune when the upload covered the file exactly as it is now: a
        # session that grew after upload (mid-session push, then more shots
        # appended), or a marker that predates version recording, is retained.
        if not _upload_covers_file(path, marker):
            continue
        for suffix in (PUSHED_SUFFIX, PARKED_SUFFIX, STATE_SUFFIX):
            sidecar = _sidecar(path, suffix)
            if sidecar.exists():
                sidecar.unlink()
        path.unlink(missing_ok=True)
        deleted.append(path.name)
    return deleted


def summarize(log_dir: Path) -> Dict[str, int]:
    """Count pushed / parked / pending sessions for ``status``."""
    files = session_files(log_dir)
    pushed = sum(1 for p in files if is_pushed(p))
    parked = sum(1 for p in files if is_parked(p))
    pending = sum(1 for p in files if not is_pushed(p) and not is_parked(p))
    captures_pending = sum(len(pending_captures(p)) for p in files if is_pushed(p))
    return {
        "total": len(files),
        "pushed": pushed,
        "parked": parked,
        "pending": pending,
        "captures_pending": captures_pending,
    }
