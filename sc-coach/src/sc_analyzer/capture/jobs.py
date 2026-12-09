"""Engine runs in the background: recording a long game takes minutes, longer than a tool call
should block. One run at a time per server (one StarCraft II); callers poll for the result.

`EngineJobs` belongs to the server, not to the tools: settings changes rebuild the tools, and a
running job must survive that.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path


# Measured on a CPU-only Windows worker (c7i.xlarge, no GPU), 2026-12-08, so on the slow side;
# replaced by the job's own rate once it has run a while.
RECORD_LOOPS_PER_S = 200.0  # observing every 16 loops, window minimized (8-min game: 51 s, 27-min: 180 s)
RENDER_LOOPS_PER_S = 110.0  # rendering on, playing straight to the next moment
SHOT_S = 3.0  # moving the camera and rendering one moment (20 moments to 24:45: 361 s in all)
START_S = 25.0  # starting the engine and loading the replay
MEASURED_AFTER_S = 30.0
MAX_FAILURES = 20  # failed runs nobody has asked about yet, newest kept


@dataclass
class Job:
    replay_id: str
    name: str  # the replay file's name, for "busy" answers
    log: Path
    length_loops: int
    record: bool  # records the game before rendering
    moment_loops: tuple[int, ...]  # of the moments it renders
    shots: frozenset[Path] = frozenset()  # the pointer files of the shots it renders
    started: float = field(default_factory=time.monotonic)
    done: bool = False
    error: str | None = None
    elsewhere: bool = False  # another process is recording this replay

    def stages(self) -> list[dict]:
        try:
            text = self.log.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return []
        stages = []
        for line in text.splitlines():
            if line.startswith("{"):
                try:
                    stages.append(json.loads(line))
                except ValueError:
                    continue
        return stages


@dataclass(frozen=True)
class Progress:
    loop: int | None  # where the engine is in the game, once it reports
    ready_in_s: int
    elsewhere: bool = False


class EngineJobs:
    def __init__(self, spawn: Callable[[Callable[[], None]], None] | None = None) -> None:
        self._spawn = spawn or _thread
        self._lock = threading.Lock()
        self._job: Job | None = None
        self._failures: list[Job] = []  # failed jobs, each reported once

    def current(self) -> Job | None:
        with self._lock:
            return self._job

    def running(self) -> Job | None:
        job = self.current()
        return job if job is not None and not job.done else None

    def start(self, job: Job, work: Callable[[], None]) -> None:
        """Run `work` in the background as `job`. It raises to fail the job."""
        with self._lock:
            if self._job is not None and not self._job.done:
                raise RuntimeError("An engine run is already in progress")
            self._job = job
            self._failures = [f for f in self._failures if not _retries(job, f)]

        def run() -> None:
            try:
                work()
            except Exception as e:  # reported to the next caller for this replay
                job.error = str(e)
                with self._lock:
                    self._failures = [*self._failures, job][-MAX_FAILURES:]
            finally:
                job.done = True

        self._spawn(run)

    def take_failure(self, replay_id: str, record: bool, shots: frozenset[Path] = frozenset()) -> str | None:
        """A failed run's error, once: a recording's to the next process_replay, a screenshot
        run's to the next call that needs one of its shots."""
        with self._lock:
            for f in self._failures:
                if f.replay_id == replay_id and f.record == record and (record or f.shots & shots):
                    self._failures.remove(f)
                    return f.error
            return None

    def progress(self, job: Job, now: float | None = None) -> Progress:
        """Where the job is and a guess at when it's done, from the engine's log lines. The
        recording session comes first (when there is one), then the rendering session."""
        now = time.monotonic() if now is None else now
        stages = job.stages()
        elsewhere = any(s.get("stage") == "recording_elsewhere" for s in stages)
        sessions = [i for i, s in enumerate(stages) if s.get("stage") == "replay_started"]
        current = stages[sessions[-1]:] if sessions else []
        recording = bool(current) and current[0].get("recording", False)
        loops = [s["loop"] for s in current if s.get("stage") == "progress"]
        loop = loops[-1] if loops else None
        shots = sum(1 for s in stages if s.get("stage") == "shot")
        render_left = max(0, len(job.moment_loops) - shots) * SHOT_S
        last_moment = max(job.moment_loops, default=0)
        render_session = START_S + last_moment / RENDER_LOOPS_PER_S + render_left
        if recording or (not sessions and job.record and not elsewhere):
            rate = RECORD_LOOPS_PER_S
            timed = [s for s in current if s.get("stage") == "progress" and "s" in s]
            if len(timed) > 1 and timed[-1]["s"] - timed[0]["s"] >= MEASURED_AFTER_S:
                rate = max(0.1, (timed[-1]["loop"] - timed[0]["loop"]) / (timed[-1]["s"] - timed[0]["s"]))
            left = (START_S if loop is None else 0) + (job.length_loops - (loop or 0)) / rate
            left += render_session if job.moment_loops else 0
        elif job.moment_loops:
            left = (START_S if loop is None else 0) + max(0, last_moment - (loop or 0)) / RENDER_LOOPS_PER_S + render_left
        else:
            left = START_S
        return Progress(loop if recording else None, max(1, round(left)), elsewhere)


def _retries(job: Job, failed: Job) -> bool:
    """Whether `job` tries again what `failed` couldn't do."""
    return job.replay_id == failed.replay_id and job.record == failed.record and (job.record or bool(job.shots & failed.shots))


def covers(job: Job, replay_id: str, record: bool, shots: frozenset[Path]) -> bool:
    """Whether `job` makes everything a call is waiting for."""
    return job.replay_id == replay_id and job.record == record and (record or shots <= job.shots)


def _thread(work: Callable[[], None]) -> None:
    threading.Thread(target=work, name="engine-job", daemon=True).start()
