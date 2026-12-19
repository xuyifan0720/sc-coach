"""Which StarCraft II process is running, and which replay it has open.

Plain data and the pure parts of reading `pgrep`, `lsof` and executable paths, kept free
of macOS frameworks so they're testable anywhere. `macos.py` runs the commands.

A probe distinguishes a confirmed answer from a failed or ambiguous one: "no SC2" and
"couldn't tell" lead to different actions (asking the user to start SC2 vs. waiting or
reporting), and an unreadable file list must never be taken as "nothing open".
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from sc_analyzer.viewer.layout import Rect

_BASE = re.compile(r"^Base(\d+)$")


class WindowLostError(RuntimeError):
    """SC2's window (or its process) went away between looking for it and using it.

    Expected while SC2 hands a replay to another version of itself or exits; the viewer
    waits it out during such transitions and explains it otherwise."""


@dataclass(frozen=True)
class Client:
    """One running SC2: its process and, when its folder says, its build."""

    pid: int
    build: int | None  # from Versions/Base<build>; None when unknown


@dataclass(frozen=True)
class ClientProbe:
    kind: Literal["found", "absent", "ambiguous", "failed"]
    client: Client | None = None  # when found
    detail: str = ""  # why it failed or is ambiguous


@dataclass(frozen=True)
class FileProbe:
    kind: Literal["loaded", "empty", "ambiguous", "failed"]
    path: Path | None = None  # when loaded
    detail: str = ""


def build_of(executable: Path) -> int | None:
    """The build from `.../Versions/Base<build>/SC2.app/Contents/MacOS/SC2`; None otherwise."""
    parts = executable.parts
    # .../Versions/Base<build>/SC2.app/Contents/MacOS/SC2
    if len(parts) >= 6 and parts[-6] == "Versions":
        m = _BASE.match(parts[-5])
        if m:
            return int(m.group(1))
    return None


def parse_pgrep(returncode: int, stdout: str, stderr: str) -> list[int] | None:
    """Candidate process ids; [] when pgrep confirmed none; None when it failed."""
    if returncode == 1 and not stdout.strip() and not stderr.strip():
        return []
    if returncode != 0 or stderr.strip():
        return None
    pids = []
    for token in stdout.split():
        if not token.isdigit():
            return None
        pids.append(int(token))
    return pids or None  # exit 0 with no ids makes no sense


@dataclass(frozen=True)
class Candidate:
    pid: int
    executable: Path | None  # resolved; None when the process is gone
    error: str | None = None  # couldn't tell what it runs


def resolve_client(candidates: list[Candidate], executables: set[Path]) -> ClientProbe:
    """The one SC2 among `candidates` whose executable is an installed engine."""
    errors = [c for c in candidates if c.error is not None]
    if errors:
        return ClientProbe("failed", detail=f"couldn't read process {errors[0].pid}: {errors[0].error}")
    matches = [c for c in candidates if c.executable is not None and c.executable in executables]
    if not matches:
        return ClientProbe("absent")  # helpers and unrelated programs, or gone meanwhile
    if len(matches) > 1:
        return ClientProbe("ambiguous", detail="several StarCraft II processes: " + ", ".join(str(c.pid) for c in matches))
    match = matches[0]
    assert match.executable is not None
    return ClientProbe("found", Client(match.pid, build_of(match.executable)))


def classify_lsof(pid: int, returncode: int, stdout: str, stderr: str) -> FileProbe:
    """The replay a process has open, from `lsof -a -p <pid> -Fn`.

    Empty only on a successful listing that names the process and holds no replay.
    """
    if returncode != 0:
        return FileProbe("failed", detail=f"lsof exited {returncode}" + (f": {stderr.strip()}" if stderr.strip() else ""))
    lines = stdout.splitlines()
    records = [line for line in lines if line.startswith("p")]
    if records != [f"p{pid}"]:
        return FileProbe("failed", detail="lsof didn't list the process")
    for line in lines:  # "n" alone is a descriptor without a name (seen in SC2's listing)
        if not line or line[0] not in "pfn" or (line[0] == "f" and len(line) < 2):
            return FileProbe("failed", detail="unexpected lsof output")
    replays = {line[1:] for line in lines if line.startswith("n") and line.lower().endswith(".sc2replay")}
    if len(replays) > 1:
        return FileProbe("ambiguous", detail="several replays open: " + ", ".join(sorted(replays)))
    if replays:
        return FileProbe("loaded", Path(replays.pop()))
    if stderr.strip():  # a listing with warnings may be incomplete
        return FileProbe("failed", detail=f"lsof warned: {stderr.strip()}")
    return FileProbe("empty")


@dataclass(frozen=True)
class Frame:
    """One screenshot of one SC2 window. Text read off it is in that window's points."""

    path: Path
    client: Client
    window: Rect  # the window's bounds in screen points when it was taken
    window_id: int | None = None

