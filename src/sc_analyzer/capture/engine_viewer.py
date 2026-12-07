"""view_replay through the SC2 API: StarCraft II renders each moment itself (Windows).

Unlike the Mac's ReplayViewer, nothing is clicked or read off the screen. Each call starts the
replay's own engine (render.py), plays the replay from the start to the last moment, and saves
a screenshot of the game view (no interface) and the minimap at every moment. The game is
deterministic, so every shot is saved and reused, including ones without a `center` (the
camera goes to the biggest army group, which is the same each time).

The camera sits a little farther out than SC2's own (distance 34), so fights fit; `wide` moments
are farther still, about a whole base.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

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

from .capturer import CaptureError, ReplayCapturer, log_tail

RENDER = Path(__file__).with_name("render.py")
UNCENTERED = "army"  # file names of shots without a center
DISTANCE = 45.0  # camera distance; 34 is SC2's own, 80 tilts and shows the map's edge
WIDE_DISTANCE = 60.0


class EngineReplayViewer:
    def __init__(
        self,
        capturer: ReplayCapturer,
        shots_dir: Path,
        max_cache_bytes: int = DEFAULT_MAX_CACHE_BYTES,
    ) -> None:
        self._capturer = capturer
        self._shots_dir = shots_dir
        self._max_cache_bytes = max_cache_bytes
        self._lock = threading.Lock()  # one SC2 at a time

    def view(self, replay: ReplayToView, moments: list[Moment]) -> ViewResult:
        check_moments(replay, moments)
        if replay.base_build is None:
            raise ValueError("The replay's build is needed to start its engine")
        folder = self._shots_dir / replay.replay_id[:16]
        with self._lock:
            shots: list[Shot | None] = [_saved(folder, m) for m in moments]
            missing: dict[Path, int] = {}  # file -> first moment rendered into it
            for i, shot in enumerate(shots):
                if shot is None:
                    missing.setdefault(shot_paths(folder, moments[i], UNCENTERED)[0], i)
            if missing:
                rendered = dict(zip(missing, self._render(replay, folder, [moments[i] for i in missing.values()])))
                for i, shot in enumerate(shots):
                    if shot is None:  # moments that map to the same file share its picture
                        shots[i] = shared_shot(rendered[shot_paths(folder, moments[i], UNCENTERED)[0]], moments[i])
                trim_cache(self._shots_dir, self._max_cache_bytes)
            return ViewResult("ready", tuple(s for s in shots if s is not None))

    def _render(self, replay: ReplayToView, folder: Path, moments: list[Moment]) -> list[Shot]:
        folder.mkdir(parents=True, exist_ok=True)
        paths = [shot_paths(folder, m, UNCENTERED) for m in moments]
        request, log = folder / "_request.json", folder / "_render.log"
        request.write_text(
            json.dumps([
                {"loop": round(m.seconds * LOOPS_PER_SECOND), "center": m.center, "distance": _distance(m),
                 "screenshot": str(screenshot), "minimap": str(minimap)}
                for m, (screenshot, minimap) in zip(moments, paths)
            ]),
            encoding="utf-8",
        )  # fmt: skip
        assert replay.base_build is not None
        ok = self._capturer.run_engine(RENDER, replay.path, replay.base_build, log, request)
        rendered = {line["index"]: line for line in _stages(log) if line.get("stage") == "shot"}
        if not ok or len(rendered) != len(moments):
            raise CaptureError(f"StarCraft II couldn't render the replay (log: {log}): {log_tail(log)}")
        shots = []
        for i, (m, (screenshot, minimap)) in enumerate(zip(moments, paths)):
            loop = rendered[i]["loop"]
            shown = round(loop / LOOPS_PER_SECOND)
            center = m.center or tuple(rendered[i]["center"])
            meta = {"shown_seconds": shown, "shown_loop": loop, "center": center, "distance": _distance(m)}
            sidecar(screenshot).write_text(json.dumps(meta), encoding="utf-8")
            moment = Moment(m.seconds, center, m.note, m.wide)
            shots.append(Shot(moment, shown, screenshot, minimap, reused=False, shown_loop=loop))
        return shots


def _saved(folder: Path, m: Moment) -> Shot | None:
    screenshot, minimap = shot_paths(folder, m, UNCENTERED)
    meta = sidecar(screenshot)
    if not (screenshot.is_file() and minimap.is_file() and meta.is_file()):
        return None
    saved = json.loads(meta.read_text(encoding="utf-8"))
    if saved.get("distance") != _distance(m):  # taken with an older camera
        return None
    # The saved center: another center that rounds to the same file may have taken it.
    moment = Moment(m.seconds, tuple(saved["center"]), m.note, m.wide)
    return Shot(moment, saved["shown_seconds"], screenshot, minimap, True, shown_loop=saved.get("shown_loop"))


def _distance(m: Moment) -> float:
    return WIDE_DISTANCE if m.wide else DISTANCE


def _stages(log: Path) -> list[dict]:
    """The engine's JSON progress lines."""
    stages = []
    for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith("{"):
            try:
                stages.append(json.loads(line))
            except ValueError:
                continue
    return stages
