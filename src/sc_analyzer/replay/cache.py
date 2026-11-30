"""In-memory cache of parsed replays, shared by all tools in a process.

Keyed by file path plus its modified time and size: a repeat call is a stat
call (microseconds) and never reads the file; if the file changes, it's parsed
again. Keeps the most recently used `max_entries` parsed replays.
"""

from __future__ import annotations

import hashlib
import threading
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path

from sc_analyzer.replay.model import ParsedReplay
from sc_analyzer.replay.sc2reader_loader import load_parsed_replay

# (file contents, replay id, name for error messages) -> ParsedReplay
Loader = Callable[[bytes, str, str], ParsedReplay]

# (resolved path, modified time in ns, size)
_Key = tuple[Path, int, int]


class ReplayCache:
    def __init__(self, max_entries: int = 8, loader: Loader = load_parsed_replay) -> None:
        if max_entries < 1:
            raise ValueError("max_entries must be at least 1")
        self._max_entries = max_entries
        self._loader = loader
        self._entries: OrderedDict[_Key, ParsedReplay] = OrderedDict()
        # Tools run in worker threads; parse one replay at a time so concurrent
        # calls for the same file don't both parse it.
        self._lock = threading.Lock()

    def get(self, path: str | Path) -> ParsedReplay:
        path = Path(path).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(f"Replay file not found: {path}")
        stat = path.stat()
        key = (path, stat.st_mtime_ns, stat.st_size)

        with self._lock:
            replay = self._entries.get(key)
            if replay is not None:
                self._entries.move_to_end(key)
                return replay

            data = path.read_bytes()
            # The replay id identifies the game's contents, for storing results
            # later (the same game is never counted twice). Not used for caching.
            replay_id = hashlib.sha256(data).hexdigest()
            replay = self._loader(data, replay_id, path.name)
            for old in [k for k in self._entries if k[0] == path]:  # file changed
                del self._entries[old]
            self._entries[key] = replay
            if len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)  # least recently used
            return replay

    def __len__(self) -> int:
        return len(self._entries)
