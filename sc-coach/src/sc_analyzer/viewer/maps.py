"""The map's playable area, read from the map file SC2 keeps in its cache."""

from __future__ import annotations

from functools import cache
from pathlib import Path

from sc_analyzer.capture.deps import default_cache_dirs
from sc_analyzer.viewer.layout import MapBounds

# Battle.net keeps maps at <ab>/<cd>/<abcd...>.s2ma by their hash.
DEFAULT_CACHE_DIRS = default_cache_dirs()


def map_file(map_hash: str, cache_dirs: tuple[Path, ...] = DEFAULT_CACHE_DIRS) -> Path | None:
    for root in cache_dirs:
        path = root / map_hash[:2] / map_hash[2:4] / f"{map_hash}.s2ma"
        if path.is_file():
            return path
    return None


@cache
def map_bounds(map_hash: str, cache_dirs: tuple[Path, ...] = DEFAULT_CACHE_DIRS) -> MapBounds | None:
    """Camera bounds of the map, or None if the map isn't in SC2's cache."""
    path = map_file(map_hash, cache_dirs)
    if path is None:
        return None
    from sc2reader.resources import Map  # only here: reading map files is rare

    with path.open("rb") as f:
        info = Map(f, filename=str(path)).map_info
    return MapBounds(info.camera_left, info.camera_bottom, info.camera_right, info.camera_top)
