"""Run replays through StarCraft II's own engine (the SC2 API, on Windows): record every unit's
state through the whole game, and render moments (process_replay).

The engine script (render.py, with frames.py, recorder.py, engine.py and locks.py beside it) runs
in its own Python 3.12 environment, started with uv.
"""

from .capturer import CaptureError, ReplayCapturer, find_sc2_dir, find_uv
from .engine_viewer import EngineReplayViewer
from .jobs import EngineJobs

__all__ = ["CaptureError", "EngineJobs", "EngineReplayViewer", "ReplayCapturer", "find_sc2_dir", "find_uv"]
