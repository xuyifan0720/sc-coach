"""ReplayViewer against a simulated StarCraft II (no game, no macOS calls)."""

import json
from pathlib import Path

import pytest

from sc_analyzer.viewer import (
    MapBounds, Moment, NeedsLoginError, NotRunningError, ReplayToView, ReplayViewer, ViewerError,
)
from sc_analyzer.viewer.layout import Layout
from sc_analyzer.viewer.replay_viewer import SEEK_SPEED, sidecar
from tests.fake_sc2 import WINDOW, FakeSc2

BOUNDS = MapBounds(20, 26, 158, 164)


def target(length: int = 600) -> ReplayToView:
    return ReplayToView(Path("/replays/game.SC2Replay"), "ab" * 32, length, "maphash")


def viewer(sc2: FakeSc2, tmp_path: Path) -> ReplayViewer:
    return ReplayViewer(sc2, tmp_path / "shots", bounds_for=lambda h: BOUNDS)


def played_through(sc2: FakeSc2, v: ReplayViewer, replay: ReplayToView) -> None:
    """First call opens the replay and starts the play-through; let it finish."""
    first = v.view(replay, [Moment(60)])
    assert first.status == "fast-forwarding"
    sc2.sleep(first.ready_in_s)


def test_first_call_opens_the_replay_and_fast_forwards(tmp_path):
    sc2 = FakeSc2(length=600)
    result = viewer(sc2, tmp_path).view(target(), [Moment(300, (116, 58))])
    assert sc2.opened == [Path("/replays/game.SC2Replay")]
    assert result.status == "fast-forwarding"
    assert result.shots == ()
    assert sc2.seek_target is not None and sc2.seek_target > 590  # sent to the end
    assert result.ready_in_s == pytest.approx((sc2.seek_target - result.at_seconds) / SEEK_SPEED + 5, abs=1)


def test_still_fast_forwarding_reports_progress_without_reopening(tmp_path):
    sc2, replay = FakeSc2(length=600), target()
    v = viewer(sc2, tmp_path)
    v.view(replay, [Moment(60)])
    sc2.sleep(10)
    again = v.view(replay, [Moment(60)])
    assert again.status == "fast-forwarding" and again.at_seconds > 60
    assert len(sc2.opened) == 1


def test_moments_are_visited_in_time_order_and_paused_on_the_second(tmp_path):
    sc2, replay = FakeSc2(length=600), target()
    v = viewer(sc2, tmp_path)
    played_through(sc2, v, replay)
    moments = [Moment(400, (116, 58), "fight"), Moment(120, (36, 42), "main"), Moment(250)]
    result = v.view(replay, moments)

    assert result.status == "ready"
    assert [s.moment for s in result.shots] == moments  # same order as asked
    assert [s.shown_seconds for s in result.shots] == [400, 120, 250]
    assert all(s.screenshot.is_file() and s.minimap.is_file() for s in result.shots)
    assert not sc2.playing and int(sc2.game) == 400  # last visited, paused
    layout = Layout(WINDOW)
    assert sc2.camera_clicks == [  # in time order: 120 then 400; no click for the camera-less moment
        pytest.approx(layout.minimap_point(36, 42, BOUNDS)),
        pytest.approx(layout.minimap_point(116, 58, BOUNDS)),
    ]


def test_landing_late_aims_earlier(tmp_path):
    sc2, replay = FakeSc2(length=600, click_error_s=+8), target()  # clicks land after the aim
    v = viewer(sc2, tmp_path)
    played_through(sc2, v, replay)
    (shot,) = v.view(replay, [Moment(300)]).shots
    assert shot.shown_seconds == 300


def test_a_moment_next_to_the_current_position(tmp_path):
    # After the play-through SC2 sits near the end: 9:40 is on the slider's handle.
    sc2, replay = FakeSc2(length=600), target()
    v = viewer(sc2, tmp_path)
    played_through(sc2, v, replay)
    (shot,) = v.view(replay, [Moment(580)]).shots
    assert shot.shown_seconds == 580


def test_a_moment_just_ahead_is_reached_by_playing(tmp_path):
    sc2, replay = FakeSc2(length=600), target()
    v = viewer(sc2, tmp_path)
    played_through(sc2, v, replay)
    v.view(replay, [Moment(300)])
    clicks = sc2.timeline_clicks
    (shot,) = v.view(replay, [Moment(320)]).shots
    assert shot.shown_seconds == 320 and sc2.timeline_clicks == clicks


def test_moments_with_a_camera_position_are_reused(tmp_path):
    sc2, replay = FakeSc2(length=600), target()
    v = viewer(sc2, tmp_path)
    played_through(sc2, v, replay)
    first = v.view(replay, [Moment(300, (100, 100), "look")])
    clicks = sc2.timeline_clicks
    again = v.view(replay, [Moment(300, (100, 100), "look")])
    assert again.shots[0].reused and not first.shots[0].reused
    assert again.shots[0].screenshot == first.shots[0].screenshot
    assert sc2.timeline_clicks == clicks  # SC2 wasn't touched


def test_replay_already_open_is_not_reloaded(tmp_path):
    # e.g. after a restart: SC2 still shows the game, played through, so it only
    # needs a short seek from its last checkpoint to the end, not a reload.
    sc2, replay = FakeSc2(length=600), target()
    played_through(sc2, viewer(sc2, tmp_path), replay)
    fresh = viewer(sc2, tmp_path)
    result = fresh.view(replay, [Moment(300)])
    if result.status == "fast-forwarding":  # a short seek from the last checkpoint
        assert result.ready_in_s <= 20
        sc2.sleep(result.ready_in_s)
        result = fresh.view(replay, [Moment(300)])
    assert result.status == "ready" and result.shots[0].shown_seconds == 300
    assert len(sc2.opened) == 1


def test_restart_during_the_play_through_keeps_waiting(tmp_path):
    sc2, replay = FakeSc2(length=600), target()
    viewer(sc2, tmp_path).view(replay, [Moment(60)])
    sc2.sleep(5)
    result = viewer(sc2, tmp_path).view(replay, [Moment(60)])
    assert result.status == "fast-forwarding" and len(sc2.opened) == 1


OTHER = Path("/replays/other.SC2Replay")


def test_another_replay_showing_is_quit_first(tmp_path):
    sc2 = FakeSc2(length=600, showing=OTHER)  # SC2 would ignore our replay while this shows
    result = viewer(sc2, tmp_path).view(target(), [Moment(60)])
    assert result.status == "fast-forwarding"
    assert sc2.loaded == Path("/replays/game.SC2Replay") and sc2.keys == ["f10"]


def test_a_dropped_open_is_sent_again(tmp_path):
    sc2 = FakeSc2(length=600, showing=OTHER)
    sc2.drop_opens = 1
    result = viewer(sc2, tmp_path).view(target(), [Moment(60)])
    assert result.status == "fast-forwarding" and len(sc2.opened) == 2


def test_an_ignored_play_through_click_is_repeated(tmp_path):
    sc2 = FakeSc2(length=600)
    sc2.ignore_clicks = 2
    result = viewer(sc2, tmp_path).view(target(), [Moment(60)])
    assert result.status == "fast-forwarding" and sc2.timeline_clicks == 1


def test_switching_back_plays_through_again(tmp_path):
    sc2, replay = FakeSc2(length=600), target()
    v = viewer(sc2, tmp_path)
    played_through(sc2, v, replay)
    assert v.close().closed == replay.path
    again = v.view(replay, [Moment(300)])  # checkpoints are gone with the replay
    assert again.status == "fast-forwarding" and len(sc2.opened) == 2


def test_close_quits_the_replay_but_not_sc2(tmp_path):
    sc2 = FakeSc2(length=600, showing=OTHER)
    result = viewer(sc2, tmp_path).close()
    assert (result.closed, result.running, result.state) == (OTHER, True, "menu")
    assert sc2.loaded is None and sc2.is_running


def test_close_with_the_menu_already_open(tmp_path):
    sc2 = FakeSc2(length=600, showing=OTHER)
    sc2.menu_open = True
    viewer(sc2, tmp_path).close()
    assert sc2.loaded is None and sc2.keys == []  # F10 would have closed the menu


def test_close_with_nothing_showing_touches_nothing(tmp_path):
    sc2 = FakeSc2(length=600)
    result = viewer(sc2, tmp_path).close()
    assert (result.closed, result.running, result.state) == (None, True, "menu")
    assert sc2.focused == 0 and sc2.keys == []


def test_status_reads_without_touching_sc2(tmp_path):
    sc2 = FakeSc2(length=600, showing=OTHER)
    sc2.game = 125
    status = viewer(sc2, tmp_path).status()
    assert status.running and status.replay == OTHER and status.on_screen
    assert status.panel is not None and (status.panel.now, status.panel.total) == (125, 600)
    assert sc2.focused == 0 and sc2.keys == []


def test_status_when_sc2_isnt_running(tmp_path):
    status = viewer(FakeSc2(length=600, running=False), tmp_path).status()
    assert not status.running and status.replay is None


def test_login_screen(tmp_path):
    sc2 = FakeSc2(length=600, login=True)
    with pytest.raises(NeedsLoginError):
        viewer(sc2, tmp_path).view(target(), [Moment(60)])


def test_doesnt_start_sc2(tmp_path):
    sc2 = FakeSc2(length=600, running=False)
    with pytest.raises(NotRunningError):
        viewer(sc2, tmp_path).view(target(), [Moment(60)])
    assert sc2.opened == []


def test_sc2_quitting_while_the_replay_opens_isnt_restarted(tmp_path):
    sc2 = FakeSc2(length=600)
    def quit_instead(path: Path, client) -> None:
        sc2.opened.append(path)
        sc2.is_running = False
    sc2.open_replay = quit_instead
    with pytest.raises(NotRunningError):
        viewer(sc2, tmp_path).view(target(), [Moment(60)])
    assert len(sc2.opened) == 1  # not sent again: that would start SC2


def test_sc2_quitting_before_the_replay_is_sent_isnt_restarted(tmp_path):
    sc2 = FakeSc2(length=600)
    lookup = sc2.open_replay_file
    def quits_during_lookup(client):
        answer = lookup(client)
        sc2.is_running = False
        return answer
    sc2.open_replay_file = quits_during_lookup
    with pytest.raises(NotRunningError):
        viewer(sc2, tmp_path).view(target(), [Moment(60)])
    assert sc2.opened == []


def test_replays_opening_elsewhere_dont_close_the_one_showing(tmp_path):
    sc2 = FakeSc2(length=600, showing=OTHER, handler="QuickTime Player.app")
    with pytest.raises(ViewerError, match="QuickTime Player.app"):
        viewer(sc2, tmp_path).view(target(), [Moment(60)])
    assert sc2.loaded == OTHER and sc2.opened == [] and sc2.keys == []


def test_handler_is_checked_again_before_a_resend(tmp_path):
    sc2 = FakeSc2(length=600)
    sc2.drop_opens = 1  # the first open is lost, so it's sent again after 25 s
    send = sc2.open_replay
    def send_then_change_handler(path: Path, client) -> None:
        send(path, client)
        sc2.handler = "QuickTime Player.app"
    sc2.open_replay = send_then_change_handler
    with pytest.raises(ViewerError, match="QuickTime Player.app"):
        viewer(sc2, tmp_path).view(target(), [Moment(60)])
    assert len(sc2.opened) == 1


def test_sc2_quitting_during_the_handler_lookup_isnt_restarted(tmp_path):
    sc2 = FakeSc2(length=600)
    calls = 0
    def quits_on_the_second_lookup(path: Path) -> str | None:  # the first is before quitting a replay
        nonlocal calls
        calls += 1
        sc2.is_running = calls < 2
        return None
    sc2.other_replay_handler = quits_on_the_second_lookup
    with pytest.raises(NotRunningError):
        viewer(sc2, tmp_path).view(target(), [Moment(60)])
    assert sc2.opened == []


def test_bad_moments(tmp_path):
    v = viewer(FakeSc2(length=600), tmp_path)
    with pytest.raises(ValueError, match="outside the game"):
        v.view(target(), [Moment(601)])
    with pytest.raises(ValueError, match="At most"):
        v.view(target(), [Moment(i) for i in range(21)])
    with pytest.raises(ValueError, match="at least one"):
        v.view(target(), [])


def test_cache_is_trimmed_oldest_first(tmp_path):
    sc2, replay = FakeSc2(length=600), target()
    v = ReplayViewer(sc2, tmp_path / "shots", max_cache_bytes=3000, bounds_for=lambda h: BOUNDS)
    played_through(sc2, v, replay)
    v.view(replay, [Moment(100, (50, 50))])
    v.view(replay, [Moment(200, (60, 60))])
    total = sum(p.stat().st_size for p in (tmp_path / "shots").rglob("*") if p.is_file())
    assert total <= 3000


def test_a_shot_whose_clock_cant_be_read_isnt_reused(tmp_path):
    sc2, replay = FakeSc2(length=600), target()
    v = viewer(sc2, tmp_path)
    played_through(sc2, v, replay)
    for lines in ([], ["5:00 > 6:00", "Seeking"]):  # unreadable; busy (the clock shows the target)
        sc2.shot_lines = lines
        (shot,) = v.view(replay, [Moment(300, (100, 100))]).shots
        assert (shot.clock_read, shot.shown_seconds) == (False, 300)
        assert not sidecar(shot.screenshot).exists()
        assert shot.screenshot.is_file() and shot.screenshot.name != "05m00s_100_100.png"  # set aside


def test_older_shots_without_a_read_clock_are_taken_again(tmp_path):
    sc2, replay = FakeSc2(length=600), target()
    v = viewer(sc2, tmp_path)
    played_through(sc2, v, replay)
    (first,) = v.view(replay, [Moment(300, (100, 100))]).shots
    sidecar(first.screenshot).write_text(json.dumps({"shown_seconds": 300, "note": None}))  # as saved before
    (again,) = v.view(replay, [Moment(300, (100, 100))]).shots
    assert not again.reused and len(sc2.captured) == 2


def test_a_reused_shot_reports_where_its_camera_was(tmp_path):
    sc2, replay = FakeSc2(length=600), target()
    v = viewer(sc2, tmp_path)
    played_through(sc2, v, replay)
    v.view(replay, [Moment(300, (100, 100))])
    (again,) = v.view(replay, [Moment(300, (100.3, 99.8), "close by")]).shots  # same file
    assert again.reused and again.moment == Moment(300, (100, 100), "close by")


def test_moments_with_the_same_file_are_taken_once(tmp_path):
    sc2, replay = FakeSc2(length=600), target()
    v = viewer(sc2, tmp_path)
    played_through(sc2, v, replay)
    first, second = v.view(replay, [Moment(300, (100, 100), "a"), Moment(300, (100.3, 99.8), "b")]).shots
    assert len(sc2.captured) == 1
    assert first.screenshot == second.screenshot and first.shown_seconds == second.shown_seconds
    assert (first.moment, second.moment) == (Moment(300, (100, 100), "a"), Moment(300, (100, 100), "b"))


def test_shots_without_a_camera_position_keep_their_own_files(tmp_path):
    sc2, replay = FakeSc2(length=600), target()
    v = viewer(sc2, tmp_path)
    played_through(sc2, v, replay)
    (first,) = v.view(replay, [Moment(300)]).shots
    picture = first.screenshot.read_bytes()
    (second,) = v.view(replay, [Moment(300)]).shots
    assert second.screenshot != first.screenshot and second.minimap != first.minimap
    assert first.screenshot.read_bytes() == picture and first.minimap.is_file()
    assert not sidecar(first.screenshot).exists()
