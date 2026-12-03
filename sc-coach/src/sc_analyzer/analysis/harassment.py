"""Harassment: workers killed by the enemy, grouped into events.

Worker deaths of one player within 20s and 15 map units of each other form one
event (harass trickles: a mine drop, an Oracle, Hellions running by). Only events
near one of the victim's town halls count: workers dying far from home were pulled
into an attack (SCV pull, worker rush) or scouting. Workers that die in a big army
fight at a base show up here too.
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass

from sc_analyzer.analysis.losses import Death, center_of, enemy_kills, group_deaths
from sc_analyzer.replay.gametime import seconds_to_loop
from sc_analyzer.replay.model import ParsedReplay, ReplayPlayer
from sc_analyzer.replay.unit_kinds import TOWNHALLS

GAP_S = 20
DISTANCE = 15
BASE_RADIUS = 25  # how close to one of the victim's town halls the workers must die
# Harassing units the victim killed: this close to the event, until shortly after it.
RESPONSE_MARGIN = 10
RESPONSE_TAIL = seconds_to_loop(10)


@dataclass(frozen=True)
class NearestBase:
    type_name: str
    position: tuple[int, int]
    distance: float


@dataclass(frozen=True)
class HarassEvent:
    start_loop: int
    end_loop: int
    center: tuple[float, float]
    spread: float
    victim: ReplayPlayer
    attacker: ReplayPlayer
    workers_lost: dict[str, int]
    killed_by: dict[str, int]  # killing unit types
    attackers_lost: dict[str, int]  # attacker's army units the victim killed during/right after
    nearest_base: NearestBase | None  # victim's closest town hall when it started (always within BASE_RADIUS)
    workers_before: int | None  # from the stats sample just before
    workers_after: int | None  # from the first stats sample after

    @property
    def worker_count(self) -> int:
        return sum(self.workers_lost.values())


def find_harassment(replay: ParsedReplay, min_workers: int = 3) -> list[HarassEvent]:
    kills = enemy_kills(replay)
    events: list[HarassEvent] = []
    for victim in replay.players:
        worker_deaths = [d for d in kills if d.kind == "worker" and d.unit.owner_pid == victim.pid]
        for group in group_deaths(worker_deaths, GAP_S, DISTANCE):
            if len(group) < min_workers:
                continue
            event = _event(replay, victim, group, kills)
            if event.nearest_base is not None and event.nearest_base.distance <= BASE_RADIUS:
                events.append(event)
    events.sort(key=lambda e: (e.start_loop, e.victim.pid))
    return events


def _event(replay: ParsedReplay, victim: ReplayPlayer, group: list[Death], kills: tuple[Death, ...]) -> HarassEvent:
    start, end = group[0].loop, group[-1].loop
    cx, cy, spread = center_of(group)
    attacker_pid = Counter(d.killer_pid for d in group).most_common(1)[0][0]
    attackers_lost = [
        d for d in kills
        if d.unit.owner_pid == attacker_pid
        and d.killer_pid == victim.pid
        and d.kind != "worker"
        and start <= d.loop <= end + RESPONSE_TAIL
        and math.dist((cx, cy), d.pos) <= spread + RESPONSE_MARGIN
    ]
    before = replay.stats_at(victim.pid, start - 1)
    after = replay.stats_after(victim.pid, end)
    return HarassEvent(
        start_loop=start,
        end_loop=end,
        center=(cx, cy),
        spread=spread,
        victim=victim,
        attacker=replay.player(attacker_pid),
        workers_lost=_counts(d.type_name for d in group),
        killed_by=_counts(d.killer_type or "unknown" for d in group),
        attackers_lost=_counts(d.type_name for d in attackers_lost),
        nearest_base=_nearest_base(replay, victim.pid, start, (cx, cy)),
        workers_before=before.workers if before else None,
        workers_after=after.workers if after else None,
    )


def _nearest_base(replay: ParsedReplay, pid: int, loop: int, point: tuple[float, float]) -> NearestBase | None:
    best: NearestBase | None = None
    for u in replay.units_of(pid):
        if u.start_pos is None or not u.exists_at(loop):
            continue
        type_name = u.type_at(loop)
        if type_name not in TOWNHALLS:
            continue
        distance = math.dist(point, u.start_pos)
        if best is None or distance < best.distance:
            best = NearestBase(type_name, u.start_pos, distance)
    return best


def _counts(names) -> dict[str, int]:
    return dict(sorted(Counter(names).items(), key=lambda kv: (-kv[1], kv[0])))
