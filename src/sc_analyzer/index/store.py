"""The replay index file: a SQLite database of facts about the user's games.

A cache: everything in it comes from the replay files. Each schema version has
its own default file so multiple installs can share it when compatible.

Every call opens its own connection, so tools in worker threads, the indexer and
other sc_analyzer processes can share the file.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import astuple
from datetime import UTC
from pathlib import Path
from typing import Any

from sc_analyzer.index.rows import FileStamp, IndexedGame
from sc_analyzer.index.schema import INDEX_VERSION, SCHEMA

BUSY_TIMEOUT_S = 30  # how long to wait for another process that is writing
COPY_OF = "copy of "


class IndexVersionError(RuntimeError):
    """The database at the requested path uses a different schema."""


class ReplayIndex:
    def __init__(self, path: str | Path) -> None:
        self._path = Path(path).expanduser().resolve()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._create_tables()

    @property
    def path(self) -> Path:
        return self._path

    # --- reading -------------------------------------------------------------------

    def query(self, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
        """Run a SELECT. The connection is read-only: anything else is an error."""
        con = sqlite3.connect(f"{self._path.as_uri()}?mode=ro", uri=True, timeout=BUSY_TIMEOUT_S)
        try:
            con.row_factory = sqlite3.Row
            return [dict(row) for row in con.execute(sql, params)]
        finally:
            con.close()

    def game_count(self) -> int:
        return self.query("SELECT COUNT(*) AS n FROM games")[0]["n"]

    def known_files(self) -> dict[str, FileStamp]:
        """Every file the indexer has dealt with, indexed or skipped, by path."""
        rows = self.query(
            "SELECT path, file_size, file_mtime_ns FROM games "
            "UNION ALL SELECT path, file_size, file_mtime_ns FROM skipped_files"
        )
        return {r["path"]: FileStamp(r["path"], r["file_size"], r["file_mtime_ns"]) for r in rows}

    # --- writing -------------------------------------------------------------------

    def set_my_handles(self, handles: Iterable[str]) -> None:
        """Whose games `my_games` shows."""
        with self._write() as con:
            con.execute("DELETE FROM my_handles")
            con.executemany("INSERT INTO my_handles (handle) VALUES (?)", [(h,) for h in set(handles)])

    def add_game(self, file: FileStamp, game: IndexedGame, baseline: bool = False) -> bool:
        """Index the game in `file`, replacing what was known about that file. `baseline`:
        the file is in a baseline folder.

        False when the same game is already indexed from another file (a copy of the
        replay): the file is then recorded as skipped, so the game isn't counted twice.
        """
        with self._write() as con:
            _forget(con, file.path)
            other = con.execute("SELECT path FROM games WHERE replay_id = ?", (game.replay_id,)).fetchone()
            if other is not None:
                _skip(con, file, COPY_OF + other[0])
                return False
            game_id = con.execute(
                "INSERT INTO games (replay_id, path, file_size, file_mtime_ns, played_at, map, "
                "length_seconds, game_version, category, baseline) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    game.replay_id, file.path, file.size, file.mtime_ns,
                    game.played_at.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S"),
                    game.map, game.length_seconds, game.game_version, game.category, int(baseline),
                ),
            ).lastrowid
            tables = (  # fights before fight_sides, which refer to them
                ("game_players", game.players), ("timings", game.timings), ("minute_stats", game.minutes),
                ("units_made", game.units_made), ("fights", game.fights), ("fight_sides", game.fight_sides),
                ("harassment", game.harassment), ("builds", game.builds),
            )
            for table, rows in tables:
                if rows:
                    marks = ", ".join("?" * (len(astuple(rows[0])) + 1))
                    con.executemany(f"INSERT INTO {table} VALUES ({marks})", [(game_id, *astuple(r)) for r in rows])
            return True

    def skip_file(self, file: FileStamp, reason: str) -> None:
        """Remember that `file` holds nothing to index (not a 1v1 game, unreadable, ...)."""
        with self._write() as con:
            _forget(con, file.path)
            _skip(con, file, reason)

    def remove_file(self, path: str) -> None:
        """Forget a file that's gone, with its game."""
        with self._write() as con:
            _forget(con, path)

    # --- the file ------------------------------------------------------------------

    @contextmanager
    def _write(self, setup: bool = False) -> Iterator[sqlite3.Connection]:
        """One transaction, holding the write lock from the start. (One that reads first
        and takes the lock later fails if another process wrote in between.)

        Setup checks the version itself since an empty database has no version yet.
        """
        con = sqlite3.connect(self._path, timeout=BUSY_TIMEOUT_S, isolation_level=None)
        try:
            con.execute("PRAGMA foreign_keys = ON")
            con.execute("BEGIN IMMEDIATE")
            try:
                if not setup:
                    version = con.execute("PRAGMA user_version").fetchone()[0]
                    if version != INDEX_VERSION:
                        raise self._version_error(version)
                yield con
            except BaseException:
                con.execute("ROLLBACK")
                raise
            con.execute("COMMIT")
        finally:
            con.close()

    def _create_tables(self) -> None:
        with self._write(setup=True) as con:
            version = con.execute("PRAGMA user_version").fetchone()[0]
            if version != INDEX_VERSION:
                if version != 0 or con.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone():
                    raise self._version_error(version)
                for statement in SCHEMA:
                    con.execute(statement)
                con.execute(f"PRAGMA user_version = {INDEX_VERSION}")
        con = sqlite3.connect(self._path, timeout=BUSY_TIMEOUT_S)
        try:
            con.execute("PRAGMA journal_mode = WAL")  # readers don't wait for the indexer
        finally:
            con.close()

    def _version_error(self, version: int) -> IndexVersionError:
        return IndexVersionError(
            f"Replay index {self._path} has schema version {version}, expected {INDEX_VERSION}. "
            "Use a separate cache file for this version of sc_analyzer."
        )


def _skip(con: sqlite3.Connection, file: FileStamp, reason: str) -> None:
    con.execute("INSERT INTO skipped_files VALUES (?, ?, ?, ?)", (file.path, file.size, file.mtime_ns, reason))


def _forget(con: sqlite3.Connection, path: str) -> None:
    con.execute("DELETE FROM games WHERE path = ?", (path,))  # its other rows go with it
    # Copies of this file were skipped because of it; they get read again.
    con.execute("DELETE FROM skipped_files WHERE path = ? OR reason = ?", (path, COPY_OF + path))
