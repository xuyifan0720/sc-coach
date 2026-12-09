"""Estimate where units were at a moment, from position evidence.

For each unit we take the nearest evidence before and after the moment. Its
uncertainty grows with the time gap times how fast the unit could move, and the
estimate uses whichever of the two is more certain. Structures that never flew
don't move, so they're exact. Deterministic: same replay, same answer.
"""

from __future__ import annotations

import bisect
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TypeVar

from sc_analyzer.replay.gametime import LOOPS_PER_SECOND
from sc_analyzer.replay.model import ParsedReplay, PositionEvidence, UnitRecord
from sc_analyzer.replay.unit_kinds import STRUCTURES, unit_kind
from sc_analyzer.replay.unit_stats import (
    DEFAULT_SPEED,
    FLYING_STRUCTURE_SPEED,
    FLYING_STRUCTURES,
    TOP_SPEED,
)

T = TypeVar("T")

# How much of its top speed a unit is assumed to cover per second between pieces
# of evidence. 1.0 = always moving at full speed (a safe upper bound).
DRIFT_FACTOR = 1.0

STRUCTURE_RADIUS = 1.0

# Radius limits for each confidence label; anything larger is "unknown".
CONFIDENCE_LEVELS: tuple[tuple[float, str], ...] = ((3.0, "high"), (10.0, "medium"), (25.0, "low"))


def confidence_for(radius: float) -> str:
    for limit, label in CONFIDENCE_LEVELS:
        if radius <= limit:
            return label
    return "unknown"


@dataclass(frozen=True)
class PositionEstimate:
    unit: UnitRecord
    type_name: str  # type at the queried moment
    x: float
    y: float
    radius: float  # the unit is within this distance of (x, y), if our speeds are right
    source: str  # evidence used: "created", "combat", "structure", ...
    evidence_loop: int

    @property
    def confidence(self) -> str:
        return confidence_for(self.radius)


def estimate_position(replay: ParsedReplay, unit: UnitRecord, loop: int) -> PositionEstimate | None:
    """Estimated position of `unit` at `loop`, or None if it didn't exist then."""
    return estimate_from_evidence(unit, replay.position_index.get(unit.unit_id, ()), loop)


def estimate_from_evidence(
    unit: UnitRecord,
    evidence: Sequence[PositionEvidence],
    loop: int,
    drift_factor: float = DRIFT_FACTOR,
) -> PositionEstimate | None:
    """Like estimate_position, with the evidence given (sorted by loop)."""
    if not unit.exists_at(loop):
        return None
    type_name = unit.type_at(loop)

    if _is_fixed_structure(unit, loop) and unit.start_pos is not None:
        x, y = unit.start_pos
        return PositionEstimate(unit, type_name, x, y, STRUCTURE_RADIUS, "structure", unit.started_loop)
    if not evidence:
        return None

    speed = _top_speed(unit) * drift_factor
    i = bisect.bisect_right(evidence, loop, key=lambda e: e.loop)
    best: PositionEstimate | None = None
    for ev in (evidence[i - 1] if i > 0 else None, evidence[i] if i < len(evidence) else None):
        if ev is None:
            continue
        radius = ev.radius + speed * abs(loop - ev.loop) / LOOPS_PER_SECOND
        if best is None or radius < best.radius:
            best = PositionEstimate(unit, type_name, ev.x, ev.y, radius, ev.source, ev.loop)
    return best


def _is_fixed_structure(unit: UnitRecord, loop: int) -> bool:
    """A structure that hasn't lifted off by `loop` is where it was built."""
    return all(t in STRUCTURES and t not in FLYING_STRUCTURES for at, t in unit.types if at <= loop)


def _top_speed(unit: UnitRecord) -> float:
    """Fastest of the unit's types (a sieged tank can unsiege and drive away)."""
    speeds = [
        FLYING_STRUCTURE_SPEED if t in FLYING_STRUCTURES else TOP_SPEED.get(t, DEFAULT_SPEED)
        for _, t in unit.types
    ]
    return max(speeds)


def estimate_player_units(
    replay: ParsedReplay,
    pid: int,
    loop: int,
    kinds: frozenset[str],
    unit_type: str | None = None,
) -> list[PositionEstimate]:
    """Estimates for one player's units of the given kinds (see unit_kinds.UnitKind).

    Skips hallucinations, ignored units (larva, beacons, ...) and units still in
    production; structures under construction are included.
    """
    estimates: list[PositionEstimate] = []
    for unit in replay.units_of(pid):
        if unit.hallucinated or not unit.exists_at(loop):
            continue
        type_name = unit.type_at(loop)
        kind = unit_kind(type_name)
        if kind not in kinds or (kind != "structure" and not unit.finished_by(loop)):
            continue
        if unit_type is not None and type_name.lower() != unit_type.lower():
            continue
        est = estimate_position(replay, unit, loop)
        if est is not None:
            estimates.append(est)
    return estimates


def group_estimates(estimates: Sequence[PositionEstimate], max_size: float = 8.0) -> list[list[PositionEstimate]]:
    """Group nearby estimates (see group_points). Callers should only group estimates of
    similar confidence."""
    return group_points(estimates, max_size, key=lambda e: e.unit.unit_id)


def group_points(items: Sequence[T], max_size: float = 8.0, *, key: Callable[[T], object]) -> list[list[T]]:
    """Group nearby items (anything with `x` and `y`). Every two members of a group are at most
    `max_size` apart.

    Greedy and deterministic: repeatedly take the item with the most others within max_size/2
    as a seed, and form a group of everything within max_size/2 of it. `key` breaks ties
    between items at the same place.
    """
    reach = max_size / 2
    ordered = sorted(items, key=lambda e: (e.x, e.y, key(e)))
    neighbors = [
        {j for j, b in enumerate(ordered) if math.dist((a.x, a.y), (b.x, b.y)) <= reach}
        for a in ordered
    ]
    remaining = set(range(len(ordered)))
    groups: list[list[T]] = []
    while remaining:
        # Most neighbors still ungrouped; ties go to the lowest index (stable).
        seed = max(sorted(remaining), key=lambda i: len(neighbors[i] & remaining))
        members = sorted(neighbors[seed] & remaining)
        groups.append([ordered[i] for i in members])
        remaining -= set(members)
    return groups
