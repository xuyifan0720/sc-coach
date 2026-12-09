"""Read a recording written by capture/recorder.py: the state of every unit at any loop.

A query reads one manifest and the segments it needs (each a keyframe plus at most
keyframe_loops of deltas), so the state at 20:00 of a long game costs one segment, not the game.
Anything that doesn't add up (a digest, a line count, a loop out of order, a delta about a unit
that isn't there) raises RecordingDamaged; the store then drops the recording so it's made again.
"""

from __future__ import annotations

import bisect
import hashlib
import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from sc_analyzer.capture.recorder import check_manifest

Row = dict  # one unit: {"id", "owner", "type", "x"?, "y"?, ..., "in"?, "last_x"?, ...}


class RecordingDamaged(RuntimeError):
    pass


@dataclass(frozen=True)
class Manifest:
    folder: Path
    replay_id: str
    sample_loops: int
    keyframe_loops: int
    first_loop: int
    last_loop: int
    segments: tuple[dict, ...]  # {first_loop, last_loop, lines, sha256, file}

    def segment_index(self, loop: int) -> int:
        """The segment holding `loop`, clamped to the recording."""
        loop = self.clamp(loop)
        return bisect.bisect_right([s["first_loop"] for s in self.segments], loop) - 1

    def clamp(self, loop: int) -> int:
        return max(self.first_loop, min(loop, self.last_loop))


def read_manifest(folder: Path) -> Manifest | None:
    """The folder's manifest if it is complete and consistent; None if missing or not."""
    try:
        raw = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        return _manifest(folder, raw)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _manifest(folder: Path, raw: dict) -> Manifest:
    check_manifest(raw)
    segments = tuple(raw["segments"])
    return Manifest(
        folder, raw["replay_id"], int(raw["sample_loops"]), int(raw["keyframe_loops"]),
        int(segments[0]["first_loop"]), int(raw["last_loop"]), segments,
    )


@dataclass(frozen=True)
class Segment:
    first_loop: int
    last_loop: int
    keyframe: dict[int, Row]
    deltas: tuple[tuple[int, dict], ...]  # (loop, line), in loop order

    def state_at(self, loop: int) -> tuple[int, dict[int, Row]]:
        """(the last recorded loop at or before `loop`, every unit then)."""
        state = {i: dict(r) for i, r in self.keyframe.items()}
        as_of = self.first_loop
        for at, line in self.deltas:
            if at > loop:
                break
            apply(state, line)
            as_of = at
        return as_of, state

    def states(self) -> Iterator[tuple[int, dict[int, Row]]]:
        """Every recorded loop with the state then (the same dict, updated in place)."""
        state = {i: dict(r) for i, r in self.keyframe.items()}
        yield self.first_loop, state
        for at, line in self.deltas:
            apply(state, line)
            yield at, state


def load_segment(manifest: Manifest, index: int) -> Segment:
    entry = manifest.segments[index]
    try:
        data = (manifest.folder / entry["file"]).read_bytes()
    except OSError as e:
        raise RecordingDamaged(f"segment {entry['file']} is missing") from e
    if hashlib.sha256(data).hexdigest() != entry["sha256"]:
        raise RecordingDamaged(f"segment {entry['file']} doesn't match its digest")
    lines = data.decode("utf-8").splitlines()
    if len(lines) != entry["lines"]:
        raise RecordingDamaged(f"segment {entry['file']} has {len(lines)} lines, not {entry['lines']}")
    try:
        first = json.loads(lines[0])
        keyframe = {r["id"]: r for r in first["units"]}
        deltas = tuple((d["loop"], d) for d in map(json.loads, lines[1:]))
    except (ValueError, KeyError, TypeError) as e:
        raise RecordingDamaged(f"segment {entry['file']} can't be read") from e
    loops = [first.get("keyframe"), *(at for at, _ in deltas)]
    if loops[0] != entry["first_loop"] or loops[-1] != entry["last_loop"]:
        raise RecordingDamaged(f"segment {entry['file']} doesn't cover its stated loops")
    if any(not 0 < b - a <= manifest.sample_loops for a, b in zip(loops, loops[1:])):
        raise RecordingDamaged(f"segment {entry['file']} has loops out of order or more than {manifest.sample_loops} apart")
    segment = Segment(entry["first_loop"], entry["last_loop"], keyframe, deltas)
    try:
        for _ in segment.states():  # every delta is about a unit that's there
            pass
    except KeyError as e:
        raise RecordingDamaged(f"segment {entry['file']} changes a unit that isn't there") from e
    return segment


def apply(state: dict[int, Row], line: dict) -> None:
    for row in line.get("add", ()):
        if row["id"] in state:
            raise KeyError(row["id"])
        state[row["id"]] = dict(row)
    for change in line.get("set", ()):
        row = state[change["id"]]
        for key, value in change.items():
            if value is None:
                row.pop(key, None)
            else:
                row[key] = value
    for unit_id in line.get("gone", ()):
        del state[unit_id]


def position(row: Row, state: dict[int, Row]) -> tuple[float, float] | None:
    """Where the unit is: its own position, or its carrier's for cargo; None if neither is known."""
    if "x" in row and "y" in row:
        return row["x"], row["y"]
    carrier = state.get(row["in"]) if "in" in row else None
    if carrier is not None and "x" in carrier and "y" in carrier:
        return carrier["x"], carrier["y"]
    return None


def last_seen(row: Row) -> tuple[float, float, int] | None:
    if "last_x" in row and "last_y" in row:
        return row["last_x"], row["last_y"], row["last_loop"]
    return None
