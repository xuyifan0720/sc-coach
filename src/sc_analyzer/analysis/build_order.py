"""A player's build order: structures, units, morphs and upgrades over time.

What the replay records sets when each step is listed:
- structures: when construction started (what build orders usually show)
- units: when they finished (a replay doesn't record when training started)
- morphs (Orbital Command, Lair, Baneling, ...): when they finished
- upgrades: when research completed
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from sc_analyzer.replay.gametime import seconds_to_loop
from sc_analyzer.replay.model import ParsedReplay, ReplayPlayer
from sc_analyzer.replay.unit_kinds import GAS_BUILDINGS, TOWNHALLS, unit_kind

# Type changes worth a build-order line. Mode switches (depots lowering, tanks
# sieging, Gateways becoming Warp Gates after research) aren't steps.
MORPHS = frozenset({
    "OrbitalCommand", "PlanetaryFortress", "Lair", "Hive", "GreaterSpire",
    "Baneling", "Ravager", "Lurker", "BroodLord", "Overseer",
})
NOT_STEPS = frozenset({"CreepTumor", "CreepTumorBurrowed", "CreepTumorQueen"})  # spread, not build
MERGE_WINDOW = seconds_to_loop(2)  # e.g. two Marines from a Reactor become one line, count 2
WORKER_CHECKPOINTS = (4 * 60, 6 * 60, 8 * 60, 10 * 60)


@dataclass(frozen=True)
class BuildStep:
    loop: int
    item: str  # unit/structure type or upgrade name
    kind: str  # "structure", "unit", "worker", "morph" or "upgrade"
    event: str  # "started", "finished" or "researched"
    supply_used: float | None  # from the latest stats sample (up to ~7s earlier)
    supply_cap: float | None
    count: int = 1
    cancelled: bool = False  # a structure that was cancelled before finishing


@dataclass(frozen=True)
class BuildOrder:
    player: ReplayPlayer
    steps: tuple[BuildStep, ...]
    townhall_loops: tuple[int, ...]  # when each town hall after the first started (new bases, extra production Hatcheries, rebuilds)
    first_gas_loop: int | None
    first_army_loop: int | None  # first army unit finished
    workers_at: dict[int, int]  # seconds -> workers, from the game's stats


def build_order(
    replay: ParsedReplay,
    pid: int,
    start: int = 0,
    end: int | None = None,
    include_workers: bool = False,
) -> BuildOrder:
    end = replay.duration_loops if end is None else end
    raw: list[BuildStep] = []
    townhall_loops: list[int] = []
    gas_loops: list[int] = []
    army_loops: list[int] = []

    for u in replay.units_of(pid):
        if u.hallucinated:
            continue
        # Morphs count even for starting units (the first Orbital Command).
        for loop, type_name in u.types[1:]:
            if type_name in MORPHS:
                raw.append(_step(replay, pid, loop, type_name, "morph", "finished"))
        if u.started_loop == 0:  # starting workers and town hall aren't steps themselves
            continue
        first = u.types[0][1]
        kind = unit_kind(first)
        if kind == "structure" and first not in NOT_STEPS:
            cancelled = u.finished_loop is None and u.died_loop is not None and u.killer_pid is None
            raw.append(_step(replay, pid, u.started_loop, first, "structure", "started", cancelled=cancelled))
            if first in TOWNHALLS:
                townhall_loops.append(u.started_loop)
            if first in GAS_BUILDINGS:
                gas_loops.append(u.started_loop)
        elif kind == "worker":
            if include_workers:
                raw.append(_step(replay, pid, u.started_loop, first, "worker", "finished"))
        elif kind in ("army", "support", "other"):
            raw.append(_step(replay, pid, u.started_loop, first, "unit", "finished"))
            if kind == "army":
                army_loops.append(u.started_loop)

    for up in replay.upgrades:
        if up.pid == pid:
            raw.append(_step(replay, pid, up.loop, up.name, "upgrade", "researched"))

    steps = sorted((s for s in raw if start <= s.loop <= end), key=lambda s: (s.loop, s.item))
    return BuildOrder(
        player=replay.player(pid),
        steps=tuple(_merge(steps)),
        townhall_loops=tuple(sorted(townhall_loops)),
        first_gas_loop=min(gas_loops, default=None),
        first_army_loop=min(army_loops, default=None),
        workers_at=_workers_at(replay, pid),
    )


def _step(replay: ParsedReplay, pid: int, loop: int, item: str, kind: str, event: str, cancelled: bool = False) -> BuildStep:
    stats = replay.stats_at(pid, loop)
    return BuildStep(
        loop=loop,
        item=item,
        kind=kind,
        event=event,
        supply_used=stats.supply_used if stats else None,
        supply_cap=stats.supply_cap if stats else None,
        cancelled=cancelled,
    )


def _merge(steps: list[BuildStep]) -> list[BuildStep]:
    """Fold repeats of the same item that follow each other within MERGE_WINDOW."""
    merged: list[BuildStep] = []
    for s in steps:
        last = merged[-1] if merged else None
        if (
            last is not None
            and (last.item, last.event, last.cancelled) == (s.item, s.event, s.cancelled)
            and s.loop - last.loop <= MERGE_WINDOW
        ):
            merged[-1] = replace(last, count=last.count + 1)
        else:
            merged.append(s)
    return merged


def _workers_at(replay: ParsedReplay, pid: int) -> dict[int, int]:
    out = {}
    for seconds in WORKER_CHECKPOINTS:
        loop = seconds_to_loop(seconds)
        if loop > replay.duration_loops:
            break
        stats = replay.stats_at(pid, loop)
        if stats is not None:
            out[seconds] = stats.workers
    return out
