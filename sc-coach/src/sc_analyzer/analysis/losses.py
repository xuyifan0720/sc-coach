"""Units killed by the enemy, and grouping those deaths by time and place.

Only deaths with an enemy killer count as losses. Deaths without a killer are
morphs (Larva into eggs, Drones into buildings, High Templar into an Archon);
deaths by the unit's own player are MULEs and grenades expiring and Sentry
hallucinations ending.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass

from sc_analyzer.replay.gametime import LOOPS_PER_SECOND
from sc_analyzer.replay.model import ParsedReplay, Position, UnitRecord
from sc_analyzer.replay.unit_kinds import UnitKind, unit_kind


@dataclass(frozen=True)
class Death:
    unit: UnitRecord
    loop: int
    pos: Position
    type_name: str  # type when it died
    kind: UnitKind  # "army", "worker", "structure", "support" or "other"
    value: int  # minerals + gas
    killer_pid: int
    killer_type: str | None  # type of the killing unit, if known


def enemy_kills(replay: ParsedReplay) -> tuple[Death, ...]:
    """Every unit killed by the enemy, in time order. A few ms even for long games."""
    units = replay.units_by_id
    deaths: list[Death] = []
    for u in replay.units:
        if (
            u.died_loop is None
            or u.death_pos is None
            or u.hallucinated
            or u.killer_pid is None
            or u.killer_pid == u.owner_pid
        ):
            continue
        type_name = u.type_at(u.died_loop)
        kind = unit_kind(type_name)
        if kind == "ignored":
            continue
        killer = units.get(u.killer_unit_id) if u.killer_unit_id is not None else None
        deaths.append(
            Death(
                unit=u,
                loop=u.died_loop,
                pos=u.death_pos,
                type_name=type_name,
                kind=kind,
                value=replay.unit_value(type_name),
                killer_pid=u.killer_pid,
                killer_type=killer.type_at(u.died_loop) if killer else None,
            )
        )
    deaths.sort(key=lambda d: (d.loop, d.unit.unit_id))
    return tuple(deaths)


def group_deaths(deaths: Sequence[Death], max_gap_s: float, max_distance: float) -> list[list[Death]]:
    """Group deaths into events: two deaths are linked if they're within `max_gap_s`
    seconds and `max_distance` map units of each other, and linked deaths form one
    event (so a fight that moves across the map stays one event).

    `deaths` must be sorted by time. Groups come back in time order.
    """
    max_gap = max_gap_s * LOOPS_PER_SECOND
    parent = list(range(len(deaths)))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, d in enumerate(deaths):
        j = i - 1
        while j >= 0 and d.loop - deaths[j].loop <= max_gap:
            if math.dist(d.pos, deaths[j].pos) <= max_distance:
                parent[root(i)] = root(j)
            j -= 1

    groups: dict[int, list[Death]] = defaultdict(list)
    for i, d in enumerate(deaths):
        groups[root(i)].append(d)
    return sorted(groups.values(), key=lambda g: (g[0].loop, g[0].unit.unit_id))


def center_of(deaths: Sequence[Death]) -> tuple[float, float, float]:
    """(x, y, spread): average position and distance of the farthest death from it."""
    cx = sum(d.pos[0] for d in deaths) / len(deaths)
    cy = sum(d.pos[1] for d in deaths) / len(deaths)
    spread = max(math.dist((cx, cy), d.pos) for d in deaths)
    return cx, cy, spread
