"""Game time conversions.

Replays count time in game loops. At "Faster" speed (all ladder games) there are
16 loops per game second and game seconds run 1.4x faster than real ones, so one
real second is 22.4 loops. Times shown to players and the agent are real "m:ss".
"""

from __future__ import annotations

import re

LOOPS_PER_SECOND = 22.4

_CLOCK = re.compile(r"^\s*(?:(\d+):)?(\d+(?:\.\d+)?)\s*$")


def loop_to_seconds(loop: int) -> float:
    return loop / LOOPS_PER_SECOND


def seconds_to_loop(seconds: float) -> int:
    return round(seconds * LOOPS_PER_SECOND)


def format_clock(loop: int) -> str:
    """Format a game loop as "m:ss" (real time), e.g. 6048 -> "4:30"."""
    total = round(loop_to_seconds(loop))  # round: 5:48 -> 7795 loops -> 347.99s must print 5:48
    return f"{total // 60}:{total % 60:02d}"


def parse_clock(value: str | int | float) -> float:
    """Parse "4:30", "270" or 270 into seconds of real game time."""
    if isinstance(value, bool):
        raise ValueError(f"Invalid game time: {value!r}")
    if isinstance(value, int | float):
        seconds = float(value)
    else:
        match = _CLOCK.match(value)
        if not match:
            raise ValueError(f"Invalid game time {value!r}; use m:ss like '4:30' or seconds")
        minutes, secs = match.groups()
        if minutes is not None and float(secs) >= 60:
            raise ValueError(f"Invalid game time {value!r}; seconds must be under 60")
        seconds = int(minutes or 0) * 60 + float(secs)
    if seconds < 0:
        raise ValueError(f"Game time can't be negative: {value!r}")
    return seconds
