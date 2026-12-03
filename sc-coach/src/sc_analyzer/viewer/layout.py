"""Where things are on SC2's replay screen, and map <-> screen conversions.

Positions were measured on a 1920x1200 window. SC2 scales its interface with the
window height, keeping the minimap at the bottom left and the replay panel at
the bottom right, so other sizes are scaled from those corners.
"""

from __future__ import annotations

from dataclasses import dataclass

REF_WIDTH = 1920
REF_HEIGHT = 1200

# Measured at 1920x1200 (window points, origin top-left).
_PANEL_TEXT = (1520, 640, 400, 50)  # clock "19:36 / 39:28" and state ("Faster", "Seeking")
_TIMELINE_START_X = 1542.6  # x of 0:00 on the timeline bar
_TIMELINE_END_X = 1897.0  # x of the game's end
_TIMELINE_Y = 705
_MINIMAP = (31, 897, 291, 287)  # the map picture inside the minimap frame


@dataclass(frozen=True)
class Rect:
    x: float
    y: float
    w: float
    h: float


@dataclass(frozen=True)
class MapBounds:
    """The part of the map the camera can show, which is what the minimap draws."""

    left: float
    bottom: float
    right: float
    top: float


@dataclass(frozen=True)
class Layout:
    window: Rect  # SC2's window in screen points

    @property
    def scale(self) -> float:
        return self.window.h / REF_HEIGHT

    def _from_right(self, x: float) -> float:
        return self.window.x + self.window.w - (REF_WIDTH - x) * self.scale

    def _from_left(self, x: float) -> float:
        return self.window.x + x * self.scale

    def _from_bottom(self, y: float) -> float:
        return self.window.y + self.window.h - (REF_HEIGHT - y) * self.scale

    def panel_text(self) -> Rect:
        """The replay panel's clock and state line, in screen points."""
        x, y, w, h = _PANEL_TEXT
        return Rect(self._from_right(x), self._from_bottom(y), w * self.scale, h * self.scale)

    def timeline_point(self, seconds: float, total_seconds: float) -> tuple[float, float]:
        """Where to click on the timeline to jump to `seconds`."""
        fraction = min(max(seconds / total_seconds, 0.0), 1.0)
        x = _TIMELINE_START_X + (_TIMELINE_END_X - _TIMELINE_START_X) * fraction
        return self._from_right(x), self._from_bottom(_TIMELINE_Y)

    def minimap(self) -> Rect:
        x, y, w, h = _MINIMAP
        return Rect(self._from_left(x), self._from_bottom(y), w * self.scale, h * self.scale)

    def minimap_point(self, map_x: float, map_y: float, bounds: MapBounds) -> tuple[float, float]:
        """Screen point on the minimap for a map position (map y points up, screen y down)."""
        box = self.minimap()
        width, height = bounds.right - bounds.left, bounds.top - bounds.bottom
        k = min(box.w / width, box.h / height)  # the map keeps its shape, centered in the box
        x0 = box.x + (box.w - width * k) / 2
        y0 = box.y + (box.h - height * k) / 2
        x = min(max(map_x, bounds.left), bounds.right)
        y = min(max(map_y, bounds.bottom), bounds.top)
        return x0 + (x - bounds.left) * k, y0 + (bounds.top - y) * k
