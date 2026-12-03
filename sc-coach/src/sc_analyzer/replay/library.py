"""Finding replay files on disk."""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from platformdirs import user_documents_path

from sc_analyzer.profile import DEFAULT_CONFIG_PATH, ReplayConfigError, read_config_section

REPLAY_SUFFIX = ".SC2Replay"


def default_replay_dirs(home: Path | None = None) -> list[Path]:
    """Look for multiplayer replays in StarCraft II's normal account folders."""
    documents = user_documents_path() if home is None and sys.platform == "win32" else None
    home = home or Path.home()
    roots = [
        home / "Library/Application Support/Blizzard/StarCraft II/Accounts",
        (documents or home / "Documents") / "StarCraft II/Accounts",
    ]
    if documents is not None:
        roots.append(home / "Documents/StarCraft II/Accounts")
    if sys.platform.startswith("linux"):
        prefix = Path(os.environ.get("WINEPREFIX") or home / ".wine").expanduser()
        roots.extend(sorted(prefix.glob("drive_c/users/*/Documents/StarCraft II/Accounts")))
    dirs: list[Path] = []
    for root in roots:
        if root.is_dir():
            dirs.extend(sorted(root.glob("*/*/Replays/Multiplayer")))
    return list(dict.fromkeys(d.resolve() for d in dirs))


def baseline_replay_dirs(config_path: Path = DEFAULT_CONFIG_PATH) -> list[Path]:
    """Folders of games to compare the user's with (pro replays they downloaded), from
    the config file:

        [baseline]
        folders = ["~/Documents/SC2 pro replays"]

    Replays in their subfolders count too. Without the setting there are none.
    """
    folders = read_config_section(config_path, "baseline").get("folders", [])
    if not isinstance(folders, list) or not all(isinstance(d, str) and d for d in folders):
        raise ReplayConfigError(f"{config_path}: [baseline] folders must be a list of folder paths, not {folders!r}")
    try:
        return [Path(d).expanduser() for d in folders]
    except RuntimeError as exc:
        raise ReplayConfigError(f"{config_path}: [baseline] {exc}") from exc


@dataclass(frozen=True)
class ReplayFile:
    path: Path
    modified: datetime  # local time; SC2 writes the file when the game ends


def scan_replays(dirs: list[Path], subfolders: bool = False) -> Iterator[os.DirEntry[str]]:
    """Every replay file in `dirs`, and in the folders inside them with `subfolders`.
    Folders that don't exist are passed over."""
    for d in dirs:
        try:
            entries = list(os.scandir(d))
        except FileNotFoundError:
            continue
        for entry in entries:
            if entry.is_file() and entry.name.lower().endswith(REPLAY_SUFFIX.lower()):
                yield entry
            elif subfolders and entry.is_dir(follow_symlinks=False):  # a link could lead back here
                yield from scan_replays([Path(entry.path)], subfolders=True)


def recent_replays(dirs: list[Path], limit: int = 10, offset: int = 0) -> list[ReplayFile]:
    """Replays in `dirs` (not subfolders), newest first."""
    found = [ReplayFile(Path(e.path), datetime.fromtimestamp(e.stat().st_mtime)) for e in scan_replays(dirs)]
    found.sort(key=lambda f: (f.modified, f.path.name), reverse=True)
    return found[offset : offset + limit]
