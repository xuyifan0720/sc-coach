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
from sc_analyzer.capture import EngineReplayViewer, ReplayCapturer
from sc_analyzer.index import Indexer
from sc_analyzer.profile import PlayerProfile, matches_player, split_clan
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
# view_replay drops per-type counts above this, keeping totals (Claude Code warns above ~10k tokens).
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
        viewer: ReplayViewer | EngineReplayViewer | None = None,  # adds view_replay (needs StarCraft II on this machine)
        indexer: Indexer | None = None,  # adds query_replays
        capturer: ReplayCapturer | None = None,  # adds capture_replay (needs StarCraft II on Windows)
        same_patches: Iterable[Iterable[str]] = (),  # patches compare_builds takes as one (see BuildPool)
    ) -> None:
        self._cache = cache
        self._replay_dirs = list(replay_dirs or [])
        self._profile = profile or PlayerProfile()
        self._viewer = viewer
        self._capturer = capturer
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
            else (self._view_replay_spec(),) if self._viewer is not None
            else ()
        ) + ((self._capture_replay_spec(),) if self._capturer is not None else ())

    def _capture_replay_spec(self) -> ToolSpec:
        return ToolSpec(
            name="capture_replay",
            description=(
                "Record every unit's exact state through a whole replay: StarCraft II "
                "re-simulates the game and the state of each unit of both players is saved "
                "every 5 s of game time (position, HP, shields, energy, build progress), with "
                "fog of war off and cloaked and burrowed units included. Writes a JSON-lines file and returns its path and a summary; "
                "read the file with your own tools rather than in full (about 1 MB per 8 "
                "minutes). Its first line describes the capture, including `unit_types` (type "
                "id -> name); each further line is one moment: {loop, units: [{id, owner, "
                "type, position [x, y, z], hp, shield, energy, build_progress, cloaked, "
                "burrowed}]}. Game loops: "
                "22.4 per second. `id & 0xFFFFFFFF` is the unit id in replay tracker events.\n"
                "Slow: a few minutes per game, during which StarCraft II runs in its own "
                "window. Use the data tools first to pick the games worth it. Each replay is "
                "captured once; asking again returns the saved file."
            ),
            input_schema={"type": "object", "properties": {"path": _PATH_PROPERTY}, "required": ["path"]},
            fn=self.capture_replay,
        )

    def capture_replay(self, args: JsonDict) -> JsonDict:
        if self._capturer is None:
            raise ValueError("Capturing replays needs StarCraft II on Windows")
        path = Path(args["path"]).expanduser().resolve()
        replay = self._cache.get(path)
        return self._capturer.capture(path, replay.replay_id, replay.base_build)

    def _viewer_specs(self) -> tuple[ToolSpec, ...]:
        no_args = {"type": "object", "properties": {}, "required": []}
        return (
            self._view_replay_spec(),
            ToolSpec(
                name="replay_viewer_status",
                description=(
                    "Which replay StarCraft II has open (map, players, length) and where its "
                    "clock is. Doesn't touch SC2: the clock is only read when SC2 is on screen."
                ),
                input_schema=no_args,
                fn=self.replay_viewer_status,
            ),
            ToolSpec(
                name="close_replay",
                description=(
                    "Quit the replay StarCraft II has open, back to SC2's menus; SC2 keeps "
                    "running. Not needed between replays (view_replay switches by itself); use "
                    "it when the user wants SC2 back."
                ),
                input_schema=no_args,
                fn=self.close_replay,
            ),
        )

    def _view_replay_spec(self) -> ToolSpec:
        on_mac = isinstance(self._viewer, ReplayViewer)
        if on_mac:
            how = (
                "Look at moments of a replay in StarCraft II itself: for each moment, SC2 jumps "
                "there, pauses, puts the camera on `center`, and saves a screenshot plus an "
                "enlarged minimap."
            )
            slow = (
                "The first call on a replay may return status 'fast-forwarding': SC2 plays "
                "through the game once (about 7 s per game minute); call again with the same "
                "moments after `ready_in_s`. After that, every moment is quick. Moments with a "
                "`center` are saved and reused by later calls. Asking for another replay closes "
                "the one showing (that replay's play-through is lost). StarCraft II must already "
                "be running, started from Battle.net and logged in; "
                "if it reports SC2 isn't running, ask the user to start it. SC2 takes over the "
                "Mac's screen while it works; if it shows its login screen, the user has to log "
                "in on the Mac. Never quit SC2 or control it any other way (e.g. computer use): "
                "quitting logs the user out."
            )
            uncentered = "omit to leave the camera where it is"
        else:
            how = (
                "Look at moments of a replay as StarCraft II renders them: for each moment, SC2 "
                "plays the game to there, puts the camera on `center` (without one, on the "
                "biggest group of army units) and saves the game view, without the game's "
                "interface, plus an enlarged minimap. Fog of war is off. The view is about 30 "
                "map units across, a little wider than the game's own camera; `wide` moments "
                "show about 40 (a whole base, or a spread-out fight) with smaller units. The "
                "images don't use the "
                "players' colors from the replay: tell the players apart by race, unit types and "
                "positions from the data tools. The response gives each moment's `center`."
            )
            slow = (
                "Each call starts StarCraft II in its own window for a minute or a few: it plays "
                "the replay from the start to the last moment you ask for, plus a few seconds "
                "per moment. Moments are saved and reused by later calls."
            )
            uncentered = "omit to look at the biggest group of army units"
        moment_properties: JsonDict = {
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
        if not on_mac:
            moment_properties["wide"] = {
                "type": "boolean",
                "description": "Camera farther out: base layouts, flanks, armies spread over the map. "
                "Ask for the same moment both ways to see the fight and its surroundings.",
            }
        return ToolSpec(
            name="view_replay",
            description=(
                f"{how} Returns file paths: open them with your file-reading tool, "
                "minimaps first (cheap: where every unit is), then screenshots of the moments "
                "you want to judge closely.\n"
                "Watching is slow; the data tools are cheap. Before calling, use them to find "
                "every moment worth seeing (fights from get_engagements, harassment, timings) "
                "and their map positions, then ask for all of them in ONE call. Use images for "
                "what the data can't show: where armies stood, formations and flanks, spells "
                "(e.g. storms), creep, what a fight looked like.\n"
                "Each moment also gives every player's units and structures in the whole game "
                "(not just on screen) at the time shown, from the replay data: trust these for "
                "counts and unit types, since small units in screenshots are easy to misread. "
                "Units still training aren't in them; structures under construction are. "
                "Workers and supply are from the game's stats sample at `stats_as_of`. For more "
                "(bank, income, upgrades, losses), call get_game_snapshot with the moment's "
                "`counts_at`.\n"
                f"{slow}"
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "path": _PATH_PROPERTY,
                    "moments": {
                        "type": "array",
                        "maxItems": MAX_MOMENTS,
                        "description": f"What to look at (up to {MAX_MOMENTS}); any order",
                        "items": {"type": "object", "properties": moment_properties, "required": ["time"]},
                    },
                },
                "required": ["path", "moments"],
            },
            fn=self.view_replay,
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
        return {"time": format_clock(loop), "players": out}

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
        if self._viewer is None:
            raise ValueError("Viewing replays in StarCraft II isn't available on this machine")
        path = Path(args["path"]).expanduser().resolve()
        replay = self._cache.get(path)
        you = self._you(replay, args)
        moments = [_moment(m) for m in args.get("moments") or []]
        if isinstance(self._viewer, ReplayViewer) and any(m.wide for m in moments):
            raise ValueError("`wide` needs StarCraft II on Windows; on the Mac the camera is the game's own")
        target = ReplayToView(
            path, replay.replay_id, round(replay.duration_seconds), replay.map_hash, replay.base_build
        )
        # Rendered through the API, SC2 doesn't draw the replay's player colors.
        colors = isinstance(self._viewer, ReplayViewer)
        return _view_json(self._viewer.view(target, moments), replay, you, colors)


    def replay_viewer_status(self, args: JsonDict) -> JsonDict:
        assert isinstance(self._viewer, ReplayViewer)
        return self._status_json(self._viewer.status(), args)

    def close_replay(self, args: JsonDict) -> JsonDict:
        assert isinstance(self._viewer, ReplayViewer)
        closed = self._viewer.close()
        return {
            "closed": self._replay_json(closed, args) if closed else None,
            "message": "Quit the replay; StarCraft II is back at its menus." if closed else "No replay was open.",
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
        return {
            "sc2_running": status.running,
            "replay": self._replay_json(status.replay, args) if status.replay else None,
            "on_screen": status.on_screen,
            "clock": clock,
        }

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


def _view_json(result: ViewResult, replay: ParsedReplay, you: frozenset[int], colors: bool = True) -> JsonDict:
    if result.status != "ready":
        assert result.at_seconds is not None
        return {
            "status": result.status,
            "at": format_clock(seconds_to_loop(result.at_seconds)),
            "game_length": format_clock(replay.duration_loops),
            "ready_in_s": result.ready_in_s,
            "message": "StarCraft II is playing through the replay once. Call again with the same moments after ready_in_s.",
        }
    snapshots: dict[int, GameSnapshot] = {}
    moments = []
    for s in result.shots:
        loop = s.shown_loop if s.shown_loop is not None else seconds_to_loop(s.shown_seconds)
        loop = max(0, min(loop, replay.duration_loops))
        if loop not in snapshots:
            snapshots[loop] = take_snapshot(replay, loop)
        moments.append(
            {
                "time": format_clock(seconds_to_loop(s.moment.seconds)),
                "time_shown": format_clock(seconds_to_loop(s.shown_seconds)),
                "center": list(s.moment.center) if s.moment.center else None,
                "note": s.moment.note,
                "minimap": str(s.minimap),
                "screenshot": str(s.screenshot),
                "reused": s.reused,
            }
            | ({"wide": True} if s.moment.wide else {})
            | ({} if s.clock_read else {"clock_read": False})  # time_shown is the time asked for
            | {"counts_at": _precise_clock(loop), "players": [_counts_json(p) for p in snapshots[loop].players]}
        )
    out: JsonDict = {
        "status": "ready",
        "players": [
            {"name": p.name, "you": p.pid in you, "race": p.race} | ({"color": p.color} if colors else {})
            for p in replay.players
        ],
        "moments": moments,
    }
    if len(json.dumps(out, ensure_ascii=False).encode()) > COUNTS_BUDGET_BYTES:
        for m in moments:
            for p in m["players"]:
                for key in _BREAKDOWNS:
                    del p[key]
        out["note"] = (
            "Per-type counts left out to keep the result small; call get_game_snapshot at a "
            "moment's counts_at for its breakdown."
        )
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
