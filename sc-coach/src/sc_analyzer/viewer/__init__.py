"""Look at moments of a replay in StarCraft II itself (macOS only for now)."""

from sc_analyzer.viewer.layout import MapBounds, Rect
from sc_analyzer.viewer.replay_viewer import (
    CloseResult,
    MissingPermissionError,
    Moment,
    NeedsLoginError,
    NotRunningError,
    PlaybackStalledError,
    ReplayDesyncError,
    ReplayToView,
    ReplayViewer,
    Shot,
    ViewerError,
    ViewResult,
)

__all__ = [
    "CloseResult",
    "MapBounds",
    "MissingPermissionError",
    "Moment",
    "NeedsLoginError",
    "NotRunningError",
    "PlaybackStalledError",
    "Rect",
    "ReplayDesyncError",
    "ReplayToView",
    "ReplayViewer",
    "Shot",
    "ViewResult",
    "ViewerError",
]
