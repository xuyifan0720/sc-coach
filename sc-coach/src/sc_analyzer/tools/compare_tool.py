"""`compare_builds`: which replays have the build order most like one replay's.
`search_builds`: which have what some keywords describe ('BlinkTech', 'Gateway 4').

The comparison and the search are `sc_analyzer.builds`. This finds the replays to
search, gets their builds (from the replay index where it has them, otherwise from
the replay files), picks whose build to take from each, and words the result.
"""

from __future__ import annotations

import hashlib
import sqlite3
import statistics
import threading
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import tzinfo
from pathlib import Path
from typing import Protocol

from sc_analyzer.analysis.build_parser import GameBuilds, PlayerBuild, ReplayBuildParser
from sc_analyzer.builds import BuildPool, Comparison
from sc_analyzer.builds.search import SCAN_S, first_copy, parse_term, search, term_times
from sc_analyzer.builds.views import WINDOW_S
from sc_analyzer.index import Indexer, ReplayIndex, stored_builds
from sc_analyzer.index.builds import stored_players
from sc_analyzer.profile import matches_player, split_clan
from sc_analyzer.replay.gametime import format_clock, parse_clock, seconds_to_loop
from sc_analyzer.replay.library import scan_replays
from sc_analyzer.replay.model import ParsedReplay
from sc_analyzer.replay.parser import PlayerInfo, read_replay_info
from sc_analyzer.replay.sc2reader_loader import load_parsed_replay
from sc_analyzer.tools.query_tool import REFRESH_WAIT_S
from sc_analyzer.tools.registry import JsonDict, ToolSpec

DEFAULT_MATCHES = 5
MAX_MATCHES = 20
MAX_POOL = 10  # replays that can be listed one by one
MAX_MOVES = 4  # moved items listed for each match, the costliest
MAX_PATHS = 5  # replays listed for each reason they were left out
MAX_TERMS = 10
RACES = {"p": "Protoss", "t": "Terran", "z": "Zerg"}

_DESCRIPTION = (
    "Find the replays whose build order is most like one replay's. `target` is the replay to match; the "
    "result ranks the builds it is compared with, most alike first.\n"
    "What it is compared with: every replay in `folder` (subfolders too; default: the user's StarCraft II "
    "replay folders), narrowed by `race` and `opponent_race` (default: the target's matchup) and by "
    "`players` (default: anyone). E.g. folder = a folder of pro replays, players = ['Serral', 'Reynor']: "
    "those players' builds in the target's matchup. Or give `pool`, up to "
    f"{MAX_POOL} replay paths you picked yourself: then `folder`, `race`, `opponent_race` and `players` are "
    "ignored and each listed replay's build in the target's matchup is compared.\n"
    f"Builds are compared over the first {format_clock(seconds_to_loop(WINDOW_S))} by the order things were "
    "made in, never by clock time or supply, so a slower run of the same build is the same build (a target "
    "that ended sooner is compared up to its end). From the target it takes your build ('you', or the "
    "player given as `me`). From each other replay it takes the build of whoever played the matchup asked "
    "for; in a mirror matchup without `players` that is your build if you played the game, otherwise both "
    "players'.\n"
    "`similarity` is 0 to 1 and combines three scores in `scores`: `full_sequence` (every structure, unit "
    "and upgrade in order, and every 4th worker as 'Probe 16', 'Probe 20'), `tech_path` (only the choices "
    "that define the strategy: the first of each tech and production structure, every town hall, each "
    "upgrade) and `spending` (how the resources were split over the items, whatever the order). A difference "
    "weighs what the item costs (minerals + gas): an extra Stargate is a bigger difference than an extra "
    "Pylon, and the same item at another point in the order is a small one.\n"
    "`differences` says for each match what only the target has, what only the match has, and what the "
    "match made earlier or later ('Forge 3 earlier': three places earlier in the order than in the target; "
    "'Gateway #2' is the second Gateway). `pool.median_similarity` is what a typical build of the pool "
    "scores against the target: read a match's similarity against it.\n"
    "A build only compares with builds of the same patch (or patches the user's config says play the same), "
    "since research times and costs change between patches. `left_out` lists the builds that weren't "
    "compared and why (with `pool`, every listed replay that wasn't). Folder searches check the matchup "
    "from indexed player data or the replay header before loading the builds."
)

_PROPERTIES: JsonDict = {
    "target": {"type": "string", "description": "Path to the .SC2Replay file whose build to match"},
    "folder": {
        "type": "string",
        "description": "Folder of replays to search, with its subfolders. Default: the user's StarCraft II replay folders",
    },
    "race": {"type": "string", "description": "Only builds of this race: Protoss, Terran or Zerg. Default: the target's race"},
    "opponent_race": {
        "type": "string",
        "description": "Only builds against this race. Default: the race the target's build was played against",
    },
    "players": {
        "type": "array",
        "items": {"type": "string"},
        "description": "Only builds by these players: names or Battle.net handles. Default: every player in the folder",
    },
    "limit": {"type": "integer", "description": f"How many matches to return (default {DEFAULT_MATCHES}, max {MAX_MATCHES})"},
    "pool": {
        "type": "array",
        "items": {"type": "string"},
        "maxItems": MAX_POOL,
        "description": (
            f"Instead of a folder: up to {MAX_POOL} replay paths to compare the target with. The folder, race "
            "and player arguments are then ignored"
        ),
    },
}

# (file contents, replay id, name for error messages) -> ParsedReplay
Loader = Callable[[bytes, str, str], ParsedReplay]
# (the call's `me`, clan, name, handle) -> whether that player is "you"
IsYou = Callable[[str | None, str, str, str], bool]


class BuildsReader(Protocol):
    def read(self, paths: Sequence[str], skipped_too: bool = False) -> dict[str, GameBuilds | str]:
        """For each replay file its game with the players' builds, or why there is none.

        `skipped_too`: also read the files the replay index leaves out (games against
        the computer, team games); without it they come back with the index's reason.
        """
        ...


class ReplayBuildsReader:
    """Builds from replay files, kept in memory so a file is parsed once.

    Keyed like `ReplayCache` (path, modified time, size), but it keeps only the
    builds, so hundreds of games fit.
    """

    def __init__(self, loader: Loader = load_parsed_replay) -> None:
        self._loader = loader
        self._parser = ReplayBuildParser(loader)
        self._kept: dict[Path, tuple[tuple[int, int], GameBuilds]] = {}
        self._lock = threading.Lock()  # tools run in worker threads

    def read(self, paths: Sequence[str], skipped_too: bool = False) -> dict[str, GameBuilds | str]:
        games: dict[str, GameBuilds | str] = {}
        for path in paths:
            try:
                games[path] = self.get(path)
            except (OSError, ValueError) as e:  # missing, or not a readable replay
                games[path] = f"can't be read ({type(e).__name__})"
        return games

    def get(self, path: str | Path) -> GameBuilds:
        path = Path(path).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(f"Replay file not found: {path}")
        stat = path.stat()
        stamp = (stat.st_mtime_ns, stat.st_size)
        with self._lock:
            kept = self._kept.get(path)
            if kept is not None and kept[0] == stamp:
                return kept[1]
            data = path.read_bytes()
            replay = self._loader(data, hashlib.sha256(data).hexdigest(), path.name)
            game = self._parser.game(replay, str(path))
            self._kept[path] = (stamp, game)
            return game


class IndexBuildsReader:
    """Builds from the replay index. A file the index hasn't seen is read by `files`."""

    def __init__(self, index: ReplayIndex, files: BuildsReader) -> None:
        self._index = index
        self._files = files

    def read(self, paths: Sequence[str], skipped_too: bool = False) -> dict[str, GameBuilds | str]:
        try:
            stored = stored_builds(self._index, paths)
        except sqlite3.Error:  # e.g. the file was rebuilt with other tables by another version
            return self._files.read(paths, skipped_too)
        games: dict[str, GameBuilds | str] = {**stored.skipped, **stored.games}
        games.update(self._files.read([p for p in paths if p not in stored.games and (skipped_too or p not in stored.skipped)]))
        return {path: games[path] for path in paths}


@dataclass(frozen=True)
class _Candidate:
    path: str
    game: GameBuilds
    player: PlayerBuild


@dataclass(frozen=True)
class _Search:
    """Which builds to compare the target with."""

    paths: list[str]
    race: str
    opponent_race: str
    players: tuple[str, ...] = ()  # names or handles; empty: anyone
    listed: bool = False  # the caller named each replay (`pool`), so each one left out is explained
    folder: str | None = None  # how the result names where it looked

    @property
    def matchup(self) -> str:
        return f"{self.race[:1]}v{self.opponent_race[:1]}"


class CompareTool:
    def __init__(
        self,
        is_you: IsYou,
        replay_dirs: Sequence[Path] = (),  # searched when the call names no folder
        indexer: Indexer | None = None,  # builds come from its index where it has them
        same_patches: Iterable[Iterable[str]] = (),  # see sc_analyzer.builds.BuildPool
        reader: BuildsReader | None = None,
        window_s: float = WINDOW_S,
        tz: tzinfo | None = None,  # for dates; None: this computer's time zone
    ) -> None:
        self._is_you = is_you
        self._replay_dirs = list(replay_dirs)
        self._indexer = indexer
        if reader is None:
            reader = ReplayBuildsReader()
            if indexer is not None:
                reader = IndexBuildsReader(indexer.index, reader)
        self._reader = reader
        self._same_patches = tuple(tuple(patches) for patches in same_patches)
        self._window_s = window_s
        self._tz = tz

    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="compare_builds",
            description=_DESCRIPTION,
            input_schema={"type": "object", "properties": _PROPERTIES, "required": ["target"]},
            fn=self.compare_builds,
        )

    def compare_builds(self, args: JsonDict) -> JsonDict:
        unknown = sorted(set(args) - set(_PROPERTIES) - {"me"})
        if unknown:
            raise ValueError(f"Unknown argument {unknown[0]!r}; the arguments are {', '.join(_PROPERTIES)}, me")
        target_path = args.get("target")
        if not isinstance(target_path, str) or not target_path:
            raise ValueError("target must be the path of one replay file")
        target_path = str(Path(target_path).expanduser())
        limit = int(args.get("limit", DEFAULT_MATCHES))
        if not 1 <= limit <= MAX_MATCHES:
            raise ValueError(f"limit must be 1-{MAX_MATCHES}")
        me = args.get("me") or None

        if self._indexer is not None:
            self._indexer.refresh(REFRESH_WAIT_S)  # so a game just played comes from the index
        target_game = self._reader.read([target_path], skipped_too=True)[target_path]
        if isinstance(target_game, str):
            raise ValueError(f"Can't use {target_path} as the target: it {target_game}")
        target = self._target(target_game, me)
        search = self._search(args, target.build.race, target.build.opponent_race)
        window_s = min(self._window_s, target_game.length_s)  # a game that ended early is compared up to its end
        left_out: dict[str, list[str]] = {}
        candidates = self._candidates(search, me, left_out, target_game.replay_id, window_s)
        pool = BuildPool([c.player.build for c in candidates], window_s, same_patches=self._same_patches)
        group = pool.patch_group(target.build)
        by_build = {id(c.player.build): c for c in candidates}
        matches = [(by_build[id(match.build)], match) for match in pool.closest(target.build)]
        for c in candidates:
            if pool.patch_group(c.player.build) != group:
                left_out.setdefault(f"another patch than the target's ({target_game.patch})", []).append(c.path)
        # Equally alike: the newer game first, then by path, so the order doesn't hang on how the folder was listed.
        matches.sort(key=lambda m: (-m[1].overall, -_when(m[0].game), m[0].path))

        searched: JsonDict = {"replays": len(search.paths)}
        if not search.listed:
            searched = {"folder": search.folder, "matchup": search.matchup, **searched}
            if search.players:
                searched["players"] = list(search.players)
        out: JsonDict = {
            "compared": f"the first {_clock(window_s)} of each build",
            "target": self._game_json(target_path, target_game, target, me)
            | {"tech_path": list(pool.tech_path(target.build)), "build": list(pool.full_sequence(target.build))},
            "matches": [
                self._game_json(c.path, c.game, c.player, me)
                | {
                    "similarity": round(m.overall, 2),
                    "scores": {
                        "full_sequence": round(m.full.similarity, 2),
                        "tech_path": round(m.tech.similarity, 2),
                        "spending": round(m.spending, 2),
                    },
                    "tech_path": list(pool.tech_path(c.player.build)),
                    "differences": {"tech_path": _differences(m.tech), "full_sequence": _differences(m.full)},
                }
                for c, m in matches[:limit]
            ],
            "pool": {**searched, "builds_compared": len(matches)},
        }
        if matches:
            out["pool"]["median_similarity"] = round(statistics.median(m.overall for _, m in matches), 2)
        if len(matches) > limit:
            out["pool"]["matches_not_shown"] = len(matches) - limit
        if window_s < self._window_s:
            out["note"] = (
                f"The target game ended at {_clock(window_s)}, so only that much of each build is compared: "
                "a match started the same way, whatever it did later."
            )
        if left_out:
            out["left_out"] = [
                {"reason": reason, "replays": len(ps), "paths": ps[:MAX_PATHS]} for reason, ps in left_out.items()
            ]
        return out

    def _target(self, game: GameBuilds, me: str | None) -> PlayerBuild:
        players = "players are " + ", ".join(f"{p.name} ({p.handle})" for p in game.players)
        if len(game.players) != 2:
            raise ValueError(f"Builds are compared in 1v1 games; the target has {len(game.players)} players")
        you = [p for p in game.players if self._is_you(me, p.clan, p.name, p.handle)]
        if len(you) == 1:
            return you[0]
        if me and not you:
            raise ValueError(f"`me` is {me!r}, but no such player is in the target replay; {players}")
        whose = "Both players are" if you else "Nobody is"
        raise ValueError(f"{whose} marked as you in the target replay. Pass `me` to say whose build to match; {players}")

    def _search(self, args: JsonDict, race: str | None, opponent_race: str | None) -> _Search:
        """Which builds the call asks for: the listed replays, or a folder with filters.
        `race` and `opponent_race` are the defaults, and the matchup of listed replays."""
        pool = args.get("pool")
        if pool:
            if not isinstance(pool, list) or not all(isinstance(p, str) and p for p in pool):
                raise ValueError("pool must be a list of replay file paths")
            paths = list(dict.fromkeys(str(Path(p).expanduser()) for p in pool))
            if len(paths) > MAX_POOL:
                raise ValueError(
                    f"pool has {len(paths)} replays; the most is {MAX_POOL}. For more, search a `folder` instead"
                )
            assert race and opponent_race
            return _Search(paths, race, opponent_race, listed=True)

        folder = args.get("folder")
        if folder:
            if not isinstance(folder, str) or not Path(folder).expanduser().is_dir():
                raise ValueError(f"Folder not found: {folder}")
            entries = scan_replays([Path(folder).expanduser()], subfolders=True)
        elif self._replay_dirs:
            entries = scan_replays(self._replay_dirs)
        else:
            raise ValueError("No StarCraft II replay folder was found on this computer; pass `folder` or `pool`")
        players = args.get("players") or []
        if not isinstance(players, list) or not all(isinstance(p, str) and p for p in players):
            raise ValueError("players must be a list of player names or Battle.net handles")
        race = _race(args.get("race"), "race") or race
        opponent_race = _race(args.get("opponent_race"), "opponent_race") or opponent_race
        if not race or not opponent_race:
            raise ValueError("Give race and opponent_race: Protoss, Terran or Zerg")
        return _Search(
            paths=sorted(e.path for e in entries),  # of two copies of a replay, the same one is kept every time
            race=race,
            opponent_race=opponent_race,
            players=tuple(players),
            folder=str(Path(folder).expanduser()) if folder else "the user's StarCraft II replay folders",
        )

    def _candidates(
        self,
        search: _Search,
        me: str | None,
        left_out: dict[str, list[str]],
        target_id: str | None = None,  # the target's replay id, left out
        window_s: float = 0,  # games that ended sooner are left out
    ) -> list[_Candidate]:
        """The builds the search asks for that can be compared, in the order the replays were given."""
        paths, names_in_other_matchups = self._matchup_paths(search)
        games = self._reader.read(paths, skipped_too=search.listed)
        for name in search.players:
            if name not in names_in_other_matchups and not any(
                _is(name, p) for g in games.values() if not isinstance(g, str) for p in g.players
            ):
                raise ValueError(f"No replay in {search.folder} has a player {name!r}")
        seen = {target_id}
        candidates = []
        for path, game in games.items():
            explain = search.listed  # in a folder, a replay the search didn't ask for is simply not part of it
            if isinstance(game, str):
                reason = game
            elif game.replay_id == target_id:
                reason = "the target itself"
            elif game.replay_id in seen:
                reason = "a copy of another replay in the pool"
            elif len(game.players) != 2:
                reason = "not a 1v1 game"
            else:
                sides = [p for p in game.players if (p.build.race, p.build.opponent_race) == (search.race, search.opponent_race)]
                if search.players:
                    sides = [p for p in sides if any(_is(name, p) for name in search.players)]
                elif len(sides) == 2:  # a mirror: yours if you played it
                    sides = [p for p in sides if self._is_you(me, p.clan, p.name, p.handle)] or sides
                if not sides:
                    reason = f"not a {search.matchup} game"
                elif game.length_s < window_s:
                    reason, explain = f"ended before {_clock(window_s)}", True
                else:
                    seen.add(game.replay_id)
                    candidates += [_Candidate(path, game, p) for p in sides]
                    continue
            if explain:
                left_out.setdefault(reason, []).append(path)
        return candidates

    def _matchup_paths(self, search: _Search) -> tuple[list[str], set[str]]:
        """Discard known mismatches before decoding any builds from a folder."""
        if search.listed:
            return search.paths, set()  # explicit pools are small and every exclusion is reported
        indexed: dict[str, list[PlayerInfo]] = {}
        if self._indexer is not None:
            try:
                indexed = stored_players(self._indexer.index, search.paths)
            except sqlite3.Error:
                pass  # headers are also available if the index is unreadable
        matchup = sorted((search.race, search.opponent_race))
        paths = []
        names_found = set()
        for path in search.paths:
            roster: Sequence[PlayerInfo] | None = indexed.get(path)
            if roster is None:
                try:
                    roster = read_replay_info(path).players
                except Exception:  # metadata is advisory; the full parser may still read it
                    paths.append(path)
                    continue
            elif not roster:
                continue  # the index already skipped it
            races = sorted(player.race for player in roster)
            if len(races) != 2 or any(race not in RACES.values() for race in races) or races == matchup:
                paths.append(path)  # uncertain headers are left to the full parser
            else:
                for player in roster:
                    clan, name = split_clan(player.name)
                    names_found.update(q for q in search.players if matches_player(q, clan, name, player.handle))
        return paths, names_found

    def _game_json(self, path: str, game: GameBuilds, player: PlayerBuild, me: str | None) -> JsonDict:
        played = game.played_at.astimezone(self._tz).strftime("%Y-%m-%d %H:%M") if game.played_at else None
        return {
            "path": path,
            "player": player.name,
            "you": self._is_you(me, player.clan, player.name, player.handle),
            "matchup": f"{player.build.race[:1]}v{player.build.opponent_race[:1]}",
            "result": player.build.result,
            "map": game.map,
            "played_at": played,
            "patch": game.patch,
            "length": _clock(game.length_s),
        }


_SEARCH_DESCRIPTION = (
    "Find the builds that have what a few keywords describe, e.g. Blink and Robo in PvT: for when there is "
    "no replay to match (with one, use compare_builds). `terms` are item names as the game spells them "
    "(BlinkTech, RoboticsFacility, TwilightCouncil, WarpGateResearch, Barracks, Stimpack, SpawningPool, ...), "
    "each optionally with which one: 'Gateway 4' is the fourth Gateway, 'Probe 20' the 20th worker, "
    "'Nexus 1' the first expansion. Builds are searched up to `until`; by default up to when most builds "
    f"that have the terms made them, at most {format_clock(seconds_to_loop(SCAN_S))}, so an opening is "
    "searched over its first minutes and a longer build further. Give `until` only when the user names a time.\n"
    "A build scores higher for having the rarer terms and for making them earlier, and the terms listed first "
    "weigh most: put the most important first ('BlinkTech', 'RoboticsFacility' favors builds with early Blink). "
    "`score` is 0 to 1; 1 is every term, each as early as any build here made it. `made` says when each "
    "term was made: structures when started, units when finished, upgrades when researched.\n"
    "Searches every replay in `folder` (subfolders too; default: the user's StarCraft II replay folders), "
    "builds of `race` against `opponent_race`, by `players` (default: anyone). A term no build has is "
    "reported with the items these builds do have."
)

_SEARCH_PROPERTIES: JsonDict = {
    "terms": {
        "type": "array",
        "items": {"type": "string"},
        "minItems": 1,
        "maxItems": MAX_TERMS,
        "description": "What to look for, most important first, e.g. ['BlinkTech', 'RoboticsFacility', 'Gateway 4']",
    },
    "race": {"type": "string", "description": "Builds of this race: Protoss, Terran or Zerg"},
    "opponent_race": {"type": "string", "description": "Builds against this race"},
    "folder": _PROPERTIES["folder"],
    "players": _PROPERTIES["players"],
    "until": {"type": "string", "description": "Search each build up to this time (m:ss; default: fitted to the terms)"},
    "limit": {"type": "integer", "description": f"How many builds to return (default {DEFAULT_MATCHES}, max {MAX_MATCHES})"},
}


class SearchTool:
    """`search_builds`. Searches like the `CompareTool` it is given and shares its reader."""

    def __init__(self, compare: CompareTool) -> None:
        self._compare = compare

    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="search_builds",
            description=_SEARCH_DESCRIPTION,
            input_schema={
                "type": "object",
                "properties": _SEARCH_PROPERTIES,
                "required": ["terms", "race", "opponent_race"],
            },
            fn=self.search_builds,
        )

    def palette(self, args: JsonDict) -> JsonDict:
        """What the builds `search_builds` would search have made, for a GUI to offer as terms: each item, its
        kind, how many builds made it, and the copies a term can ask for (`first` to `most`: workers count the
        ones a game starts with), within `until` (default the longest fitted window)."""
        _check_args(args, set(_SEARCH_PROPERTIES) - {"terms", "limit"})
        until_s = _until(args) or SCAN_S
        wanted, candidates, left_out = self._pool(args)
        kinds: dict[str, str] = {}
        builds_with: Counter[str] = Counter()
        most: Counter[str] = Counter()
        for c in candidates:
            for step in c.player.build.steps:
                if step.seconds < until_s:
                    kinds.setdefault(step.item, step.kind)
            copies: Counter[str] = Counter()
            for name, copy in term_times(c.player.build, until_s):
                copies[name] = max(copies[name], copy)
            for item in {s.item for s in c.player.build.steps if s.seconds < until_s}:
                builds_with[item] += 1
                most[item] = max(most[item], copies[item.lower()])
        out: JsonDict = {
            "items": [
                {"item": i, "kind": k, "builds_with": builds_with[i], "first": first_copy(k), "most": most[i]}
                for i, k in kinds.items()
            ],
            "pool": {"folder": wanted.folder, "matchup": wanted.matchup, "replays": len(wanted.paths),
                     "builds": len(candidates)},
        }
        if left_out:
            out["left_out"] = {reason: len(ps) for reason, ps in left_out.items()}
        return out

    def _pool(self, args: JsonDict) -> tuple[_Search, list[_Candidate], dict[str, list[str]]]:
        compare = self._compare
        if compare._indexer is not None:
            compare._indexer.refresh(REFRESH_WAIT_S)
        wanted = compare._search(args, None, None)
        left_out: dict[str, list[str]] = {}
        return wanted, compare._candidates(wanted, args.get("me") or None, left_out), left_out

    def search_builds(self, args: JsonDict) -> JsonDict:
        _check_args(args, set(_SEARCH_PROPERTIES))
        texts = args.get("terms")
        if not isinstance(texts, list) or not texts or not all(isinstance(t, str) for t in texts):
            raise ValueError("terms must be a list of item names, e.g. ['BlinkTech', 'Gateway 4']")
        if len(texts) > MAX_TERMS:
            raise ValueError(f"At most {MAX_TERMS} terms")
        terms = [parse_term(t) for t in texts]
        limit = int(args.get("limit", DEFAULT_MATCHES))
        if not 1 <= limit <= MAX_MATCHES:
            raise ValueError(f"limit must be 1-{MAX_MATCHES}")
        until_s = _until(args)
        me = args.get("me") or None

        compare = self._compare
        wanted, candidates, left_out = self._pool(args)
        by_build = {id(c.player.build): c for c in candidates}
        found = search([c.player.build for c in candidates], terms, until_s)
        until_s = found.window_s
        names = {s.item.lower(): s.item for c in candidates for s in c.player.build.steps if s.seconds < until_s}
        shown = [f"{names.get(t.key[0], t.item)}{'' if t.copy == 1 else f' {t.copy}'}" for t in found.terms]
        # Equal scores: the newer game first, then by path.
        hits = sorted(
            ((by_build[id(h.build)], h) for h in found.hits), key=lambda m: (-m[1].score, -_when(m[0].game), m[0].path)
        )
        pool = BuildPool([c.player.build for c in candidates], until_s)

        searched: JsonDict = {"folder": wanted.folder, "matchup": wanted.matchup, "replays": len(wanted.paths)}
        if wanted.players:
            searched["players"] = list(wanted.players)
        out: JsonDict = {
            "searched": f"the first {_clock(until_s)} of each build",
            "terms": [{"term": t, "builds_with": n} for t, n in zip(shown, found.builds_with)],
            "matches": [
                compare._game_json(c.path, c.game, c.player, me)
                | {
                    "score": round(h.score, 2),
                    "made": {t: None if s is None else _clock(s) for t, s in zip(shown, h.times)},
                    "tech_path": list(pool.tech_path(h.build)),
                }
                for c, h in hits[:limit]
            ],
            "pool": {**searched, "builds_searched": len(candidates), "builds_with_a_term": len(hits)},
        }
        if len(hits) > limit:
            out["pool"]["matches_not_shown"] = len(hits) - limit
        missing = [t for t, n in zip(shown, found.builds_with) if not n]
        if missing and candidates:
            out["not_in_any_build"] = missing
            out["items_in_these_builds"] = sorted(set(names.values()))
        if left_out:
            out["left_out"] = [
                {"reason": reason, "replays": len(ps), "paths": ps[:MAX_PATHS]} for reason, ps in left_out.items()
            ]
        return out


def _check_args(args: JsonDict, allowed: set[str]) -> None:
    unknown = sorted(set(args) - allowed - {"me"})
    if unknown:
        names = [n for n in _SEARCH_PROPERTIES if n in allowed]
        raise ValueError(f"Unknown argument {unknown[0]!r}; the arguments are {', '.join(names)}, me")


def _until(args: JsonDict) -> float | None:
    if not args.get("until"):
        return None
    until_s = parse_clock(args["until"])
    if until_s <= 0:
        raise ValueError("until must be after 0:00")
    return until_s


def _differences(c: Comparison) -> JsonDict:
    """Seen from the target (a). Empty when the two are the same."""
    out: JsonDict = {}
    if c.only_a:
        out["only_target"] = dict(Counter(t.item for t in c.only_a))
    if c.only_b:
        out["only_match"] = dict(Counter(t.item for t in c.only_b))
    moved = [m for m in c.moved if m.steps]
    if moved:
        out["match_made"] = [
            f"{m.item}{'' if m.copy == 1 else f' #{m.copy}'} {abs(m.steps)} {'later' if m.steps > 0 else 'earlier'}"
            for m in moved[:MAX_MOVES]
        ]
        if len(moved) > MAX_MOVES:
            out["more_moved"] = len(moved) - MAX_MOVES
    return out


def _when(game: GameBuilds) -> float:
    return game.played_at.timestamp() if game.played_at else 0.0


def _is(name: str, player: PlayerBuild) -> bool:
    return matches_player(name, player.clan, player.name, player.handle)


def _race(value: object, argument: str) -> str | None:
    """'Protoss' for 'protoss' or 'P'; None when the argument wasn't given."""
    if value is None or value == "":
        return None
    key = str(value).strip().lower()
    if key not in RACES and key not in (r.lower() for r in RACES.values()):
        raise ValueError(f"{argument} must be Protoss, Terran or Zerg, not {value!r}")
    return RACES[key[0]]


def _clock(seconds: float) -> str:
    return format_clock(seconds_to_loop(seconds))
