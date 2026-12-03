"""Load s2protocol decoder modules without going through `s2protocol.versions`.

`s2protocol.versions/__init__.py` imports the `imp` module, which was removed in
Python 3.12, so importing anything under `s2protocol.versions` crashes. The
per-build protocol files themselves (`versions/protocol<build>.py`) work fine,
so we load them straight from disk with importlib.

This is the only module that knows about s2protocol's file layout.
"""

from __future__ import annotations

import importlib.util
import logging
import re
from functools import cache
from pathlib import Path
from typing import Any, Iterator, Protocol, cast

import s2protocol

logger = logging.getLogger(__name__)

# Locating the folder doesn't import s2protocol.versions, so its __init__.py never runs.
VERSIONS_DIR = Path(s2protocol.__path__[0]) / "versions"
_PROTOCOL_FILE = re.compile(r"^protocol(\d+)\.py$")


class ReplayDecoder(Protocol):
    """The functions we use from an s2protocol protocol module."""

    def decode_replay_header(self, contents: bytes) -> dict[str, Any]: ...
    def decode_replay_details(self, contents: bytes) -> dict[str, Any]: ...
    def decode_replay_initdata(self, contents: bytes) -> dict[str, Any]: ...
    def decode_replay_tracker_events(self, contents: bytes) -> Iterator[dict[str, Any]]: ...
    def decode_replay_game_events(self, contents: bytes) -> Iterator[dict[str, Any]]: ...
    def decode_replay_message_events(self, contents: bytes) -> Iterator[dict[str, Any]]: ...


@cache
def available_builds() -> tuple[int, ...]:
    """Base builds that have a protocol file, sorted numerically."""
    builds = sorted(
        int(m.group(1))
        for f in VERSIONS_DIR.iterdir()
        if (m := _PROTOCOL_FILE.match(f.name))
    )
    if not builds:
        raise RuntimeError(f"No protocol files found in {VERSIONS_DIR}")
    return tuple(builds)


def latest_build() -> int:
    return available_builds()[-1]


@cache  # also means the fallback warning is logged once per build, not once per file
def resolve_build(base_build: int) -> int:
    """The protocol build to use for a replay: an exact match, else the newest.

    Recent patches haven't changed the replay format, so the newest protocol
    usually decodes replays from builds s2protocol hasn't published yet.
    """
    if base_build in available_builds():
        return base_build
    latest = latest_build()
    logger.warning("No protocol for build %s; falling back to %s", base_build, latest)
    return latest


@cache
def load_protocol(build: int) -> ReplayDecoder:
    """Load the protocol module for an exact build. Raises if it doesn't exist."""
    path = VERSIONS_DIR / f"protocol{build}.py"
    if not path.is_file():
        raise ValueError(f"No s2protocol protocol file for build {build}")
    spec = importlib.util.spec_from_file_location(f"sc_analyzer_s2protocol_{build}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return cast(ReplayDecoder, module)


def get_protocol(base_build: int) -> ReplayDecoder:
    """The decoder for a replay's base build, with fallback to the newest."""
    return load_protocol(resolve_build(base_build))
