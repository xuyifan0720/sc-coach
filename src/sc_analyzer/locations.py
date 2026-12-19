"""Shared plugin setup for replay folders and the local StarCraft II installation."""

from __future__ import annotations

import json
import os
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from sc_analyzer.capture.capturer import DEFAULT_SC2_DIR, installed_builds
from sc_analyzer.capture.deps import default_cache_dirs
from sc_analyzer.profile import DEFAULT_CONFIG_PATH, ReplayConfigError, load_profile
from sc_analyzer.replay.library import baseline_replay_dirs, default_replay_dirs
from sc_analyzer.tools.registry import JsonDict, ToolSpec

LOCATIONS_PATH = DEFAULT_CONFIG_PATH.with_name("locations.json")
DEFAULTS_PATH = Path(__file__).with_name("locations.default.json")
MAC_EXECUTABLE = Path("SC2.app/Contents/MacOS/SC2")


@dataclass(frozen=True)
class Locations:
    replay_folders: tuple[Path, ...] = ()
    sc2_install: Path | None = None
    battle_net_cache: Path | None = None

    @classmethod
    def read(cls, path: Path = LOCATIONS_PATH) -> Locations:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            data = json.loads(DEFAULTS_PATH.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeError) as exc:
            raise ValueError(f"Invalid location config at {path}: {exc}") from exc
        if not isinstance(data, dict) or data.keys() - {"replay_folders", "sc2_install", "battle_net_cache"}:
            raise ValueError(f"{path}: expected replay_folders, sc2_install, or battle_net_cache settings")
        folders = data.get("replay_folders", [])
        install = data.get("sc2_install")
        if not isinstance(folders, list):
            raise ValueError(f"{path}: replay_folders must be an array of paths")
        cache_dir = data.get("battle_net_cache")
        return cls(
            tuple(_absolute(folder) for folder in folders),
            None if install is None else _absolute(install),
            None if cache_dir is None else _absolute(cache_dir),
        )

    def replay_dirs(self) -> list[Path]:
        return list(self.replay_folders) if self.replay_folders else default_replay_dirs()

    def game_dir(self) -> Path | None:
        if self.sc2_install is not None:
            install = self.sc2_install
            if sys.platform == "darwin" and install.parent.name == "Versions":
                install = install.parent.parent  # a saved build folder; a patch replaces it
            return install if _has_game(install) else None
        return next(iter(discover_game_dirs()), None)

    def cache_dirs(self) -> tuple[Path, ...]:
        return (self.battle_net_cache,) if self.battle_net_cache is not None else default_cache_dirs()

    def as_dict(self) -> JsonDict:
        return {
            "replay_folders": list(map(str, self.replay_folders)),
            "sc2_install": str(self.sc2_install) if self.sc2_install else None,
            "battle_net_cache": str(self.battle_net_cache) if self.battle_net_cache else None,
        }


def _absolute(value: object) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Expected a non-empty path")
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise ValueError(f"Use an absolute path or a home-relative path starting with ~/: {value}")
    return path.resolve()


def mac_executables(directory: Path) -> list[Path]:
    """SC2 engines in an install root (one per patch in Versions/Base<build>) or in one version folder."""
    if directory.parent.name == "Versions" and directory.name.startswith("Base") and directory.name[4:].isdigit():
        directory = directory.parent.parent  # a running replay can switch to a sibling build
    return [exe for exe in (directory / MAC_EXECUTABLE, *directory.glob(f"Versions/Base*/{MAC_EXECUTABLE}"))
            if exe.is_file()]


def _has_game(directory: Path) -> bool:
    if sys.platform == "darwin":
        return bool(mac_executables(directory))
    if sys.platform == "win32":
        return bool(installed_builds(directory))
    return False


def discover_game_dirs() -> list[Path]:
    roots = []
    if sys.platform in {"darwin", "win32"} and os.environ.get("SC2PATH"):
        roots.append(Path(os.environ["SC2PATH"]).expanduser())
    if sys.platform == "darwin":
        roots.extend([Path("/Applications/StarCraft II"), Path.home() / "Applications/StarCraft II"])
    elif sys.platform == "win32":
        for name in ("ProgramFiles(x86)", "ProgramFiles"):
            if folder := os.environ.get(name):
                roots.append(Path(folder) / "StarCraft II")
        roots.append(DEFAULT_SC2_DIR)
    return list(dict.fromkeys(path.resolve() for path in roots if path.is_absolute() and _has_game(path)))


def _save(path: Path, changes: JsonDict) -> Locations:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Serialize the read-modify-write across Codex and Claude processes. Closing
    # the descriptor releases the lock, including when validation fails.
    with path.with_suffix(".lock").open("a+b") as lock:
        lock.seek(0)
        if sys.platform == "win32":
            import msvcrt

            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(lock, fcntl.LOCK_EX)
        previous = Locations.read(path)
        folders, install = previous.replay_folders, previous.sc2_install
        if "replay_folders" in changes:
            raw_folders = changes["replay_folders"]
            if not isinstance(raw_folders, list):
                raise ValueError("replay_folders must be an array of paths")
            folders = tuple(dict.fromkeys(_absolute(item) for item in raw_folders))
            for folder in folders:
                if not folder.is_dir():
                    raise ValueError(f"Replay folder does not exist: {folder}")
        if "sc2_install" in changes:
            value = changes["sc2_install"]
            install = None if value is None else _absolute(value)
            if install is not None and not _has_game(install):
                raise ValueError(f"No supported StarCraft II installation found in {install}")
        cache_dir = previous.battle_net_cache
        if "battle_net_cache" in changes:
            value = changes["battle_net_cache"]
            cache_dir = None if value is None else _absolute(value)
            if cache_dir is not None and not cache_dir.is_dir():
                raise ValueError(f"Battle.net cache directory does not exist: {cache_dir}")
        settings = Locations(folders, install, cache_dir)
        temp = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=path.parent, prefix=".locations-", delete=False,
            ) as file:
                temp = Path(file.name)
                json.dump(settings.as_dict(), file, ensure_ascii=False, indent=2)
                file.write("\n")
            temp.replace(path)
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
        return settings


def configure_sc2(args: JsonDict) -> JsonDict:
    if args.keys() - {"replay_folders", "sc2_install", "battle_net_cache"}:
        raise ValueError("Use replay_folders, sc2_install, or battle_net_cache to save setup choices")
    config_error = None
    if args:
        settings = _save(LOCATIONS_PATH, args)
    else:
        try:
            settings = Locations.read(LOCATIONS_PATH)
        except ValueError as exc:
            settings = Locations()
            config_error = str(exc)
    from sc_analyzer.analysis.build_parser import same_patches

    analysis_config_error = None
    try:
        load_profile([])
        baseline_replay_dirs()
        same_patches()
    except ReplayConfigError as exc:
        analysis_config_error = str(exc)
    game = settings.game_dir()
    return {
        "config_path": str(LOCATIONS_PATH),
        "saved": bool(args),
        "configured": settings.as_dict(),
        "detected": {
            "replay_folders": list(map(str, default_replay_dirs())),
            "sc2_installs": list(map(str, discover_game_dirs())),
            "battle_net_caches": [str(path) for path in default_cache_dirs() if path.is_dir()],
        },
        "effective": {
            "replay_folders": list(map(str, settings.replay_dirs())),
            "sc2_install": str(game) if game else None,
            "battle_net_caches": list(map(str, settings.cache_dirs())),
        },
        "missing_replay_folders": [str(path) for path in settings.replay_folders if not path.is_dir()],
        "platform": sys.platform,
        "config_error": config_error,
        "analysis_config_error": analysis_config_error,
    }


SETUP_TOOL = ToolSpec(
    "configure_sc2",
    "Inspect SC2 setup and discover replay folders and game installations in standard locations. "
    "Call with no arguments to inspect without saving. Save confirmed locations by passing the "
    "complete list of personal replay folders, the SC2 installation, or the Battle.net cache. "
    "Omitted settings stay as they are. An empty replay list or a null path restores discovery.",
    {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "replay_folders": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Folders that directly contain your .SC2Replay files. An empty array restores discovery.",
            },
            "sc2_install": {
                "type": ["string", "null"],
                "description": "StarCraft II installation folder on this host, or null to restore discovery.",
            },
            "battle_net_cache": {
                "type": ["string", "null"],
                "description": "Cache directory already used by Battle.net, or null to use the default.",
            },
        },
    },
    configure_sc2,
)
