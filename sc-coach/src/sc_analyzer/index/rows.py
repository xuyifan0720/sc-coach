"""What goes into the replay index for one game (see `schema` for the tables).

The row types list their fields in the tables' column order, after `game_id`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class FileStamp:
    """A replay file as the indexer saw it. A changed size or time means: read it again."""

    path: str
    size: int
    mtime_ns: int


@dataclass(frozen=True)
class PlayerRow:
    pid: int
    name: str
    clan: str
    handle: str
    race: str
    result: str
    mmr: int | None


@dataclass(frozen=True)
class TimingRow:
    pid: int
    what: str
    seconds: int


@dataclass(frozen=True)
class MinuteRow:
    pid: int
    minute: int
    workers: int
    supply_used: float
    supply_cap: int
    army_value: int
    minerals: int
    vespene: int
    mineral_income: int
    vespene_income: int
    resources_lost: int
    resources_killed: int


@dataclass(frozen=True)
class UnitsMadeRow:
    pid: int
    minute: int
    unit: str
    count: int


@dataclass(frozen=True)
class FightRow:
    fight: int
    start_seconds: int
    end_seconds: int
    kind: str


@dataclass(frozen=True)
class FightSideRow:
    fight: int
    pid: int
    army_value_lost: int
    structure_value_lost: int
    army_value_before: int | None
    army_value_after: int | None


@dataclass(frozen=True)
class HarassRow:
    event: int
    pid: int  # the player who lost the workers
    start_seconds: int
    end_seconds: int
    workers_lost: int
    workers_before: int | None
    workers_after: int | None


@dataclass(frozen=True)
class BuildRow:
    pid: int
    steps: str  # JSON, see `builds`


@dataclass(frozen=True)
class IndexedGame:
    replay_id: str
    played_at: datetime  # timezone-aware
    map: str
    length_seconds: int
    game_version: str
    category: str
    players: tuple[PlayerRow, ...]
    timings: tuple[TimingRow, ...] = ()
    minutes: tuple[MinuteRow, ...] = ()
    units_made: tuple[UnitsMadeRow, ...] = ()
    fights: tuple[FightRow, ...] = ()
    fight_sides: tuple[FightSideRow, ...] = ()  # one per player for each of `fights`
    harassment: tuple[HarassRow, ...] = ()
    builds: tuple[BuildRow, ...] = ()  # one per player
