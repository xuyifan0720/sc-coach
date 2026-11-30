"""Who the user is in their replays.

Identified by Battle.net handles (e.g. "1-S2-1-1111111"), not names: names and
clan tags change, differ per region, and aren't unique.

Read from ~/.config/sc_analyzer/config.toml:

    [player]
    handles = ["1-S2-1-1111111", "2-S2-1-4444444"]

If there's no config yet, the handles are taken from SC2's replay folders (each
account's folder is named after its handle) and written to the config so the
user can check them; on a shared computer other people's accounts show up too.

The same file can name folders of baseline replays (see
sc_analyzer.replay.library.baseline_replay_dirs) and the patches that play the
same (see sc_analyzer.analysis.build_parser.same_patches).
"""

from __future__ import annotations

import logging
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

DEFAULT_CONFIG_PATH = Path.home() / ".config" / "sc_analyzer" / "config.toml"

_HANDLE = re.compile(r"^\d+-S2-\d+-\d+$")


class ReplayConfigError(ValueError):
    """The optional player and analysis config cannot be used."""


def read_config_section(path: Path, section: str) -> dict:
    try:
        with path.open("rb") as file:
            config = tomllib.load(file)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise ReplayConfigError(f"{path}: {exc}") from exc
    values = config.get(section, {})
    if not isinstance(values, dict):
        raise ReplayConfigError(f"{path}: [{section}] must be a table")
    return values


@dataclass(frozen=True)
class PlayerProfile:
    handles: frozenset[str] = frozenset()

    def is_me(self, handle: str) -> bool:
        return handle in self.handles


def matches_player(query: str, clan: str, name: str, handle: str) -> bool:
    """A player given as a handle, a name, or '<clan> name' (case-insensitive)."""
    q = query.strip().lower()
    return q in (handle.lower(), name.lower()) or bool(clan) and q == f"<{clan}> {name}".lower()


def split_clan(full_name: str) -> tuple[str, str]:
    """Split '<TAG> JoueurÉlan' into the clan tag and player name."""
    if full_name.startswith("<") and "> " in full_name:
        clan, name = full_name[1:].split("> ", 1)
        return clan, name
    return "", full_name


def handles_from_replay_dirs(replay_dirs: list[Path]) -> list[str]:
    """Handles from SC2's folder layout: Accounts/<id>/<handle>/Replays/Multiplayer."""
    handles = {d.parent.parent.name for d in replay_dirs}
    return sorted(h for h in handles if _HANDLE.match(h))


def load_profile(replay_dirs: list[Path], config_path: Path = DEFAULT_CONFIG_PATH) -> PlayerProfile:
    if config_path.is_file():
        handles = read_config_section(config_path, "player").get("handles", [])
        if not isinstance(handles, list) or any(not isinstance(h, str) or not _HANDLE.match(h) for h in handles):
            raise ReplayConfigError(f"{config_path}: not Battle.net handles like '1-S2-1-1111111': {handles!r}")
        return PlayerProfile(frozenset(handles))

    handles = handles_from_replay_dirs(replay_dirs)
    if handles:
        _write_config(config_path, handles)
        logger.warning("Saved your Battle.net handles %s to %s; edit it if any aren't yours", handles, config_path)
    return PlayerProfile(frozenset(handles))


def _write_config(path: Path, handles: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    listed = ", ".join(f'"{h}"' for h in handles)
    path.write_text(
        "# Battle.net handles of your accounts: tools mark these players as you.\n"
        "# Found from your StarCraft II replay folders; remove any that aren't yours.\n"
        "[player]\n"
        f"handles = [{listed}]\n"
        "\n"
        "# Folders of replays to compare your games with, such as pro games you downloaded.\n"
        "# Replays in their subfolders count too.\n"
        "# [baseline]\n"
        '# folders = ["~/Documents/SC2 pro replays"]\n'
        "\n"
        "# Patches that play the same. Builds are compared within one patch; the patches\n"
        "# in one list count as one. A patch listed twice counts where it is listed first.\n"
        "# [patches]\n"
        '# same = [["5.0.15", "5.0.17"]]\n',
        encoding="utf-8",
    )
