"""ReplayViewer when SC2 changes hands, stops, desyncs or lacks permissions (simulated SC2).

A replay plays only in the build that recorded it. Opening one from an older build makes
SC2 hand it to that version: no process for a moment, a new one, its window, then the file.
That version exits when its replay is quit, and the current one may come back at login.
"""

from pathlib import Path

import pytest

from sc_analyzer.viewer import (
    MapBounds, MissingPermissionError, Moment, NeedsLoginError, NotRunningError, PlaybackStalledError,
    ReplayDesyncError, ReplayToView, ReplayViewer, ViewerError,
)
from sc_analyzer.viewer.client import ClientProbe, FileProbe, WindowLostError
from sc_analyzer.viewer.replay_viewer import HANDOFF_S, OPEN_TIMEOUT_S, sidecar
from tests.fake_sc2 import FakeSc2

BOUNDS = MapBounds(20, 26, 158, 164)
GAME = Path("/replays/game.SC2Replay")
OTHER = Path("/replays/other.SC2Replay")
OLD, NEW = 98310, 98745


def target(build: int | None = NEW, length: int = 600) -> ReplayToView:
    return ReplayToView(GAME, "ab" * 32, length, "maphash", build)


def viewer(sc2: FakeSc2, tmp_path: Path) -> ReplayViewer:
    return ReplayViewer(sc2, tmp_path / "shots", bounds_for=lambda h: BOUNDS)


def opens(sc2: FakeSc2) -> int:
    return sum(1 for i in sc2.inputs if i[0] == "open")


def old_client_showing(after_exit=None) -> FakeSc2:
    """The older SC2 swapped in for OTHER; it exits when its replay is quit."""
    sc2 = FakeSc2(length=600, showing=OTHER, pid=101, build=OLD)
    sc2.quit_exits, sc2.after_exit = True, after_exit
    return sc2


# --- SC2 handing a replay to another version of itself ---


def test_an_old_replay_waits_out_the_handoff_and_plays_through(tmp_path):
    sc2 = FakeSc2(length=600)
    sc2.replay_builds[GAME] = OLD
    result = viewer(sc2, tmp_path).view(target(OLD), [Moment(60)])
    assert result.status == "fast-forwarding"
    assert (sc2.pid, sc2.build, sc2.loaded) == (101, OLD, GAME)
    assert opens(sc2) == 1  # not sent again into the gap
    assert [i[0] for i in sc2.inputs] == ["open", "click"]  # nothing sent until the new SC2 showed the replay
    assert sc2.focus_calls[-1] is False  # no `open -a` for an SC2 that's taking over


def test_the_old_version_exiting_and_the_current_one_at_login(tmp_path):
    sc2 = old_client_showing(after_exit=(6.0, 300, NEW))
    with pytest.raises(NeedsLoginError, match="previous replay closed") as e:
        viewer(sc2, tmp_path).view(target(NEW), [Moment(60)])
    assert "wasn't sent" in str(e.value)
    assert sc2.opened == [] and sc2.t < OPEN_TIMEOUT_S


def test_the_old_version_exiting_for_good(tmp_path):
    sc2 = old_client_showing()
    with pytest.raises(NotRunningError, match="exited") as e:
        viewer(sc2, tmp_path).view(target(NEW), [Moment(60)])
    assert "Battle.net" in str(e.value)
    assert sc2.opened == [] and sc2.t <= OPEN_TIMEOUT_S + 1  # one budget, not one per phase


def current_back_at_menus(sc2: FakeSc2, at: float) -> None:
    sc2.at(at, lambda: (setattr(sc2, "pid", 300), setattr(sc2, "build", NEW), setattr(sc2, "is_running", True),
                        setattr(sc2, "quit_exits", False)))


def test_a_replacement_at_its_menus_is_used(tmp_path):
    sc2 = old_client_showing()
    current_back_at_menus(sc2, 6.0)
    result = viewer(sc2, tmp_path).view(target(NEW), [Moment(60)])
    assert result.status == "fast-forwarding" and sc2.loaded == GAME and sc2.pid == 300 and opens(sc2) == 1


def test_a_late_replacement_menu_stops_before_sending(tmp_path):
    sc2 = old_client_showing()
    current_back_at_menus(sc2, 70.0)
    with pytest.raises(ViewerError, match="too little of this call's time"):
        viewer(sc2, tmp_path).view(target(NEW), [Moment(60)])
    assert sc2.opened == [] and sc2.loaded is None


def test_a_late_load_stops_without_clicking_and_the_next_call_continues(tmp_path):
    sc2 = FakeSc2(length=600)
    sc2.replay_builds[GAME] = OLD
    sc2.handoff = (3.0, 4.0, 84.0)  # the file shows ~91 s after the open: past the budget
    v = viewer(sc2, tmp_path)
    with pytest.raises(ViewerError, match="didn't show the replay"):
        v.view(target(OLD), [Moment(60)])
    assert opens(sc2) == 1 and sc2.t <= OPEN_TIMEOUT_S + 2
    sc2.handoff = (0, 0, 0)
    sc2.sleep(5)  # it loads meanwhile
    assert sc2.loaded == GAME
    result = v.view(target(OLD), [Moment(60)])
    assert result.status == "fast-forwarding" and opens(sc2) == 1  # same file: not quit or opened again


def test_loaded_with_no_time_left_for_the_play_through(tmp_path):
    sc2 = FakeSc2(length=600)
    sc2.replay_builds[GAME] = OLD
    sc2.handoff = (3.0, 4.0, 81.0)  # shows at ~88 s: loaded, but the play-through can't start in time
    sc2.ignore_clicks = 5
    v = viewer(sc2, tmp_path)
    with pytest.raises(ViewerError, match="The replay is loaded. Call view_replay again"):
        v.view(target(OLD), [Moment(60)])
    assert sc2.t <= OPEN_TIMEOUT_S + 1
    clicks = sum(1 for i in sc2.inputs if i[0] == "click")
    assert 1 <= clicks <= 2  # none after the budget ran out
    sc2.ignore_clicks = 0
    assert v.view(target(OLD), [Moment(60)]).status == "fast-forwarding" and opens(sc2) == 1


def test_a_window_that_never_shows(tmp_path):
    sc2 = FakeSc2(length=600)
    sc2.replay_builds[GAME] = OLD
    sc2.handoff = (3.0, 500.0, 0.0)
    with pytest.raises(ViewerError, match="without a window") as e:
        viewer(sc2, tmp_path).view(target(OLD), [Moment(60)])
    assert not isinstance(e.value, NotRunningError) and "prompt" in str(e.value)
    assert opens(sc2) == 1


def test_a_cross_build_open_is_never_sent_again(tmp_path):
    sc2 = FakeSc2(length=600)
    sc2.drop_opens = 1  # nothing happens: SC2 may be asking whether to load the old version
    with pytest.raises(ViewerError, match="prompt"):
        viewer(sc2, tmp_path).view(target(OLD), [Moment(60)])
    assert opens(sc2) == 1


def test_a_window_gap_disables_the_dropped_open_retry(tmp_path):
    sc2 = FakeSc2(length=600)
    sc2.drop_opens = 1
    sc2.at(1, lambda: setattr(sc2, "window_visible", False))
    sc2.at(3, lambda: setattr(sc2, "window_visible", True))
    with pytest.raises(ViewerError, match="didn't show the replay"):
        viewer(sc2, tmp_path).view(target(), [Moment(60)])
    assert opens(sc2) == 1


def test_a_dropped_open_is_sent_again_with_an_unknown_build(tmp_path):
    sc2 = FakeSc2(length=600, showing=OTHER, build=None)
    sc2.drop_opens = 1
    assert viewer(sc2, tmp_path).view(target(OLD), [Moment(60)]).status == "fast-forwarding"
    assert opens(sc2) == 2


def test_the_wrong_replay_loading_is_not_accepted(tmp_path):
    sc2 = FakeSc2(length=600)
    real = sc2._load
    sc2._load = lambda path: real(OTHER)  # e.g. another request got there first
    with pytest.raises(ViewerError, match="another replay open"):
        viewer(sc2, tmp_path).view(target(), [Moment(60)])
    assert opens(sc2) == 1 and sc2.timeline_clicks == 0  # its busy panel wasn't taken for ours


def test_the_wrong_build_is_not_accepted(tmp_path):
    sc2 = FakeSc2(length=600)  # loads the 98310 replay in itself, without switching
    with pytest.raises(ViewerError, match="build 98745, but it's from build 98310"):
        viewer(sc2, tmp_path).view(target(OLD), [Moment(60)])
    assert opens(sc2) == 1 and sc2.timeline_clicks == 0


def test_overlapping_processes_are_waited_out(tmp_path):
    sc2 = FakeSc2(length=600)
    sc2.replay_builds[GAME] = OLD
    v = viewer(sc2, tmp_path)
    send = sc2.open_replay

    def send_then_overlap(path, client) -> None:
        send(path, client)
        sc2.client_probes = [ClientProbe("ambiguous", detail="several StarCraft II processes: 100, 101")] * 6

    sc2.open_replay = send_then_overlap
    assert v.view(target(OLD), [Moment(60)]).status == "fast-forwarding" and opens(sc2) == 1


def test_a_window_lost_between_screenshot_and_reading_it_is_waited_out(tmp_path):
    sc2 = FakeSc2(length=600)
    read, failed = sc2.text_boxes, []

    def loses_once(frame):
        if sc2.loaded is not None and not failed:
            failed.append(1)
            raise WindowLostError("went away while its text was read")
        return read(frame)

    sc2.text_boxes = loses_once
    assert viewer(sc2, tmp_path).view(target(), [Moment(60)]).status == "fast-forwarding"
    assert failed and opens(sc2) == 1


def test_a_genuine_screenshot_error_is_reported(tmp_path):
    sc2 = FakeSc2(length=600)

    def broken(path, client):
        raise RuntimeError("Screenshot failed: could not create image")

    sc2.capture = broken
    with pytest.raises(RuntimeError, match="Screenshot failed"):
        viewer(sc2, tmp_path).view(target(), [Moment(60)])
    assert sc2.opened == []


def test_sc2_closing_mid_moment_is_explained(tmp_path):
    sc2 = FakeSc2(length=600)
    v = viewer(sc2, tmp_path)
    first = v.view(target(), [Moment(60)])
    sc2.sleep(first.ready_in_s)
    sc2.at(sc2.t + 1, lambda: setattr(sc2, "is_running", False))
    with pytest.raises(NotRunningError, match="closed while the viewer was using it"):
        v.view(target(), [Moment(300)])


# --- probes that can't tell ---


@pytest.mark.parametrize("probe", [ClientProbe("failed", detail="pgrep exited 3"), ClientProbe("ambiguous", detail="several")])
def test_an_unclear_process_probe_sends_nothing(tmp_path, probe):
    sc2 = FakeSc2(length=600)
    sc2.client_probes = [probe]
    with pytest.raises(ViewerError) as e:
        viewer(sc2, tmp_path).view(target(), [Moment(60)])
    assert not isinstance(e.value, NotRunningError)
    assert sc2.inputs == [] and sc2.focused == 0


@pytest.mark.parametrize("probe", [FileProbe("failed", detail="lsof exited 1"), FileProbe("ambiguous", detail="two")])
def test_an_unreadable_file_list_never_opens(tmp_path, probe):
    sc2 = FakeSc2(length=600)
    sc2.file_probes = [probe]
    with pytest.raises(ViewerError, match="nothing was sent"):
        viewer(sc2, tmp_path).view(target(), [Moment(60)])
    assert sc2.inputs == [] and sc2.focused == 0


# --- permissions ---


def test_no_screen_recording_takes_no_screenshot_and_sends_nothing(tmp_path):
    sc2 = FakeSc2(length=600)
    sc2.perms["screen_recording"] = False  # its captures would come back blank
    with pytest.raises(MissingPermissionError, match="Screen Recording") as e:
        viewer(sc2, tmp_path).view(target(), [Moment(60)])
    assert "Privacy & Security" in str(e.value)
    assert sc2.scratch == [] and sc2.captured == [] and sc2.inputs == [] and sc2.focused == 0


def test_no_accessibility_sends_nothing(tmp_path):
    sc2 = FakeSc2(length=600, showing=OTHER)
    sc2.perms["accessibility"] = False
    with pytest.raises(MissingPermissionError, match="Accessibility"):
        viewer(sc2, tmp_path).view(target(), [Moment(60)])
    assert sc2.inputs == [] and sc2.loaded == OTHER


def test_cached_shots_need_neither_sc2_nor_permissions(tmp_path):
    sc2 = FakeSc2(length=600)
    v = viewer(sc2, tmp_path)
    first = v.view(target(), [Moment(60)])
    sc2.sleep(first.ready_in_s)
    v.view(target(), [Moment(300, (100, 100))])
    sc2.is_running = False
    sc2.perms = {"screen_recording": False, "accessibility": False}
    again = v.view(target(), [Moment(300, (100, 100))])
    assert again.status == "ready" and again.shots[0].reused


def test_status_without_screen_recording_reports_process_facts(tmp_path):
    sc2 = FakeSc2(length=600, showing=OTHER)
    sc2.perms["screen_recording"] = False
    status = viewer(sc2, tmp_path).status()
    assert status.running and status.replay == OTHER and status.state == "replay" and status.client_build == NEW
    assert dict(status.permissions)["screen_recording"] is False
    assert sc2.scratch == []


# --- "Replay Desync!" ---


def played_through(sc2: FakeSc2, v: ReplayViewer, replay: ReplayToView) -> None:
    first = v.view(replay, [Moment(60)])
    assert first.status == "fast-forwarding"
    sc2.sleep(first.ready_in_s)


def test_a_desync_while_opening_stops_the_retries(tmp_path):
    sc2 = FakeSc2(length=600)
    sc2.desync_on_open = True
    v = viewer(sc2, tmp_path)
    with pytest.raises(ReplayDesyncError, match="Replay Desync"):
        v.view(target(), [Moment(60)])
    with pytest.raises(ReplayDesyncError):  # again, not "fast-forwarding" with a fresh estimate
        v.view(target(), [Moment(60)])
    assert sc2.loaded == GAME and sc2.keys == [] and opens(sc2) == 1  # never dismissed


def test_a_desync_during_the_play_through(tmp_path):
    sc2 = FakeSc2(length=600)
    v = viewer(sc2, tmp_path)
    assert v.view(target(), [Moment(60)]).status == "fast-forwarding"
    sc2.sleep(10)
    sc2.desync = True
    inputs = list(sc2.inputs)
    with pytest.raises(ReplayDesyncError):
        v.view(target(), [Moment(60)])
    assert sc2.inputs == inputs


def test_a_desync_during_a_jump(tmp_path):
    sc2 = FakeSc2(length=600)
    v = viewer(sc2, tmp_path)
    played_through(sc2, v, target())
    sc2.at(sc2.t + 0.5, lambda: setattr(sc2, "desync", True))
    with pytest.raises(ReplayDesyncError):
        v.view(target(), [Moment(120, (100, 100))])
    assert not list((tmp_path / "shots").rglob("02m00s*"))


def test_a_desync_while_playing_forward(tmp_path):
    sc2 = FakeSc2(length=600)
    v = viewer(sc2, tmp_path)
    played_through(sc2, v, target())
    v.view(target(), [Moment(300)])
    sc2.at(sc2.t + 6, lambda: setattr(sc2, "desync", True))  # while it plays from 5:00 to 5:20
    with pytest.raises(ReplayDesyncError):
        v.view(target(), [Moment(320, (100, 100))])


def test_a_desynced_final_frame_leaves_the_cache_alone(tmp_path):
    sc2 = FakeSc2(length=600)
    v = viewer(sc2, tmp_path)
    played_through(sc2, v, target())
    capture = sc2.capture

    def desync_at_the_shot(path, client):
        if not path.name.startswith("_"):
            sc2.desync = True
        return capture(path, client)

    sc2.capture = desync_at_the_shot
    with pytest.raises(ReplayDesyncError):
        v.view(target(), [Moment(300, (100, 100))])
    folder = tmp_path / "shots" / ("ab" * 8)
    assert not [p for p in folder.iterdir() if p.name.startswith("05m00s")]  # no picture, sidecar or staging file


def test_a_desynced_replay_is_quit_from_its_dialog_to_open_another(tmp_path):
    sc2 = FakeSc2(length=600, showing=OTHER)
    sc2.desync = True
    result = viewer(sc2, tmp_path).view(target(), [Moment(60)])
    assert result.status == "fast-forwarding" and sc2.loaded == GAME
    assert sc2.keys == []  # clicked Quit Replay on the dialog: no F10 or Esc


def test_a_desync_dialog_without_a_readable_quit_button_is_left_alone(tmp_path):
    sc2 = FakeSc2(length=600, showing=OTHER)
    sc2.desync, sc2.desync_quit_button = True, False
    with pytest.raises(ReplayDesyncError, match="click Quit Replay on that dialog"):
        viewer(sc2, tmp_path).view(target(), [Moment(60)])
    assert sc2.inputs == [] and sc2.loaded == OTHER


def test_close_quits_a_desynced_replay_from_its_dialog(tmp_path):
    sc2 = FakeSc2(length=600, showing=OTHER)
    sc2.desync = True
    result = viewer(sc2, tmp_path).close()
    assert (result.closed, result.state) == (OTHER, "menu") and sc2.keys == []


def test_close_leaves_a_desync_dialog_it_cant_read(tmp_path):
    sc2 = FakeSc2(length=600, showing=OTHER)
    sc2.desync, sc2.desync_quit_button = True, False
    with pytest.raises(ReplayDesyncError):
        viewer(sc2, tmp_path).close()
    assert sc2.inputs == []


def test_status_reports_a_desync_not_a_seek(tmp_path):
    sc2 = FakeSc2(length=600, showing=OTHER)
    sc2.desync, sc2.seek_target = True, 531
    status = viewer(sc2, tmp_path).status()
    assert status.state == "desync" and status.panel is None and status.replay == OTHER
    assert sc2.inputs == [] and sc2.focused == 0


# --- a stuck clock without a dialog that could be read ---


def test_a_clock_that_stopped_is_reported_after_a_while(tmp_path):
    sc2 = FakeSc2(length=600)
    v = viewer(sc2, tmp_path)
    assert v.view(target(), [Moment(60)]).status == "fast-forwarding"
    sc2.frozen = True
    assert v.view(target(), [Moment(60)]).status == "fast-forwarding"  # not yet
    sc2.sleep(50)
    with pytest.raises(PlaybackStalledError, match="stuck"):
        v.view(target(), [Moment(60)])


def test_a_slow_seek_that_moves_isnt_a_stall(tmp_path):
    sc2 = FakeSc2(length=3000)  # a 50-minute game: over 6 minutes of fast-forwarding
    v = viewer(sc2, tmp_path)
    replay = target(length=3000)
    for _ in range(5):
        result = v.view(replay, [Moment(60)])
        assert result.status == "fast-forwarding"
        sc2.sleep(50)


def test_a_paused_replay_isnt_a_stall(tmp_path):
    sc2 = FakeSc2(length=600)
    v = viewer(sc2, tmp_path)
    played_through(sc2, v, target())
    for _ in range(3):
        assert v.view(target(), [Moment(300)]).status == "ready"
        sc2.sleep(60)


# --- closing, and what SC2 does then ---


def test_close_on_the_old_version_reports_it_exited(tmp_path):
    sc2 = old_client_showing()
    result = viewer(sc2, tmp_path).close()
    assert (result.closed, result.running, result.state) == (OTHER, False, "stopped")


def test_close_on_the_old_version_reports_the_login_screen(tmp_path):
    sc2 = old_client_showing(after_exit=(6.0, 300, NEW))
    result = viewer(sc2, tmp_path).close()
    assert (result.closed, result.running, result.state) == (OTHER, True, "login")


def test_close_without_sc2(tmp_path):
    result = viewer(FakeSc2(length=600, running=False), tmp_path).close()
    assert (result.closed, result.running, result.state) == (None, False, "stopped")


def test_close_that_cant_confirm_raises(tmp_path):
    sc2 = FakeSc2(length=600, showing=OTHER)
    click = sc2.click
    sc2.click = lambda x, y, client: sc2.inputs.append(("click", x, y)) if sc2.menu_open else click(x, y, client)
    with pytest.raises(ViewerError, match="didn't leave the replay"):
        viewer(sc2, tmp_path).close()


def quit_clicks(sc2: FakeSc2) -> int:
    return sum(1 for i in sc2.inputs if i[0] == "click")


def test_an_ignored_quit_click_is_repeated_when_switching(tmp_path):
    sc2 = FakeSc2(length=600, showing=OTHER)
    sc2.ignore_quit_clicks = 1
    result = viewer(sc2, tmp_path).view(target(), [Moment(60)])
    assert result.status == "fast-forwarding" and sc2.loaded == GAME
    before_open = sc2.inputs[:sc2.inputs.index(("open", GAME))]
    assert [i[0] for i in before_open] == ["key", "click", "click"]  # the menu isn't toggled again
    assert opens(sc2) == 1


@pytest.mark.parametrize("desync", [False, True])
def test_ignored_quit_clicks_are_repeated_when_closing(tmp_path, desync):
    sc2 = FakeSc2(length=600, showing=OTHER)
    sc2.desync, sc2.ignore_quit_clicks = desync, 2
    result = viewer(sc2, tmp_path).close()
    assert (result.closed, result.state) == (OTHER, "menu") and quit_clicks(sc2) == 3


@pytest.mark.parametrize("act", [lambda v: v.close(), lambda v: v.view(target(), [Moment(60)])])
def test_quit_clicks_are_limited_and_the_rest_left_to_computer_use(tmp_path, act):
    sc2 = FakeSc2(length=600, showing=OTHER)
    sc2.ignore_quit_clicks = 99
    with pytest.raises(ViewerError, match="didn't leave the replay.*Quit Replay.*computer use.*else ask the user"):
        act(viewer(sc2, tmp_path))
    assert quit_clicks(sc2) == 3 and sc2.loaded == OTHER and opens(sc2) == 0


def test_an_unanswered_version_prompt_is_left_to_computer_use(tmp_path):
    sc2 = FakeSc2(length=600)
    sc2.open_replay = lambda path, client: sc2.inputs.append(("open", path))  # nothing loads until it's answered
    with pytest.raises(ViewerError, match="load an older version.*computer use.*else ask the user"):
        viewer(sc2, tmp_path).view(target(OLD), [Moment(60)])
    assert opens(sc2) == 1


@pytest.mark.parametrize("slow", ["button gone", "file released"])
def test_a_slow_quit_is_not_clicked_again(tmp_path, slow):
    """SC2 took the click but needs a while: without the button, or without the file, never click."""
    sc2 = FakeSc2(length=600, showing=OTHER)
    lines = sc2._lines

    def click(x, y, client):
        sc2.inputs.append(("click", x, y))
        if slow == "button gone":
            sc2.menu_open = False
            sc2.at(sc2.t + 10, sc2._quit)
        else:
            stale = lines()  # the menu stays drawn after the file closes
            sc2.loaded, sc2._lines = None, lambda: stale
            sc2.at(sc2.t + 10, lambda: setattr(sc2, "_lines", lines))

    sc2.click = click
    result = viewer(sc2, tmp_path).close()
    assert (result.closed, result.state) == (OTHER, "menu") and quit_clicks(sc2) == 1


# --- status before opening another replay ---


def test_status_warns_when_the_builds_differ(tmp_path):
    sc2 = FakeSc2(length=600, showing=OTHER)
    status = viewer(sc2, tmp_path).status(GAME, OLD)
    assert status.target == GAME and status.target_build == OLD
    assert "build 98310" in status.warning and "login" in status.warning


def test_status_warns_when_leaving_a_swapped_in_version(tmp_path):
    sc2 = FakeSc2(length=600)
    sc2.replay_builds[OTHER] = OLD
    v = viewer(sc2, tmp_path)
    v.view(ReplayToView(OTHER, "cd" * 32, 600, "maphash", OLD), [Moment(60)])
    status = v.status(GAME, OLD)  # same build, but this SC2 took over for OTHER
    assert status.client_build == OLD and "swapped in" in status.warning


def test_status_warns_about_the_replay_being_left_when_going_back_to_a_current_one(tmp_path):
    sc2 = FakeSc2(length=600)
    sc2.replay_builds[OTHER] = OLD
    v = viewer(sc2, tmp_path)
    v.view(ReplayToView(OTHER, "cd" * 32, 600, "maphash", OLD), [Moment(60)])
    current = v.status(GAME, NEW).warning
    assert "before this one can be opened" in current and "switch versions" not in current
    third = v.status(GAME, 98000).warning  # neither the version running nor the one that comes back
    assert "before this one can be opened" in third and "build 98000" in third


def test_status_recognizes_an_older_client_it_didnt_see_start(tmp_path):
    warning = viewer(old_client_showing(), tmp_path).status(GAME, NEW).warning  # e.g. after a server restart
    assert "seems to have been swapped in" in warning and "before this one can be opened" in warning


def test_status_gives_no_warning_for_the_replay_showing(tmp_path):
    sc2 = FakeSc2(length=600, showing=GAME)
    assert viewer(sc2, tmp_path).status(GAME, NEW).warning is None


def test_status_after_a_normal_switch_has_no_warning(tmp_path):
    sc2 = FakeSc2(length=600)
    v = viewer(sc2, tmp_path)
    v.view(target(), [Moment(60)])  # opened from the menus: this SC2 started normally
    assert v.status(OTHER, NEW).warning is None


def test_status_with_unknown_provenance_is_cautious(tmp_path):
    sc2 = FakeSc2(length=600, showing=OTHER)  # e.g. after a server restart
    warning = viewer(sc2, tmp_path).status(GAME, NEW).warning
    assert warning is not None and "may" in warning


def test_status_reads_the_menus_and_login(tmp_path):
    assert viewer(FakeSc2(length=600), tmp_path).status().state == "menu"
    assert viewer(FakeSc2(length=600, login=True), tmp_path).status().state == "login"
    assert viewer(FakeSc2(length=600, running=False), tmp_path).status().state == "stopped"


def test_status_when_the_process_probe_fails(tmp_path):
    sc2 = FakeSc2(length=600)
    sc2.client_probes = [ClientProbe("failed", detail="pgrep exited 3")]
    status = viewer(sc2, tmp_path).status()
    assert status.running is None and status.state == "unknown" and "pgrep" in status.detail


def test_a_reusable_shot_replaces_an_older_one_only_once_validated(tmp_path):
    sc2 = FakeSc2(length=600)
    v = viewer(sc2, tmp_path)
    played_through(sc2, v, target())
    (shot,) = v.view(target(), [Moment(300, (100, 100))]).shots
    assert sidecar(shot.screenshot).is_file()
    assert not [p for p in shot.screenshot.parent.iterdir() if "staging" in p.name]


@pytest.mark.parametrize("handoff", [(2, 91, 1), (2, 2, 90)])
def test_retry_waits_for_late_window_or_file_without_resending(tmp_path, handoff):
    sc2 = FakeSc2(length=600)
    sc2.replay_builds[GAME] = OLD
    sc2.handoff = handoff
    v = viewer(sc2, tmp_path)
    with pytest.raises(ViewerError, match="didn't show"):
        v.view(target(OLD), [Moment(60)])
    assert sc2.loaded is None
    assert v.view(target(OLD), [Moment(60)]).status == "fast-forwarding"
    assert sc2.focus_calls == [True, False] and opens(sc2) == 1


def test_retry_while_prompt_is_visible_only_observes(tmp_path):
    sc2 = FakeSc2(length=600)
    sc2.drop_opens = 1
    sc2.at(1, lambda: setattr(sc2, "_lines", lambda: []))
    v = viewer(sc2, tmp_path)
    for _ in range(2):
        with pytest.raises(ViewerError, match="prompt"):
            v.view(target(OLD), [Moment(60)])
    assert sc2.focus_calls == [True] and opens(sc2) == 1


def test_initial_prompt_is_not_a_menu(tmp_path):
    sc2 = FakeSc2(length=600)
    sc2._lines = lambda: []
    with pytest.raises(ViewerError, match="prompt"):
        viewer(sc2, tmp_path).view(target(), [Moment(60)])
    assert not sc2.inputs


def test_window_loss_after_handoff_is_not_a_second_handoff(tmp_path):
    sc2 = FakeSc2(length=600)
    sc2.replay_builds[GAME] = OLD
    sc2.at(12.2, lambda: setattr(sc2, "window_visible", False))
    with pytest.raises(ViewerError, match="window went away"):
        viewer(sc2, tmp_path).view(target(OLD), [Moment(60)])


def test_unvalidated_capture_cannot_be_exported(tmp_path):
    from sc_analyzer.viewer.export import export_images

    sc2 = FakeSc2(length=600)
    v = viewer(sc2, tmp_path)
    played_through(sc2, v, target())
    v.view(target(), [Moment(300)])
    with pytest.raises(ValueError, match="view_replay returned"):
        export_images([str(sc2.captured[-1])], tmp_path / "out", v.shots_dir)


def test_stall_confirmation_can_observe_a_finished_seek(tmp_path):
    sc2 = FakeSc2(length=600)
    v = viewer(sc2, tmp_path)
    v.view(target(), [Moment(60)])
    sc2.frozen = True
    sc2.sleep(50)

    def finish():
        sc2.frozen = False
        sc2.seek_target = None
        sc2.playing = False
        sc2.game = sc2.played_to = 595

    sc2.at(sc2.t + 1, finish)
    assert v.view(target(), [Moment(60)]).status == "ready"


def prompted(sc2: FakeSc2, tmp_path: Path) -> ReplayViewer:
    """A call that sent an older replay and ran out of time on SC2's prompt, over its menus."""
    sc2.replay_builds[GAME] = OLD
    send = sc2.open_replay
    sc2.open_replay = lambda path, client: sc2.inputs.append(("open", path))  # only the prompt shows
    v = viewer(sc2, tmp_path)
    with pytest.raises(ViewerError, match="prompt"):
        v.view(target(OLD), [Moment(60)])
    sc2.open_replay = send
    return v


@pytest.mark.parametrize("lingers", [0, 5, 15])
@pytest.mark.parametrize("gap", [3, 15])
def test_a_retry_right_after_accepting_the_prompt_waits_for_the_switch(tmp_path, lingers, gap):
    sc2 = FakeSc2(length=600)
    v = prompted(sc2, tmp_path)
    sc2.handoff = (gap, 4.0, 5.0)
    if lingers:
        sc2.at(sc2.t + lingers, lambda: sc2._hand_off(GAME, OLD))  # at its menus meanwhile
    else:
        sc2._hand_off(GAME, OLD)  # no SC2 from the start
    assert v.view(target(OLD), [Moment(60)]).status == "fast-forwarding"
    assert (sc2.build, sc2.loaded) == (OLD, GAME) and opens(sc2) == 1


def test_a_prompt_accepted_after_the_retry_reported_it_is_not_sent_again(tmp_path):
    sc2 = FakeSc2(length=600)
    v = prompted(sc2, tmp_path)
    with pytest.raises(ViewerError, match="still at its menus"):
        v.view(target(OLD), [Moment(60)])
    sc2._hand_off(GAME, OLD)
    assert v.view(target(OLD), [Moment(60)]).status == "fast-forwarding" and opens(sc2) == 1


def test_a_prompt_accepted_at_the_end_of_the_call_is_still_a_switch(tmp_path):
    sc2 = FakeSc2(length=600)
    sc2.replay_builds[GAME] = OLD
    send = sc2.open_replay
    sc2.open_replay = lambda path, client: sc2.at(sc2.t + 85, lambda: send(path, client))
    sc2.handoff = (10.0, 4.0, 5.0)
    v = viewer(sc2, tmp_path)
    with pytest.raises(ViewerError, match="may be switching") as e:
        v.view(target(OLD), [Moment(60)])
    assert not isinstance(e.value, NotRunningError)
    assert v.view(target(OLD), [Moment(60)]).status == "fast-forwarding" and opens(sc2) == 1


def test_a_retry_after_sc2_exited_says_so(tmp_path):
    sc2 = FakeSc2(length=600)
    v = prompted(sc2, tmp_path)
    before = sc2.t
    sc2.is_running = False
    with pytest.raises(NotRunningError, match="isn't running"):
        v.view(target(OLD), [Moment(60)])
    assert sc2.t - before <= HANDOFF_S + 1 and opens(sc2) == 1


@pytest.mark.parametrize("restarted", [False, True])
def test_a_declined_prompt_is_reported_then_sent_again(tmp_path, restarted):
    sc2 = FakeSc2(length=600)
    v = prompted(sc2, tmp_path)
    before = sc2.t
    with pytest.raises(ViewerError, match="still at its menus.*computer use"):
        v.view(target(OLD), [Moment(60)])
    assert sc2.t - before <= HANDOFF_S + 1 and opens(sc2) == 1
    if restarted:
        sc2.pid = 205
    assert v.view(target(OLD), [Moment(60)]).status == "fast-forwarding" and opens(sc2) == 2


def test_restart_at_login_does_not_mark_the_current_build_as_swapped(tmp_path):
    sc2 = FakeSc2(length=600)
    sc2.drop_opens = 1
    v = viewer(sc2, tmp_path)
    with pytest.raises(ViewerError, match="prompt"):
        v.view(target(OLD), [Moment(60)])
    sc2.pid, sc2.login = 205, True
    with pytest.raises(NeedsLoginError):
        v.view(target(OLD), [Moment(60)])
    sc2.login = False
    assert v.view(target(), [Moment(60)]).status == "fast-forwarding"
    assert v.status(OTHER, NEW).warning is None
