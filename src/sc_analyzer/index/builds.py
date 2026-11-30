"""Each player's build in the replay index, so builds can be compared
(`sc_analyzer.builds`) without reading the replay files again.

`builds.steps` is a JSON list of [item, kind, cost, loop, count] in game order: the
whole game, workers included, as `analysis.build_parser.build_steps` gives it.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from sc_analyzer.analysis.build_order import BuildOrder
from sc_analyzer.analysis.build_parser import GameBuilds, build_steps, game_builds
from sc_analyzer.builds import Step
from sc_analyzer.index.rows import BuildRow
from sc_analyzer.index.store import COPY_OF, ReplayIndex
from sc_analyzer.replay.gametime import loop_to_seconds, seconds_to_loop
from sc_analyzer.replay.model import ParsedReplay, patch_of
from sc_analyzer.replay.parser import PlayerInfo

_CHUNK = 500  # paths in one query


@dataclass(frozen=True)
class StoredBuilds:
    games: dict[str, GameBuilds]  # by replay file path
    skipped: dict[str, str]  # path -> why the index holds no game for that file


def build_rows(replay: ParsedReplay, orders: Iterable[BuildOrder]) -> tuple[BuildRow, ...]:
    """`orders`: each player's build order, made with `include_workers`."""
    return tuple(BuildRow(order.player.pid, encode_steps(build_steps(replay, order))) for order in orders)


def encode_steps(steps: Iterable[Step]) -> str:
    return json.dumps(
        [[s.item, s.kind, s.cost, seconds_to_loop(s.seconds), s.count] for s in steps], separators=(",", ":")
    )


def decode_steps(text: str) -> tuple[Step, ...]:
    return tuple(Step(item, kind, cost, loop_to_seconds(loop), count) for item, kind, cost, loop, count in json.loads(text))


def stored_players(index: ReplayIndex, paths: Sequence[str]) -> dict[str, list[PlayerInfo]]:
    """Read player metadata without touching build steps. An empty roster marks a skipped file."""
    players: dict[str, list[PlayerInfo]] = {}
    for chunk in _chunks(paths):
        placeholders = ", ".join("(?)" for _ in chunk)
        rows = index.query(
            f"WITH requested(path) AS (VALUES {placeholders}) "
            "SELECT r.path, p.name, p.clan, p.race, p.result, p.handle "
            "FROM requested r LEFT JOIN skipped_files s ON s.path = r.path "
            "LEFT JOIN games g ON g.path = CASE WHEN substr(s.reason, 1, ?) = ? "
            "THEN substr(s.reason, ?) ELSE r.path END "
            "LEFT JOIN game_players p USING (game_id) WHERE g.path IS NOT NULL OR s.path IS NOT NULL",
            (*chunk, len(COPY_OF), COPY_OF, len(COPY_OF) + 1),
        )
        for row in rows:
            roster = players.setdefault(row["path"], [])
            if row["race"] is not None:
                name = f"<{row['clan']}> {row['name']}" if row["clan"] else row["name"]
                roster.append(PlayerInfo(name, row["race"], row["result"], row["handle"]))
    return players


def stored_builds(index: ReplayIndex, paths: Iterable[str]) -> StoredBuilds:
    """The games the index has for these replay files, with every player's build.

    A file that was skipped as a copy of an indexed replay gets that replay's game.
    A path that is in neither `games` nor `skipped` is a file the index hasn't seen.
    """
    paths = list(dict.fromkeys(paths))
    games = _games(index, paths)
    skipped: dict[str, str] = {}
    for chunk in _chunks([p for p in paths if p not in games]):
        marks = ", ".join("?" * len(chunk))
        rows = index.query(f"SELECT path, reason FROM skipped_files WHERE path IN ({marks})", tuple(chunk))
        skipped.update((r["path"], r["reason"]) for r in rows)
    copies = {path: reason.removeprefix(COPY_OF) for path, reason in skipped.items() if reason.startswith(COPY_OF)}
    originals = _games(index, [p for p in dict.fromkeys(copies.values()) if p not in games])
    for path, original in copies.items():
        game = games.get(original) or originals.get(original)
        if game is not None:
            games[path] = game
            del skipped[path]
    return StoredBuilds(games, skipped)


def _games(index: ReplayIndex, paths: Sequence[str]) -> dict[str, GameBuilds]:
    by_path: dict[str, list[dict]] = {}
    for chunk in _chunks(paths):
        marks = ", ".join("?" * len(chunk))
        rows = index.query(
            "SELECT g.path, g.replay_id, g.map, g.length_seconds, g.played_at, g.game_version, "
            "p.name, p.clan, p.handle, p.race, p.result, b.steps "
            "FROM games g JOIN game_players p USING (game_id) JOIN builds b USING (game_id, pid) "
            f"WHERE g.path IN ({marks}) ORDER BY g.game_id, p.pid",
            tuple(chunk),
        )
        for row in rows:
            by_path.setdefault(row["path"], []).append(row)
    return {
        path: game_builds(
            rows[0]["replay_id"],
            rows[0]["map"],
            rows[0]["length_seconds"],
            datetime.strptime(rows[0]["played_at"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC),
            patch_of(rows[0]["game_version"]),
            path,
            [(r["name"], r["clan"], r["handle"], r["race"], r["result"], decode_steps(r["steps"])) for r in rows],
        )
        for path, rows in by_path.items()
    }


def _chunks(items: Sequence[str]) -> Iterable[Sequence[str]]:
    return (items[i : i + _CHUNK] for i in range(0, len(items), _CHUNK))
