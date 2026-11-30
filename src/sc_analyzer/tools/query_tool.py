"""`query_replays`: questions across many games, answered from the replay index.

The model names which games, what to measure in each and how to split them;
`sc_analyzer.index.query` builds the SQL.
"""

from __future__ import annotations

import re
import statistics
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any

from sc_analyzer.index import Indexer, IndexStatus
from sc_analyzer.index.query import (
    CATEGORIES,
    RESULTS,
    STATS,
    Game,
    GameQuery,
    Value,
    find_games,
    parse_value,
)
from sc_analyzer.profile import DEFAULT_CONFIG_PATH
from sc_analyzer.replay.gametime import format_clock, parse_clock, seconds_to_loop
from sc_analyzer.tools.registry import JsonDict, ToolSpec

GROUPS = ("matchup", "map", "month", "week", "patch", "result", "opponent_race", "opponent")
MAX_ROWS = 200
DEFAULT_GAMES = 20
DEFAULT_GROUPS = 50
REFRESH_WAIT_S = 3  # enough to index the games of a session just played

_DAYS_BACK = re.compile(r"^(\d+)d$")

_DESCRIPTION = (
    "Facts across the user's games without opening each replay: results, when things were built, "
    "numbers at a game minute, units made, fights and harassment. Covers 1v1 games against another person, from an index of the replay "
    "folders. You say which games, what to measure in each (`values`) and how to split them (`group_by`).\n"
    "Which games: `matchup`, `result`, `category` (ladder games unless you say otherwise), `patch`, `since`, "
    "`until`, `last_games`, `map`, `opponent`, `min_length`, `max_length`. All are optional; a game "
    "must pass every one given. Timings shift with balance patches (research times and costs change), "
    "so filter or group by `patch` before comparing games that are months apart.\n"
    "`values` are for 'you'; put 'opponent.' in front for the opponent's (e.g. 'opponent.timing:SpawningPool'):\n"
    "- 'timing:<milestone>': when it happened. Milestones: base_2, base_3, ... (the Nth town hall was "
    "started; rebuilt ones and extra Hatcheries count); first_gas; first_army (first army unit finished); "
    "a structure's name as in get_build_order, e.g. Stargate, SpawningPool (the first one was started); "
    "OrbitalCommand, PlanetaryFortress, Lair, Hive, GreaterSpire (the first one finished morphing); a "
    "unit's name, e.g. Oracle, Overlord, Baneling (the first one finished; not workers); an upgrade's "
    "name, e.g. WarpGateResearch, Stimpack (research finished).\n"
    f"- '<stat>@<minute>': the number at that game minute, e.g. 'workers@6'. Stats: {', '.join(STATS)} "
    "(army_value, resources_lost and resources_killed are minerals + gas; incomes are per minute). A game "
    "that ended before that minute has none.\n"
    "- 'made:<unit>': how many were made in the whole game, e.g. 'made:Probe'; 'made:<unit>@<minute>': "
    "by that minute, e.g. 'made:Stalker@6'. Unit names as in get_build_order; morphs count as what they "
    "become (a Baneling is a Zergling made and a Baneling made).\n"
    "- Fights, as get_engagements lists them (at least 1000 value died): 'fights_won', 'fights_lost' "
    "(won: you lost less value in it than the opponent), 'fight_value_lost' (army and structures you "
    "lost in fights, minerals + gas).\n"
    "- Harassment, as get_harassment lists it (3 or more workers killed at your bases): 'harassed' (how "
    "many times), 'harass_workers_lost', 'first_harassed' (when). With 'opponent.' it is what you did "
    "to them.\n"
    "- 'mmr' (rating going into the game).\n"
    "About the game, so without 'opponent.': 'length', 'fights' (how many), 'first_fight' (when it started).\n"
    "The result has `summary` over every matching game: games, wins, losses and, for each value, its "
    "average, median and `games`, the number of games that have it (a game with no third base has no "
    "'timing:base_3'). With `group_by`, `groups` gives the same for each group. Without it, `games` "
    "lists the games with their values and the `path` the other tools take. `index` says how many "
    "games are indexed and how many replay files are still `pending`: the first build takes a few "
    "minutes and does the newest games first, so say so when a result may be incomplete.\n"
    "Times are m:ss of game time; dates are in the user's time zone.\n"
    "`baseline`: true looks at the baseline games instead: replays the user keeps apart to compare "
    "their own games with, such as pro games they downloaded. 'You' is then every player, so each game "
    "is read from both sides and counts twice (a PvZ game is also a ZvP game); `matchup`, `result` and "
    "`opponent` narrow that down, and `me` picks one player by name. Run the same query with and without "
    "`baseline` to compare the user with it."
)

_PROPERTIES: JsonDict = {
    "matchup": {
        "anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}],
        "description": "One matchup or a list, your race first: 'PvZ', ['PvT', 'PvZ']",
    },
    "result": {"type": "string", "enum": list(RESULTS), "description": "Only games you won, or lost"},
    "category": {
        "type": "string",
        "enum": list(CATEGORIES),
        "description": (
            "ladder (default), custom (games that weren't matchmade, e.g. tournament games) or all "
            "(default with `baseline`)"
        ),
    },
    "patch": {
        "anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}],
        "description": "One game patch or a list: '5.0.16', ['5.0.16', '5.0.17']. Each game in the result shows its patch",
    },
    "since": {
        "type": "string",
        "description": "Games from this day on: a date 'YYYY-MM-DD', or days back from now like '30d'",
    },
    "until": {"type": "string", "description": "Games up to and including this day; same forms as `since`"},
    "last_games": {"type": "integer", "description": "Only the newest N games that pass the other filters"},
    "map": {"type": "string", "description": "Map name or a part of it, e.g. 'Sanctuary'"},
    "opponent": {"type": "string", "description": "Opponent's name or Battle.net handle"},
    "min_length": {"type": "string", "description": "Only games at least this long, m:ss (e.g. '3:00' to leave out early leaves)"},
    "max_length": {"type": "string", "description": "Only games at most this long, m:ss"},
    "baseline": {
        "type": "boolean",
        "description": "true: the baseline games (e.g. pro replays the user downloaded), from every player's side",
    },
    "values": {
        "type": "array",
        "items": {"type": "string"},
        "description": "What to measure in each game, e.g. ['timing:base_3', 'workers@6', 'opponent.made:Zergling@4']",
    },
    "group_by": {
        "type": "array",
        "items": {"type": "string", "enum": list(GROUPS)},
        "description": (
            "Split the games; one row per group, in the order of the group names (months, weeks "
            "and patches oldest first). `week` is the Monday it starts on. Leave out to list the games instead."
        ),
    },
    "sort": {
        "type": "string",
        "description": (
            "Order by one of `values`, smallest first: the games by that value, groups by its median. "
            "Groups can also be ordered by 'games' (how many). Games or groups without the value come "
            "last. Default: newest game first; groups by name."
        ),
    },
    "descending": {
        "type": "boolean",
        "description": "With `sort`: largest or most first. Groups without `sort`: reverse order, e.g. newest month first",
    },
    "limit": {
        "type": "integer",
        "description": (
            f"How many games (default {DEFAULT_GAMES}) or groups (default {DEFAULT_GROUPS}) to return, "
            f"0-{MAX_ROWS}; 0 gives only the summary"
        ),
    },
}


class QueryTool:
    def __init__(
        self,
        indexer: Indexer,
        tz: tzinfo | None = None,  # for dates; None: this computer's time zone
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._indexer = indexer
        self._tz = tz
        self._now = now

    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="query_replays",
            description=_DESCRIPTION,
            input_schema={"type": "object", "properties": _PROPERTIES, "required": []},
            fn=self.query_replays,
        )

    def query_replays(self, args: JsonDict) -> JsonDict:
        unknown = sorted(set(args) - set(_PROPERTIES) - {"me"})
        if unknown:
            raise ValueError(f"Unknown argument {unknown[0]!r}; the arguments are {', '.join(_PROPERTIES)}, me")
        values = tuple(parse_value(v) for v in _strings(args.get("values")))
        group_by = _strings(args.get("group_by"))
        bad = [k for k in group_by if k not in GROUPS]
        if bad:
            raise ValueError(f"Can't group by {bad[0]!r}; choose from {', '.join(GROUPS)}")
        sort = _sort_key(args.get("sort"), values, grouped=bool(group_by))
        descending = bool(args.get("descending", False))
        limit = int(args.get("limit", DEFAULT_GROUPS if group_by else DEFAULT_GAMES))
        if not 0 <= limit <= MAX_ROWS:
            raise ValueError(f"limit must be 0-{MAX_ROWS}")
        baseline = bool(args.get("baseline", False))
        query = GameQuery(
            me=args.get("me") or None,
            baseline=baseline,
            matchups=tuple(_matchup(m) for m in _strings(args.get("matchup"))),
            result=args["result"].strip().capitalize() if args.get("result") else None,
            category=(args.get("category") or ("all" if baseline else "ladder")).strip().lower(),
            patches=tuple(p.strip() for p in _strings(args.get("patch"))),
            since=self._day(args["since"], end=False) if args.get("since") else None,
            until=self._day(args["until"], end=True) if args.get("until") else None,
            last_games=int(args["last_games"]) if args.get("last_games") is not None else None,
            map=args.get("map") or None,
            opponent=args.get("opponent") or None,
            min_length=parse_clock(args["min_length"]) if args.get("min_length") else None,
            max_length=parse_clock(args["max_length"]) if args.get("max_length") else None,
            values=values,
        )

        status = self._indexer.refresh(REFRESH_WAIT_S)  # so a game just played is included
        index = self._indexer.index
        if baseline and not status.pending and not index.query("SELECT 1 FROM games WHERE baseline = 1 LIMIT 1"):
            raise ValueError(
                "There are no baseline games. The user puts replays to compare with (e.g. pro games) in a "
                f"folder and names it in {DEFAULT_CONFIG_PATH} as: [baseline] folders = [\"<folder>\"]"
            )
        games = find_games(index, query)

        out: JsonDict = {"summary": _summary(games, values)}
        if group_by:
            groups: dict[tuple[str, ...], list[Game]] = {}
            for g in games:
                groups.setdefault(tuple(self._group(g, key) for key in group_by), []).append(g)
            by_name = sorted(groups.items(), key=lambda kv: _group_order(group_by, kv[0]))
            ordered = _ordered(by_name, (lambda kv: sort(kv[1])) if sort else None, descending)
            out["groups"] = [_group_json(group_by, key, members, values) for key, members in ordered[:limit]]
            hidden, hidden_name = len(ordered) - limit, "groups_not_shown"
        else:
            ordered = _ordered(games, sort, descending) if sort else games  # as found: newest first
            out["games"] = [self._game_json(g, values) for g in ordered[:limit]]
            hidden, hidden_name = len(ordered) - limit, "games_not_shown"
        if hidden > 0:
            out[hidden_name] = hidden
        out["index"] = _index_json(status)
        return out

    def _day(self, text: str, end: bool) -> datetime:
        """'30d' (30 days ago) or 'YYYY-MM-DD' in the user's time zone: where that day starts, or ends."""
        text = str(text).strip()
        if back := _DAYS_BACK.match(text):
            return self._now() - timedelta(days=int(back.group(1)))
        try:
            day = datetime.strptime(text, "%Y-%m-%d")
        except ValueError:
            raise ValueError(f"Invalid date {text!r}; use YYYY-MM-DD, or days back from now like '30d'") from None
        if end:
            day += timedelta(days=1)
        return day.replace(tzinfo=self._tz) if self._tz is not None else day.astimezone()

    def _group(self, game: Game, key: str) -> str:
        local = game.played_at.astimezone(self._tz)
        if key == "month":
            return local.strftime("%Y-%m")
        if key == "week":
            return (local.date() - timedelta(days=local.weekday())).isoformat()
        if key == "opponent":
            return game.opponent_handle  # names change and aren't unique
        return getattr(game, key)

    def _game_json(self, game: Game, values: tuple[Value, ...]) -> JsonDict:
        return {
            "path": game.path,
            "played_at": game.played_at.astimezone(self._tz).strftime("%Y-%m-%d %H:%M"),
            "map": game.map,
            "matchup": game.matchup,
            "result": game.result,
            "opponent": game.opponent,
            "length": _clock(game.length_seconds),
            "patch": game.patch,
            **{v.name: _show(v, x) for v, x in zip(values, game.values)},
        }


def _sort_key(name: Any, values: tuple[Value, ...], grouped: bool) -> Callable[[Any], float | None] | None:
    """What `sort` orders by: a game's value, or for a group (a list of games) its median or its size."""
    if not name:
        return None
    if name == "games" and grouped:
        return len
    names = [v.name for v in values]
    if name not in names:
        choices = names + (["games"] if grouped else [])
        raise ValueError(
            f"Can't sort by {name!r}; "
            + (f"choose from {', '.join(choices)}" if choices else "list it in `values` first")
        )
    i = names.index(name)
    return (lambda games: _median(games, i)) if grouped else (lambda game: game.values[i])


def _group_order(group_by: list[str], key: tuple[str, ...]) -> tuple:
    """Groups in the order of their names, with patches as numbers: 5.0.9 comes before 5.0.10."""
    return tuple(
        tuple(int(n) for n in label.split(".")) if name == "patch" else label for name, label in zip(group_by, key)
    )


def _group_json(group_by: list[str], key: tuple[str, ...], games: list[Game], values: tuple[Value, ...]) -> JsonDict:
    out: JsonDict = {}
    for name, label in zip(group_by, key):
        if name == "opponent":
            out |= {"opponent": games[0].opponent, "opponent_handle": label}  # their name in the newest game
        else:
            out[name] = label
    return out | _summary(games, values)


def _summary(games: Sequence[Game], values: tuple[Value, ...]) -> JsonDict:
    out: JsonDict = {
        "games": len(games),
        "wins": sum(g.result == "Win" for g in games),
        "losses": sum(g.result == "Loss" for g in games),
    }
    for i, v in enumerate(values):
        have = [g.values[i] for g in games if g.values[i] is not None]
        out[v.name] = {
            "average": _show(v, statistics.fmean(have)) if have else None,
            "median": _show(v, statistics.median(have)) if have else None,
            "games": len(have),
        }
    return out


def _median(games: Sequence[Game], i: int) -> float | None:
    have = [g.values[i] for g in games if g.values[i] is not None]
    return statistics.median(have) if have else None


def _ordered(items: Sequence[Any], key: Callable[[Any], float | None] | None, descending: bool) -> list[Any]:
    """`items` by `key`, with those that have no value last. No key: as given, or reversed."""
    if key is None:
        return list(reversed(items)) if descending else list(items)
    have = [x for x in items if key(x) is not None]
    return sorted(have, key=key, reverse=descending) + [x for x in items if key(x) is None]


def _index_json(status: IndexStatus) -> JsonDict:
    out: JsonDict = {"games": status.games, "pending": status.pending, "indexing": status.indexing}
    if status.pending:
        out["note"] = (
            f"{status.pending} replay files aren't indexed yet, so games may be missing from this result "
            "(the newest are indexed first)"
        )
    if status.error:
        out["error"] = status.error
    return out


def _strings(value: Any) -> list[str]:
    """An argument that may be one string or a list of them."""
    if value is None:
        return []
    return [value] if isinstance(value, str) else [str(v) for v in value]


def _matchup(text: str) -> str:
    """'pvz' -> 'PvZ'. Anything else is left for the query to reject."""
    text = text.strip()
    return f"{text[0].upper()}v{text[2].upper()}" if len(text) == 3 and text[1] in "vV" else text


def _show(value: Value, x: float | None) -> str | int | float | None:
    if x is None:
        return None
    if value.is_time:
        return _clock(x)
    x = round(x, 1)
    return int(x) if x == int(x) else x


def _clock(seconds: float) -> str:
    return format_clock(seconds_to_loop(seconds))
