"""Reads builds for `sc_analyzer.builds` out of replays: the parser that library is given.

Costs of structures and units come with the parsed replay (`unit_costs`), which
takes them from one fixed table in sc2reader: the same for every patch, with some
old or missing values (`COST_FIXES`) and none for research (`UPGRADE_COSTS`).
Both tables here cover Protoss only so far.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from sc_analyzer.analysis.build_order import BuildOrder, build_order
from sc_analyzer.builds import Build, Step
from sc_analyzer.builds.model import DEFENSE, GAS, STRUCTURE, SUPPLY, TOWNHALL, UNIT, UPGRADE, WORKER
from sc_analyzer.profile import DEFAULT_CONFIG_PATH, ReplayConfigError, read_config_section
from sc_analyzer.replay.gametime import loop_to_seconds
from sc_analyzer.replay.model import ParsedReplay
from sc_analyzer.replay.sc2reader_loader import load_parsed_replay
from sc_analyzer.replay.unit_kinds import GAS_BUILDINGS, TOWNHALLS, unit_kind

SUPPLY_ITEMS = frozenset({"Pylon", "SupplyDepot", "Overlord"})
DEFENSE_ITEMS = frozenset({"PhotonCannon", "ShieldBattery", "Bunker", "MissileTurret", "SpineCrawler", "SporeCrawler"})

# A gas building on a rich geyser is the same choice as on a normal one.
SAME_ITEM = {"AssimilatorRich": "Assimilator", "ExtractorRich": "Extractor", "RefineryRich": "Refinery"}

# minerals + gas, where sc2reader's table is out of date or has nothing.
COST_FIXES = {
    "Assimilator": 75, "ShieldBattery": 100, "RoboticsFacility": 250, "RoboticsBay": 300,
    "Immortal": 375, "WarpPrism": 250, "Tempest": 425,
}
UPGRADE_COSTS = {
    "WarpGateResearch": 100, "BlinkTech": 300, "Charge": 200, "AdeptPiercingAttack": 200,
    "ProtossGroundWeaponsLevel1": 200, "ProtossGroundArmorsLevel1": 200, "ProtossShieldsLevel1": 300,
    "ProtossAirWeaponsLevel1": 200, "ProtossAirArmorsLevel1": 300, "PsiStormTech": 400,
    "ExtendedThermalLance": 300, "GraviticDrive": 200, "ObserverGraviticBooster": 200,
    "PhoenixRangeUpgrade": 300, "VoidRaySpeedUpgrade": 200, "DarkTemplarBlinkUpgrade": 200,
    "TempestGroundAttackUpgrade": 300,
}
UNKNOWN_UPGRADE_COST = 250

_PATCH = re.compile(r"^\d+\.\d+\.\d+$")


def same_patches(config_path: Path = DEFAULT_CONFIG_PATH) -> list[list[str]]:
    """The patches that play the same, one list for each group, from the config file:

        [patches]
        same = [["5.0.15", "5.0.17"]]

    Builds are matched within one patch, and the patches of one list count as one
    (`BuildPool(same_patches=...)`). Without the setting every patch is on its own.
    """
    groups = read_config_section(config_path, "patches").get("same", [])
    lists = isinstance(groups, list) and all(isinstance(g, list) for g in groups)
    if not lists or not all(isinstance(p, str) and _PATCH.match(p) for g in groups for p in g):
        raise ReplayConfigError(
            f"{config_path}: [patches] same must be a list of lists of patches "
            f'like [["5.0.15", "5.0.17"]], not {groups!r}'
        )
    return groups

# (file contents, replay id, name for error messages) -> ParsedReplay
Loader = Callable[[bytes, str, str], ParsedReplay]


@dataclass(frozen=True)
class PlayerBuild:
    name: str
    clan: str
    handle: str
    build: Build


@dataclass(frozen=True)
class GameBuilds:
    """A game and every player's build in it: what comparing builds needs from one replay."""

    replay_id: str
    map: str
    length_s: float
    played_at: datetime | None
    patch: str
    players: tuple[PlayerBuild, ...]


def game_builds(
    replay_id: str,
    map: str,
    length_s: float,
    played_at: datetime | None,
    patch: str,
    name: str,
    players: list[tuple[str, str, str, str, str, tuple[Step, ...]]],  # name, clan, handle, race, result, steps
) -> GameBuilds:
    """`name` is what the builds call the game (`Build.replay`), e.g. the replay file's path."""
    sides = []
    for i, (who, clan, handle, race, result, steps) in enumerate(players):
        others = [p for j, p in enumerate(players) if j != i]
        build = Build(
            replay=name,
            player=handle,
            race=race,
            opponent_race=others[0][3] if len(others) == 1 else "",
            steps=steps,
            result=result if result in ("Win", "Loss") else None,
            patch=patch,
        )
        sides.append(PlayerBuild(who, clan, handle, build))
    return GameBuilds(replay_id, map, length_s, played_at, patch, tuple(sides))


def build_steps(replay: ParsedReplay, order: BuildOrder, unpriced: Counter[str] | None = None) -> tuple[Step, ...]:
    """A player's build order (one made with `include_workers`) as steps with kinds and costs.
    Cancelled steps are left out. `unpriced` counts the items no cost is known for."""
    steps = []
    for s in order.steps:
        if s.cancelled:
            continue
        item = SAME_ITEM.get(s.item, s.item)
        if s.kind == "upgrade":
            kind, cost = UPGRADE, UPGRADE_COSTS.get(item)
        else:
            kind = _kind(item, s.kind)
            cost = COST_FIXES.get(item) or sum(replay.unit_costs.get(item, (0, 0))) or None
        if cost is None:
            if unpriced is not None:
                unpriced[item] += 1
            cost = UNKNOWN_UPGRADE_COST if kind == UPGRADE else 0
        steps.append(Step(item, kind, cost, loop_to_seconds(s.loop), s.count))
    return tuple(steps)


class ReplayBuildParser:
    """A `sc_analyzer.builds.BuildParser`: every player's build in a replay file."""

    def __init__(self, loader: Loader = load_parsed_replay) -> None:
        self._loader = loader
        self.unpriced: Counter[str] = Counter()  # items a cost had to be guessed for, or had none

    def __call__(self, path: Path) -> list[Build]:
        data = Path(path).read_bytes()
        replay = self._loader(data, hashlib.sha256(data).hexdigest(), Path(path).name)
        return self.builds_in(replay, str(path))

    def builds_in(self, replay: ParsedReplay, name: str) -> list[Build]:
        return [p.build for p in self.game(replay, name).players]

    def game(self, replay: ParsedReplay, name: str) -> GameBuilds:
        """The game with every player's build. `name` is what the builds call it (`Build.replay`)."""
        return game_builds(
            replay.replay_id,
            replay.map_name,
            loop_to_seconds(replay.duration_loops),
            replay.played_at,
            replay.patch,
            name,
            [
                (
                    p.name, p.clan_tag, p.handle, p.race, p.result,
                    build_steps(replay, build_order(replay, p.pid, include_workers=True), self.unpriced),
                )
                for p in replay.players
            ],
        )


def _kind(item: str, step_kind: str) -> str:
    if step_kind == "worker":
        return WORKER
    if item in SUPPLY_ITEMS:
        return SUPPLY
    if item in TOWNHALLS:
        return TOWNHALL
    if item in GAS_BUILDINGS:
        return GAS
    if item in DEFENSE_ITEMS:
        return DEFENSE
    return STRUCTURE if unit_kind(item) == "structure" else UNIT
