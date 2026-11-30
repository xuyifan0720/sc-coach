"""Screen layout and reading SC2's replay panel."""

import pytest

from sc_analyzer.viewer import MapBounds, Rect
from sc_analyzer.viewer.layout import Layout
from sc_analyzer.viewer.panel import PanelState, is_login_screen, parse_panel

BLACKROCK = MapBounds(20, 26, 158, 164)


def test_timeline_points_at_1920x1200():
    layout = Layout(Rect(0, 0, 1920, 1200))
    assert layout.timeline_point(0, 2368) == pytest.approx((1542.6, 705))
    assert layout.timeline_point(2368, 2368) == pytest.approx((1897, 705))
    assert layout.timeline_point(1176, 2368)[0] == pytest.approx(1718.6, abs=0.1)


def test_minimap_points_match_what_worked_in_the_game():
    layout = Layout(Rect(0, 0, 1920, 1200))
    # Clicking (235, 1117) put the camera on the fight at (116, 58) in the Blackrock replay.
    x, y = layout.minimap_point(116, 58, BLACKROCK)
    assert (x, y) == pytest.approx((235, 1117), abs=3)
    # Corners of the playable area are the corners of the drawn map.
    assert layout.minimap_point(20, 164, BLACKROCK) == pytest.approx((33, 897))
    assert layout.minimap_point(158, 26, BLACKROCK) == pytest.approx((320, 1184))


def test_positions_outside_the_playable_area_are_clamped():
    layout = Layout(Rect(0, 0, 1920, 1200))
    assert layout.minimap_point(0, 0, BLACKROCK) == layout.minimap_point(20, 26, BLACKROCK)


def test_smaller_window_scales_from_the_corners():
    big, small = Layout(Rect(0, 0, 1920, 1200)), Layout(Rect(100, 50, 1440, 900))
    bx, by = big.timeline_point(0, 600)
    sx, sy = small.timeline_point(0, 600)
    assert sx == pytest.approx(100 + 1440 - (1920 - bx) * 0.75)
    assert sy == pytest.approx(50 + 900 - (1200 - by) * 0.75)
    assert small.minimap().x == pytest.approx(100 + 31 * 0.75)


@pytest.mark.parametrize(
    "lines, expected",
    [
        (["19:36 / 39:28", "Faster"], PanelState(1176, 2368, None)),
        (["2:26 > 19:17", "Seeking"], PanelState(146, None, 1157)),
        (["24:31 › 38:55", "Seeking"], PanelState(1471, None, 2335)),  # how text recognition read it once
        (["24:31 38:55", "Seeking"], PanelState(1471, None, 2335)),
        (["0:17 / 39:28", "Faster"], PanelState(17, 2368, None)),
        (["39:28", "Replay Complete"], PanelState(2368, 2368, None, complete=True)),
        (["1:02:03 / 1:10:00"], PanelState(3723, 4200, None)),
        (["19:24 / 39:28", "Loading"], PanelState(1164, 2368, None, loading=True)),  # shows the target
        (["Menu", "13/15"], None),
    ],
)
def test_parse_panel(lines, expected):
    assert parse_panel(lines) == expected


def test_seeking_flag():
    assert parse_panel(["2:26 > 19:17", "Seeking"]).seeking
    assert not parse_panel(["19:36 / 39:28", "Faster"]).seeking


def test_login_screen():
    assert is_login_screen(["BATTLENET", "player@example.com", "Password", "Keep me logged in", "Log in"])
    assert not is_login_screen(["19:36 / 39:28", "Faster"])
