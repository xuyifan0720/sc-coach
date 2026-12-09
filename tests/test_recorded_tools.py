"""get_unit_positions and get_unit_paths answered from a recording (Windows), and the budget of
view_replay's answer."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from sc_analyzer.analysis import exact
from sc_analyzer.capture.recorder import Recorder
from sc_analyzer.tools import ReplayTools
from sc_analyzer.tools.replay_tools import COUNTS_BUDGET_BYTES, _path_json, _view_json
from sc_analyzer.viewer import Moment
from sc_analyzer.viewer.replay_viewer import Shot, ViewResult
from tests.fake_replay import LENGTH_LOOPS, REPLAY, REPLAY_ID, FakeReplayCache
from tests.test_capture import FakeRender, engine_viewer

SAMPLE = 16


def units_at(loop):
    """Two Marines walk east from (40, 50) from 1:00 (loop 1344); a third rides in a Medivac
    until 2:00, then walks; a Stalker stands at (80, 30); a hallucinated Stalker too. Two Siege
    Tanks siege: one at 1:30 (inside a segment), one at 2:00 (where a keyframe starts)."""
    walking = loop >= 1344
    x = 40.0 + (loop - 1344) / 100 if walking else 40.0
    units = [
        {"id": 1, "owner": 1, "type": "Marine", "x": x, "y": 50.0, "hp": 45.0, "hp_max": 45.0},
        {"id": 2, "owner": 1, "type": "Marine", "x": x + 1, "y": 50.0, "hp": 30.0, "hp_max": 45.0},
        {"id": 6, "owner": 1, "type": "Medivac", "x": 60.0, "y": 60.0, "energy": 50.0},
        {"id": 3, "owner": 2, "type": "Stalker", "x": 80.0, "y": 30.0, "shield": 80.0, "cloak": "NotCloaked"},
        {"id": 4, "owner": 2, "type": "Stalker", "x": 82.0, "y": 30.0, "hallucination": True},
        {"id": 5, "owner": 1, "type": "SCV", "x": 20.0, "y": 20.0},
        {"id": 8, "owner": 1, "type": "SiegeTank" if loop < 2016 else "SiegeTankSieged", "x": 100.0, "y": 100.0},
        {"id": 9, "owner": 1, "type": "SiegeTank" if loop < 2688 else "SiegeTankSieged", "x": 104.0, "y": 100.0},
    ]
    if loop < 2688:
        units.append({"id": 7, "owner": 1, "type": "Marine", "in": 6, "hp": 45.0})
    else:
        units.append({"id": 7, "owner": 1, "type": "Marine", "x": 60.0 + (loop - 2688) / 50, "y": 60.0})
    return units


@pytest.fixture
def tools(tmp_path):
    viewer = engine_viewer(tmp_path, FakeRender())
    recorder = Recorder(viewer.recordings.folder(REPLAY_ID), "t", SAMPLE, 1344, {
        "replay_id": REPLAY_ID, "base_build": 98745, "duration_loops": LENGTH_LOOPS, "players": [{"pid": 1, "name": "SpeCial"}, {"pid": 2, "name": "Me"}],
    })  # fmt: skip
    for loop in [*range(0, LENGTH_LOOPS, SAMPLE), LENGTH_LOOPS]:
        recorder.observe(loop, units_at(loop))
    recorder.finish(LENGTH_LOOPS - SAMPLE, {1, 2})
    return ReplayTools(FakeReplayCache(), viewer=viewer)


def positions(tools, **args):
    return tools.get_unit_positions({"path": "game.SC2Replay", **args})


def test_positions_come_from_the_recording(tools):
    result = positions(tools, time="1:31", player="SpeCial")
    assert (result["source"], result["as_of"]) == ("recording", "1:30.71")  # the last recorded loop before
    [terran] = result["players"]
    marines = next(g for g in terran["groups"] if g["units"] == {"Marine": 2})
    assert marines["center"] == [47, 50] and marines["confidence"] == "exact"
    assert marines["evidence"] == {"recording": 2} and marines["radius"] == marines["spread"]
    assert {"units": {"Marine": 1}, "reason": "in a transport or building", "last_seen": None} not in terran["unknown"]


def test_cargo_is_where_its_carrier_is(tools):
    [terran] = positions(tools, time="1:30", player="SpeCial", kind="army", detail="units")["players"]
    cargo = next(u for u in terran["units"] if u["id"] == 7)
    assert (cargo["position"], cargo["in"]) == ([60.0, 60.0], 6)


def test_units_detail_has_the_recorded_state(tools):
    [protoss] = positions(tools, time="1:31", player="1-S2-1-1111111", detail="units")["players"]
    assert protoss["units"] == [{
        "id": 3, "type": "Stalker", "position": [80.0, 30.0], "radius": 0, "confidence": "exact",
        "evidence": "recording", "evidence_offset_s": -0.27, "shield": 80.0, "cloak": "NotCloaked",
    }]  # the hallucination isn't counted, as in the replay data's counts  # fmt: skip


def test_without_a_recording_positions_are_estimates_with_a_hint(tmp_path):
    tools = ReplayTools(FakeReplayCache(), viewer=engine_viewer(tmp_path, FakeRender()))
    result = positions(tools, time="1:30")
    assert "source" not in result and "process_replay" in result["exact_positions"]
    assert "exact instead" in next(s for s in tools.specs() if s.name == "get_unit_positions").description


def test_the_army_moves_over_time(tools):
    result = tools.get_unit_paths({"path": "game.SC2Replay", "from": "1:00", "to": "2:30", "player": "SpeCial"})
    [terran] = result["players"]
    army = terran["army"]
    assert len(army) <= 30 and army[0]["time"] == "1:00.00" and army[-1]["time"] == "2:30.00"
    assert army[0]["center"][0] < army[-1]["center"][0]  # walking east


def test_each_units_path_has_its_gaps(tools):
    result = tools.get_unit_paths({"path": "game.SC2Replay", "from": "1:30", "to": "2:30", "ids": [7]})
    [marine] = result["units"]
    assert marine["gaps"] == [{"from": "1:30.00", "to": "2:00.00", "why": "in a transport or building"}]
    assert marine["points"][0][0] == "2:00.00" and len(marine["points"]) <= 30


def test_a_unit_that_morphs_stays_on_its_path(tools):
    result = tools.get_unit_paths({"path": "game.SC2Replay", "from": "1:00", "to": "2:30", "unit_type": "SiegeTank"})
    sieged = {u["id"]: u for u in result["units"]}
    assert set(sieged) == {8, 9}
    for unit_id, at in ((8, "1:30.00"), (9, "2:00.00")):
        tank = sieged[unit_id]
        assert tank["type"] == "SiegeTank" and "gaps" not in tank
        assert tank["became"] == [{"time": at, "type": "SiegeTankSieged"}]
        assert tank["points"][-1][0] == "2:30.00"


def test_ids_asked_for_are_followed_even_if_not_counted(tools):
    result = tools.get_unit_paths({"path": "game.SC2Replay", "from": "1:00", "to": "2:00", "ids": [4]})
    [hallucination] = result["units"]
    assert hallucination["type"] == "Stalker" and len(hallucination["points"]) == 2


def test_a_walk_in_a_straight_line_is_two_points(tools):
    result = tools.get_unit_paths({"path": "game.SC2Replay", "from": "1:00", "to": "2:00", "ids": [1]})
    assert [p[0] for p in result["units"][0]["points"]] == ["1:00.00", "2:00.00"]


def test_a_turn_back_or_a_stop_is_kept_on_a_simplified_path():
    there_and_back = [(0, 0.0, 0.0), (10, 8.0, 0.0), (20, 2.0, 0.0), (30, 10.0, 0.0)]  # along one line
    assert exact.simplify(there_and_back, 0.5) == there_and_back
    stop_then_go = [(0, 0.0, 0.0), (10, 5.0, 0.0), (20, 5.0, 0.0), (30, 10.0, 0.0)]
    assert exact.simplify(stop_then_go, 0.5) == stop_then_go
    steady = [(loop, loop / 3, 0.0) for loop in range(0, 31, 10)]
    assert exact.simplify(steady, 0.5) == [steady[0], steady[-1]]


def test_a_path_never_has_more_than_30_points():
    runs = [[(i * 100, float(i), 0.0), (i * 100 + 10, float(i), 5.0)] for i in range(16)]  # short runs between gaps
    path = _path_json({"id": 1, "type": "Marine", "owner": 1, "became": [], "runs": runs, "gaps": []}, exact.PATH_TOLERANCE)
    assert len(path["points"]) == 30 and "shorter time" in path["points_thinned"]


def test_paths_need_a_recording_and_a_short_range(tmp_path, tools):
    with pytest.raises(ValueError, match="At most 5 minutes"):
        tools.get_unit_paths({"path": "game.SC2Replay", "from": "0:00", "to": "6:00"})
    with pytest.raises(ValueError, match="before"):
        tools.get_unit_paths({"path": "game.SC2Replay", "from": "2:00", "to": "1:00"})
    empty = ReplayTools(FakeReplayCache(), viewer=engine_viewer(tmp_path / "other", FakeRender()))
    with pytest.raises(ValueError, match="call process_replay first"):
        empty.get_unit_paths({"path": "game.SC2Replay", "from": "1:00", "to": "2:00"})


def test_a_damaged_recording_asks_to_record_again(tools, tmp_path):
    folder = next((tmp_path / "cache" / "recordings").iterdir())
    segment = next(folder.glob("seg-1-*.jsonl"))
    segment.write_text(segment.read_text()[:-40])
    with pytest.raises(ValueError, match="record it again"):
        positions(tools, time="1:30")
    assert "source" not in positions(tools, time="1:30")  # dropped: estimates until it's recorded again


# --- the size of view_replay's answer (Windows) ---


def many_groups_rows():
    """40 army groups per player, of many types."""
    rows = []
    for owner in (1, 2):
        for g in range(40):
            for k in range(8):
                rows.append({"id": owner * 10000 + g * 10 + k, "owner": owner, "type": f"NewUnit{(g * 8 + k) % 300:03d}", "x": 20.0 * g, "y": 10.0 * owner + k * 0.1})
    return tuple(rows)


def shot(seconds, note=None):
    rows = many_groups_rows()
    return Shot(Moment(seconds, note=note), seconds, Path("s.png"), Path("s_minimap.png"), False, shown_loop=round(seconds * 22.4), units=Path("s_units.jsonl"), unit_rows=rows)


def test_a_big_answer_drops_counts_then_groups_to_fit(monkeypatch):
    result = _view_json(ViewResult("ready", (shot(200), shot(300))), REPLAY, frozenset(), engine=True)
    groups = result["moments"][0]["players"][0]["army_groups"]
    assert len(groups) == 6 and result["moments"][0]["players"][0]["more_groups"] == 34
    assert all(len(g["units"]) <= 5 for g in groups)  # 4 types and "other"
    monkeypatch.setattr("sc_analyzer.tools.replay_tools.COUNTS_BUDGET_BYTES", 3000)
    small = _view_json(ViewResult("ready", (shot(200), shot(300))), REPLAY, frozenset(), engine=True)
    for m in small["moments"]:
        for p in m["players"]:
            assert "army" not in p and len(p.get("army_groups", [])) <= 2
    assert "units_file" in small["note"]


def test_twenty_moments_with_long_notes_stay_within_the_budget():
    long_path = Path("C:/Users/someone with a long name/AppData/Local/sc_analyzer/Cache/shots/0123456789abcdef/05m00s_army_feedc0de")
    shots = tuple(
        replace(shot(400 + i, note="ü" * 1000), screenshot=long_path / "s.png", minimap=long_path / "m.png", units=long_path / "u.jsonl")
        for i in range(20)
    )
    result = _view_json(ViewResult("ready", shots), REPLAY, frozenset(), engine=True)
    assert len(json.dumps(result, ensure_ascii=False).encode()) <= COUNTS_BUDGET_BYTES
    assert "notes" in result["note"] and all("note" not in m for m in result["moments"])


def test_moments_that_dont_fit_are_left_out_for_another_call():
    deep = Path("C:/Users/игрок/AppData/Local/sc_analyzer/Cache/shots/" + "каталог/" * 40 + "0123456789abcdef")
    shots = tuple(
        replace(shot(400 + i), screenshot=deep / "s.png", minimap=deep / "m.png", units=deep / "u.jsonl")
        for i in range(20)
    )
    result = _view_json(ViewResult("ready", shots), REPLAY, frozenset(), engine=True)
    assert len(json.dumps(result, ensure_ascii=False).encode()) <= COUNTS_BUDGET_BYTES
    assert len(result["moments"]) + len(result["left_out"]) == 20 and "another call" in result["note"]
    assert result["left_out"][-1] == "6:59"


def test_short_notes_are_echoed_back():
    result = _view_json(ViewResult("ready", (shot(400, note="the drop"),)), REPLAY, frozenset(), engine=True)
    assert result["moments"][0]["note"] == "the drop"
