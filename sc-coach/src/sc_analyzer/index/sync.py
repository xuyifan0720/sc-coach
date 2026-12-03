"""Keep the replay index in step with the replay folders.

A pass lists the folders and compares every file's size and modified time with what
the index knows. New and changed files are parsed, newest first; games whose file
is gone are removed; everything else is left alone. The first pass parses every
replay (minutes); later ones only the games played since.

Baseline folders hold games to compare the user's with (pro replays they
downloaded). They are searched with their subfolders, and their games are marked.

One pass runs at a time: a lock file next to the index keeps other sc_analyzer
processes (one per Claude session) from parsing the same files.
"""

from __future__ import annotations

import hashlib
import logging
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import chain
from pathlib import Path

from sc_analyzer.index.extract import index_rows, skip_reason
from sc_analyzer.index.rows import FileStamp
from sc_analyzer.index.store import ReplayIndex
from sc_analyzer.replay.library import scan_replays
from sc_analyzer.replay.model import ParsedReplay
from sc_analyzer.replay.parser import InvalidReplayError
from sc_analyzer.replay.sc2reader_loader import load_parsed_replay

logger = logging.getLogger(__name__)

# (file contents, replay id, name for error messages) -> ParsedReplay
Loader = Callable[[bytes, str, str], ParsedReplay]
Progress = Callable[[int, int], None]  # (files done, files to do)


@dataclass(frozen=True)
class SyncReport:
    """What one pass did."""

    added: int = 0  # games indexed
    skipped: int = 0  # files recorded as holding nothing to index
    removed: int = 0  # files that were gone
    busy: bool = False  # another session was indexing, so this pass did nothing


@dataclass(frozen=True)
class IndexStatus:
    games: int  # indexed
    skipped: int  # files with nothing to index
    pending: int  # replay files the index doesn't have yet
    indexing: bool  # they are being worked on, here or in another session
    error: str | None = None  # why the last background pass failed


class Indexer:
    def __init__(
        self,
        index: ReplayIndex,
        replay_dirs: list[Path],
        loader: Loader = load_parsed_replay,
        baseline_dirs: list[Path] | None = None,
    ) -> None:
        self.index = index
        self._dirs = replay_dirs
        self._baseline_dirs = list(baseline_dirs or [])
        self._loader = loader
        self._lock_path = index.path.with_name(index.path.name + ".lock")
        self._pass_lock = threading.Lock()  # one pass at a time in this process
        self._thread_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._busy_elsewhere = False
        self._error: str | None = None

    def sync(self, on_progress: Progress | None = None) -> SyncReport:
        """One pass, start to end."""
        with self._pass_lock, _file_lock(self._lock_path) as held:
            if not held:
                return SyncReport(busy=True)
            on_disk = self._stamps()
            known = self.index.known_files()
            gone = known.keys() - on_disk.keys()
            for path in gone:
                self.index.remove_file(path)
            todo = sorted(
                (f for f in on_disk.values() if known.get(f.path) != f), key=lambda f: f.mtime_ns, reverse=True
            )
            added = skipped = 0
            for done, file in enumerate(todo, start=1):
                outcome = self._index_file(file)
                added += outcome is True
                skipped += outcome is False
                if on_progress is not None:
                    on_progress(done, len(todo))
            return SyncReport(added, skipped, len(gone))

    def refresh(self, wait_s: float = 0) -> IndexStatus:
        """Start a pass in the background unless one is running, give it `wait_s` to
        finish, and report where the index stands.

        A few new games are done within the wait. The first build isn't: the caller
        gets what is indexed so far, with `pending` saying how much is missing.
        """
        with self._thread_lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, name="replay-index", daemon=True)
                self._thread.start()
            thread = self._thread
        thread.join(wait_s)
        return self.status()

    def status(self) -> IndexStatus:
        known = self.index.known_files()
        games = self.index.game_count()
        pending = sum(known.get(f.path) != f for f in self._stamps().values())
        running = self._thread is not None and self._thread.is_alive()
        return IndexStatus(
            games=games,
            skipped=len(known) - games,
            pending=pending,
            indexing=pending > 0 and (running or self._busy_elsewhere),
            error=self._error,
        )

    def _run(self) -> None:
        try:
            report = self.sync()
        except Exception as e:  # reported through status(); the tools keep working
            logger.exception("Indexing replays failed")
            self._error = f"{type(e).__name__}: {e}"
        else:
            self._busy_elsewhere, self._error = report.busy, None

    def _index_file(self, file: FileStamp) -> bool | None:
        """True: its game was indexed. False: recorded as skipped. None: left for the next pass."""
        path = Path(file.path)
        try:
            data = path.read_bytes()
        except OSError:  # e.g. deleted since the folder was listed
            return None
        game = None
        try:
            replay = self._loader(data, hashlib.sha256(data).hexdigest(), path.name)
            reason = skip_reason(replay)
            if reason is None:
                game = index_rows(replay)
        except InvalidReplayError:
            reason = "not a readable replay"
        except Exception as e:  # one odd file mustn't stop the rest
            logger.warning("Couldn't index %s", path, exc_info=True)
            reason = f"couldn't be indexed ({type(e).__name__}: {e})"
        if game is not None:
            baseline = any(path.is_relative_to(d) for d in self._baseline_dirs)
            return self.index.add_game(file, game, baseline)  # False for a copy: the store records it
        self.index.skip_file(file, reason)
        return False

    def _stamps(self) -> dict[str, FileStamp]:
        """Every replay file in the folders, by path."""
        stamps = {}
        for entry in chain(scan_replays(self._dirs), scan_replays(self._baseline_dirs, subfolders=True)):
            stat = entry.stat()
            stamps[entry.path] = FileStamp(entry.path, stat.st_size, stat.st_mtime_ns)
        return stamps


@contextmanager
def _file_lock(path: Path) -> Iterator[bool]:
    """Hold `path` as a lock between processes. Gives False when another one holds it.

    The lock goes away with the process, so a crash can't leave it behind.
    """
    try:
        import fcntl
    except ImportError:  # Windows: no lock. Two sessions may parse the same files; the store copes.
        yield True
        return
    with open(path, "w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            held = True
        except BlockingIOError:
            held = False
        yield held  # closing the file releases it
