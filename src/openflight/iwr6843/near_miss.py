"""Self-trigger near misses (#427): what a swing that did not fire came closest to.

The firmware keeps, for each swing the self-trigger did not fire on, how far
the range rules and the ball-leave fallback got
(``firmware/iwr6843/l3_nearmiss.h``). ``triggerLog nearmiss`` prints the swing
going on first, then the recorded ones, newest first, three lines each::

    nearmiss n=2 held=3
    nearmiss i=0 open=1 agems=46 rule=leave
    nearrange i=0 why=few_points fit=ok points=3 bin=39.67 snr=5.20 need=2.00 mps=31.20 offsetms=0.00
    nearleave i=0 why=unconfirmed points=2 hits=0 bin=43.70 snr=7.70 need=4.00 mps=25.10

This module reads that reply, and the firmware replay builds the same records
from the C state, so a board's near miss and a replayed one read alike.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class NearMiss:  # pylint: disable=too-many-instance-attributes
    """One swing that did not fire: how far each rule got."""

    index: int
    open: bool  # the swing was still going on when it was read
    age_ms: float  # armed time since the record's last frame
    rule: str  # the rule it is filed under: "range", "leave" or "none"
    range_why: str  # "none", "no_approach", "no_line", "few_points", "passed" or "pending"
    fit_why: str  # the club-in line's verdict on that frame
    club_points: int
    club_bin: float
    club_snr: float
    club_need: float
    club_mps: float
    offset_ms: float  # the crossing relative to that frame (+ ahead)
    leave_why: str  # "none", "unconfirmed" or "confirming"
    ball_points: int
    ball_hits: int
    ball_bin: float
    ball_snr: float
    ball_need: float
    ball_mps: float
    # The capture frame of the record's last frame: a replay knows it, a
    # board (whose frame count starts over at every arm) does not.
    frame: int | None = None

    def as_dict(self) -> dict:
        return asdict(self)

    def summary(self) -> str:
        """One line for a log: the rule, why, and the numbers that say how close."""
        parts = [f"{self.age_ms:.0f} ms ago" + (" (still going on)" if self.open else "")]
        if self.range_why == "no_approach":
            parts.append(
                f"range no_approach: a club track of {self.club_points} points at bin "
                f"{self.club_bin:.1f}, snr {self.club_snr:.1f} of {self.club_need:.1f}, "
                f"line {self.fit_why}"
            )
        elif self.range_why != "none":
            parts.append(
                f"range {self.range_why}: {self.club_points} club points at bin "
                f"{self.club_bin:.1f}, {self.club_mps:.1f} m/s, snr {self.club_snr:.1f} "
                f"of {self.club_need:.1f}"
                + (
                    f", crossing {self.offset_ms:+.1f} ms"
                    if self.range_why in ("passed", "pending")
                    else ""
                )
            )
        if self.leave_why != "none":
            parts.append(
                f"leave {self.leave_why}: {self.ball_points} ball points, "
                f"{self.ball_hits} seen again, bin {self.ball_bin:.1f}, "
                f"{self.ball_mps:.1f} m/s, snr {self.ball_snr:.1f} of {self.ball_need:.1f}"
            )
        return "; ".join(parts)


@dataclass(frozen=True)
class NearMissReport:
    """A ``triggerLog nearmiss`` reply: swings recorded since boot and those held."""

    count: int
    records: tuple[NearMiss, ...]

    def within(self, max_age_ms: float) -> tuple[NearMiss, ...]:
        """The records whose last frame is at most ``max_age_ms`` of armed time old."""
        return tuple(r for r in self.records if r.age_ms <= max_age_ms)


def new_since(report: NearMissReport, seen: int | None) -> tuple[NearMiss, ...]:
    """The recorded swings a read holds that an earlier read did not, newest first.

    ``seen`` is the earlier read's ``count`` (swings recorded since boot).
    The swing still going on is left out: it has not been missed yet, and
    the next read has it as a record. With no earlier read (None), or a
    count that went down (the board started over), every recorded swing
    held is new. The board holds three, so more than three new swings
    come back as the newest three.
    """
    recorded = tuple(record for record in report.records if not record.open)
    if seen is None or report.count < seen:
        return recorded
    return recorded[: report.count - seen]


def _fields(line: str) -> dict[str, str]:
    return dict(token.split("=", 1) for token in line.split()[1:] if "=" in token)


def _lines(reply: str, name: str) -> list[dict[str, str]]:
    return [
        _fields(line.strip()) for line in reply.splitlines() if line.strip().startswith(name + " ")
    ]


def parse_near_miss_reply(reply: str) -> NearMissReport | None:
    """The records of a ``triggerLog nearmiss`` reply, or None when the reply
    has no ``nearmiss n=`` line (an image without the command answers with the
    triggerLog usage). A record missing one of its three lines, or with a
    field that is not a number, raises ValueError."""
    heads = _lines(reply, "nearmiss")
    summary = next((h for h in heads if "n" in h), None)
    if summary is None:
        return None
    ranges = {int(f["i"]): f for f in _lines(reply, "nearrange")}
    leaves = {int(f["i"]): f for f in _lines(reply, "nearleave")}
    records = []
    for head in heads:
        if "i" not in head:
            continue
        index = int(head["i"])
        if index not in ranges or index not in leaves:
            raise ValueError(f"triggerLog nearmiss: record {index} is incomplete")
        club, ball = ranges[index], leaves[index]
        records.append(
            NearMiss(
                index=index,
                open=head.get("open") == "1",
                age_ms=float(head["agems"]),
                rule=head.get("rule", "none"),
                range_why=club["why"],
                fit_why=club["fit"],
                club_points=int(club["points"]),
                club_bin=float(club["bin"]),
                club_snr=float(club["snr"]),
                club_need=float(club["need"]),
                club_mps=float(club["mps"]),
                offset_ms=float(club["offsetms"]),
                leave_why=ball["why"],
                ball_points=int(ball["points"]),
                ball_hits=int(ball["hits"]),
                ball_bin=float(ball["bin"]),
                ball_snr=float(ball["snr"]),
                ball_need=float(ball["need"]),
                ball_mps=float(ball["mps"]),
            )
        )
    return NearMissReport(count=int(summary["n"]), records=tuple(records))


__all__ = ["NearMiss", "NearMissReport", "new_since", "parse_near_miss_reply"]
