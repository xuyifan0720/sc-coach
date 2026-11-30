"""Re-simulate replays through the SC2 API: every unit's exact state (capture_replay), and
screenshots of moments rendered by the game (view_replay on Windows).

Works where StarCraft II runs the API: Windows. The
engine scripts (engine.py, render.py) run in their own Python 3.12 environment, started with uv.
"""

from .capturer import CaptureError, ReplayCapturer, find_sc2_dir, find_uv
from .engine_viewer import EngineReplayViewer

__all__ = ["CaptureError", "EngineReplayViewer", "ReplayCapturer", "find_sc2_dir", "find_uv"]
