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


# --- which SC2 runs and which replay it has open (viewer/client.py) ---

from pathlib import Path  # noqa: E402

from sc_analyzer.viewer.client import (  # noqa: E402
    Candidate, Client, build_of, classify_lsof, parse_pgrep, resolve_client,
)
from sc_analyzer.viewer.panel import is_replay_desync  # noqa: E402

ROOT = Path("/Applications/StarCraft II")
OLD = ROOT / "Versions/Base98310/SC2.app/Contents/MacOS/SC2"
NEW = ROOT / "Versions/Base98745/SC2.app/Contents/MacOS/SC2"
FLAT = ROOT / "SC2.app/Contents/MacOS/SC2"  # an install folder holding one version


def test_build_from_the_version_folder():
    assert build_of(OLD) == 98310
    assert build_of(FLAT) is None
    assert build_of(ROOT / "Versions/Base98310x/SC2.app/Contents/MacOS/SC2") is None
    assert build_of(ROOT / "Versions/Latest/SC2.app/Contents/MacOS/SC2") is None


@pytest.mark.parametrize(
    "code, out, err, expected",
    [
        (1, "", "", []),  # none running
        (0, "123\n456\n", "", [123, 456]),
        (0, "12x\n", "", None),
        (0, "", "", None),
        (2, "", "pgrep: bad option", None),
        (1, "", "pgrep: cannot list processes", None),
        (0, "123\n", "warning", None),
    ],
)
def test_pgrep_answers(code, out, err, expected):
    assert parse_pgrep(code, out, err) == expected


def test_resolving_the_sc2_process():
    installed = {OLD, NEW, FLAT}
    assert resolve_client([Candidate(7, OLD)], installed).client == Client(7, 98310)
    assert resolve_client([Candidate(7, FLAT)], installed).client == Client(7, None)  # unknown build stays unknown
    helper = Candidate(8, ROOT / "Support/SC2Switcher.app/Contents/MacOS/SC2Switcher")
    assert resolve_client([helper], installed).kind == "absent"
    assert resolve_client([Candidate(9, None)], installed).kind == "absent"  # gone meanwhile
    assert resolve_client([], installed).kind == "absent"
    assert resolve_client([Candidate(7, OLD), helper], installed).client == Client(7, 98310)
    both = resolve_client([Candidate(7, OLD), Candidate(9, NEW)], installed)
    assert both.kind == "ambiguous" and both.client is None  # never the first of two
    assert resolve_client([Candidate(7, OLD), Candidate(9, None, error="EPERM")], installed).kind == "failed"


REPLAY_OUT = "p42\nfcwd\nn/\nf31\nn/Users/me/Replays/game.SC2Replay\n"


@pytest.mark.parametrize(
    "code, out, err, kind",
    [
        (0, REPLAY_OUT, "", "loaded"),
        (0, REPLAY_OUT + "f32\nn/Users/me/Replays/game.SC2Replay\n", "", "loaded"),  # the same file twice
        (0, REPLAY_OUT + "f33\nn/Users/me/Replays/other.SC2Replay\n", "", "ambiguous"),
        (0, "p42\nfcwd\nn/\n", "", "empty"),
        (0, "p42\nf12\nn\nf31\nn/Users/me/Replays/game.SC2Replay\n", "", "loaded"),  # a nameless descriptor
        (0, "p42\nfcwd\nn/\n", "lsof: WARNING: can't stat()", "failed"),  # maybe incomplete
        (0, REPLAY_OUT, "lsof: WARNING: can't stat()", "loaded"),
        (1, "", "", "failed"),  # the process is gone, or lsof failed
        (0, "fcwd\nn/\n", "", "failed"),  # no process record
        (0, "p43\nfcwd\nn/\n", "", "failed"),  # another process
        (0, "p42\nx??\n", "", "failed"),  # malformed
    ],
)
def test_lsof_answers(code, out, err, kind):
    probe = classify_lsof(42, code, out, err)
    assert probe.kind == kind
    if kind == "loaded":
        assert probe.path == Path("/Users/me/Replays/game.SC2Replay")


@pytest.mark.parametrize(
    "lines, expected",
    [
        (["Replay Desync!"], True),
        (["Replay", "Desync!"], True),  # split across lines
        (["REPLAY  DESYNC"], True),
        (["ReplayDesync!"], True),
        (["Replay Desync"], True),
        (["Options", "Load", "Quit Replay"], False),  # the dialog's buttons alone
        (["Replay Complete"], False),
        (["0:03 > 8:51", "Seeking"], False),  # a frozen clock alone
        ([], False),
    ],
)
def test_desync_title(lines, expected):
    assert is_replay_desync(lines) is expected
