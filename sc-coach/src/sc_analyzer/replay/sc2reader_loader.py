"""Build a ParsedReplay with sc2reader.

The only module that imports sc2reader. Everything is converted into our own
types right away, so tools never handle sc2reader objects.
"""

from __future__ import annotations

import io
import math
import struct
from dataclasses import dataclass

import sc2reader
from sc2reader.data import datapacks
from sc2reader.engine import GameEngine
from sc2reader.engine.plugins import ContextLoader, GameHeartNormalizer, SelectionTracker
from sc2reader.exceptions import SC2ReaderError

from sc_analyzer.replay.gametime import seconds_to_loop
from sc_analyzer.replay.model import (
    ParsedReplay,
    Position,
    PositionEvidence,
    ReplayPlayer,
    StatsSample,
    UnitRecord,
    UpgradeRecord,
)
from sc_analyzer.replay.parser import InvalidReplayError
from sc_analyzer.replay.unit_kinds import STRUCTURES, WORKERS, is_cosmetic_upgrade
from sc_analyzer.replay.unit_stats import FLYING_STRUCTURES

# Errors sc2reader lets through when a file is corrupt or truncated.
_DECODE_ERRORS = (SC2ReaderError, KeyError, IndexError, ValueError, struct.error, EOFError)

COMBAT_RADIUS = 1.5  # combat position samples are rounded to whole map units
BUILDER_RADIUS = 3.5  # builder stands next to the footprint; a Nexus is 5x5
LANDED_RADIUS = 1.5
BUILD_MATCH_DISTANCE = 2.5  # command target vs. structure position
BUILD_MATCH_WINDOW = seconds_to_loop(60)  # worker walking to the build site
HALLUCINATION_WINDOW = seconds_to_loop(1)  # the cast is instant: the unit appears on the command's loop

# Build ability suffixes whose structure has a different type name.
_BUILT_TYPES = {"CreepTumor": ("CreepTumorQueen", "CreepTumor"), "NydusCanal": ("NydusWorm",)}

# sc2reader's ability table (ids -> names) for each patch from 5.0.12 to 5.0.17, newest first. sc2reader
# picks it by build number, with cutoffs that don't match the patches: the ids changed in
# 5.0.14 (93333), not at its 95122, and the first 5.0.16 builds (97172, 97337) are below its
# 97364. China's servers also number builds their own way (5.0.15.95435 at the 2025 relaunch,
# against the global 5.0.15.95299), while the patch in the header is the same on every server.
# Checked on the user's games of each patch: with these tables every ability id that differs
# between them is used by the right race (Chrono Boost by Protoss, Overseer morphs by Zerg).
# Later patches are left to sc2reader, whose updates may bring a table for them.
_TABLES_BY_PATCH = (((5, 0, 16), "97364"), ((5, 0, 14), "96883"), ((5, 0, 12), "89720"))
_LAST_CHECKED_PATCH = (5, 0, 17)


def ability_table(patch: tuple[int, ...]) -> str | None:
    """sc2reader's ability table for a patch like (5, 0, 15); None (sc2reader's own choice) outside
    the patches checked, 5.0.12 to 5.0.17."""
    if not (5, 0, 12) <= patch <= _LAST_CHECKED_PATCH:
        return None
    return next((table for first, table in _TABLES_BY_PATCH if patch >= first), None)


class _Replay(sc2reader.resources.Replay):
    def _get_datapack(self):
        table = ability_table(tuple(self.versions[1:4])) if self.expansion == "LotV" else None
        return datapacks["LotV"][table] if table else super()._get_datapack()


_FACTORY = sc2reader.factories.SC2Factory()  # like sc2reader.load_replay's: no plugins, no cache


def load_parsed_replay(data: bytes, replay_id: str, name: str = "replay") -> ParsedReplay:
    """Parse replay file contents. `name` is only used in error messages."""
    recorder = _CommandRecorder()
    # Our own engine, so sc2reader's global defaults stay untouched.
    engine = GameEngine(
        plugins=[GameHeartNormalizer(), ContextLoader(), SelectionTracker(), recorder]
    )
    try:
        replay = _FACTORY.load(_Replay, io.BytesIO(data), load_level=4, engine=engine)
    except _DECODE_ERRORS as e:
        raise InvalidReplayError(f"{name}: not a readable SC2 replay ({type(e).__name__}: {e})") from e

    player_ids = {p.pid for p in replay.players}
    # From the events themselves: sc2reader's unit.location is the *last known*
    # position (later events overwrite it), not where the unit appeared.
    start_pos: dict[int, Position] = {}
    death_pos: dict[int, Position] = {}
    stats: dict[int, list[StatsSample]] = {pid: [] for pid in player_ids}
    upgrades: list[UpgradeRecord] = []
    combat: list[tuple[int, int, float, float]] = []  # (unit_id, loop, x, y)

    for event in replay.tracker_events:
        match type(event).__name__:
            case "UnitBornEvent" | "UnitInitEvent":
                start_pos.setdefault(event.unit_id, (event.x, event.y))
            case "UnitDiedEvent":
                death_pos[event.unit_id] = (event.x, event.y)
            case "PlayerStatsEvent" if event.pid in player_ids:
                stats[event.pid].append(_stats_sample(event))
            case "UpgradeCompleteEvent" if event.pid in player_ids:
                if not is_cosmetic_upgrade(event.upgrade_type_name):
                    upgrades.append(UpgradeRecord(event.frame, event.pid, event.upgrade_type_name))
            case "UnitPositionsEvent":
                combat.extend((u.id, event.frame, x, y) for u, (x, y) in event.units.items())

    units = tuple(
        _unit_record(u, p.pid, start_pos.get(u.id), death_pos.get(u.id), recorder.hallucinations)
        for p in replay.players
        for u in p.units
        if u.started_at is not None and u.type_history
    )
    unit_costs = {
        t.name: (t.minerals or 0, t.vespene or 0)
        for p in replay.players
        for u in p.units
        for t in u.type_history.values()
    }
    by_id = {u.unit_id: u for u in units}
    evidence = [
        PositionEvidence(uid, loop, x, y, COMBAT_RADIUS, "combat")
        for uid, loop, x, y in combat
        if uid in by_id
    ]
    evidence += _command_evidence(recorder.commands, units, by_id)

    return ParsedReplay(
        replay_id=replay_id,
        map_name=replay.map_name,
        game_version=replay.release_string,
        base_build=replay.base_build,  # the engine that plays it: a hotfix (5.0.15.96592) can run an older one (95841)
        duration_loops=replay.frames,
        players=tuple(_player(p) for p in replay.players),
        units=units,
        stats={pid: tuple(samples) for pid, samples in stats.items()},
        upgrades=tuple(upgrades),
        unit_costs=unit_costs,
        evidence=tuple(evidence),
        map_hash=getattr(replay, "map_hash", None),
        played_at=replay.end_time,
        game_type=replay.real_type,
        category=replay.category,
    )


@dataclass(frozen=True)
class _Command:
    loop: int
    pid: int
    ability: str
    x: float
    y: float
    selected: tuple[int, ...]  # unit ids selected when the command was issued


@dataclass(frozen=True)
class _Hallucination:
    loop: int
    pid: int
    unit_type: str  # what the Sentry made a copy of, e.g. "Phoenix"


class _CommandRecorder:
    """sc2reader engine plugin: records commands that tell us where a unit is or will be,
    and Sentry hallucination casts.

    Must run after SelectionTracker, which keeps each player's current selection.
    """

    name = "ScAnalyzerCommandRecorder"

    def __init__(self) -> None:
        self.commands: list[_Command] = []
        self.hallucinations: list[_Hallucination] = []

    def handleCommandEvent(self, event, replay) -> None:  # noqa: N802 (sc2reader's naming)
        ability = getattr(event, "ability_name", "") or ""
        if ability.startswith("Hallucinate"):  # e.g. HallucinatePhoenix
            self.hallucinations.append(_Hallucination(event.frame, event.player.pid, ability.removeprefix("Hallucinate")))
            return
        if not ability.startswith(("Build", "Land")):
            return
        if not hasattr(event, "x"):  # e.g. BuildSiegeTank: trained, no target point
            return
        selection = getattr(event.player, "selection", None)
        selected = tuple(u.id for u in selection[10]) if selection else ()
        self.commands.append(_Command(event.frame, event.player.pid, ability, event.x, event.y, selected))


def _command_evidence(
    commands: list[_Command], units: tuple[UnitRecord, ...], by_id: dict[int, UnitRecord]
) -> list[PositionEvidence]:
    evidence: list[PositionEvidence] = []
    structures = sorted(
        (u for u in units if u.types[0][1] in STRUCTURES and u.start_pos and u.started_loop > 0),
        key=lambda u: u.started_loop,
    )
    matched: set[int] = set()

    for c in commands:
        if c.ability.startswith("Build"):
            ev = _builder_evidence(c, structures, matched, by_id)
            if ev:
                evidence.append(ev)
        elif c.ability.startswith("Land"):
            evidence.extend(_landing_evidence(c, by_id))
    # Blink commands were tried and dropped: the Stalker was near the target only
    # 74% of the time (blink on cooldown fails silently; out of range walks first).
    return evidence


def _builder_evidence(
    c: _Command, structures: list[UnitRecord], matched: set[int], by_id: dict[int, UnitRecord]
) -> PositionEvidence | None:
    """The worker (or Queen, for tumors) that placed a structure stood next to it when it started."""
    suffix = c.ability.removeprefix("Build")
    built_types = _BUILT_TYPES.get(suffix, (suffix,))
    builders = [
        uid for uid in c.selected
        if (u := by_id.get(uid)) and u.exists_at(c.loop)
        and (u.type_at(c.loop) in WORKERS or u.type_at(c.loop) == "Queen")
    ]
    if len(builders) != 1:  # several workers selected: the game picks one, we can't tell which
        return None
    for s in structures:
        if s.started_loop < c.loop:
            continue
        if s.started_loop > c.loop + BUILD_MATCH_WINDOW:
            break
        if (
            s.unit_id not in matched
            and by_id[s.unit_id].owner_pid == c.pid
            and s.types[0][1] in built_types
            and s.start_pos is not None
            and math.dist(s.start_pos, (c.x, c.y)) <= BUILD_MATCH_DISTANCE
        ):
            matched.add(s.unit_id)
            return PositionEvidence(builders[0], s.started_loop, *s.start_pos, BUILDER_RADIUS, "builder")
    return None


def _landing_evidence(c: _Command, by_id: dict[int, UnitRecord]) -> list[PositionEvidence]:
    """A flying Terran building lands at the command's target point."""
    if len(c.selected) != 1:
        return []
    u = by_id.get(c.selected[0])
    if u is None or not u.exists_at(c.loop) or u.type_at(c.loop) not in FLYING_STRUCTURES:
        return []
    for loop, type_name in u.types:
        if loop > c.loop and type_name not in FLYING_STRUCTURES:
            return [PositionEvidence(u.unit_id, loop, c.x, c.y, LANDED_RADIUS, "landed")]
    return []


def _player(p) -> ReplayPlayer:
    # A computer player has no account, so no clan tag, handle or rating.
    return ReplayPlayer(
        pid=p.pid,
        name=p.name,
        clan_tag=getattr(p, "clan_tag", None) or "",
        race=p.play_race,
        result=p.result or "Undecided",
        handle=getattr(p, "toon_handle", None) or "",
        color=p.color.name if getattr(p, "color", None) else None,
        mmr=getattr(p, "mmr", None),
        is_human=p.is_human,
    )


def _unit_record(
    u,
    owner_pid: int,
    start_pos: Position | None,
    death_pos: Position | None,
    hallucinations: list[_Hallucination],
) -> UnitRecord:
    return UnitRecord(
        unit_id=u.id,
        owner_pid=owner_pid,
        types=tuple(sorted((frame, t.name) for frame, t in u.type_history.items())),
        started_loop=u.started_at,
        finished_loop=u.finished_at,
        died_loop=u.died_at,
        start_pos=start_pos,
        death_pos=death_pos if u.died_at is not None else None,
        killer_pid=u.killed_by.pid if u.killed_by else None,
        killer_unit_id=u.killing_unit.id if u.killing_unit else None,
        hallucinated=_is_hallucination(u, owner_pid, hallucinations),
    )


def _is_hallucination(u, owner_pid: int, hallucinations: list[_Hallucination]) -> bool:
    # sc2reader only knows if the unit was ever selected (the flag comes from
    # selection events). Hallucinations also expire by being "killed" by the
    # owner's own Sentry, which catches the ones that were never selected.
    if u.hallucinated:
        return True
    killer = u.killing_unit
    if (
        killer is not None
        and u.killed_by is not None
        and u.killed_by.pid == owner_pid
        and killer.name == "Sentry"
    ):
        return True
    # One the enemy killed before it expired: it appeared as the owner cast
    # Hallucination for its type.
    first_type = min(u.type_history.items())[1].name if u.type_history else u.name
    return any(
        h.pid == owner_pid and h.unit_type == first_type and 0 <= u.started_at - h.loop <= HALLUCINATION_WINDOW
        for h in hallucinations
    )


def _stats_sample(e) -> StatsSample:
    return StatsSample(
        loop=e.frame,
        minerals=e.minerals_current,
        vespene=e.vespene_current,
        mineral_income=e.minerals_collection_rate,
        vespene_income=e.vespene_collection_rate,
        supply_used=e.food_used,
        supply_cap=e.food_made,
        workers=e.workers_active_count,
        army_value=e.minerals_used_current_army + e.vespene_used_current_army,
        resources_lost=e.minerals_lost + e.vespene_lost,
        resources_killed=e.minerals_killed + e.vespene_killed,
    )
