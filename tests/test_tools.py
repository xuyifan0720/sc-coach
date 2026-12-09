import os

import pytest

from sc_analyzer.index import Indexer, ReplayIndex
from sc_analyzer.profile import PlayerProfile
from sc_analyzer.replay import PlayerInfo, ReplayCache, ReplayInfo
from sc_analyzer.tools import ReplayTools

ME = PlayerProfile(frozenset({"1-S2-1-1111111"}))


@pytest.fixture
def tools():
    return ReplayTools(ReplayCache(), profile=ME)


def you_flags(result):
    return {p["name"]: p["you"] for p in result["players"]}


def test_every_tool_takes_me(tools):
    for spec in tools.specs():
        assert "me" in spec.input_schema["properties"], spec.name


def test_get_replay_players_missing_file(tools, tmp_path):
    with pytest.raises(FileNotFoundError):
        tools.get_replay_players({"path": str(tmp_path / "nope.SC2Replay")})


def test_list_replays_only_1v1_between_people_by_default(tmp_path, monkeypatch):
    me = PlayerInfo("Me", "Protoss", "Win", "1-S2-1-1111111")
    ally = PlayerInfo("Ally", "Zerg", "Win", "1-S2-1-7")
    human = PlayerInfo("Them", "Terran", "Loss", "1-S2-1-8")
    computer = PlayerInfo("A.I. 1 (Elite)", "Terran", "Loss", "0-S2-0-0", is_human=False)
    games = {"ladder": (me, human), "vs_ai": (me, computer), "coop": (me, ally, computer, computer)}
    for age, name in enumerate(games):
        path = tmp_path / f"{name}.SC2Replay"
        path.write_bytes(b"x")
        os.utime(path, (10_000 - age, 10_000 - age))
    monkeypatch.setattr(
        "sc_analyzer.tools.replay_tools.read_replay_info",
        lambda path: ReplayInfo("Blackrock LE", "5.0.17.98310", 98310, 98310, 600.0, games[path.stem]),
    )
    tools = ReplayTools(ReplayCache(), replay_dirs=[tmp_path], profile=ME)

    assert [r["path"] for r in tools.list_replays({})["replays"]] == [str(tmp_path / "ladder.SC2Replay")]
    everything = tools.list_replays({"only_1v1": False})["replays"]
    assert [r["matchup"] for r in everything] == ["PvT", "PvT", "PZvTT"]


def test_query_replays_needs_an_indexer(tools, tmp_path):
    assert "query_replays" not in {s.name for s in tools.specs()}

    indexed = ReplayTools(ReplayCache(), indexer=Indexer(ReplayIndex(tmp_path / "index.sqlite"), []))
    assert "query_replays" in {s.name for s in indexed.specs()}


def test_list_replays_folder_argument_and_limits(tools, tmp_path):
    assert tools.list_replays({"folder": str(tmp_path)}) == {"replays": []}
    with pytest.raises(FileNotFoundError):
        tools.list_replays({"folder": str(tmp_path / "missing")})
    with pytest.raises(FileNotFoundError, match="pass `folder`"):
        tools.list_replays({})  # no default folders configured
    with pytest.raises(ValueError):
        tools.list_replays({"folder": str(tmp_path), "limit": 0})


def test_tool_names_are_unique(tools):
    names = [t.name for t in tools.specs()]
    assert len(names) == len(set(names))


def test_input_schemas_are_object_schemas(tools):
    for spec in tools.specs():
        assert spec.input_schema["type"] == "object"
        assert set(spec.input_schema["required"]) <= set(spec.input_schema["properties"])


# --- view_replay, against a simulated StarCraft II ---


@pytest.fixture
def viewing(tmp_path):
    from sc_analyzer.viewer import MapBounds, ReplayViewer
    from tests.fake_sc2 import FakeSc2

    sc2 = FakeSc2(length=367)  # the test replay is 6:07
    viewer = ReplayViewer(sc2, tmp_path / "shots", bounds_for=lambda h: MapBounds(20, 26, 158, 164))
    return sc2, ReplayTools(ReplayCache(), profile=ME, viewer=viewer)


def test_view_replay_only_with_a_viewer(tools, viewing):
    viewer_tools = {"view_replay", "replay_viewer_status", "close_replay"}
    assert not viewer_tools & {s.name for s in tools.specs()}
    assert viewer_tools <= {s.name for s in viewing[1].specs()}
    mac = {s.name: s for s in viewing[1].specs()}
    assert not {"process_replay", "get_unit_paths", "capture_replay"} & set(mac)  # Windows only
    assert mac["view_replay"].description.startswith("Screenshots of moments")
    assert "can only drive the running game and take screenshots" in mac["view_replay"].description
    assert "wide" not in mac["view_replay"].input_schema["properties"]["moments"]["items"]["properties"]
