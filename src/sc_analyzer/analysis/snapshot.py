"""Game state at a moment in time, rebuilt from a ParsedReplay."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from sc_analyzer.replay.model import ParsedReplay, ReplayPlayer
from sc_analyzer.replay.unit_kinds import unit_kind


@dataclass(frozen=True)
class PlayerSnapshot:
    player: ReplayPlayer
    stats_loop: int | None  # loop of the stats sample used (stats are recorded every ~7s)
    supply_used: float
    supply_cap: float
    minerals: int
    vespene: int
    mineral_income: int  # per minute
    vespene_income: int
    workers: int
    army_value: int  # minerals + gas
    resources_lost: int
    resources_killed: int
    army: dict[str, int]  # finished army units by type
    support: dict[str, int]  # overlords, overseers
    structures: dict[str, int]  # finished structures by type
    structures_in_progress: dict[str, int]
    upgrades: tuple[str, ...]  # finished research, in completion order
    units_lost: dict[str, int]  # by type at death, workers and structures included


@dataclass(frozen=True)
class GameSnapshot:
    loop: int
    players: tuple[PlayerSnapshot, ...]


def take_snapshot(replay: ParsedReplay, loop: int) -> GameSnapshot:
    """State of every player at `loop`. Clamped to the end of the game."""
    loop = max(0, min(loop, replay.duration_loops))
    return GameSnapshot(loop=loop, players=tuple(_player_snapshot(replay, p, loop) for p in replay.players))


def _player_snapshot(replay: ParsedReplay, player: ReplayPlayer, loop: int) -> PlayerSnapshot:
    army: Counter[str] = Counter()
    support: Counter[str] = Counter()
    structures: Counter[str] = Counter()
    in_progress: Counter[str] = Counter()
    lost: Counter[str] = Counter()

    for unit in replay.units_of(player.pid):
        if unit.hallucinated:
            continue
        if unit.died_loop is not None and unit.died_loop <= loop:
            type_name = unit.type_at(unit.died_loop)
            if unit_kind(type_name) != "ignored":
                lost[type_name] += 1
            continue
        if not unit.exists_at(loop):
            continue
        type_name = unit.type_at(loop)
        kind = unit_kind(type_name)
        if kind == "structure":
            (structures if unit.finished_by(loop) else in_progress)[type_name] += 1
        elif not unit.finished_by(loop):
            continue  # only structures show up while in production
        elif kind == "army":
            army[type_name] += 1
        elif kind == "support":
            support[type_name] += 1
        elif kind == "other":
            army[type_name] += 1  # unknown type, most likely a new unit: show rather than hide

    stats = replay.stats_at(player.pid, loop)
    upgrades = tuple(u.name for u in replay.upgrades if u.pid == player.pid and u.loop <= loop)

    return PlayerSnapshot(
        player=player,
        stats_loop=stats.loop if stats else None,
        supply_used=stats.supply_used if stats else 0,
        supply_cap=stats.supply_cap if stats else 0,
        minerals=stats.minerals if stats else 0,
        vespene=stats.vespene if stats else 0,
        mineral_income=stats.mineral_income if stats else 0,
        vespene_income=stats.vespene_income if stats else 0,
        workers=stats.workers if stats else 0,
        army_value=stats.army_value if stats else 0,
        resources_lost=stats.resources_lost if stats else 0,
        resources_killed=stats.resources_killed if stats else 0,
        army=_sorted(army),
        support=_sorted(support),
        structures=_sorted(structures),
        structures_in_progress=_sorted(in_progress),
        upgrades=upgrades,
        units_lost=_sorted(lost),
    )


def _sorted(counts: Counter[str]) -> dict[str, int]:
    """Most common first, ties by name, so output is stable."""
    return dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))
