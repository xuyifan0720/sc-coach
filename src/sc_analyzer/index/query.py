"""Find indexed games from one player's side and read facts about each.

The caller picks from fixed names (`GameQuery`, `parse_value`) and this module
writes the SQL: nothing a caller sends is run as SQL.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sc_analyzer.index.store import ReplayIndex
from sc_analyzer.profile import matches_player
from sc_analyzer.replay.model import patch_of

# The minute_stats columns a value can read.
STATS = (
    "workers", "supply_used", "supply_cap", "army_value", "minerals", "vespene",
    "mineral_income", "vespene_income", "resources_lost", "resources_killed",
)
MATCHUPS = tuple(f"{mine}v{theirs}" for mine in "PTZ" for theirs in "PTZ")
RESULTS = ("Win", "Loss")
_CATEGORY_SQL = {"ladder": "g.category = 'Ladder'", "custom": "g.category != 'Ladder'", "all": None}
CATEGORIES = tuple(_CATEGORY_SQL)

_OPPONENT = "opponent."
_TIMING = "timing:"
_MADE = "made:"
_PLAYED_AT = "%Y-%m-%d %H:%M:%S"  # how games.played_at is stored, in UTC
_PATCH = re.compile(r"^\d+\.\d+\.\d+$")

# In the SQL below, g is the game (games) and {p} the player it is about: me or opp (game_players).
_VALUE_LOST = "army_value_lost + structure_value_lost"
_FIGHTS_AHEAD = (  # fights where a lost less value than b
    "(SELECT COUNT(*) FROM fight_sides a JOIN fight_sides b USING (game_id, fight) "
    "WHERE a.game_id = g.game_id AND a.pid = {a}.pid AND b.pid != a.pid "
    "AND a.army_value_lost + a.structure_value_lost < b.army_value_lost + b.structure_value_lost)"
)
# name -> (SQL, whether it is a game time)
GAME_VALUES: dict[str, tuple[str, bool]] = {
    "length": ("g.length_seconds", True),
    "fights": ("(SELECT COUNT(*) FROM fights WHERE game_id = g.game_id)", False),
    "first_fight": ("(SELECT MIN(start_seconds) FROM fights WHERE game_id = g.game_id)", True),
}
PLAYER_VALUES: dict[str, tuple[str, bool]] = {
    "mmr": ("{p}.mmr", False),
    "fights_won": (_FIGHTS_AHEAD.replace("{a}", "{p}"), False),
    "fights_lost": (_FIGHTS_AHEAD.replace("{a}", "{other}"), False),
    "fight_value_lost": (
        f"(SELECT COALESCE(SUM({_VALUE_LOST}), 0) FROM fight_sides WHERE game_id = g.game_id AND pid = {{p}}.pid)",
        False,
    ),
    "harassed": ("(SELECT COUNT(*) FROM harassment WHERE game_id = g.game_id AND pid = {p}.pid)", False),
    "harass_workers_lost": (
        "(SELECT COALESCE(SUM(workers_lost), 0) FROM harassment WHERE game_id = g.game_id AND pid = {p}.pid)",
        False,
    ),
    "first_harassed": (
        "(SELECT MIN(start_seconds) FROM harassment WHERE game_id = g.game_id AND pid = {p}.pid)",
        True,
    ),
}
VALUE_FORMS = (
    "'timing:<milestone>' (e.g. 'timing:base_3'), '<stat>@<minute>' (e.g. 'workers@6'; stats: "
    f"{', '.join(STATS)}), 'made:<unit>' or 'made:<unit>@<minute>' (e.g. 'made:Stalker@6'), "
    f"{', '.join(PLAYER_VALUES)}; put 'opponent.' in front for the opponent's. "
    f"For the game as a whole: {', '.join(GAME_VALUES)}"
)


@dataclass(frozen=True)
class Value:
    """One fact to read per game, e.g. 'timing:base_3' or 'opponent.workers@6'."""

    name: str  # as the caller wrote it
    sql: str  # an expression over g (games), me and opp (game_players)
    params: tuple[Any, ...] = ()
    is_time: bool = False  # seconds of game time
    # For a milestone or unit: (its name, SQL listing the names the index has), to catch a misspelling.
    spelled: tuple[str, str] | None = None


def parse_value(name: str) -> Value:
    p, what = ("opp", name.removeprefix(_OPPONENT)) if name.startswith(_OPPONENT) else ("me", name)
    other = "me" if p == "opp" else "opp"
    if what in GAME_VALUES and p == "me":
        sql, is_time = GAME_VALUES[what]
        return Value(name, sql, is_time=is_time)
    if what in PLAYER_VALUES:
        sql, is_time = PLAYER_VALUES[what]
        return Value(name, sql.format(p=p, other=other), is_time=is_time)
    if what.startswith(_TIMING) and len(what) > len(_TIMING):
        milestone = what.removeprefix(_TIMING)
        sql = f"(SELECT seconds FROM timings WHERE game_id = g.game_id AND pid = {p}.pid AND what = ?)"
        return Value(name, sql, (milestone,), is_time=True, spelled=(milestone, "SELECT DISTINCT what FROM timings"))
    subject, at, minute = what.partition("@")
    if at and not (minute.isascii() and minute.isdigit() and int(minute) >= 1):
        subject = ""  # no such value
    if subject.startswith(_MADE) and len(subject) > len(_MADE):
        unit = subject.removeprefix(_MADE)
        made = f"SELECT SUM(count) FROM units_made WHERE game_id = g.game_id AND pid = {p}.pid AND unit = ?"
        spelled = (unit, "SELECT DISTINCT unit FROM units_made")
        if not at:
            return Value(name, f"COALESCE(({made}), 0)", (unit,), spelled=spelled)
        # None for a game that ended before that minute, like the stats.
        sql = f"CASE WHEN g.length_seconds >= ? THEN COALESCE(({made} AND minute <= ?), 0) END"
        return Value(name, sql, (int(minute) * 60, unit, int(minute)), spelled=spelled)
    if subject in STATS and at:
        sql = f"(SELECT {subject} FROM minute_stats WHERE game_id = g.game_id AND pid = {p}.pid AND minute = ?)"
        return Value(name, sql, (int(minute),))
    raise ValueError(f"Unknown value {name!r}. Values are {VALUE_FORMS}.")


@dataclass(frozen=True)
class GameQuery:
    """Which games, and what to read from each. Every filter given must hold."""

    me: str | None = None  # a player's name or handle; None: the user (the index's my_handles)
    # Only the baseline games (see schema), and with no `me` from every player's side: each game twice.
    baseline: bool = False
    matchups: tuple[str, ...] = ()  # e.g. 'PvZ', the player's race first; empty: any
    result: str | None = None  # 'Win' or 'Loss'
    category: str = "ladder"  # 'ladder', 'custom' or 'all'
    patches: tuple[str, ...] = ()  # e.g. '5.0.16'; empty: any
    since: datetime | None = None  # played at or after this (with a time zone)
    until: datetime | None = None  # played before this
    last_games: int | None = None  # only the newest N that match the rest
    map: str | None = None  # the map's name or a part of it
    opponent: str | None = None  # a name or handle
    min_length: float | None = None  # game seconds
    max_length: float | None = None
    values: tuple[Value, ...] = ()


@dataclass(frozen=True)
class Game:
    path: str
    played_at: datetime  # UTC
    map: str
    length_seconds: int
    race: str  # the player's
    result: str  # the player's
    opponent: str  # their name in this game
    opponent_handle: str
    opponent_race: str
    game_version: str = ""  # e.g. '5.0.16.97563'
    values: tuple[float | None, ...] = ()  # in the order of the query's values; None: the game has none

    @property
    def matchup(self) -> str:
        return f"{self.race[:1]}v{self.opponent_race[:1]}"

    @property
    def patch(self) -> str:
        return patch_of(self.game_version)


def find_games(index: ReplayIndex, query: GameQuery) -> list[Game]:
    """The games that match, newest first."""
    _check(query)
    _check_patches(index, query.patches)
    _check_spelling(index, query.values)
    me_params: list[str] = []
    if query.me is not None:
        me_params = _handles(index, query.me)
        is_me = f"me.handle IN ({_marks(me_params)})"
    elif query.baseline:
        is_me = "TRUE"
    elif index.query("SELECT 1 FROM my_handles LIMIT 1"):
        is_me = "me.handle IN (SELECT handle FROM my_handles)"
    else:
        raise ValueError("The user's accounts aren't known, so say whose games to look at with `me`")

    where: list[str] = []
    params: list[Any] = []

    def need(condition: str, *values: Any) -> None:
        where.append(condition)
        params.extend(values)

    if query.baseline:
        need("g.baseline = 1")
    if query.matchups:
        need(f"substr(me.race, 1, 1) || 'v' || substr(opp.race, 1, 1) IN ({_marks(query.matchups)})", *query.matchups)
    if query.result is not None:
        need("me.result = ?", query.result)
    if _CATEGORY_SQL[query.category] is not None:
        need(_CATEGORY_SQL[query.category])
    if query.patches:
        # A version is the patch and a build number: '5.0.16.97563'.
        need(f"({' OR '.join(['g.game_version LIKE ?'] * len(query.patches))})", *(f"{p}.%" for p in query.patches))
    if query.since is not None:
        need("g.played_at >= ?", query.since.astimezone(UTC).strftime(_PLAYED_AT))
    if query.until is not None:
        need("g.played_at < ?", query.until.astimezone(UTC).strftime(_PLAYED_AT))
    if query.map is not None:
        need("instr(lower(g.map), lower(?)) > 0", query.map.strip())
    if query.opponent is not None:
        theirs = _handles(index, query.opponent)
        need(f"opp.handle IN ({_marks(theirs)})", *theirs)
    if query.min_length is not None:
        need("g.length_seconds >= ?", query.min_length)
    if query.max_length is not None:
        need("g.length_seconds <= ?", query.max_length)

    value_columns = "".join(f", {v.sql} AS value_{i}" for i, v in enumerate(query.values))
    sql = (
        "SELECT g.path, g.played_at, g.map, g.length_seconds, g.game_version, me.race, me.result, "
        f"opp.name AS opponent, opp.handle AS opponent_handle, opp.race AS opponent_race{value_columns} "
        "FROM games g "
        f"JOIN game_players me ON me.game_id = g.game_id AND {is_me} "
        "JOIN game_players opp ON opp.game_id = g.game_id AND opp.pid != me.pid "
        f"WHERE {' AND '.join(where) or 'TRUE'} "
        "ORDER BY g.played_at DESC, g.game_id DESC, me.pid"
    )
    limit = []
    if query.last_games is not None:
        sql += " LIMIT ?"
        limit = [query.last_games]
    # In the order the question marks appear in the statement.
    all_params = (*(p for v in query.values for p in v.params), *me_params, *params, *limit)
    return [
        Game(
            path=r["path"],
            played_at=datetime.strptime(r["played_at"], _PLAYED_AT).replace(tzinfo=UTC),
            map=r["map"],
            length_seconds=r["length_seconds"],
            race=r["race"],
            result=r["result"],
            opponent=r["opponent"],
            opponent_handle=r["opponent_handle"],
            opponent_race=r["opponent_race"],
            game_version=r["game_version"],
            values=tuple(r[f"value_{i}"] for i in range(len(query.values))),
        )
        for r in index.query(sql, all_params)
    ]


def _check(query: GameQuery) -> None:
    bad = [m for m in query.matchups if m not in MATCHUPS]
    if bad:
        raise ValueError(f"Unknown matchup {bad[0]!r}; use the player's race first, e.g. 'PvZ' (one of {', '.join(MATCHUPS)})")
    if query.result is not None and query.result not in RESULTS:
        raise ValueError(f"result must be one of {', '.join(RESULTS)}")
    if query.category not in CATEGORIES:
        raise ValueError(f"category must be one of {', '.join(CATEGORIES)}")
    if query.last_games is not None and query.last_games < 1:
        raise ValueError("last_games must be at least 1")
    bad = [p for p in query.patches if not _PATCH.match(p)]
    if bad:
        raise ValueError(f"Unknown patch {bad[0]!r}; a patch is three numbers, e.g. '5.0.16'")
    for when in (query.since, query.until):
        if when is not None and when.tzinfo is None:
            raise ValueError("since and until need a time zone")


def _check_patches(index: ReplayIndex, patches: tuple[str, ...]) -> None:
    """A patch no game was played on would otherwise look like a patch with no matching games."""
    if not patches:
        return
    known = {patch_of(r["game_version"]) for r in index.query("SELECT DISTINCT game_version FROM games")}
    missing = [p for p in patches if p not in known]
    if missing and known:
        newest_first = sorted(known, key=lambda p: [int(n) for n in p.split(".")], reverse=True)
        raise ValueError(f"No indexed game is on patch {missing[0]!r}; the indexed games are on {', '.join(newest_first)}")


def _check_spelling(index: ReplayIndex, values: tuple[Value, ...]) -> None:
    """A misspelled milestone or unit would otherwise look like something that never happened."""
    for value in values:
        if value.spelled is None:
            continue
        name, known_sql = value.spelled
        known = [next(iter(row.values())) for row in index.query(known_sql)]
        if known and name not in known:
            close = difflib.get_close_matches(name, known, n=5, cutoff=0.5)
            hint = f" Did you mean {', '.join(close)}?" if close else ""
            raise ValueError(f"No indexed game has {name!r} (in {value.name!r}).{hint}")


def _handles(index: ReplayIndex, who: str) -> list[str]:
    """The handles of the indexed players that `who` (a name or a handle) refers to."""
    players = index.query("SELECT DISTINCT handle, name, clan FROM game_players")
    found = sorted({p["handle"] for p in players if matches_player(who, p["clan"], p["name"], p["handle"])})
    if not found:
        raise ValueError(f"No player {who!r} in the indexed games")
    return found


def _marks(values: tuple | list) -> str:
    return ", ".join("?" * len(values))
