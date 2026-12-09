"""Map and mod files a replay needs, fetched into the Battle.net cache.

The SC2 API runs offline, so every depot file the replay names must be cached before it starts.
"""

import hashlib
import os
import secrets
from pathlib import Path
import sys
import urllib.request


def default_cache_dirs() -> tuple[Path, ...]:
    """Battle.net cache locations on the game host, with an optional override."""
    if folder := os.environ.get("SC2_BATTLENET_CACHE"):
        return (Path(folder).expanduser(),)
    if sys.platform == "win32":
        data = Path(os.environ.get("ProgramData", r"C:\ProgramData"))
        return (data / "Blizzard Entertainment/Battle.net/Cache",)
    if sys.platform == "darwin":
        return (Path("/Users/Shared/Blizzard/Battle.net/Cache"),)
    return ()


def cache_handles(replay_path):
    """The depot files (map and mods) the replay names, as sc2reader DepotFiles."""
    import sc2reader

    replay = sc2reader.load_replay(str(replay_path), load_level=1)
    return replay.raw_data["replay.initData"]["game_description"]["cache_handles"]


def download(url):
    with urllib.request.urlopen(url, timeout=120) as response:
        return response.read()


def fetch_dependencies(handles, cache=None, download=download):
    """Cache each handle's file, checked against its hash. Returns a line per handle."""
    if cache is None:
        cache = next(iter(default_cache_dirs()), None)
        if cache is None:
            raise ValueError("Set SC2_BATTLENET_CACHE to the cache directory used by StarCraft II")
    lines = []
    for handle in handles:
        path = cache / handle.hash[:2] / handle.hash[2:4] / f"{handle.hash}.{handle.type}"
        if path.exists():
            lines.append(f"cached {handle.type} {handle.hash}")
            continue
        data = download(handle.url)
        if hashlib.sha256(data).hexdigest() != handle.hash:
            raise ValueError(f"{handle.url} doesn't match its hash")
        path.parent.mkdir(parents=True, exist_ok=True)
        # A temp file of its own: two servers fetching the same file don't write into one.
        temp = path.with_name(f"{path.name}.{secrets.token_hex(4)}.tmp")
        temp.write_bytes(data)
        try:
            temp.replace(path)
        except PermissionError:  # Windows: another process has the file open, having just cached it
            temp.unlink(missing_ok=True)
            if not (path.exists() and hashlib.sha256(path.read_bytes()).hexdigest() == handle.hash):
                raise
        lines.append(f"downloaded {handle.type} {handle.hash} ({len(data)} bytes) from {handle.url}")
    return lines
