"""The self-trigger's fire log, read from the board after each fire (#399).

A ``.l3dump`` holds raw I/Q, not why the board fired: its running floor and
threshold, the rule (``cause=crossing|end``), the club track, the destination
bin and the shot machine. The board still has all of that in ``triggerLog``
until the readback rearms it, so the capture worker reads it first and the
session JSONL keeps it next to the ``iwr6843_capture`` entry.

Every reply line is a tag and ``key=value`` pairs (``trig floor=41.50 ...``,
``range impact cause=crossing ...``); :func:`parse_lines` reads them generically
and :attr:`FireLog.summary` picks the values that explain a fire.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

# Driver method -> what it reads, in the order they are read.
FIRE_LOG_READS = (
    ("trigger_log", "triggerLog: the front end's floor, threshold and settings"),
    ("club_track", "triggerLog track: the club track, the impact rule that fired, the leave"),
    ("shot_status", "triggerLog shot: the shot machine, the ball track and the launch"),
    ("trigger_trace", "triggerLog trace: what the detector was offered"),
)


def _clean(reply: str) -> str:
    """The reply without the CLI's closing ``Done``."""
    return "\n".join(line for line in reply.splitlines() if line.strip() != "Done").strip()


def parse_lines(text: str) -> dict[str, dict[str, str]]:
    """``{tag: {key: value}}`` for each line's first token, first line of a tag only."""
    parsed: dict[str, dict[str, str]] = {}
    for line in text.splitlines():
        tokens = line.split()
        if not tokens or tokens[0] in parsed:
            continue
        parsed[tokens[0]] = dict(
            token.split("=", 1) for token in tokens[1:] if "=" in token
        )
    return parsed


def _number(value: str | None, kind: type) -> Any:
    if value is None or value in ("", "-"):
        return None
    try:
        return kind(value)
    except ValueError:
        return None


def _flag(value: str | None) -> bool | None:
    return {"1": True, "0": False}.get(value or "")


@dataclass(frozen=True)
class FireLog:
    """The board's account of one fire: the reply texts and what failed."""

    texts: dict[str, str]
    errors: dict[str, str]
    read_s: float
    parsed: dict[str, dict[str, str]] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        parsed: dict[str, dict[str, str]] = {}
        for text in self.texts.values():
            for tag, values in parse_lines(text).items():
                parsed.setdefault(tag, values)
        object.__setattr__(self, "parsed", parsed)

    @property
    def summary(self) -> dict[str, Any]:
        """The values that explain a fire; None where the board did not say."""
        trig = self.parsed.get("trig", {})
        trigcfg = self.parsed.get("trigcfg", {})
        impact = self.parsed.get("range", {})
        track = self.parsed.get("clubtrack", {})
        leave = self.parsed.get("leave", {})
        shot = self.parsed.get("shot", {})
        return {
            "cause": impact.get("cause") or None,
            "fired": _flag(impact.get("fired")),
            "offset_ms": _number(impact.get("offsetms"), float),
            "impact_us": _number(impact.get("t"), int),
            "floor": _number(trig.get("floor"), float),
            "threshold": _number(trig.get("thr"), float),
            "snr": _number(trigcfg.get("snr"), float),
            "tee_bin": _number(trigcfg.get("tee"), int),
            "destination_bin": _number(track.get("dest"), int),
            "club_points": _number(track.get("count"), int),
            "leave_fired": _flag(leave.get("fired")),
            "shot_state": shot.get("state") or None,
        }

    def to_dict(self) -> dict[str, Any]:
        """For the session JSONL."""
        return {
            "summary": self.summary,
            "texts": dict(self.texts),
            "errors": dict(self.errors),
            "read_s": round(self.read_s, 4),
        }


def read_fire_log(radar: Any) -> FireLog:
    """Read the four ``triggerLog`` replies. A read the radar lacks or refuses
    is recorded in ``errors`` and the others are still read: a fire log never
    costs the capture."""
    texts: dict[str, str] = {}
    errors: dict[str, str] = {}
    started = time.monotonic()
    for name, _what in FIRE_LOG_READS:
        read = getattr(radar, name, None)
        if read is None:
            errors[name] = "not supported by this radar driver"
            continue
        try:
            texts[name] = _clean(read())
        except Exception as error:  # pylint: disable=broad-exception-caught
            errors[name] = str(error)
    return FireLog(texts=texts, errors=errors, read_s=time.monotonic() - started)
