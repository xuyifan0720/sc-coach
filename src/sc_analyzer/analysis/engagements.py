"""Fights between armies, found by grouping army and structure deaths.

Worker deaths are left out here (see `harassment`). Deaths within 10s and 15 map
units of each other are linked, linked deaths form one engagement, and only
engagements where enough value died are kept.
"""

from __future__ import annotations

import bisect
import math
from collections import Counter
from dataclasses import dataclass

from sc_analyzer.analysis.losses import Death, center_of, enemy_kills, group_deaths
from sc_analyzer.replay.gametime import seconds_to_loop
from sc_analyzer.replay.model import ParsedReplay, ReplayPlayer
from sc_analyzer.replay.unit_kinds import unit_kind

GAP_S = 10
DISTANCE = 15
PEAK_WINDOW = seconds_to_loop(5)
# A unit counts as involved if it has evidence (combat sample, kill, death) this
# close to the fight, from shortly before it started until it ended.
INVOLVED_MARGIN = 10
INVOLVED_LEAD = seconds_to_loop(5)
_ARMY_KINDS = frozenset({"army", "support", "other"})
_INVOLVED_SOURCES = frozenset({"combat", "killer", "died"})


@dataclass(frozen=True)
class SideResult:
    player: ReplayPlayer
    units_lost: dict[str, int]
    army_value_lost: int
    structure_value_lost: int
    army_value_before: int | None  # from the stats sample just before the fight
    army_value_after: int | None  # from the first stats sample after it
    involved: dict[str, int]  # army units seen in the fight (a lower bound), lost ones included

    @property
    def value_lost(self) -> int:
        return self.army_value_lost + self.structure_value_lost


@dataclass(frozen=True)
class Engagement:
    start_loop: int
    end_loop: int
    peak_loop: int  # start of the 5 seconds in which the most value died
    center: tuple[float, float]
    spread: float  # distance of the farthest death from the center
    kind: str  # "army fight", "one-sided" or "base attack"
    sides: tuple[SideResult, ...]
    deaths: tuple[Death, ...]  # every army/structure death in the fight, in time order

    @property
    def value_lost(self) -> int:
        return sum(s.value_lost for s in self.sides)


def find_engagements(replay: ParsedReplay, min_value: int = 1000) -> list[Engagement]:
    deaths = [d for d in enemy_kills(replay) if d.kind != "worker"]
    involvement = _InvolvementIndex(replay)
    engagements = []
    for group in group_deaths(deaths, GAP_S, DISTANCE):
        if sum(d.value for d in group) >= min_value:
            engagements.append(_engagement(replay, group, involvement))
    return engagements


def _engagement(replay: ParsedReplay, group: list[Death], involvement: _InvolvementIndex) -> Engagement:
    start, end = group[0].loop, group[-1].loop
    cx, cy, spread = center_of(group)
    involved = involvement.units_near(cx, cy, spread + INVOLVED_MARGIN, start - INVOLVED_LEAD, end)

    sides = []
    for p in replay.players:
        lost = [d for d in group if d.unit.owner_pid == p.pid]
        before = replay.stats_at(p.pid, start - 1)
        after = replay.stats_after(p.pid, end)
        sides.append(
            SideResult(
                player=p,
                units_lost=_counts(d.type_name for d in lost),
                army_value_lost=sum(d.value for d in lost if d.kind in _ARMY_KINDS),
                structure_value_lost=sum(d.value for d in lost if d.kind == "structure"),
                army_value_before=before.army_value if before else None,
                army_value_after=after.army_value if after else None,
                involved=involved.get(p.pid, {}),
            )
        )
    return Engagement(
        start_loop=start,
        end_loop=end,
        peak_loop=_peak(group),
        center=(cx, cy),
        spread=spread,
        kind=_kind(sides),
        sides=tuple(sides),
        deaths=tuple(group),
    )


def _kind(sides: list[SideResult]) -> str:
    total = sum(s.value_lost for s in sides)
    if sum(s.structure_value_lost for s in sides) >= 0.5 * total:
        return "base attack"
    if all(s.army_value_lost >= 0.1 * total for s in sides):
        return "army fight"
    return "one-sided"


def _peak(group: list[Death]) -> int:
    """Start of the PEAK_WINDOW with the most value lost (the spike inside the fight)."""
    loops = [d.loop for d in group]
    best_loop, best_value = group[0].loop, -1
    for i, d in enumerate(group):
        j = bisect.bisect_right(loops, d.loop + PEAK_WINDOW)
        value = sum(x.value for x in group[i:j])
        if value > best_value:
            best_loop, best_value = d.loop, value
    return best_loop


class _InvolvementIndex:
    """Combat-related position evidence of army units, sorted by time, for fast window queries."""

    def __init__(self, replay: ParsedReplay) -> None:
        units = replay.units_by_id
        rows = []
        for uid, evidence in replay.position_index.items():
            unit = units.get(uid)
            if unit is None or unit.hallucinated:
                continue
            for e in evidence:
                if e.source in _INVOLVED_SOURCES:
                    rows.append((e.loop, e.x, e.y, uid))
        rows.sort()
        self._rows = rows
        self._loops = [r[0] for r in rows]
        self._units = units

    def units_near(self, x: float, y: float, radius: float, start: int, end: int) -> dict[int, dict[str, int]]:
        """owner pid -> army unit types with evidence within `radius` of (x, y) between start and end."""
        lo = bisect.bisect_left(self._loops, start)
        hi = bisect.bisect_right(self._loops, end)
        seen: dict[int, str] = {}
        for loop, ex, ey, uid in self._rows[lo:hi]:
            if uid not in seen and math.dist((x, y), (ex, ey)) <= radius:
                type_name = self._units[uid].type_at(loop)
                if unit_kind(type_name) in _ARMY_KINDS:
                    seen[uid] = type_name
        by_owner: dict[int, Counter[str]] = {}
        for uid, type_name in seen.items():
            by_owner.setdefault(self._units[uid].owner_pid, Counter())[type_name] += 1
        return {pid: _counts(c.elements()) for pid, c in by_owner.items()}


def _counts(names) -> dict[str, int]:
    return dict(sorted(Counter(names).items(), key=lambda kv: (-kv[1], kv[0])))
