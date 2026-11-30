"""Our own representation of a parsed replay.

Built once per replay by a loader (see `sc2reader_loader`), then queried by
analysis code and tools. Nothing here depends on sc2reader, so the parsing
library can be swapped without touching tools.

Units are stored as lifespans (started / finished / died plus type changes), so
"what existed at time T" is a filter over units rather than a replay of events.
"""

from __future__ import annotations

import bisect
from dataclasses import dataclass, field
from datetime import datetime
from functools import cached_property

from sc_analyzer.replay.gametime import loop_to_seconds

Position = tuple[int, int]


@dataclass(frozen=True)
class ReplayPlayer:
    pid: int  # player id in the replay, starting at 1
    name: str
    clan_tag: str
    race: str
    result: str  # "Win", "Loss", "Tie" or "Undecided"
    handle: str  # Battle.net handle, e.g. "1-S2-1-1111111"; "" for a computer player
    color: str | None = None  # in-game color, e.g. "Red"
    # Matchmaking rating going into the game. None when the replay has none: custom
    # games, co-op, and some ladder opponents.
    mmr: int | None = None
    is_human: bool = True  # False for a computer player


@dataclass(frozen=True)
class UnitRecord:
    unit_id: int
    owner_pid: int
    types: tuple[tuple[int, str], ...]  # (loop, type name) for each type change, sorted
    started_loop: int  # when it appeared (construction start for structures)
    finished_loop: int | None  # None if never finished
    died_loop: int | None  # None if alive at the end
    start_pos: Position | None
    death_pos: Position | None = None
    killer_pid: int | None = None
    killer_unit_id: int | None = None
    hallucinated: bool = False  # Sentry hallucination: costs nothing, not a real unit

    def type_at(self, loop: int) -> str:
        """Unit type at a loop, e.g. "Gateway" before warp gate research, then "WarpGate"."""
        i = bisect.bisect_right(self.types, loop, key=lambda t: t[0]) - 1
        return self.types[max(i, 0)][1]

    @property
    def final_type(self) -> str:
        return self.types[-1][1]

    def exists_at(self, loop: int) -> bool:
        return self.started_loop <= loop and (self.died_loop is None or self.died_loop > loop)

    def finished_by(self, loop: int) -> bool:
        return self.finished_loop is not None and self.finished_loop <= loop


@dataclass(frozen=True)
class StatsSample:
    """One per-player stats row. The game records these about every 7 seconds."""

    loop: int
    minerals: int  # unspent bank
    vespene: int
    mineral_income: int  # per minute
    vespene_income: int
    supply_used: float
    supply_cap: float
    workers: int
    army_value: int  # minerals + gas of current army units
    resources_lost: int  # total minerals + gas lost so far
    resources_killed: int  # total minerals + gas of enemy units killed so far


@dataclass(frozen=True)
class PositionEvidence:
    """Where a unit was (within `radius`) at a moment, and why we know."""

    unit_id: int
    loop: int
    x: float
    y: float
    radius: float
    source: str  # "created", "died", "combat", "builder", "killer", "landed"


@dataclass(frozen=True)
class UpgradeRecord:
    loop: int
    pid: int
    name: str


def patch_of(game_version: str) -> str:
    """'5.0.16' for '5.0.16.97563': the balance patch, without the build number of its hotfixes."""
    return ".".join(game_version.split(".")[:3])


@dataclass(frozen=True)
class ParsedReplay:
    replay_id: str  # sha256 of the file contents
    map_name: str
    game_version: str
    base_build: int
    duration_loops: int
    players: tuple[ReplayPlayer, ...]
    units: tuple[UnitRecord, ...]
    stats: dict[int, tuple[StatsSample, ...]] = field(default_factory=dict)  # pid -> samples
    upgrades: tuple[UpgradeRecord, ...] = ()  # completed research, cosmetics excluded
    # Unit type -> (minerals, gas). Sums over killed units match the game's own
    # "resources lost" counter within a few percent.
    unit_costs: dict[str, tuple[int, int]] = field(default_factory=dict)
    # Position evidence found while parsing (combat samples, builders, landings). Evidence that follows from `units` (created, died, killer) is
    # added when the index is built.
    evidence: tuple[PositionEvidence, ...] = ()
    map_hash: str | None = None  # names the map file in SC2's cache (sha256 hex)
    played_at: datetime | None = None  # when the game ended (UTC)
    # Team sizes counted from the players in the game: "1v1", "2v2", "FFA", ... Co-op
    # missions count their computer players, e.g. "3v3".
    game_type: str = ""
    # How the game was set up: "Ladder" (matchmaking, which includes co-op), "Private"
    # (custom lobby) or "Public" (open lobby, e.g. arcade).
    category: str = ""

    @property
    def patch(self) -> str:
        return patch_of(self.game_version)

    @cached_property
    def position_index(self) -> dict[int, tuple[PositionEvidence, ...]]:
        """unit_id -> all its position evidence, sorted by time. Built on first use."""
        from sc_analyzer.replay.positions import build_position_index  # avoids an import cycle

        return build_position_index(self)

    @cached_property
    def units_by_id(self) -> dict[int, UnitRecord]:
        return {u.unit_id: u for u in self.units}

    @property
    def duration_seconds(self) -> float:
        return loop_to_seconds(self.duration_loops)

    def player(self, pid: int) -> ReplayPlayer:
        for p in self.players:
            if p.pid == pid:
                return p
        raise KeyError(f"No player with pid {pid}")

    @cached_property
    def _units_by_owner(self) -> dict[int, tuple[UnitRecord, ...]]:
        grouped: dict[int, list[UnitRecord]] = {p.pid: [] for p in self.players}
        for u in self.units:
            grouped.setdefault(u.owner_pid, []).append(u)
        return {pid: tuple(us) for pid, us in grouped.items()}

    def units_of(self, pid: int) -> tuple[UnitRecord, ...]:
        return self._units_by_owner.get(pid, ())

    def stats_at(self, pid: int, loop: int) -> StatsSample | None:
        """Latest stats sample at or before `loop`, or None before the first one."""
        samples = self.stats.get(pid, ())
        i = bisect.bisect_right(samples, loop, key=lambda s: s.loop) - 1
        return samples[i] if i >= 0 else None

    def stats_after(self, pid: int, loop: int) -> StatsSample | None:
        """Earliest stats sample at or after `loop`, or None after the last one."""
        samples = self.stats.get(pid, ())
        i = bisect.bisect_left(samples, loop, key=lambda s: s.loop)
        return samples[i] if i < len(samples) else None

    def unit_value(self, type_name: str) -> int:
        minerals, gas = self.unit_costs.get(type_name, (0, 0))
        return minerals + gas
