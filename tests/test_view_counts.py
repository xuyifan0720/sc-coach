"""Unit and structure counts that come with every view_replay moment, on both viewers."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from sc_analyzer.profile import PlayerProfile
from sc_analyzer.replay.gametime import parse_clock, seconds_to_loop
from sc_analyzer.replay.model import UnitRecord
from sc_analyzer.tools import ReplayTools
from sc_analyzer.tools.replay_tools import COUNTS_BUDGET_BYTES, _view_json
from sc_analyzer.viewer import Moment
from sc_analyzer.viewer.replay_viewer import Shot, ViewResult
from tests.fake_replay import LENGTH_LOOPS, REPLAY, FakeReplayCache

ME = PlayerProfile(frozenset({"1-S2-1-1111111"}))
YOU = frozenset({2})


def shot(seconds, shown=None, **kwargs):
    shown = seconds if shown is None else shown
    return Shot(Moment(seconds), shown, Path("shot.png"), Path("shot_minimap.png"), False, **kwargs)


def counts(*shots):
    return _view_json(ViewResult("ready", shots), REPLAY, YOU)


def players(moment):
    terran, protoss = moment["players"]
    assert (terran["name"], protoss["name"]) == ("SpeCial", "Me")  # in the order of the top-level players
    return terran, protoss


def test_each_moment_has_every_players_counts():
    [moment] = counts(shot(150))["moments"]  # 2:30
    terran, protoss = players(moment)
    assert terran == {
        "name": "SpeCial",
        "totals": {"units": 17, "army_units": 1, "support_units": 0, "workers": 16, "structures": 2, "structures_in_progress": 0},
        "supply": "18/31",
        "stats_as_of": "1:54",
        "army": {"Marine": 1},
        "support_units": {},
        "structures": {"Barracks": 1, "CommandCenter": 1},
        "structures_in_progress": {},
    }  # fmt: skip
    assert protoss["totals"] == {
        "units": 16, "army_units": 0, "support_units": 0, "workers": 16, "structures": 1, "structures_in_progress": 0,
    }  # fmt: skip
    assert "clock_read" not in moment


def test_structures_under_construction_are_counted_apart():
    terran, _ = players(counts(shot(90))["moments"][0])  # 1:30: the Barracks is building
    assert terran["structures"] == {"CommandCenter": 1}
    assert terran["structures_in_progress"] == {"Barracks": 1}
    assert terran["totals"]["structures_in_progress"] == 1


def test_counts_are_at_the_time_shown_not_the_time_asked_for():
    [moment] = counts(shot(150, shown=185))["moments"]  # asked for 2:30, the screenshot shows 3:05
    terran, _ = players(moment)
    assert terran["army"] == {}  # the Marine died at 3:00
    assert (moment["time"], moment["time_shown"], moment["counts_at"]) == ("2:30", "3:05", "3:05.00")


def test_an_exact_loop_is_used_when_known():
    on_the_second, rendered = counts(shot(300), shot(300, shown_loop=6721))["moments"]
    assert players(on_the_second)[1]["army"] == {}
    assert players(rendered)[1]["army"] == {"Stalker": 1}  # born one loop after 5:00
    assert rendered["counts_at"] == "5:00.04"
    assert seconds_to_loop(parse_clock(rendered["counts_at"])) == 6721


def test_an_unread_clock_is_marked():
    [moment] = counts(shot(150, clock_read=False))["moments"]
    assert moment["clock_read"] is False


def test_a_time_past_the_end_is_clamped():
    [moment] = counts(shot(481))["moments"]  # 8:01 rounds past the last loop
    assert seconds_to_loop(parse_clock(moment["counts_at"])) == LENGTH_LOOPS


def test_counts_at_gives_get_game_snapshot_the_same_counts():
    tools = ReplayTools(FakeReplayCache(), profile=ME)
    for s in (shot(300, shown_loop=6721), shot(481), shot(150)):
        [moment] = counts(s)["moments"]
        snapshot = tools.get_game_snapshot({"path": "game.SC2Replay", "time": moment["counts_at"]})
        for mine, theirs in zip(moment["players"], snapshot["players"]):
            assert mine["army"] == theirs["army"] and mine["structures"] == theirs["structures"]
            assert mine["totals"]["workers"] == theirs["workers"]


def test_without_a_stats_sample_workers_and_supply_are_unknown():
    terran, _ = players(counts(shot(0))["moments"][0])  # loop 0: the first sample is at loop 1
    assert terran["totals"]["workers"] is None and terran["totals"]["units"] is None
    assert terran["supply"] is None and terran["stats_as_of"] is None
    assert terran["totals"]["structures"] == 1


def test_a_sampled_zero_stays_zero():
    terran, _ = players(counts(shot(300))["moments"][0])  # every SCV lost
    assert terran["totals"]["workers"] == 0 and terran["totals"]["units"] == 0


def test_over_the_budget_only_totals_are_kept(monkeypatch):
    monkeypatch.setattr("sc_analyzer.tools.replay_tools.COUNTS_BUDGET_BYTES", 1500)
    result = counts(shot(150), shot(300))
    assert "get_game_snapshot" in result["note"]
    for moment in result["moments"]:
        for p in moment["players"]:
            assert set(p) == {"name", "totals", "supply", "stats_as_of"}
    assert players(result["moments"][0])[0]["totals"]["army_units"] == 1


def test_then_the_last_moments_lose_their_counts_but_mac_screenshots_stay(monkeypatch):
    monkeypatch.setattr("sc_analyzer.tools.replay_tools.COUNTS_BUDGET_BYTES", 1200)
    result = counts(shot(150), shot(300))
    first, last = result["moments"]
    assert "players" in first and "players" not in last and last["counts_at"]
    monkeypatch.setattr("sc_analyzer.tools.replay_tools.COUNTS_BUDGET_BYTES", 300)
    result = counts(shot(150), shot(300))
    assert len(result["moments"]) == 2 and "left_out" not in result  # retaken elsewhere: never left out
    assert all(m["screenshot"] for m in result["moments"])


def test_a_long_late_game_stays_under_the_budget():
    # 20 moments with 300 unit types each would be far over; totals keep it small.
    types = tuple(UnitRecord(100 + i, 2, ((0, f"NewUnit{i:03d}"),), 0, 0, None, (50, 50)) for i in range(300))
    late_game = replace(REPLAY, units=REPLAY.units + types)
    result = _view_json(ViewResult("ready", tuple(shot(400 + i) for i in range(20))), late_game, YOU)
    assert "note" in result
    assert len(json.dumps(result, ensure_ascii=False).encode()) < COUNTS_BUDGET_BYTES


def test_fast_forwarding_has_no_counts():
    result = _view_json(ViewResult("fast-forwarding", at_seconds=60, ready_in_s=30), REPLAY, YOU)
    assert "moments" not in result


@pytest.fixture
def mac(tmp_path):
    from sc_analyzer.viewer import MapBounds, ReplayViewer
    from tests.fake_sc2 import FakeSc2

    sc2 = FakeSc2(length=481)
    viewer = ReplayViewer(sc2, tmp_path / "shots", bounds_for=lambda h: MapBounds(20, 26, 158, 164))
    return sc2, ReplayTools(FakeReplayCache(), profile=ME, viewer=viewer)


def test_view_replay_on_the_mac_gives_counts(mac):
    sc2, tools = mac
    args = {"path": "game.SC2Replay", "moments": [{"time": "2:30"}, {"time": "5:00"}]}
    first = tools.view_replay(args)
    assert first["status"] == "fast-forwarding" and "moments" not in first
    sc2.sleep(first["ready_in_s"])
    at_230, at_500 = tools.view_replay(args)["moments"]
    assert players(at_230)[0]["totals"]["army_units"] == 1
    assert players(at_500)[1]["army"] == {}  # the clock shows 5:00; the Stalker comes a loop later
    assert at_500["counts_at"] == "5:00.00"


def test_view_replay_on_windows_gives_counts_at_the_rendered_loop(tmp_path):
    from tests.test_capture import FakeRender, engine_viewer

    tools = ReplayTools(FakeReplayCache(), profile=ME, viewer=engine_viewer(tmp_path, FakeRender()))
    [moment] = tools.view_replay({"path": "game.SC2Replay", "moments": [{"time": "5:00"}]})["moments"]
    assert players(moment)[1]["army"] == {"Stalker": 1}  # FakeRender shows the loop after 5:00
    assert moment["counts_at"] == "5:00.04"


# --- replay_viewer_status and close_replay (Mac) ---


def test_status_schema_takes_an_optional_path(mac):
    _, tools = mac
    specs = {s.name: s for s in tools.specs()}
    schema = specs["replay_viewer_status"].input_schema
    assert "path" in schema["properties"] and schema["required"] == []
    assert "path" not in specs["close_replay"].input_schema["properties"]
    assert "warning" in specs["replay_viewer_status"].description
    assert "replay_viewer_status" in specs["view_replay"].description


def test_status_json_keeps_its_fields_and_adds_the_new_ones(mac):
    sc2, tools = mac
    status = tools.replay_viewer_status({})
    assert {"sc2_running", "replay", "on_screen", "clock"} <= set(status)
    assert status["state"] == "menu" and status["client_build"] == 98745
    assert status["permissions"] == {"accessibility": True, "screen_recording": True}
    assert "target" not in status and "warning" not in status


def test_status_with_a_replay_from_another_build_warns(mac, tmp_path, monkeypatch):
    sc2, tools = mac
    sc2.build = 98310
    path = tmp_path / "game.SC2Replay"
    path.touch()
    monkeypatch.setattr("sc_analyzer.tools.replay_tools.read_replay_info", lambda path: REPLAY)
    status = tools.replay_viewer_status({"path": str(path)})
    assert status["target"]["build"] == 98745 and "build 98745" in status["warning"]


def test_status_with_an_unreadable_target_keeps_the_rest(mac, tmp_path, monkeypatch):
    sc2, tools = mac

    def broken(path):
        raise KeyError("m_version")

    path = tmp_path / "malformed.SC2Replay"
    path.touch()
    monkeypatch.setattr("sc_analyzer.tools.replay_tools.read_replay_info", broken)
    status = tools.replay_viewer_status({"path": str(path)})
    error = status["target"].pop("error")
    assert "can't be read" in error and "m_version" in error
    assert status["target"] == {"path": str(path.resolve()), "build": None}
    assert status["sc2_running"] is True and status["state"] == "menu" and status["warning"] is None


def test_status_with_a_missing_target_says_so(mac, tmp_path):
    _, tools = mac
    status = tools.replay_viewer_status({"path": str(tmp_path / "gone.SC2Replay")})
    assert "no file" in status["target"]["error"] and status["state"] == "menu"


def test_close_replay_leaves_login_and_restart_to_the_user(mac):
    _, tools = mac
    text = {s.name: s for s in tools.specs()}["close_replay"].description
    assert "ask the user to log in" in text and "Never log in, start or restart SC2 yourself" in text


def test_close_replay_reports_what_sc2_did(mac):
    from pathlib import Path

    sc2, tools = mac
    assert tools.close_replay({}) == {"closed": None, "sc2_running": True, "state": "menu", "message": "No replay was open."}
    old = Path("/replays/old.SC2Replay")
    sc2.loaded, sc2.quit_exits = old, True
    result = tools.close_replay({})
    assert result["closed"]["path"] == str(old)
    assert (result["sc2_running"], result["state"]) == (False, "stopped") and "exited" in result["message"]
