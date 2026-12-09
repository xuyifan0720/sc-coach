"""Composition root: the one place that wires runtime, tools and prompts together."""

from __future__ import annotations

import logging
import sys
import threading
from functools import partial
from pathlib import Path
from typing import Any

from mcp.server.lowlevel import Server

from sc_analyzer.analysis.build_parser import same_patches
from sc_analyzer.capture import EngineJobs, EngineReplayViewer, ReplayCapturer, find_uv
from sc_analyzer.index import INDEX_DB, Indexer, ReplayIndex
from sc_analyzer.locations import Locations, SETUP_TOOL
from sc_analyzer.mcp_server import MCP_INSTRUCTIONS, create_server
from sc_analyzer.paths import RECORDINGS_DIR, SHOTS_DIR
from sc_analyzer.profile import DEFAULT_CONFIG_PATH, PlayerProfile, ReplayConfigError, load_profile
from sc_analyzer.recording import RecordingStore
from sc_analyzer.replay import ReplayCache
from sc_analyzer.replay.library import baseline_replay_dirs
from sc_analyzer.tools import ReplayTools
from sc_analyzer.viewer import ReplayViewer
from sc_analyzer.viewer.maps import map_bounds

logger = logging.getLogger(__name__)


def build_replay_viewer(
    capturer: ReplayCapturer | None, sc2_dir: Path | None, cache_dirs: tuple[Path, ...],
    jobs: EngineJobs | None = None,
) -> ReplayViewer | EngineReplayViewer | None:
    """Screenshots of moments: by driving StarCraft II on a Mac, or recorded and rendered through
    the SC2 API where the capturer runs it (Windows). None where neither is possible."""
    if capturer is not None:
        return EngineReplayViewer(capturer, SHOTS_DIR, RecordingStore(RECORDINGS_DIR), jobs)
    if sys.platform != "darwin" or sc2_dir is None:
        return None
    from sc_analyzer.viewer.macos import MacSc2Screen

    return ReplayViewer(MacSc2Screen(sc2_dir), SHOTS_DIR, bounds_for=partial(map_bounds, cache_dirs=cache_dirs))


def build_replay_capturer(sc2_dir: Path | None, cache_dir: Path | None) -> ReplayCapturer | None:
    """Re-simulates replays through the SC2 API on Windows; None where that isn't possible."""
    if sys.platform != "win32":
        return None
    uv = find_uv()
    if sc2_dir is None or uv is None:
        return None
    return ReplayCapturer(sc2_dir, uv, cache_dir=cache_dir)


def build_indexer(replay_dirs: list[Path], profile: PlayerProfile) -> Indexer:
    """Keeps the replay index (see sc_analyzer.index) in step with the replay folders."""
    baseline = baseline_replay_dirs()
    index = ReplayIndex(INDEX_DB)
    index.set_my_handles(profile.handles)
    return Indexer(index, replay_dirs, baseline_dirs=baseline)


def build_replay_tools(
    cache: ReplayCache | None = None,
    profile: PlayerProfile | None = None,
    indexer: Indexer | None = None,
    locations: Locations | None = None,
    *,
    refresh_index: bool = False,
    jobs: EngineJobs | None = None,  # the server's: engine runs outlive rebuilt tools
) -> ReplayTools:
    locations = locations if locations is not None else Locations.read()
    replay_dirs = locations.replay_dirs()
    sc2_dir = locations.game_dir()
    patches = []
    try:
        if profile is None:
            profile = load_profile(replay_dirs)
        patches = same_patches()
        if indexer is None:
            indexer = build_indexer(replay_dirs, profile)
    except ReplayConfigError as exc:
        # A missing baseline list must not delete existing entries from the shared index.
        logger.warning("Replay indexing is unavailable until the analysis config is fixed. %s", exc)
        indexer = None
    if refresh_index and indexer is not None:
        indexer.refresh()
    cache_dirs = locations.cache_dirs()
    capturer = build_replay_capturer(sc2_dir, next(iter(cache_dirs), None))
    return ReplayTools(
        cache if cache is not None else ReplayCache(),
        replay_dirs=replay_dirs,
        profile=profile,
        viewer=build_replay_viewer(capturer, sc2_dir, cache_dirs, jobs),
        indexer=indexer,
        same_patches=patches,
    )


def build_mcp_server() -> Server[Any]:
    """Build the shared server for desktop MCP clients."""
    cache = ReplayCache()
    jobs = EngineJobs()
    lock = threading.Lock()
    active_locations = None
    active_config_mtime = None
    active_specs = ()

    def config_mtime() -> int | None:
        try:
            return DEFAULT_CONFIG_PATH.stat().st_mtime_ns
        except OSError:
            return None

    def specs():
        nonlocal active_locations, active_config_mtime, active_specs
        with lock:
            try:
                locations = Locations.read()
            except ValueError as exc:
                if not active_specs:
                    logger.warning("%s", exc)
                locations = active_locations or Locations()
            if locations != active_locations or config_mtime() != active_config_mtime:
                tools = build_replay_tools(cache, locations=locations, refresh_index=True, jobs=jobs)
                active_specs = (SETUP_TOOL, *tools.specs())
                active_locations = locations
                active_config_mtime = config_mtime()
            return active_specs

    specs()  # Index any discovered or configured replays before the first question.
    return create_server(specs, instructions=MCP_INSTRUCTIONS)
