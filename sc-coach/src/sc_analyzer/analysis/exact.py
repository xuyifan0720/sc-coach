"""Unit positions from a recording (Windows): what the engine reported, not estimates.

Rows are the recording's units (capture/frames.py): positions as the engine reports them, cargo
at its carrier's position. The same units are counted as in the replay data's own counts
(snapshot.py): hallucinations never, units only once finished (structures while building too).
Unit type names are the engine's; they match tracker names for almost every unit.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from sc_analyzer.analysis.positions import group_points
from sc_analyzer.recording import Loaded, position
from sc_analyzer.recording.reader import apply
from sc_analyzer.replay.unit_kinds import unit_kind

ARMY = frozenset({"army", "other"})  # what snapshots count as army: unknown (new) types too
MAX_GROUP_TYPES = 4
MAX_GROUPS = 6
MAX_PATH_POINTS = 30
MAX_PATH_UNITS = 40
MAX_PATH_LOOPS = 5 * 60 * 22.4
PATH_TOLERANCE = 0.5  # map units a simplified path may stray from the recorded one


@dataclass(frozen=True)
class Placed:
    """A unit and where it is (None when the engine didn't say)."""

    row: dict
    x: float
    y: float

    @property
    def type(self) -> str:
        return self.row["type"]


def counted(row: dict, kinds: frozenset[str], unit_type: str | None = None) -> bool:
    """Whether a unit is in `kinds` (unit_kinds.UnitKind values) the way the replay data counts it."""
    if row.get("hallucination"):
        return False
    kind = unit_kind(row["type"])
    if kind not in kinds or (kind != "structure" and row.get("build_progress", 1.0) < 1.0):
        return False
    return unit_type is None or row["type"].lower() == unit_type.lower()


def placed(state: dict[int, dict], owner: int, kinds: frozenset[str], unit_type: str | None = None) -> tuple[list[Placed], list[dict]]:
    """(units with a position, units without one) of a player."""
    known, unknown = [], []
    for row in state.values():
        if row["owner"] != owner or not counted(row, kinds, unit_type):
            continue
        at = position(row, state)
        if at is None:
            unknown.append(row)
        else:
            known.append(Placed(row, at[0], at[1]))
    return known, unknown


def groups(units: list[Placed]) -> list[list[Placed]]:
    """Nearby units together, biggest group first."""
    found = group_points(units, key=lambda u: u.row["id"])
    return sorted(found, key=lambda g: (-len(g), min(u.row["id"] for u in g)))


def center_and_spread(units: Iterable[Placed]) -> tuple[tuple[float, float], float]:
    units = list(units)
    cx = sum(u.x for u in units) / len(units)
    cy = sum(u.y for u in units) / len(units)
    return (cx, cy), max(math.dist((u.x, u.y), (cx, cy)) for u in units)


def type_counts(names: Iterable[str], limit: int | None = None) -> dict[str, int]:
    """Most numerous first; beyond `limit` types, the rest as "other"."""
    counts = sorted(Counter(names).items(), key=lambda kv: (-kv[1], kv[0]))
    if limit is None or len(counts) <= limit:
        return dict(counts)
    return dict(counts[:limit]) | {"other": sum(n for _, n in counts[limit:])}


def army_groups(rows: Iterable[dict], owner: int) -> tuple[list[dict], int]:
    """A moment's army of one player, grouped: ([{units, center, spread}], groups left out)."""
    state = {r["id"]: r for r in rows}
    known, _ = placed(state, owner, ARMY)
    found = groups(known)
    shown = []
    for g in found[:MAX_GROUPS]:
        (cx, cy), spread = center_and_spread(g)
        shown.append({"units": type_counts((u.type for u in g), MAX_GROUP_TYPES), "center": [round(cx), round(cy)], "spread": round(spread, 1)})
    return shown, max(0, len(found) - MAX_GROUPS)


# --- over time ---


def states_between(loaded: Loaded, first: int, last: int) -> Iterator[tuple[int, dict[int, dict]]]:
    """The state at `first` (the last recorded loop at or before it), then every recorded loop
    up to `last`. The state dict is shared and changes between steps."""
    indexes = sorted(loaded.segments)
    segment = loaded.segments[indexes[0]]
    as_of, state = segment.state_at(first)
    yield as_of, state
    for at, line in segment.deltas:
        if at <= as_of:
            continue
        if at > last:
            return
        apply(state, line)
        yield at, state
    for index in indexes[1:]:
        for loop, later in loaded.segments[index].states():
            if loop > last:
                return
            yield loop, later


def simplify(points: list[tuple[int, float, float]], tolerance: float) -> list[tuple[int, float, float]]:
    """Ramer-Douglas-Peucker on (loop, x, y); the ends are kept. A point's error is its distance
    from where the unit would be at that loop, moving steadily between the kept points, so a
    stop or a turn back along the same line is kept."""
    if len(points) <= 2:
        return points
    worst, index = -1.0, 0
    for i in range(1, len(points) - 1):
        d = _off_course(points[i], points[0], points[-1])
        if d > worst:
            worst, index = d, i
    if worst <= tolerance:
        return [points[0], points[-1]]
    return simplify(points[: index + 1], tolerance)[:-1] + simplify(points[index:], tolerance)


def _off_course(point: tuple[int, float, float], start: tuple[int, float, float], end: tuple[int, float, float]) -> float:
    (loop, x, y), (l0, x0, y0), (l1, x1, y1) = point, start, end
    t = (loop - l0) / (l1 - l0) if l1 != l0 else 0.0
    return math.dist((x, y), (x0 + t * (x1 - x0), y0 + t * (y1 - y0)))
