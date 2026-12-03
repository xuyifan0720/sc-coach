"""What gets compared: one player's build in one game."""

from __future__ import annotations

from dataclasses import dataclass

# What a step is. The views pick steps by these.
STRUCTURE = "structure"  # any structure that isn't one of the next four
TOWNHALL = "townhall"
SUPPLY = "supply"  # Pylon, Supply Depot, Overlord
GAS = "gas"
DEFENSE = "defense"  # static defense
WORKER = "worker"
UNIT = "unit"
UPGRADE = "upgrade"
KINDS = (STRUCTURE, TOWNHALL, SUPPLY, GAS, DEFENSE, WORKER, UNIT, UPGRADE)


@dataclass(frozen=True)
class Step:
    item: str  # e.g. 'Stargate', 'Probe', 'BlinkTech'
    kind: str  # one of KINDS
    cost: int  # minerals + gas for one of them
    seconds: float  # game time. Puts the steps in order and bounds the window; never part of a score
    count: int = 1  # how many at once

    def __post_init__(self) -> None:
        if self.kind not in KINDS:
            raise ValueError(f"Unknown kind {self.kind!r} for {self.item}; kinds are {', '.join(KINDS)}")


@dataclass(frozen=True)
class Build:
    replay: str  # the caller's name for the game, e.g. the replay file's path
    player: str  # the caller's name for the player, e.g. a Battle.net handle
    race: str
    opponent_race: str
    steps: tuple[Step, ...]  # in game order
    result: str | None = None  # 'Win' or 'Loss' when known
    # The game's balance patch, e.g. '5.0.16'. The same build can look different on
    # another patch (research that takes longer finishes later in the order).
    patch: str | None = None
