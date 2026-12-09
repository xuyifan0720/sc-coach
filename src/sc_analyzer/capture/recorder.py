"""Write a replay's recording: keyframes with every unit, and between them only what changed.

Standard library only: render.py imports it as a sibling, in the engine's environment, and
sc_analyzer imports it as `sc_analyzer.capture.recorder` (the reader shares check_manifest).

A recording is a folder: `manifest.json` plus segment files `seg-<n>-<token>.jsonl`. Segment n
starts at the first observation at or after loop n * keyframe_loops with a keyframe line
{"keyframe": loop, "units": [unit, ...]}, followed by one line per later observation:
{"loop": L, "add": [unit, ...], "set": [{"id", field: value or null, ...}], "gone": [id, ...]}
(keys only when non-empty). A unit is a dict from frames.unit_lines. A row written without
coordinates carries the unit's last known position as last_x, last_y, last_loop when there is one.

The manifest is written last (a temp file, then os.replace), so an interrupted run publishes
nothing; its segment files are orphans that the cache cleans up later.
"""

import hashlib
import json
import os
from pathlib import Path

VERSION = 1
OBSERVER = 0
HISTORY = ("last_x", "last_y", "last_loop")  # derived from earlier rows, not compared


class RecordingError(RuntimeError):
    pass


def check_manifest(raw, replay_id=None):
    """Raise ValueError unless `raw` (a parsed manifest.json) is a complete recording of this
    kind, of `replay_id` when given: segments in order with no gap, from the game's start to its
    end. The engine, the recorder and the reader accept exactly the same manifests."""
    if raw["version"] != VERSION or raw["observer"] != OBSERVER:
        raise ValueError("another kind of recording")
    if replay_id is not None and raw["replay_id"] != replay_id:
        raise ValueError("another replay's recording")
    sample, keyframe, duration, last = (_int(raw[k]) for k in ("sample_loops", "keyframe_loops", "duration_loops", "last_loop"))
    segments = raw["segments"]
    if not segments or sample <= 0 or keyframe <= 0:
        raise ValueError("empty")
    for s in segments:
        if not (isinstance(s["file"], str) and "/" not in s["file"] and "\\" not in s["file"]):
            raise ValueError("bad file name")
        if not (_int(s["first_loop"]) <= _int(s["last_loop"]) and _int(s["lines"]) >= 1
                and isinstance(s["sha256"], str) and len(s["sha256"]) == 64):
            raise ValueError("bad segment")
    for a, b in zip(segments, segments[1:]):
        # Ordered, and no gap: consecutive recorded loops are at most sample_loops apart.
        if not 0 < b["first_loop"] - a["last_loop"] <= sample:
            raise ValueError("segments out of order or missing")
    if segments[-1]["last_loop"] != last:
        raise ValueError("last loop doesn't match")
    # The whole game: observed from its first loop, and to within a sample of its end (the pass
    # stops when the replay ends, which can be a little past duration_loops).
    if segments[0]["first_loop"] > sample or not duration - sample <= last <= duration + 2 * sample:
        raise ValueError("doesn't cover the game")


def _int(value):
    if type(value) is not int:  # not a bool, a float or a string of digits
        raise ValueError(f"{value!r} isn't a loop count")
    return value


def dumps(obj):
    return json.dumps(obj, separators=(",", ":"))


class Recorder:
    def __init__(self, folder, token, sample_loops, keyframe_loops, meta):
        """meta: replay_id, base_build, duration_loops and players ([{pid, name}]) for the manifest."""
        self.folder = Path(folder)
        self.token = token
        self.sample_loops = sample_loops
        self.keyframe_loops = keyframe_loops
        self.meta = meta
        self.folder.mkdir(parents=True, exist_ok=True)
        self.state = {}  # id -> the unit's last row (without history)
        self.history = {}  # id -> (x, y, loop): last known position, kept after the unit is gone
        self.owners = set()
        self.last_loop = None
        self.segments = []  # finished: {first_loop, last_loop, lines, sha256, file}
        self._index = None  # current segment's number
        self._file = None
        self._digest = None
        self._lines = 0
        self._first = None

    def observe(self, loop, units):
        """Record one observation (every unit, as frames.unit_lines gives them). An observation at
        or before the last recorded loop is ignored: no loop is recorded twice."""
        if self.last_loop is not None and loop <= self.last_loop:
            return
        if self.last_loop is not None and loop - self.last_loop > self.sample_loops:
            raise RecordingError(f"Observed loop {loop}, {loop - self.last_loop} loops after {self.last_loop} (at most {self.sample_loops})")
        current = {u["id"]: u for u in units}
        index = loop // self.keyframe_loops
        if self._index is None or index > self._index:
            self._start_segment(index, loop)
            self._write({"keyframe": loop, "units": [self._with_history(u) for u in current.values()]})
        else:
            self._write(self._delta(loop, current))
        for u in current.values():
            self.owners.add(u["owner"])
            if "x" in u and "y" in u:
                self.history[u["id"]] = (u["x"], u["y"], loop)
        self.state = current
        self.last_loop = loop

    def finish(self, min_last_loop, players):
        """Publish the manifest. Fails, publishing nothing, if the recording doesn't reach
        min_last_loop or a player was never seen."""
        self._close_segment()
        missing = set(players) - self.owners
        if self.last_loop is None or self.last_loop < min_last_loop or missing:
            raise RecordingError(
                f"Recording incomplete: last loop {self.last_loop} (needs {min_last_loop}), "
                f"players never seen: {sorted(missing)}"
            )
        manifest = {
            "version": VERSION,
            "observer": OBSERVER,
            **self.meta,
            "sample_loops": self.sample_loops,
            "keyframe_loops": self.keyframe_loops,
            "last_loop": self.last_loop,
            "segments": self.segments,
        }
        try:
            check_manifest(manifest, self.meta.get("replay_id"))
        except (ValueError, KeyError, TypeError) as e:
            raise RecordingError(f"Recording incomplete: {e}") from e
        path = self.folder / "manifest.json"
        temp = self.folder / f"manifest.json.{self.token}.tmp"
        temp.write_text(json.dumps(manifest), encoding="utf-8")
        os.replace(temp, path)
        return path

    def close(self):
        """Stop without publishing (the files written so far stay, as orphans)."""
        if self._file is not None:
            self._file.close()
            self._file = None

    def _delta(self, loop, current):
        line = {"loop": loop}
        add = [self._with_history(u) for i, u in current.items() if i not in self.state]
        gone = [i for i in self.state if i not in current]
        changed = []
        for i, u in current.items():
            old = self.state.get(i)
            if old is None:
                continue
            diff = {k: u.get(k) for k in old.keys() | u.keys() if old.get(k) != u.get(k)}
            if diff:
                if "x" not in u and "x" in diff:  # lost its position: say where it was last
                    diff.update(self._history(i))
                changed.append({"id": i, **diff})
        if add:
            line["add"] = add
        if changed:
            line["set"] = changed
        if gone:
            line["gone"] = gone
        return line

    def _with_history(self, u):
        if "x" in u and "y" in u:
            return u
        return {**u, **self._history(u["id"])}

    def _history(self, unit_id):
        known = self.history.get(unit_id)
        return {} if known is None else dict(zip(HISTORY, known))

    def _start_segment(self, index, loop):
        self._close_segment()
        self._index = index
        self._first = loop
        self._lines = 0
        self._digest = hashlib.sha256()
        name = f"seg-{index}-{self.token}.jsonl"
        self._file = (self.folder / name).open("wb")
        self.segments.append({"first_loop": loop, "file": name})

    def _close_segment(self):
        if self._file is None:
            return
        self._file.close()
        self._file = None
        self.segments[-1].update(last_loop=self.last_loop, lines=self._lines, sha256=self._digest.hexdigest())

    def _write(self, line):
        data = (dumps(line) + "\n").encode("utf-8")
        self._file.write(data)
        self._digest.update(data)
        self._lines += 1
