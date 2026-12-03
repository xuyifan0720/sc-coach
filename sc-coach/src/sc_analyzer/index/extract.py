"""Turn a parsed replay into its rows for the replay index. Reads no files, writes nothing.

`timings.what` names:
- `base_2`, `base_3`, ...: the player's 2nd, 3rd, ... town hall was started. Counts
  every town hall that wasn't cancelled, so also a rebuilt one or an extra Hatchery.
- `first_gas`: the first gas building was started.
- `first_army`: the first army unit finished.
- a structure's name (`Stargate`, `SpawningPool`): the first one was started. Town
  halls and gas buildings only appear as the names above.
- `OrbitalCommand`, `PlanetaryFortress`, `Lair`, `Hive`, `GreaterSpire`: the first
  one finished morphing.
- a unit's name (`Oracle`, `Overlord`, `Baneling`): the first one finished. Workers
  have none.
- an upgrade's name (`WarpGateResearch`, `Stimpack`): its research finished.

Fights and harassment are the ones `get_engagements` and `get_harassment` list by
default: fights where at least 1000 value died, events with at least 3 workers lost.
"""

from __future__ import annotations

from collections.abc import Iterator

from collections import Counter

from sc_analyzer.analysis.build_order import BuildOrder, build_order
from sc_analyzer.analysis.engagements import find_engagements
from sc_analyzer.analysis.harassment import find_harassment
from sc_analyzer.index.builds import build_rows
from sc_analyzer.index.rows import (
    FightRow,
    FightSideRow,
    HarassRow,
    IndexedGame,
    MinuteRow,
    PlayerRow,
    TimingRow,
    UnitsMadeRow,
)
from sc_analyzer.replay.gametime import loop_to_seconds, seconds_to_loop
from sc_analyzer.replay.model import ParsedReplay
from sc_analyzer.replay.unit_kinds import GAS_BUILDINGS, TOWNHALLS, unit_kind

RACES = frozenset({"Protoss", "Terran", "Zerg"})
SUPPLY_LIMIT = 200  # the replay counts supply structures past this; the game shows 200


def skip_reason(replay: ParsedReplay) -> str | None:
    """Why this game stays out of the index, or None when it goes in.

    Only 1v1 games between two people are indexed, ladder or custom: no co-op, team
    games, arcade maps, mods with other races or games against the computer.
    """
    if replay.game_type != "1v1":
        return f"not a 1v1 game ({replay.game_type or 'unknown type'})"
    if not all(p.is_human for p in replay.players):
        return "a game against the computer"
    other = sorted({p.race for p in replay.players} - RACES)
    if other:
        return f"not a standard game (race {other[0]!r})"
    if replay.played_at is None:
        return "the replay has no date"
    return None


def index_rows(replay: ParsedReplay) -> IndexedGame:
    """The index rows for a game that `skip_reason` lets in."""
    reason = skip_reason(replay)
    if reason is not None:
        raise ValueError(f"Not indexed: {reason}")
    orders = [build_order(replay, p.pid, include_workers=True) for p in replay.players]
    fights = find_engagements(replay)
    return IndexedGame(
        replay_id=replay.replay_id,
        played_at=replay.played_at,
        map=replay.map_name,
        length_seconds=round(replay.duration_seconds),
        game_version=replay.game_version,
        category=replay.category,
        players=tuple(
            PlayerRow(p.pid, p.name, p.clan_tag, p.handle, p.race, p.result, p.mmr) for p in replay.players
        ),
        timings=tuple(t for order in orders for t in _timings(order)),
        minutes=tuple(m for p in replay.players for m in _minutes(replay, p.pid)),
        units_made=tuple(u for order in orders for u in _units_made(order)),
        fights=tuple(
            FightRow(n, _seconds(f.start_loop), _seconds(f.end_loop), f.kind) for n, f in enumerate(fights, start=1)
        ),
        fight_sides=tuple(
            FightSideRow(
                n, s.player.pid, s.army_value_lost, s.structure_value_lost, s.army_value_before, s.army_value_after
            )
            for n, f in enumerate(fights, start=1)
            for s in f.sides
        ),
        harassment=tuple(
            HarassRow(
                n, e.victim.pid, _seconds(e.start_loop), _seconds(e.end_loop), e.worker_count,
                e.workers_before, e.workers_after,
            )
            for n, e in enumerate(find_harassment(replay), start=1)
        ),
        builds=build_rows(replay, orders),
    )


def _seconds(loop: int) -> int:
    return round(loop_to_seconds(loop))


def _timings(order: BuildOrder) -> list[TimingRow]:
    pid = order.player.pid
    loops: dict[str, int] = {}  # what -> when it first happened
    bases = 1
    for step in order.steps:  # in time order
        if step.cancelled:
            continue
        if step.kind == "structure" and step.item in TOWNHALLS:
            for _ in range(step.count):
                bases += 1
                loops[f"base_{bases}"] = step.loop
        elif step.kind == "structure" and step.item in GAS_BUILDINGS:
            loops.setdefault("first_gas", step.loop)
        elif step.kind in ("structure", "upgrade", "unit", "morph"):  # not workers
            loops.setdefault(step.item, step.loop)
    if order.first_army_loop is not None:
        loops["first_army"] = order.first_army_loop
    return [TimingRow(pid, what, _seconds(loop)) for what, loop in loops.items()]


def _units_made(order: BuildOrder) -> list[UnitsMadeRow]:
    """How many of each unit finished in each game minute. Morphs count as the unit they become."""
    made: Counter[tuple[int, str]] = Counter()
    for step in order.steps:
        if step.kind in ("unit", "worker") or step.kind == "morph" and unit_kind(step.item) != "structure":
            made[int(loop_to_seconds(step.loop) // 60) + 1, step.item] += step.count
    return [UnitsMadeRow(order.player.pid, minute, unit, count) for (minute, unit), count in sorted(made.items())]


def _minutes(replay: ParsedReplay, pid: int) -> Iterator[MinuteRow]:
    for minute in range(1, int(replay.duration_seconds // 60) + 1):
        s = replay.stats_at(pid, seconds_to_loop(minute * 60))  # the game samples about every 7 s
        if s is None:
            continue
        yield MinuteRow(
            pid=pid,
            minute=minute,
            workers=s.workers,
            supply_used=s.supply_used,
            supply_cap=min(int(s.supply_cap), SUPPLY_LIMIT),
            army_value=s.army_value,
            minerals=s.minerals,
            vespene=s.vespene,
            mineral_income=s.mineral_income,
            vespene_income=s.vespene_income,
            resources_lost=s.resources_lost,
            resources_killed=s.resources_killed,
        )
