"""Tools that read replay files.

Tools are methods on ReplayTools so they share one ReplayCache: the first call
on a replay parses it (about 0.1-0.5s), later calls reuse the parsed result.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path

from sc_analyzer.analysis import exact
from sc_analyzer.analysis.build_order import BuildOrder, build_order
from sc_analyzer.analysis.engagements import Engagement, find_engagements
from sc_analyzer.analysis.harassment import HarassEvent, find_harassment
from sc_analyzer.analysis.losses import enemy_kills
from sc_analyzer.analysis.positions import (
    PositionEstimate,
    estimate_player_units,
    group_estimates,
)
from sc_analyzer.analysis.snapshot import GameSnapshot, PlayerSnapshot, take_snapshot
from sc_analyzer.capture import EngineReplayViewer
from sc_analyzer.index import Indexer
from sc_analyzer.profile import PlayerProfile, matches_player, split_clan
from sc_analyzer.recording import RecordingDamaged
from sc_analyzer.replay.cache import ReplayCache
from sc_analyzer.replay.gametime import (
    LOOPS_PER_SECOND,
    format_clock,
    parse_clock,
    seconds_to_loop,
)
from sc_analyzer.replay.model import ParsedReplay, ReplayPlayer
from sc_analyzer.replay.library import recent_replays
from sc_analyzer.replay.parser import InvalidReplayError, ReplayInfo, read_replay_info
from sc_analyzer.tools.compare_tool import CompareTool, SearchTool
from sc_analyzer.tools.query_tool import QueryTool
from sc_analyzer.tools.registry import JsonDict, ToolSpec
from sc_analyzer.viewer.export import MAX_IMAGES, export_images
from sc_analyzer.viewer.replay_viewer import (
    MAX_MOMENTS,
    Moment,
    ReplayToView,
    ReplayViewer,
    ViewerStatus,
    ViewResult,
)

_PATH_PROPERTY = {"type": "string", "description": "Path to the .SC2Replay file"}
_TIME_PROPERTY = {
    "type": "string",
    "description": "Game time as shown in game, m:ss (e.g. '4:30'), or seconds",
}
MAX_LIST = 50
BUILD_ORDER_DEFAULT_SPAN = seconds_to_loop(10 * 60)
# view_replay shortens its answer above this (Claude Code warns above ~10k tokens).
COUNTS_BUDGET_BYTES = 30_000
_BREAKDOWNS = ("army", "support_units", "structures", "structures_in_progress")

_KINDS = {
    "army": frozenset({"army", "support", "other"}),
    "workers": frozenset({"worker"}),
    "structures": frozenset({"structure"}),
    "all": frozenset({"army", "support", "other", "worker", "structure"}),
}


_PLAYER_PROPERTY = {
    "type": "string",
    "description": "Player name or Battle.net handle, or 'me' for whoever is 'you'; default both players",
}
_ME_PROPERTY = {
    "type": "string",
    "description": (
        "Who 'you' is for this call: a player name or Battle.net handle (e.g. '1-S2-1-1111111'). "
        "Default: the user's own accounts. Pass it to analyze another player's games "
        "(e.g. a pro) from their side."
    ),
}


_WATCH_FIRST = (
    "Use the data tools first to find every moment worth seeing (fights from get_engagements, "
    "harassment, timings) and their map positions, then ask for all of them in ONE call.\n"
)
_COUNTS_TEXT = (
    "Each moment also gives every player's units and structures in the whole game (not just on "
    "screen) at the time shown, from the replay data: trust these for counts and unit types, since "
    "small units in screenshots are easy to misread. Units still training aren't in them; "
    "structures under construction are. Workers and supply are from the game's stats sample at "
    "`stats_as_of`. For more (bank, income, upgrades, losses), call get_game_snapshot with the "
    "moment's `counts_at`. A big answer is shortened (its `note` says how): breakdowns first, "
    "then the last moments' `players`, which get_game_snapshot at `counts_at` gives again.\n"
)


def _moments_property(uncentered: str, wide: bool) -> JsonDict:
    properties: JsonDict = {
        "time": {"type": "string", "description": "Game time, m:ss"},
        "center": {
            "type": "array",
            "items": {"type": "number"},
            "minItems": 2,
            "maxItems": 2,
            "description": f"Map position [x, y] for the camera, e.g. a fight's center; {uncentered}",
        },
        "note": {"type": "string", "description": "Why you're looking; echoed back with the images"},
    }
    if wide:
        properties["wide"] = {
            "type": "boolean",
            "description": "Camera farther out: base layouts, flanks, armies spread over the map. "
            "Ask for the same moment both ways to see the fight and its surroundings.",
        }
    return {
        "type": "array",
        "maxItems": MAX_MOMENTS,
        "description": f"What to look at (up to {MAX_MOMENTS}); any order",
        "items": {"type": "object", "properties": properties, "required": ["time"]},
    }


def _with_me(spec: ToolSpec) -> ToolSpec:
    """Every tool takes the same optional `me` argument."""
    schema = {**spec.input_schema, "properties": {**spec.input_schema["properties"], "me": _ME_PROPERTY}}
    return replace(spec, input_schema=schema)


class ReplayTools:
    def __init__(
        self,
        cache: ReplayCache,
        replay_dirs: list[Path] | None = None,
        profile: PlayerProfile | None = None,
        # ReplayViewer (macOS) adds view_replay; EngineReplayViewer (Windows) adds process_replay,
        # get_unit_paths and its own view_replay, and exact positions in get_unit_positions once
        # a game is recorded.
        viewer: ReplayViewer | EngineReplayViewer | None = None,
        indexer: Indexer | None = None,  # adds query_replays
        same_patches: Iterable[Iterable[str]] = (),  # patches compare_builds takes as one (see BuildPool)
    ) -> None:
        self._cache = cache
        self._replay_dirs = list(replay_dirs or [])
        self._profile = profile or PlayerProfile()
        self._viewer = viewer
        self._recordings = viewer.recordings if isinstance(viewer, EngineReplayViewer) else None
        self._query = QueryTool(indexer) if indexer is not None else None
        self._compare = CompareTool(self._is_you, self._replay_dirs, indexer, same_patches)
        self._search = SearchTool(self._compare)

    @property
    def search_tool(self) -> SearchTool:
        """`search_builds` and its `palette`, for callers other than an agent (the GUI)."""
        return self._search

    def specs(self) -> tuple[ToolSpec, ...]:
        return tuple(_with_me(s) for s in self._specs())

    def _specs(self) -> tuple[ToolSpec, ...]:
        return (
            ToolSpec(
                name="list_replays",
                description=(
                    "List recent replays, newest first: when played, map, length, and from "
                    "your side `you` (name, race, result), `opponents`, and `matchup` with your "
                    "race first (e.g. 'PvT'). 'You' is the user by default, or the player given "
                    "as `me`. Lists 1v1 games between two people unless `only_1v1` is false. "
                    "Uses the user's StarCraft II replay folders unless `folder` is given. Use "
                    "the returned `path` with the other tools."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "folder": {"type": "string", "description": "Folder to list instead of the default replay folders"},
                        "limit": {"type": "integer", "description": f"How many replays (default 10, max {MAX_LIST})"},
                        "offset": {"type": "integer", "description": "Skip this many of the newest (for paging, default 0)"},
                        "mine_only": {"type": "boolean", "description": "Only games 'you' played in (default true; ignored when nobody is 'you')"},
                        "only_1v1": {"type": "boolean", "description": "Only 1v1 games between two people (default true); false also lists team games, co-op, arcade maps and games against the computer"},
                    },
                    "required": [],
                },
                fn=self.list_replays,
            ),
            ToolSpec(
                name="get_replay_players",
                description=(
                    "Read a StarCraft II replay file (.SC2Replay) and return the map, game "
                    "length and each player's name, clan tag, race and result (Win/Loss)."
                ),
                input_schema={
                    "type": "object",
                    "properties": {"path": _PATH_PROPERTY},
                    "required": ["path"],
                },
                fn=self.get_replay_players,
            ),
            ToolSpec(
                name="get_game_snapshot",
                description=(
                    "Game state of every player at a moment in a replay: supply, bank, "
                    "income, workers, army value, finished army units, structures (finished "
                    "and under construction), completed upgrades, and units lost so far. "
                    "Units still being trained or warped in don't appear until they finish. "
                    "Economy numbers come from the game's stats, recorded about every 7 seconds."
                ),
                input_schema={
                    "type": "object",
                    "properties": {"path": _PATH_PROPERTY, "time": _TIME_PROPERTY},
                    "required": ["path", "time"],
                },
                fn=self.get_game_snapshot,
            ),
            ToolSpec(
                name="get_unit_positions",
                description=(
                    "Estimated map positions (x, y map coordinates) of units at a moment. "
                    "Replays don't record most positions, so each estimate comes from the "
                    "nearest evidence in time: where a unit was created or died, combat "
                    "position samples (only for units fighting, about every 11s), the worker "
                    "that placed a structure, a killer being within range of its victim. "
                    "`radius` is how far off the estimate can be (it assumes the unit moved at "
                    "top speed since the evidence; it held 97% of the time in tests). "
                    "Confidence: high (radius <= 3), medium (<= 10), low (<= 25). Units with "
                    "no recent evidence are listed under `unknown` with where they were last "
                    "seen. `evidence_offset_s` is when the evidence was, relative to the "
                    "requested time (negative = before). Structures that never lifted off are "
                    "exact. Units still in production are not included."
                    + (
                        " Once process_replay has recorded the game, positions are exact instead "
                        "(`source: recording`): the engine's own, at the recorded loop `as_of` "
                        "(at most 0.7 s before the time asked for), with confidence 'exact'; "
                        "detail 'units' adds each unit's id, hp, shield, energy and state."
                        if self._recordings is not None else ""
                    )
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "path": _PATH_PROPERTY,
                        "time": _TIME_PROPERTY,
                        "player": _PLAYER_PROPERTY,
                        "kind": {
                            "type": "string",
                            "enum": sorted(_KINDS),
                            "description": "army (default; includes Overlords/Overseers), workers, structures or all",
                        },
                        "unit_type": {"type": "string", "description": "Only this unit type, e.g. 'Observer'"},
                        "detail": {
                            "type": "string",
                            "enum": ["groups", "units"],
                            "description": "groups (default): nearby units grouped; units: one entry per unit",
                        },
                    },
                    "required": ["path", "time"],
                },
                fn=self.get_unit_positions,
            ),
            ToolSpec(
                name="get_engagements",
                description=(
                    "Fights in a replay, in time order. Found by grouping army and structure "
                    "deaths (workers are left out; see get_harassment) that happen within 10s "
                    "and 15 map units of each other. Each fight has start/end, `peak` (the 5s "
                    "with the most value lost), center and spread (map coordinates), kind "
                    "('army fight', 'one-sided' or 'base attack'), the trade (who lost less "
                    "value), and per player: units lost, value lost (minerals + gas, army and "
                    "structures), army value just before and after, and `involved` army units "
                    "seen in the fight (a lower bound). Values match the game's own loss counter "
                    "within a few percent."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "path": _PATH_PROPERTY,
                        "min_value": {"type": "integer", "description": "Only fights where at least this much value died, both sides together (default 1000)"},
                        "start": {"type": "string", "description": "Only fights ending at or after this time (m:ss)"},
                        "end": {"type": "string", "description": "Only fights starting at or before this time (m:ss)"},
                        "limit": {"type": "integer", "description": "Return at most this many, biggest first then by time (default 20)"},
                    },
                    "required": ["path"],
                },
                fn=self.get_engagements,
            ),
            ToolSpec(
                name="get_harassment",
                description=(
                    "Harassment: workers killed by the enemy near the victim's bases, grouped "
                    "into events (worker deaths within 20s and 15 map units of each other, "
                    "within 25 of a town hall). Each event has start/end, victim and attacker, "
                    "workers lost, which enemy units killed them, the victim's nearest town hall "
                    "(type, position, distance), worker count before and after (from the game's "
                    "stats), and enemy army units the victim killed during or right after it. "
                    "Workers that die in a big fight at a base also appear here; check "
                    "get_engagements for the same time."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "path": _PATH_PROPERTY,
                        "player": {"type": "string", "description": "Only events where this player lost workers ('me' for the user); default both"},
                        "min_workers": {"type": "integer", "description": "Only events with at least this many workers lost (default 3)"},
                        "start": {"type": "string", "description": "Only events ending at or after this time (m:ss)"},
                        "end": {"type": "string", "description": "Only events starting at or before this time (m:ss)"},
                    },
                    "required": ["path"],
                },
                fn=self.get_harassment,
            ),
            ToolSpec(
                name="get_build_order",
                description=(
                    "Build order per player: one line per step, 'time supply item' (e.g. "
                    "'2:59 28/46 Marine x2'), plus milestones (when "
                    "each town hall after the first started, which includes extra production "
                    "Hatcheries and rebuilt bases; first gas; first army unit; workers at "
                    "4/6/8/10 min). Structures are listed when construction started, units and morphs "
                    "(Orbital Command, Lair, Baneling, ...) when they finished (replays don't "
                    "record when training started), upgrades when research completed. Repeats "
                    "within 2s are folded into one step with `count`. Supply comes from the "
                    "game's stats, recorded every ~7s, so it can lag by a few supply. Workers "
                    "are left out unless include_workers is true. For an opening, set end to "
                    "6:00 and ask for one player."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "path": _PATH_PROPERTY,
                        "player": {
                            "type": "string",
                            "description": (
                                "Player name or Battle.net handle, 'me' for whoever is 'you', or 'all'; "
                                "default 'me' when someone is 'you', otherwise all players"
                            ),
                        },
                        "start": {"type": "string", "description": "From this time (m:ss, default 0:00)"},
                        "end": {"type": "string", "description": "Until this time (m:ss, default 10 minutes after start)"},
                        "include_workers": {"type": "boolean", "description": "Also list each worker (default false)"},
                    },
                    "required": ["path"],
                },
                fn=self.get_build_order,
            ),
            self._compare.spec(),
            self._search.spec(),
        ) + ((self._query.spec(),) if self._query is not None else ()) + (
            self._viewer_specs() if isinstance(self._viewer, ReplayViewer)
            else self._engine_specs() if isinstance(self._viewer, EngineReplayViewer)
            else ()
        ) + ((self._export_spec(),) if self._viewer is not None else ())

    def _export_spec(self) -> ToolSpec:
        return ToolSpec(
            name="export_images",
            description=(
                "Small copies of view_replay's images, for a report page the user will open or "
                "share. Each screenshot or minimap you list (paths view_replay returned) is saved "
                "as a JPEG in `folder`, named `<replay>_<name>.jpg`: screenshots at most 1600 px "
                "wide (about 300 KB), minimaps at their own size (about 60 KB), so 20 moments come "
                "to about 7.5 MB. The originals stay in a cache that is trimmed, so a report "
                "should use these copies. Put `folder` where your page's files belong (your "
                "scratchpad or workspace, e.g. `<report>/img`) and reference the files by "
                "relative path. "
                f"At most {MAX_IMAGES} images per call; images no longer in the "
                "cache are listed in `missing` (ask view_replay for them again)."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "images": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "`screenshot` and `minimap` paths from view_replay",
                    },
                    "folder": {"type": "string", "description": "Absolute path of the folder to write the copies in (created if missing)"},
                },
                "required": ["images", "folder"],
            },
            fn=self.export_images,
        )

    def _viewer_specs(self) -> tuple[ToolSpec, ...]:
        no_args = {"type": "object", "properties": {}, "required": []}
        return (
            self._view_replay_spec(),
            ToolSpec(
                name="replay_viewer_status",
                description=(
                    "What StarCraft II is doing: whether it runs (and its build), which replay it has open "
                    "(map, players, length), the screen it shows (`state`: replay, menu, login, desync, "
                    "loading, no_window, stopped or unknown), its replay clock and the macOS permissions. "
                    "Doesn't touch SC2: the screen is only read when SC2 is visible. Before opening a "
                    "different replay with view_replay, call this with that replay's `path`: if it gives a "
                    "`warning` (SC2 may switch to another version, and leaving it may need another login), "
                    "tell the user before calling view_replay. A `target.error` means that replay can't be "
                    "read: fix the path or file first."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "path": _PATH_PROPERTY | {"description": "Optional: a replay you're about to open, to check what opening it may cost"},
                    },
                    "required": [],
                },
                fn=self.replay_viewer_status,
            ),
            ToolSpec(
                name="close_replay",
                description=(
                    "Quit the replay StarCraft II has open. Says what SC2 did afterwards (`state`): back at "
                    "its menus, at login, or exited. It waits up to 90 seconds for a replacement client. "
                    "If SC2 ends at its login screen, ask the user to log in; if it exited, ask the user to "
                    "start it from Battle.net. Never log in, start or restart SC2 yourself. Not needed "
                    "between replays (view_replay switches by itself); use it when the user wants SC2 back."
                ),
                input_schema=no_args,
                fn=self.close_replay,
            ),
        )

    def _engine_view_spec(self) -> ToolSpec:
        return ToolSpec(
            name="view_replay",
            description=(
                "Screenshots of moments of a replay, rendered by StarCraft II's own engine "
                "(Windows), for showing the user and for what positions can't show (spells, creep, "
                "formations). For where units were, use process_replay's recording instead "
                "(get_unit_positions, get_unit_paths): record first, then pick the moments and "
                "centers from exact data. Each moment saves the game view without the game's "
                "interface, plus an enlarged minimap, and gives every unit of both players in its "
                "exact frame: `army_groups` per player (where the army stood, biggest group first; "
                "`totals` has the counts) and `units_file`, one JSON line per unit (id, owner, "
                "type, x, y, hp, shield, energy, ...; cargo has `in`, its carrier's id). The camera "
                "goes to `center` (without one, to the biggest group of army units); the view is "
                "about 30 map units across, `wide` about 40. Fog of war is off. Colors: in ladder "
                "games the images draw player 1 blue and player 2 red (not the replay's own "
                "colors), and each player's `color` says which; other games have no `color`, so "
                "tell the players apart with the units data (`owner` is the player's `id`). "
                "Units still in production, and units inside a Nydus network, aren't reported.\n"
                + _WATCH_FIRST + _COUNTS_TEXT +
                "StarCraft II plays the game from the start to the latest new moment in a visible "
                "window, in the background: up to a few minutes for moments late in a long game. "
                "Until it's done the answer is status 'processing' with `ready_in_s`: call again "
                "with the same moments then. Shots are saved and reused by later calls. Only 1v1 "
                "games. For a report page, export_images makes small copies."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "path": _PATH_PROPERTY,
                    "moments": _moments_property("omit to look at the biggest group of army units", wide=True),
                },
                "required": ["path", "moments"],
            },
            fn=self.view_replay,
        )

    def _view_replay_spec(self) -> ToolSpec:
        return ToolSpec(
            name="view_replay",
            description=(
                "Screenshots of moments of a replay, taken in StarCraft II itself (macOS). On macOS, "
                "StarCraft II's engine can't be run as a program, so this tool can only drive the "
                "running game and take screenshots: there are no exact unit positions and no "
                "recording of the game. Unit positions in the replay data are estimates "
                "(get_unit_positions); the minimap and screenshots show where units actually were, "
                "so open them to judge positions. For each moment, SC2 jumps there, pauses, puts the "
                "camera on `center`, and saves a screenshot plus an enlarged minimap. Returns file "
                "paths: open them with your file-reading tool, minimaps first (cheap: where every "
                "unit is), then screenshots of the moments you want to judge closely. The "
                "screenshots are also what to show the user (for a report page, export_images "
                "makes small copies).\n"
                + _WATCH_FIRST + _COUNTS_TEXT +
                "The first call on a replay may return status 'fast-forwarding': SC2 plays "
                "through the game once (about 7 s per game minute); call again with the same "
                "moments after `ready_in_s`, and only while it says 'fast-forwarding' (an error "
                "means it stopped). After that, every moment is quick. Moments with a `center` are "
                "saved and reused by later calls. Asking for another replay closes the one showing "
                "(that replay's play-through is lost), so finish one replay before the next: up to "
                f"{MAX_MOMENTS} moments per call, reusing centers. A replay from an older build "
                "plays only in that version of SC2: SC2 may swap itself for it (it may ask first), "
                "and leaving that replay later may close SC2, so the user has to start it and log "
                "in again. Before opening a different replay, call replay_viewer_status with its "
                "`path` and tell the user any `warning`. StarCraft II must already be running, "
                "started from Battle.net and logged in; if it reports SC2 isn't running, ask the "
                "user to start it. SC2 takes over the Mac's screen while it works; if it shows its "
                "login screen, the user has to log in on the Mac. Never start or quit SC2: quitting logs "
                "the user out. Use computer use on SC2 only for a step this tool reports it couldn't "
                "finish, such as a prompt to load an older version, then call again."
            ),
            input_schema={
                "type": "object",
                "properties": {"path": _PATH_PROPERTY, "moments": _moments_property("omit to leave the camera where it is", wide=False)},
                "required": ["path", "moments"],
            },
            fn=self.view_replay,
        )

    def _engine_specs(self) -> tuple[ToolSpec, ...]:
        return (
            ToolSpec(
                name="process_replay",
                description=(
                    "Record a replay with StarCraft II's own engine (Windows): every unit's position "
                    "and state for the whole game, as the engine reports them, about every 0.7 s. "
                    "After that, get_unit_positions (exact) and get_unit_paths answer any question "
                    "about where this game's units were, at any time, without running StarCraft II "
                    "again. Call it once per game you'll look at closely, before choosing moments "
                    "for view_replay: the exact positions show where fights really were and where "
                    "to point the camera. Takes about a minute for an 8-minute game on a computer "
                    "without a graphics card (3 minutes for 27 minutes), in the background in a "
                    "minimized StarCraft II window. Until it's done the answer is status "
                    "'processing' with `ready_in_s`: call again then. Recordings are saved and "
                    "reused. Only 1v1 games."
                ),
                input_schema={"type": "object", "properties": {"path": _PATH_PROPERTY}, "required": ["path"]},
                fn=self.process_replay,
            ),
            self._engine_view_spec(),
            ToolSpec(
                name="get_unit_paths",
                description=(
                    "How units moved between two times, from a game recorded by process_replay "
                    "(Windows): exact, as the engine reported them about every 0.7 s. Without "
                    "`unit_type` or `ids`: each player's whole army over time (count, center, "
                    "spread), up to 30 points. With them: each unit's own path (by unit id), "
                    "simplified to at most 30 points, with gaps where it had no position (in a "
                    "transport, not reported, or gone) and `became` where it changed type (a tank "
                    "sieging, a morph) or owner. At most 5 minutes and 40 units per call."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "path": _PATH_PROPERTY,
                        "from": {"type": "string", "description": "Start, m:ss"},
                        "to": {"type": "string", "description": "End, m:ss (at most 5 minutes after `from`)"},
                        "player": _PLAYER_PROPERTY,
                        "unit_type": {"type": "string", "description": "Paths of each unit of this type, e.g. 'Stalker'"},
                        "ids": {"type": "array", "items": {"type": "integer"}, "description": "Paths of these units (ids from a units_file or get_unit_positions)"},
                    },
                    "required": ["path", "from", "to"],
                },
                fn=self.get_unit_paths,
            ),
        )

    def list_replays(self, args: JsonDict) -> JsonDict:
        limit = int(args.get("limit", 10))
        offset = int(args.get("offset", 0))
        if not 1 <= limit <= MAX_LIST or offset < 0:
            raise ValueError(f"limit must be 1-{MAX_LIST} and offset 0 or more")
        if args.get("folder"):
            folder = Path(args["folder"]).expanduser()
            if not folder.is_dir():
                raise FileNotFoundError(f"Folder not found: {folder}")
            dirs = [folder]
        else:
            dirs = self._replay_dirs
            if not dirs:
                raise FileNotFoundError(
                    "No StarCraft II replay folder found. Use configure_sc2 to set up your folders "
                    "or pass `folder` for this call."
                )

        me = args.get("me")
        # Only filter when we know who "you" is (a `me` argument or a profile).
        mine_only = bool(args.get("mine_only", True)) and bool(me or self._profile.handles)
        only_1v1 = bool(args.get("only_1v1", True))
        replays: list[JsonDict] = []
        skipped = 0
        # Newest first; header reads are ~1 ms, so filtering as we go is cheap.
        for f in recent_replays(dirs, limit=10**9):
            if len(replays) == limit:
                break
            entry: JsonDict = {"path": str(f.path), "played": f.modified.strftime("%Y-%m-%d %H:%M")}
            try:
                info = read_replay_info(f.path)
            except InvalidReplayError as e:
                if mine_only:
                    continue
                entry["error"] = str(e)
            else:
                mine = [p for p in info.players if self._is_you(me, *split_clan(p.name), p.handle)]
                if mine_only and not mine or only_1v1 and not _is_1v1(info):
                    continue
                entry |= {
                    "map": info.map_name,
                    "length": format_clock(seconds_to_loop(info.duration_seconds)),
                    **self._perspective(info.players, mine),
                }
            if skipped < offset:
                skipped += 1
                continue
            replays.append(entry)
        return {"replays": replays}

    def _perspective(self, players, mine) -> JsonDict:
        """Matchup, "you" and opponents, from your side when you're in the game."""
        if not mine:
            return {
                "matchup": "v".join(p.race[:1] for p in players),
                "players": [{"name": p.name, "race": p.race, "result": p.result} for p in players],
            }
        me = mine[0]
        others = [p for p in players if p is not me]
        # In team games teammates share your result; in 1v1 the other player is the opponent.
        teammates = [p for p in others if len(players) > 2 and p.result == me.result]
        opponents = [p for p in others if p not in teammates]
        out: JsonDict = {
            "matchup": "".join(p.race[:1] for p in [me, *teammates]) + "v" + "".join(p.race[:1] for p in opponents),
            "you": {"name": me.name, "race": me.race, "result": me.result},
            "opponents": [{"name": p.name, "race": p.race} for p in opponents],
        }
        if teammates:
            out["teammates"] = [{"name": p.name, "race": p.race} for p in teammates]
        return out

    def get_replay_players(self, args: JsonDict) -> JsonDict:
        replay = self._cache.get(args["path"])
        you = self._you(replay, args)
        return {
            "map": replay.map_name,
            "game_length": format_clock(replay.duration_loops),
            "game_version": replay.game_version,
            "players": [
                {
                    "name": p.name, "you": p.pid in you, "clan": p.clan_tag, "handle": p.handle,
                    "race": p.race, "result": p.result,
                }
                for p in replay.players
            ],
        }

    # --- who "you" is -------------------------------------------------------------

    def _is_you(self, me: str | None, clan: str, name: str, handle: str) -> bool:
        """With a `me` argument, that player; otherwise the user's own accounts."""
        if me:
            return matches_player(me, clan, name, handle)
        return self._profile.is_me(handle)

    def _you(self, replay: ParsedReplay, args: JsonDict) -> frozenset[int]:
        """Pids of the players marked "you" in this call. May be empty."""
        me = args.get("me")
        you = frozenset(p.pid for p in replay.players if self._is_you(me, p.clan_tag, p.name, p.handle))
        if me and not you:
            raise ValueError(f"`me` is {me!r}, but no such player is in this replay; {_players_text(replay)}")
        return you

    def _select_players(
        self, replay: ParsedReplay, name: str | None, you: frozenset[int]
    ) -> tuple[ReplayPlayer, ...]:
        """All players, the one(s) matching `name` (name or handle), or "you" for "me"."""
        if not name:
            return replay.players
        if name.strip().lower() == "me":
            if not you:
                raise ValueError(
                    "Nobody is marked as you in this replay (the user's accounts aren't in it and "
                    f"no `me` was given). Pass `me` or a player; {_players_text(replay)}"
                )
            return tuple(p for p in replay.players if p.pid in you)
        matches = tuple(p for p in replay.players if matches_player(name, p.clan_tag, p.name, p.handle))
        if not matches:
            raise ValueError(f"No player {name!r} in this replay; {_players_text(replay)}")
        return matches

    def get_game_snapshot(self, args: JsonDict) -> JsonDict:
        replay = self._cache.get(args["path"])
        seconds = parse_clock(args["time"])
        loop = seconds_to_loop(seconds)
        if loop > replay.duration_loops:
            raise ValueError(
                f"Time {args['time']} is after the game ended ({format_clock(replay.duration_loops)})"
            )
        you = self._you(replay, args)
        snapshot = take_snapshot(replay, loop)
        return {
            "time": format_clock(snapshot.loop),
            "players": [_player_json(p, p.player.pid in you) for p in snapshot.players],
        }

    def get_unit_positions(self, args: JsonDict) -> JsonDict:
        replay = self._cache.get(args["path"])
        loop = seconds_to_loop(parse_clock(args["time"]))
        if loop > replay.duration_loops:
            raise ValueError(
                f"Time {args['time']} is after the game ended ({format_clock(replay.duration_loops)})"
            )
        kind = args.get("kind") or "army"
        if kind not in _KINDS:
            raise ValueError(f"kind must be one of {sorted(_KINDS)}")
        detail = args.get("detail") or "groups"
        if detail not in ("groups", "units"):
            raise ValueError("detail must be 'groups' or 'units'")

        you = self._you(replay, args)
        players = self._select_players(replay, args.get("player"), you)
        if self._recordings is not None and self._recordings.manifest(replay.replay_id) is not None:
            loaded = self._recorded(replay, loop, loop)
            return exact_positions(loaded, loop, players, you, _KINDS[kind], args.get("unit_type"), detail)
        out = []
        for p in players:
            estimates = estimate_player_units(
                replay, p.pid, loop, _KINDS[kind], unit_type=args.get("unit_type")
            )
            entry: JsonDict = {"name": p.name, "you": p.pid in you, "race": p.race}
            if detail == "units":
                entry["units"] = [_unit_json(e, loop) for e in sorted(estimates, key=_unit_order)]
            else:
                known = [e for e in estimates if e.confidence != "unknown"]
                unknown = [e for e in estimates if e.confidence == "unknown"]
                entry["groups"] = [
                    _group_json(g, loop)
                    for level in ("high", "medium", "low")
                    for g in group_estimates([e for e in known if e.confidence == level])
                ]
                entry["groups"].sort(key=lambda g: -sum(g["units"].values()))
                entry["unknown"] = [_unknown_json(g, loop) for g in group_estimates(unknown)]
                entry["unknown"].sort(key=lambda g: -sum(g["units"].values()))
            out.append(entry)
        result: JsonDict = {"time": format_clock(loop), "players": out}
        if self._recordings is not None:
            result["exact_positions"] = (
                "This game is being recorded; exact positions come when process_replay says it's ready"
                if self._recordings.being_written(replay.replay_id)
                else "Call process_replay once to record this game; then positions here are exact"
            )
        return result

    def get_engagements(self, args: JsonDict) -> JsonDict:
        replay = self._cache.get(args["path"])
        min_value = int(args.get("min_value", 1000))
        limit = int(args.get("limit", 20))
        if min_value < 0 or limit < 1:
            raise ValueError("min_value must be 0 or more and limit at least 1")
        start, end = _time_range(args, replay)
        you = self._you(replay, args)

        listed = [
            e for e in find_engagements(replay, min_value=min_value)
            if e.end_loop >= start and e.start_loop <= end
        ]
        if len(listed) > limit:  # keep the biggest, then show them in time order
            listed = sorted(sorted(listed, key=lambda e: -e.value_lost)[:limit], key=lambda e: e.start_loop)

        listed_units = {d.unit.unit_id for e in listed for d in e.deaths}
        kills = enemy_kills(replay)
        summary = []
        for p in replay.players:
            in_listed = sum(s.value_lost for e in listed for s in e.sides if s.player.pid == p.pid)
            elsewhere = sum(
                d.value for d in kills
                if d.unit.owner_pid == p.pid and d.kind != "worker"
                and start <= d.loop <= end and d.unit.unit_id not in listed_units
            )
            summary.append({
                "name": p.name, "you": p.pid in you,
                "value_lost_in_listed": in_listed, "value_lost_elsewhere": elsewhere,
            })
        return {
            "engagements": [_engagement_json(e, you) for e in listed],
            "summary": {
                "listed": len(listed),
                "players": summary,
                "note": "value_lost_elsewhere = army/structure losses in smaller fights and stray kills in the same time range",
            },
        }

    def get_harassment(self, args: JsonDict) -> JsonDict:
        replay = self._cache.get(args["path"])
        min_workers = int(args.get("min_workers", 3))
        if min_workers < 1:
            raise ValueError("min_workers must be at least 1")
        start, end = _time_range(args, replay)
        you = self._you(replay, args)
        victims = {p.pid for p in self._select_players(replay, args.get("player"), you)}

        events = [
            e for e in find_harassment(replay, min_workers=min_workers)
            if e.victim.pid in victims and e.end_loop >= start and e.start_loop <= end
        ]
        worker_deaths = Counter(
            d.unit.owner_pid for d in enemy_kills(replay)
            if d.kind == "worker" and start <= d.loop <= end
        )
        return {
            "events": [_harass_json(e, you) for e in events],
            "summary": [
                {
                    "name": replay.player(pid).name,
                    "you": pid in you,
                    "workers_lost_in_listed": sum(e.worker_count for e in events if e.victim.pid == pid),
                    "workers_lost_total": worker_deaths.get(pid, 0),
                }
                for pid in sorted(victims)
            ],
        }

    def get_build_order(self, args: JsonDict) -> JsonDict:
        replay = self._cache.get(args["path"])
        you = self._you(replay, args)
        start, end = _time_range(args, replay)
        if not args.get("end"):  # default: the 10 minutes from `start`
            end = start + BUILD_ORDER_DEFAULT_SPAN
        end = min(end, replay.duration_loops)
        player = args.get("player") or ("me" if you else "all")
        players = self._select_players(replay, None if player.strip().lower() == "all" else player, you)
        include_workers = bool(args.get("include_workers", False))
        return {
            "from": format_clock(start),
            "until": format_clock(end),
            "players": [
                _build_order_json(build_order(replay, p.pid, start, end, include_workers), p.pid in you)
                for p in players
            ],
        }

    def view_replay(self, args: JsonDict) -> JsonDict:
        if isinstance(self._viewer, EngineReplayViewer):
            replay, target = self._engine_target(args)
            moments = [_moment(m) for m in args.get("moments") or []]
            return _view_json(self._viewer.view(target, moments), replay, self._you(replay, args), engine=True)
        if not isinstance(self._viewer, ReplayViewer):
            raise ValueError("Viewing replays in StarCraft II isn't available on this machine")
        path = Path(args["path"]).expanduser().resolve()
        replay = self._cache.get(path)
        you = self._you(replay, args)
        moments = [_moment(m) for m in args.get("moments") or []]
        if any(m.wide for m in moments):
            raise ValueError("`wide` needs StarCraft II on Windows; on the Mac the camera is the game's own")
        target = ReplayToView(
            path, replay.replay_id, round(replay.duration_seconds), replay.map_hash, replay.base_build
        )
        return _view_json(self._viewer.view(target, moments), replay, you)

    def export_images(self, args: JsonDict) -> JsonDict:
        if self._viewer is None:
            raise ValueError("No screenshots on this machine")
        folder = Path(str(args["folder"])).expanduser()
        result = export_images([str(i) for i in args["images"]], folder, self._viewer.shots_dir)
        out: JsonDict = {
            "folder": str(folder),
            "images": [
                {"from": e.source, "file": e.file, "width": e.width, "height": e.height, "bytes": e.bytes}
                for e in result.images
            ],
            "total_bytes": sum(e.bytes for e in result.images),
        }
        if result.missing:
            out["missing"] = result.missing
        return out

    def process_replay(self, args: JsonDict) -> JsonDict:
        if not isinstance(self._viewer, EngineReplayViewer):
            raise ValueError("Processing replays needs StarCraft II on Windows")
        replay, target = self._engine_target(args)
        result = self._viewer.record(target)
        if result.status != "ready":
            return _view_json(result, replay, frozenset())
        you = self._you(replay, args)
        return {
            "status": "ready",
            "recorded": True,
            "game_length": format_clock(replay.duration_loops),
            "players": [{"name": p.name, "you": p.pid in you, "race": p.race, "id": p.pid} for p in replay.players],
            "message": (
                "Recorded. get_unit_positions now gives exact positions at any time, and "
                "get_unit_paths how units moved; view_replay renders screenshots for the user."
            ),
        }

    def _engine_target(self, args: JsonDict) -> tuple[ParsedReplay, ReplayToView]:
        path = Path(args["path"]).expanduser().resolve()
        replay = self._cache.get(path)
        if replay.game_type != "1v1":
            raise ValueError(f"Only 1v1 games can be processed; this one is {replay.game_type or 'not 1v1'}")
        target = ReplayToView(
            path, replay.replay_id, round(replay.duration_seconds), replay.map_hash, replay.base_build,
            players=tuple((p.pid, p.name) for p in replay.players), length_loops=replay.duration_loops,
        )  # fmt: skip
        return replay, target

    def get_unit_paths(self, args: JsonDict) -> JsonDict:
        if self._recordings is None:
            raise ValueError("Unit paths need a game recorded by process_replay (StarCraft II on Windows)")
        replay = self._cache.get(args["path"])
        first, last = seconds_to_loop(parse_clock(args["from"])), seconds_to_loop(parse_clock(args["to"]))
        if not 0 <= first < last:
            raise ValueError("`from` must be before `to`")
        if first > replay.duration_loops:
            raise ValueError(f"{args['from']} is after the game ended ({format_clock(replay.duration_loops)})")
        if last - first > exact.MAX_PATH_LOOPS:
            raise ValueError("At most 5 minutes per call")
        loaded = self._recorded(replay, first, min(last, replay.duration_loops))
        you = self._you(replay, args)
        players = self._select_players(replay, args.get("player"), you)
        ids = {int(i) for i in args.get("ids") or []}
        unit_type = args.get("unit_type")
        body = exact_paths(loaded, first, last, players, you, unit_type, ids)
        return {"from": format_clock(first), "to": format_clock(last), "source": "recording"} | body

    def _recorded(self, replay: ParsedReplay, first: int, last: int):
        assert self._recordings is not None
        try:
            loaded = self._recordings.load(replay.replay_id, first, last)
        except RecordingDamaged as e:
            raise ValueError(f"The recording of this game is damaged ({e}); call process_replay to record it again") from e
        if loaded is None:
            if self._recordings.being_written(replay.replay_id):
                raise ValueError("This game is being recorded; call process_replay to see when it's ready")
            raise ValueError("This game hasn't been recorded yet: call process_replay first (it takes minutes)")
        return loaded


    def replay_viewer_status(self, args: JsonDict) -> JsonDict:
        assert isinstance(self._viewer, ReplayViewer)
        target, target_build, error = None, None, None
        if args.get("path"):
            target = Path(str(args["path"]))
            try:
                target = target.expanduser().resolve()
                if target.is_file():
                    target_build = read_replay_info(target).base_build
                else:
                    error = "There's no file at this path"
            except Exception as e:  # a bad path or malformed replay must not hide the current client's status
                error = f"This replay can't be read ({type(e).__name__}: {e})"
        out = self._status_json(self._viewer.status(target, target_build), args)
        if error is not None:
            out["target"]["error"] = f"{error}, so what opening it may cost wasn't checked. Check the path and file."
        return out

    def close_replay(self, args: JsonDict) -> JsonDict:
        assert isinstance(self._viewer, ReplayViewer)
        result = self._viewer.close()
        messages = {
            "menu": "Quit the replay; StarCraft II is back at its menus.",
            "login": "Quit the replay; StarCraft II is now at its login screen (the user has to log in again).",
            "stopped": (
                "Quit the replay, and StarCraft II exited. "
                "The user starts it again from Battle.net."
            ),
            "starting": "Quit the replay; StarCraft II is running but its window isn't on screen yet.",
        }
        if result.closed is None:
            message = "No replay was open." if result.running is not False else "StarCraft II isn't running."
        else:
            message = messages.get(result.state, "Quit the replay; couldn't tell what StarCraft II shows now.")
        return {
            "closed": self._replay_json(result.closed, args) if result.closed else None,
            "sc2_running": result.running,
            "state": result.state,
            "message": message,
        }

    def _status_json(self, status: ViewerStatus, args: JsonDict) -> JsonDict:
        clock = None
        if status.panel is not None:
            p = status.panel
            clock = {"at": format_clock(seconds_to_loop(p.now))}
            if p.seek_target is not None:
                clock["fast_forwarding_to"] = format_clock(seconds_to_loop(p.seek_target))
            if p.loading:
                clock["loading"] = True
            if p.complete:
                clock["replay_complete"] = True
        out: JsonDict = {
            "sc2_running": status.running,
            "replay": self._replay_json(status.replay, args) if status.replay else None,
            "on_screen": status.on_screen,
            "clock": clock,
            "state": status.state,
            "client_build": status.client_build,
            "permissions": dict(status.permissions),
        }
        if status.state == "desync":
            out["message"] = (
                "StarCraft II shows \"Replay Desync!\": playback stopped. Viewing another replay, or "
                "close_replay, quits it."
            )
        if status.detail:
            out["detail"] = status.detail
        if status.target is not None:
            out["target"] = {"path": str(status.target), "build": status.target_build}
            out["warning"] = status.warning
        return out

    def _replay_json(self, path: Path, args: JsonDict) -> JsonDict:
        try:
            replay = self._cache.get(path)
        except (InvalidReplayError, OSError):
            return {"path": str(path)}
        you = self._you(replay, args)
        return {
            "path": str(path),
            "map": replay.map_name,
            "game_length": format_clock(replay.duration_loops),
            "players": [{"name": p.name, "you": p.pid in you, "race": p.race} for p in replay.players],
        }


def _moment(m: JsonDict) -> Moment:
    center = m.get("center")
    if center is not None:
        if len(center) != 2:
            raise ValueError("center must be [x, y]")
        center = (float(center[0]), float(center[1]))
    return Moment(round(parse_clock(m["time"])), center, m.get("note"), bool(m.get("wide", False)))


def _view_json(result: ViewResult, replay: ParsedReplay, you: frozenset[int], engine: bool = False) -> JsonDict:
    if result.status == "fast-forwarding":
        assert result.at_seconds is not None
        return {
            "status": result.status,
            "at": format_clock(seconds_to_loop(result.at_seconds)),
            "game_length": format_clock(replay.duration_loops),
            "ready_in_s": result.ready_in_s,
            "message": "StarCraft II is playing through the replay once. Call again with the same moments after ready_in_s.",
        }
    if result.status == "processing":
        out: JsonDict = {"status": "processing", "game_length": format_clock(replay.duration_loops)}
        if result.at_seconds is not None:
            out["recorded_up_to"] = format_clock(seconds_to_loop(result.at_seconds))
        if result.elsewhere:
            out["message"] = (
                "Another program on this computer (e.g. another Claude or Codex session) is recording "
                "this game. Call again with the same arguments in a minute."
            )
        else:
            out["ready_in_s"] = result.ready_in_s
            out["message"] = "StarCraft II is working on this replay. Call again with the same arguments after ready_in_s."
        return out
    if result.status == "busy":
        return {
            "status": "busy",
            "processing": result.busy_with,
            "ready_in_s": result.ready_in_s,
            "message": "StarCraft II is busy with the work in `processing` (one engine run at a time). Call again after ready_in_s.",
        }
    snapshots: dict[int, GameSnapshot] = {}
    moments = []
    for s in result.shots:
        loop = s.shown_loop if s.shown_loop is not None else seconds_to_loop(s.shown_seconds)
        loop = max(0, min(loop, replay.duration_loops))
        if loop not in snapshots:
            snapshots[loop] = take_snapshot(replay, loop)
        players = [_counts_json(p) for p in snapshots[loop].players]
        if s.unit_rows is not None:
            for entry, p in zip(players, snapshots[loop].players):
                groups, more = exact.army_groups(s.unit_rows, p.player.pid)
                entry["army_groups"] = groups
                if more:
                    entry["more_groups"] = more
        moments.append(
            {
                "time": format_clock(seconds_to_loop(s.moment.seconds)),
                "time_shown": format_clock(seconds_to_loop(s.shown_seconds)),
                "center": list(s.moment.center) if s.moment.center else None,
                "note": s.moment.note,
                "minimap": str(s.minimap),
                "screenshot": str(s.screenshot),
            }
            | ({"units_file": str(s.units)} if s.units is not None else {})
            | {"reused": s.reused}
            | ({"wide": True} if s.moment.wide else {})
            | ({} if s.clock_read else {"clock_read": False})  # time_shown is the time asked for
            | {"counts_at": _precise_clock(loop), "players": players}
        )
    out = {
        "status": "ready",
        # On the Mac, the screenshots are the only view of where units were.
        "positions": "exact" if engine else "screenshots",
        "players": [
            {"name": p.name, "you": p.pid in you, "race": p.race}
            | ({"id": p.pid} | _engine_color(replay, p.pid) if engine else {"color": p.color})
            for p in replay.players
        ],
        "moments": moments,
    }
    return _within_budget(out, moments, reusable=engine)


# The colors the SC2 API draws a ladder game's players in. Ladder replays record player 1 Red
# and player 2 Blue, but the API draws them the other way round (seen on build 98745 in four
# games, with the user as player 1 in two and as player 2 in the other two). Custom games are
# drawn differently and haven't been studied enough to state.
_LADDER_ENGINE_COLORS = {1: "Blue", 2: "Red"}


def _engine_color(replay: ParsedReplay, pid: int) -> JsonDict:
    """The player's color in Windows screenshots, where it's known."""
    color = _LADDER_ENGINE_COLORS.get(pid) if replay.category == "Ladder" else None
    return {"color": color} if color else {}


def _within_budget(out: JsonDict, moments: list[JsonDict], reusable: bool) -> JsonDict:
    """Shorten the answer in steps until it fits COUNTS_BUDGET_BYTES (as the server sends it).
    Screenshot paths go last, and only `reusable` ones (Windows: the same shot comes back at once;
    on the Mac an uncentered shot is taken again, perhaps elsewhere)."""
    def size() -> int:
        return len(json.dumps(out, ensure_ascii=False).encode())

    if size() > COUNTS_BUDGET_BYTES:
        for m in moments:
            for p in m["players"]:
                for key in _BREAKDOWNS:
                    del p[key]
        out["note"] = (
            "Per-type counts left out to keep the result small; call get_game_snapshot at a "
            "moment's counts_at for its breakdown."
        )
    for keep in (2, 0):
        if size() <= COUNTS_BUDGET_BYTES or not any("army_groups" in p for m in moments for p in m["players"]):
            break
        for m in moments:
            for p in m["players"]:
                if "army_groups" in p:
                    dropped = len(p["army_groups"]) - keep
                    if dropped > 0:
                        p["more_groups"] = p.get("more_groups", 0) + dropped
                    p["army_groups"] = p["army_groups"][:keep]
                    if not keep:
                        del p["army_groups"]
        out["note"] = (
            "Per-type counts and some army groups left out to keep the result small; each moment's "
            "units_file has every unit, and get_unit_positions gives the groups at counts_at."
        )
    if size() > COUNTS_BUDGET_BYTES:  # long notes: the caller wrote them, in the order of `moments`
        for m in moments:
            m.pop("note", None)
        out["note"] = (out.get("note", "") + " Your notes aren't echoed back, to keep the result small.").strip()
    note = out.get("note", "")
    uncounted = 0
    while size() > COUNTS_BUDGET_BYTES and uncounted < len(moments):  # the last moments' counts
        del moments[len(moments) - 1 - uncounted]["players"]
        uncounted += 1
        out["note"] = (note + " The last moments have no counts; get_game_snapshot at their counts_at has them.").strip()
    note = out.get("note", "")
    left_out: list[str] = []
    while reusable and size() > COUNTS_BUDGET_BYTES and len(moments) > 1:  # long file paths: the rest next time
        left_out.insert(0, moments.pop()["time"])
        out["left_out"] = left_out
        out["note"] = (
            note + " The moments at `left_out` are ready but didn't fit; ask for them in another "
            "call (they're reused at once)."
        ).strip()
    return out


def _counts_json(p: PlayerSnapshot) -> JsonDict:
    """A player's units and structures at a view_replay moment."""
    sampled = p.stats_loop is not None  # workers and supply come from the stats sample
    army, support = sum(p.army.values()), sum(p.support.values())
    workers = p.workers if sampled else None
    return {
        "name": p.player.name,
        "totals": {
            "units": army + support + p.workers if sampled else None,
            "army_units": army,
            "support_units": support,
            "workers": workers,
            "structures": sum(p.structures.values()),
            "structures_in_progress": sum(p.structures_in_progress.values()),
        },
        "supply": f"{_num(p.supply_used)}/{_num(p.supply_cap)}" if sampled else None,
        "stats_as_of": format_clock(p.stats_loop) if sampled else None,
        "army": p.army,
        "support_units": p.support,
        "structures": p.structures,
        "structures_in_progress": p.structures_in_progress,
    }


def _precise_clock(loop: int) -> str:
    """A loop as "m:ss.ss", rounded down so parse_clock and seconds_to_loop give the loop back."""
    hundredths = loop * 1000 // round(LOOPS_PER_SECOND * 10)  # loop / 22.4, in hundredths of a second
    seconds = hundredths // 100
    return f"{seconds // 60}:{seconds % 60:02d}.{hundredths % 100:02d}"


def _build_order_json(b: BuildOrder, you: bool) -> JsonDict:
    steps = []
    for s in b.steps:
        supply = f" {_num(s.supply_used)}/{_num(s.supply_cap)}" if s.supply_used is not None else ""
        count = f" x{s.count}" if s.count > 1 else ""
        steps.append(f"{format_clock(s.loop)}{supply} {s.item}{count}{' (cancelled)' if s.cancelled else ''}")
    return {
        "name": b.player.name,
        "you": you,
        "race": b.player.race,
        "milestones": {
            "townhalls_started": [format_clock(loop) for loop in b.townhall_loops],
            "first_gas": format_clock(b.first_gas_loop) if b.first_gas_loop is not None else None,
            "first_army_unit": format_clock(b.first_army_loop) if b.first_army_loop is not None else None,
            "workers_at": {format_clock(seconds_to_loop(sec)): n for sec, n in b.workers_at.items()},
        },
        "steps": steps,
    }


def _player_json(p: PlayerSnapshot, you: bool) -> JsonDict:
    return {
        "name": p.player.name,
        "you": you,
        "race": p.player.race,
        "stats_as_of": format_clock(p.stats_loop) if p.stats_loop is not None else None,
        "supply": f"{_num(p.supply_used)}/{_num(p.supply_cap)}",
        "bank": {"minerals": p.minerals, "gas": p.vespene},
        "income_per_minute": {"minerals": p.mineral_income, "gas": p.vespene_income},
        "workers": p.workers,
        "army_value": p.army_value,
        "resources_lost": p.resources_lost,
        "resources_killed": p.resources_killed,
        "army": p.army,
        "support_units": p.support,
        "structures": p.structures,
        "structures_in_progress": p.structures_in_progress,
        "upgrades": list(p.upgrades),
        "units_lost": p.units_lost,
    }


def _time_range(args: JsonDict, replay: ParsedReplay) -> tuple[int, int]:
    start = seconds_to_loop(parse_clock(args["start"])) if args.get("start") else 0
    end = seconds_to_loop(parse_clock(args["end"])) if args.get("end") else replay.duration_loops
    if start > end:
        raise ValueError("start must be before end")
    return start, end


def _engagement_json(e: Engagement, you: frozenset[int]) -> JsonDict:
    a, b = sorted(e.sides, key=lambda s: s.value_lost)
    return {
        "start": format_clock(e.start_loop),
        "end": format_clock(e.end_loop),
        "duration_s": round((e.end_loop - e.start_loop) / LOOPS_PER_SECOND),
        "peak": format_clock(e.peak_loop),
        "center": [round(e.center[0]), round(e.center[1])],
        "spread": round(e.spread, 1),
        "kind": e.kind,
        "trade": {
            "ahead": a.player.name if a.value_lost < b.value_lost else None,  # None = even
            "value_difference": b.value_lost - a.value_lost,
        },
        "players": [
            {
                "name": s.player.name,
                "you": s.player.pid in you,
                "units_lost": s.units_lost,
                "army_value_lost": s.army_value_lost,
                "structure_value_lost": s.structure_value_lost,
                "army_value_before": s.army_value_before,
                "army_value_after": s.army_value_after,
                "involved": s.involved,
            }
            for s in e.sides
        ],
    }


def _harass_json(e: HarassEvent, you: frozenset[int]) -> JsonDict:
    base = e.nearest_base
    return {
        "start": format_clock(e.start_loop),
        "end": format_clock(e.end_loop),
        "victim": {"name": e.victim.name, "you": e.victim.pid in you},
        "attacker": {"name": e.attacker.name, "you": e.attacker.pid in you},
        "workers_lost": e.workers_lost,
        "killed_by": e.killed_by,
        "attackers_lost": e.attackers_lost,
        "center": [round(e.center[0]), round(e.center[1])],
        "nearest_base": {
            "type": base.type_name, "position": list(base.position), "distance": round(base.distance, 1),
        } if base else None,
        "workers_before": e.workers_before,
        "workers_after": e.workers_after,
    }


def _is_1v1(info: ReplayInfo) -> bool:
    """Two players, both people: what the replay index holds (see index.extract.skip_reason)."""
    return len(info.players) == 2 and all(p.is_human for p in info.players)


def _players_text(replay: ParsedReplay) -> str:
    return "players are " + ", ".join(f"{p.name} ({p.handle})" for p in replay.players)


def _offset_s(e: PositionEstimate, loop: int) -> int:
    """When the evidence was, in seconds relative to the requested time."""
    return round((e.evidence_loop - loop) / LOOPS_PER_SECOND)


def _unit_order(e: PositionEstimate) -> tuple:
    return (e.type_name, e.unit.unit_id)


def _unit_json(e: PositionEstimate, loop: int) -> JsonDict:
    return {
        "type": e.type_name,
        "position": [round(e.x), round(e.y)],
        "radius": round(e.radius, 1),
        "confidence": e.confidence,
        "evidence": e.source,
        "evidence_offset_s": _offset_s(e, loop),
    }


def _group_json(group: list[PositionEstimate], loop: int) -> JsonDict:
    cx = sum(e.x for e in group) / len(group)
    cy = sum(e.y for e in group) / len(group)
    spread = max(((e.x - cx) ** 2 + (e.y - cy) ** 2) ** 0.5 for e in group)
    offsets = [_offset_s(e, loop) for e in group]
    return {
        "units": _counts(e.type_name for e in group),
        "center": [round(cx), round(cy)],
        "spread": round(spread, 1),
        "radius": round(spread + max(e.radius for e in group), 1),
        "confidence": group[0].confidence,
        "evidence": _counts(e.source for e in group),
        "evidence_offset_s": [min(offsets), max(offsets)],
    }


def _unknown_json(group: list[PositionEstimate], loop: int) -> JsonDict:
    cx = sum(e.x for e in group) / len(group)
    cy = sum(e.y for e in group) / len(group)
    offsets = [_offset_s(e, loop) for e in group]
    return {
        "units": _counts(e.type_name for e in group),
        "last_seen": [round(cx), round(cy)],
        "evidence_offset_s": [min(offsets), max(offsets)],
    }


def _counts(names) -> dict[str, int]:
    return dict(sorted(Counter(names).items(), key=lambda kv: (-kv[1], kv[0])))


def _num(x: float) -> int | float:
    """50.0 -> 50, 50.5 -> 50.5 (zerglings use half supply)."""
    return int(x) if x == int(x) else x


# --- from a recording (Windows) ---


def exact_positions(loaded, loop: int, players, you: frozenset[int], kinds: frozenset[str], unit_type: str | None, detail: str) -> JsonDict:
    manifest = loaded.manifest
    segment = loaded.segments[manifest.segment_index(loop)]
    as_of, state = segment.state_at(manifest.clamp(loop))
    offset = round((as_of - loop) / LOOPS_PER_SECOND, 2)
    out = []
    for p in players:
        known, unknown = exact.placed(state, p.pid, kinds, unit_type)
        entry: JsonDict = {"name": p.name, "you": p.pid in you, "race": p.race}
        if detail == "units":
            entry["units"] = [_exact_unit_json(u.row, (u.x, u.y), offset) for u in sorted(known, key=lambda u: (u.type, u.row["id"]))]
            entry["units"] += [_exact_unit_json(r, None, offset) for r in sorted(unknown, key=lambda r: (r["type"], r["id"]))]
        else:
            entry["groups"] = [_exact_group_json(g, offset) for g in exact.groups(known)]
            entry["unknown"] = _exact_unknown_json(unknown, as_of)
        out.append(entry)
    return {"time": format_clock(loop), "source": "recording", "as_of": _precise_clock(as_of), "players": out}


_RECORDED_FIELDS = ("hp", "hp_max", "shield", "shield_max", "energy", "energy_max", "build_progress", "cloak", "burrowed", "flying", "in")


def _exact_unit_json(row: dict, at: tuple[float, float] | None, offset: float) -> JsonDict:
    out: JsonDict = {"id": row["id"], "type": row["type"]}
    if at is not None:
        out["position"] = [round(at[0], 1), round(at[1], 1)]
        out |= {"radius": 0, "confidence": "exact", "evidence": "recording", "evidence_offset_s": offset}
    else:
        out["reason"] = _no_position(row)
    for key in _RECORDED_FIELDS:
        if key in row:
            value = row[key]
            out[key] = round(value, 2) if isinstance(value, float) else value
    return out


def _exact_group_json(group: list, offset: float) -> JsonDict:
    (cx, cy), spread = exact.center_and_spread(group)
    return {
        "units": exact.type_counts(u.type for u in group),
        "center": [round(cx), round(cy)],
        "spread": round(spread, 1),
        "radius": round(spread, 1),  # each position is exact: only the spread
        "confidence": "exact",
        "evidence": {"recording": len(group)},
        "evidence_offset_s": [offset, offset],
    }


def _exact_unknown_json(rows: list[dict], as_of: int) -> list[JsonDict]:
    by_reason: dict[str, list[dict]] = {}
    for r in rows:
        by_reason.setdefault(_no_position(r), []).append(r)
    out = []
    for reason, group in sorted(by_reason.items()):
        entry: JsonDict = {"units": exact.type_counts(r["type"] for r in group), "reason": reason}
        seen = [(r["last_x"], r["last_y"], r["last_loop"]) for r in group if "last_x" in r]
        if seen:
            entry["last_seen"] = [round(sum(x for x, _, _ in seen) / len(seen)), round(sum(y for _, y, _ in seen) / len(seen))]
            entry["evidence_offset_s"] = [round((min(l for *_, l in seen) - as_of) / LOOPS_PER_SECOND, 1), round((max(l for *_, l in seen) - as_of) / LOOPS_PER_SECOND, 1)]
        out.append(entry)
    return out


def _no_position(row: dict) -> str:
    return "in a transport or building" if "in" in row else "position not reported"


def exact_paths(loaded, first: int, last: int, players, you: frozenset[int], unit_type: str | None, ids: set[int]) -> JsonDict:
    pids = {p.pid for p in players}
    if not unit_type and not ids:
        series: dict[int, list[tuple[int, int, tuple[float, float], float]]] = {pid: [] for pid in pids}
        for loop, state in exact.states_between(loaded, first, last):
            for pid in pids:
                known, _ = exact.placed(state, pid, exact.ARMY)
                if known:
                    center, spread = exact.center_and_spread(known)
                    series[pid].append((loop, len(known), center, spread))
        return {"players": [
            {"name": p.name, "you": p.pid in you, "race": p.race, "army": [
                {"time": _precise_clock(loop), "army_units": n, "center": [round(c[0]), round(c[1])], "spread": round(sp, 1)}
                for loop, n, c, sp in _evenly(series[p.pid], exact.MAX_PATH_POINTS)
            ]}
            for p in players
        ]}  # fmt: skip
    kinds = frozenset({"army", "support", "other", "worker", "structure"})
    tracks: dict[int, dict] = {}
    for loop, state in exact.states_between(loaded, first, last):
        for row in state.values():
            track = tracks.get(row["id"])
            if track is None:
                # Picked once, then followed by id: a unit that morphs (a tank sieging) or
                # changes owner stays on its path. Ids asked for are followed whatever they are.
                if row["owner"] not in pids or (row["id"] not in ids if ids else not exact.counted(row, kinds, unit_type)):
                    continue
                track = tracks[row["id"]] = {
                    "id": row["id"], "type": row["type"], "owner": row["owner"], "now": (row["type"], row["owner"]),
                    "became": [], "runs": [[]], "gaps": [], "gap": None,
                }  # fmt: skip
            elif (row["type"], row["owner"]) != track["now"]:
                (type_, owner), track["now"] = track["now"], (row["type"], row["owner"])
                change = {"time": _precise_clock(loop)}
                change |= {"type": row["type"]} if row["type"] != type_ else {}
                change |= {"owner": row["owner"]} if row["owner"] != owner else {}
                track["became"].append(change)
            if "x" in row and "y" in row:
                _close_gap(track, loop)
                track["runs"][-1].append((loop, row["x"], row["y"]))
            else:
                _open_gap(track, loop, _no_position(row))
        for unit_id, track in tracks.items():
            if unit_id not in state:
                _open_gap(track, loop, "gone")
        if len(tracks) > exact.MAX_PATH_UNITS:
            raise ValueError(f"More than {exact.MAX_PATH_UNITS} units match; narrow it with `ids`, a shorter time or one player")
    units = []
    for _, track in sorted(tracks.items()):
        _close_gap(track, None)
        units.append({k: track[k] for k in ("id", "type", "owner", "became", "gaps")} | {"runs": [r for r in track["runs"] if r]})
    tolerance = exact.PATH_TOLERANCE
    while True:
        out = {"units": [_path_json(u, tolerance) for u in units]}
        if len(json.dumps(out, ensure_ascii=False).encode()) <= COUNTS_BUDGET_BYTES:
            return out
        if tolerance > 64:
            raise ValueError("Too many path points; ask for a shorter time or fewer units")
        tolerance *= 2


def _open_gap(track: dict, loop: int, why: str) -> None:
    if track["gap"] is None or track["gap"]["why"] != why:
        _close_gap(track, loop)
        track["gap"] = {"from": loop, "why": why}
        if track["runs"][-1]:
            track["runs"].append([])


def _close_gap(track: dict, loop: int | None) -> None:
    gap = track["gap"]
    if gap is not None:
        track["gaps"].append({"from": _precise_clock(gap["from"]), "to": _precise_clock(loop) if loop is not None else None, "why": gap["why"]})
        track["gap"] = None


def _path_json(unit: dict, tolerance: float) -> JsonDict:
    points: list[tuple[int, float, float]] = []
    while True:
        points = [p for run in unit["runs"] for p in exact.simplify(run, tolerance)]
        if len(points) <= exact.MAX_PATH_POINTS or tolerance > 64:
            break
        tolerance *= 2
    thinned = len(points) > exact.MAX_PATH_POINTS  # many short runs between gaps
    if thinned:
        points = _evenly(points, exact.MAX_PATH_POINTS)
    return (
        {"id": unit["id"], "type": unit["type"], "owner": unit["owner"]}
        | ({"became": unit["became"]} if unit["became"] else {})
        | {"points": [[_precise_clock(loop), round(x, 1), round(y, 1)] for loop, x, y in points]}
        | ({"points_thinned": "more than 30 points between its gaps; ask for a shorter time for all of them"} if thinned else {})
        | ({"gaps": unit["gaps"]} if unit["gaps"] else {})
    )


def _evenly(items: list, n: int) -> list:
    """At most n items, evenly spread, the first and last kept."""
    if len(items) <= n:
        return items
    step = (len(items) - 1) / (n - 1)
    return [items[round(i * step)] for i in range(n)]

