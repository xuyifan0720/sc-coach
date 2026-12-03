"""Where builds come from. The library doesn't read replays: the caller passes
in something that does."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Protocol

from sc_analyzer.builds.model import Build


class BuildParser(Protocol):
    """Reads one replay file and gives every player's build in it."""

    def __call__(self, path: Path) -> Sequence[Build]: ...


def read_builds(
    paths: Iterable[Path],
    parser: BuildParser,
    on_error: Callable[[Path, Exception], None] | None = None,
) -> list[Build]:
    """The builds in `paths`. A file the parser fails on goes to `on_error`; without one the error is raised."""
    builds: list[Build] = []
    for path in paths:
        try:
            builds.extend(parser(path))
        except Exception as e:
            if on_error is None:
                raise
            on_error(path, e)
    return builds
