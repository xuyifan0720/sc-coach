"""process_replay and view_replay on Windows: StarCraft II's own engine records the game, and
renders moments.

Nothing is clicked or read off the screen. Two kinds of engine run, each in the background
(render.py), one at a time; callers poll until it's done:
- `record` (process_replay) plays the whole game once in a minimized engine, which skips most of
  its drawing, and saves every unit's state (see sc_analyzer.recording). Questions about any
  time are then answered from the recording without the engine.
- `view` (view_replay) plays to the moments in a visible engine and renders the ones not seen
  before. It doesn't need the recording, so the agent can record first, find the moments in
  exact data, and only then ask for screenshots.

Shots: the game is deterministic, so every shot is saved and reused, including ones without a
`center` (the camera goes to the biggest army group, which is the same each time). A run writes
files of its own (`<stem>-<token>.png`, `_minimap.png`, `_units.jsonl`) and then publishes each
shot by replacing a small pointer file `<stem>.json` at once, so two servers sharing the folder
never mix one shot's files, and an interrupted run publishes nothing. The camera sits a little
farther out than SC2's own (distance 34), so fights fit; `wide` moments are farther still.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import threading
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from sc_analyzer.capture.capturer import CaptureError, ReplayCapturer, log_tail
from sc_analyzer.capture.jobs import EngineJobs, Job, covers
from sc_analyzer.capture.locks import file_lock
from sc_analyzer.replay.gametime import LOOPS_PER_SECOND
from sc_analyzer.viewer.replay_viewer import (
    DEFAULT_MAX_CACHE_BYTES,
    Moment,
    ReplayToView,
    Shot,
    ViewResult,
    check_moments,
    shared_shot,
    shot_paths,
    sidecar,
    trim_cache,
)

if TYPE_CHECKING:  # sc_analyzer.recording uses this package's locks
    from sc_analyzer.recording import RecordingStore

logger = logging.getLogger(__name__)

RENDER = Path(__file__).with_name("render.py")
UNCENTERED = "army"  # file names of shots without a center
DISTANCE = 45.0  # camera distance; 34 is SC2's own, 80 tilts and shows the map's edge
WIDE_DISTANCE = 60.0
SHOT_VERSION = 2  # pointer files: 1 had no units and named fixed files
OBSERVER = 0
SAMPLE_LOOPS = 16  # a recorded observation every 0.71 s of game time
KEYFRAME_LOOPS = 1344  # a full snapshot every 60 s of game time


@dataclass(frozen=True)
class _Wanted:
    """A shot to render: the first moment that maps to its pointer file."""

    pointer: Path
    moment: Moment


class EngineReplayViewer:
    def __init__(
        self,
        capturer: ReplayCapturer,
        shots_dir: Path,
        recordings: RecordingStore,
        jobs: EngineJobs | None = None,
        max_cache_bytes: int = DEFAULT_MAX_CACHE_BYTES,
    ) -> None:
        self._capturer = capturer
        self._shots_dir = shots_dir
        self.recordings = recordings
        self._jobs = jobs or EngineJobs()
        self._max_cache_bytes = max_cache_bytes
        self._shots_lock = shots_dir.parent / "shots.lock"  # beside the folder: trimming never deletes it
        self._lock = threading.Lock()
        self._unpublished: dict[Path, Shot] = {}  # shots whose pointer couldn't be written
        self._new: set[Path] = set()  # pointers rendered for a call that hasn't been answered yet

    @property
    def shots_dir(self) -> Path:
        return self._shots_dir

    def record(self, replay: ReplayToView) -> ViewResult:
        """The game's recording (process_replay), made in a minimized engine; "processing" (or
        "busy") while the engine works. Polling is always right: it starts once nothing runs."""
        return self._work(replay, [], record=True)

    def view(self, replay: ReplayToView, moments: list[Moment]) -> ViewResult:
        """The moments' shots (view_replay), rendered in a visible engine; needs no recording."""
        check_moments(replay, moments)
        return self._work(replay, moments, record=False)

    def _work(self, replay: ReplayToView, moments: list[Moment], record: bool) -> ViewResult:
        if replay.base_build is None:
            raise ValueError("The replay's build is needed to start its engine")
        for started in (False, True):  # a job that finishes at once (tests) is answered at once
            with self._lock:
                shots = self._saved(replay, moments) if moments else []
                recorded = self.recordings.manifest(replay.replay_id) is not None
                if (recorded or not record) and None not in shots:
                    return ViewResult("ready", tuple(self._answered(replay, m, s) for m, s in zip(moments, shots) if s is not None))
                # A failed run is reported to the next call of its kind that still needs it.
                folder = self._folder(replay)
                missing = frozenset(_pointer(folder, m) for m, s in zip(moments, shots) if s is None)
                failure = self._jobs.take_failure(replay.replay_id, record, missing)
                if failure is not None:
                    raise CaptureError(failure)
                running = self._jobs.running()
                if running is not None:
                    if covers(running, replay.replay_id, record, missing):
                        return self._processing(running)
                    progress = self._jobs.progress(running)
                    return ViewResult("busy", busy_with=_doing(running), ready_in_s=progress.ready_in_s)
                if record and self.recordings.being_written(replay.replay_id):
                    return ViewResult("processing", elsewhere=True, ready_in_s=None)
                if started:
                    return ViewResult("processing", ready_in_s=None)
                self._start(replay, moments, shots, record=record)
        raise AssertionError("unreachable")

    def _answered(self, replay: ReplayToView, m: Moment, shot: Shot) -> Shot:
        """`reused` is whether an earlier call asked for the shot, not this one's own run."""
        pointer = _pointer(self._folder(replay), m)
        if pointer in self._new:
            self._new.discard(pointer)
            return replace(shot, reused=False)
        return shot

    def _processing(self, job: Job) -> ViewResult:
        progress = self._jobs.progress(job)
        at = None if progress.loop is None else round(progress.loop / LOOPS_PER_SECOND)
        return ViewResult("processing", at_seconds=at, ready_in_s=progress.ready_in_s, elsewhere=progress.elsewhere)

    # --- shots already made ---

    def _saved(self, replay: ReplayToView, moments: list[Moment]) -> list[Shot | None]:
        folder = self._folder(replay)
        with file_lock(self._shots_lock):
            shots = [self._shot(folder, m) for m in moments]
            keep = frozenset(f for s in shots if s is not None for f in s.files()) | frozenset(
                p for m, s in zip(moments, shots) if s is not None and (p := _pointer(folder, m)).is_file()
            )  # the pointer too: without it the next call renders the shot again
            for f in keep:
                _touch(f)  # just used: other processes trim it last
            trim_cache(self._shots_dir, self._max_cache_bytes, keep=keep)
        return shots

    def _shot(self, folder: Path, m: Moment) -> Shot | None:
        pointer = _pointer(folder, m)
        saved = _read_pointer(pointer, m)
        if saved is None:
            fresh = self._unpublished.get(pointer)
            if fresh is None or not all(f.is_file() for f in fresh.files()):
                return None
            return shared_shot(fresh, m)
        return saved

    # --- the engine run ---

    def _start(self, replay: ReplayToView, moments: list[Moment], shots: list[Shot | None], record: bool) -> None:
        folder = self._folder(replay)
        folder.mkdir(parents=True, exist_ok=True)
        wanted: dict[Path, _Wanted] = {}
        for m, shot in zip(moments, shots):
            if shot is None:
                wanted.setdefault(_pointer(folder, m), _Wanted(_pointer(folder, m), m))
        token = secrets.token_hex(4)
        log = folder / f"_render-{token}.log"
        todo = list(wanted.values())
        request = {
            "replay_id": replay.replay_id,
            "players": [{"pid": pid, "name": name} for pid, name in replay.players],
            "record": {
                "folder": str(self.recordings.folder(replay.replay_id)), "token": token,
                "sample_loops": SAMPLE_LOOPS, "keyframe_loops": KEYFRAME_LOOPS,
                "lock": str(self.recordings.writer_lock(replay.replay_id)),
            } if record else None,
            "moments": [_request_moment(w, token) for w in todo],
        }  # fmt: skip
        job = Job(
            replay.replay_id, replay.path.name, log, replay.length_loops or round(replay.length_seconds * LOOPS_PER_SECOND),
            record, tuple(round(w.moment.seconds * LOOPS_PER_SECOND) for w in todo), frozenset(wanted),
        )
        self._jobs.start(job, lambda: self._run(replay, folder, token, request, todo, job))

    def _run(self, replay: ReplayToView, folder: Path, token: str, request: dict, todo: list[_Wanted], job: Job) -> None:
        path = folder / f"_request-{token}.json"
        path.write_text(json.dumps(request), encoding="utf-8")
        assert replay.base_build is not None
        ok = self._capturer.run_engine(RENDER, replay.path, replay.base_build, job.log, path)
        stages = job.stages()
        rendered = {s["index"]: s for s in stages if s.get("stage") == "shot"}
        published = 0
        for i, w in enumerate(todo):
            if i in rendered and self._publish(w, request["moments"][i], rendered[i]):
                published += 1
        recorded = request["record"] is None or any(
            s.get("stage") in ("recorded", "recording_exists", "recording_elsewhere") for s in stages
        )
        if not ok or published < len(todo) or not recorded:
            raise CaptureError(f"StarCraft II couldn't process the replay (log: {job.log}): {log_tail(job.log)}")
        self.recordings.evict()

    def _publish(self, w: _Wanted, moment: dict, shown: dict) -> bool:
        files = {key: Path(moment[key]) for key in ("screenshot", "minimap", "units")}
        if not all(f.is_file() for f in files.values()):
            return False
        loop = int(shown["loop"])
        center = tuple(w.moment.center or shown["center"])
        meta = {
            "version": SHOT_VERSION, "observer": OBSERVER, "shown_seconds": round(loop / LOOPS_PER_SECOND),
            "shown_loop": loop, "center": list(center), "distance": _distance(w.moment),
            "files": {key: f.name for key, f in files.items()},
        }  # fmt: skip
        temp = w.pointer.with_name(f"{w.pointer.name}.{files['units'].stem}.tmp")
        with file_lock(self._shots_lock):
            try:
                temp.write_text(json.dumps(meta), encoding="utf-8")
                os.replace(temp, w.pointer)
                self._unpublished.pop(w.pointer, None)
                self._new.add(w.pointer)
            except OSError as e:  # e.g. a virus scanner holding the old pointer: return it uncached
                logger.warning("Couldn't save %s (%s); it will be rendered again next time", w.pointer, e)
                temp.unlink(missing_ok=True)
                self._unpublished[w.pointer] = _shot_from(w.moment, meta, files["screenshot"].parent, reused=False)
                self._new.add(w.pointer)
        return True

    def _folder(self, replay: ReplayToView) -> Path:
        return self._shots_dir / replay.replay_id[:16]


def _doing(job: Job) -> str:
    return f"recording {job.name}" if job.record else f"screenshots of {job.name}"


def _request_moment(w: _Wanted, token: str) -> dict:
    stem = w.pointer.stem
    folder = w.pointer.parent
    return {
        "loop": round(w.moment.seconds * LOOPS_PER_SECOND),
        "center": w.moment.center,
        "distance": _distance(w.moment),
        "screenshot": str(folder / f"{stem}-{token}.png"),
        "minimap": str(folder / f"{stem}-{token}_minimap.png"),
        "units": str(folder / f"{stem}-{token}_units.jsonl"),
    }


def _pointer(folder: Path, m: Moment) -> Path:
    return sidecar(shot_paths(folder, m, UNCENTERED)[0])


def _read_pointer(pointer: Path, m: Moment) -> Shot | None:
    """The shot a pointer names, if it's complete and current; anything else is a miss."""
    try:
        meta = json.loads(pointer.read_text(encoding="utf-8"))
        if meta["version"] != SHOT_VERSION or meta["observer"] != OBSERVER or meta["distance"] != _distance(m):
            return None
        if not isinstance(meta["shown_loop"], int):
            return None
        return _shot_from(m, meta, pointer.parent, reused=True)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _shot_from(m: Moment, meta: dict, folder: Path, reused: bool) -> Shot:
    """Raises (OSError, ValueError, KeyError) if a file is missing or the units don't parse."""
    files = {key: folder / Path(name).name for key, name in meta["files"].items()}
    if not (files["screenshot"].is_file() and files["minimap"].is_file()):
        raise FileNotFoundError(files["screenshot"])
    rows = tuple(json.loads(line) for line in files["units"].read_text(encoding="utf-8").splitlines() if line)
    # The saved center: another center that rounds to the same file may have rendered it.
    moment = replace(m, center=tuple(meta["center"]))
    return Shot(
        moment, meta["shown_seconds"], files["screenshot"], files["minimap"], reused,
        shown_loop=meta["shown_loop"], units=files["units"], unit_rows=rows,
    )  # fmt: skip


def _distance(m: Moment) -> float:
    return WIDE_DISTANCE if m.wide else DISTANCE


def _touch(path: Path) -> None:
    try:
        os.utime(path)
    except OSError:
        pass
