"""Build or update the replay index (see sc_analyzer.index), showing progress.

Usage:
    uv run python scripts/build_index.py

The MCP server does the same in the background when it starts, so this is only
for watching the first build (a few minutes) or a rebuild after an update.
"""

from __future__ import annotations

import sys
import time

from sc_analyzer.bootstrap import build_indexer
from sc_analyzer.profile import load_profile
from sc_analyzer.replay.library import default_replay_dirs


def main() -> None:
    replay_dirs = default_replay_dirs()
    if not replay_dirs:
        sys.exit("No StarCraft II replay folder found")
    indexer = build_indexer(replay_dirs, load_profile(replay_dirs))
    start = time.monotonic()

    def progress(done: int, total: int) -> None:
        if done % 25 == 0 or done == total:
            print(f"\r{done}/{total} files", end="", file=sys.stderr, flush=True)

    report = indexer.sync(progress)
    if report.busy:
        sys.exit("Another sc_analyzer session is indexing right now; run this again when it's done")
    print(file=sys.stderr)
    status = indexer.status()
    print(
        f"{report.added} games added, {report.skipped} files skipped, {report.removed} removed "
        f"in {time.monotonic() - start:.0f} s"
    )
    print(f"{indexer.index.path}: {status.games} games, {status.skipped} skipped files, {status.pending} pending")
    for row in indexer.index.query(
        "SELECT reason, COUNT(*) AS files FROM skipped_files GROUP BY reason ORDER BY files DESC LIMIT 15"
    ):
        print(f"  skipped {row['files']:>5}: {row['reason']}")


if __name__ == "__main__":
    main()
