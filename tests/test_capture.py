"""capture_replay and view_replay on Windows without StarCraft II: what runs the engine scripts
around them, and dependency fetching."""

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path

import pytest

from sc_analyzer.capture import CaptureError, EngineReplayViewer, ReplayCapturer, deps, find_sc2_dir, find_uv
from sc_analyzer.capture.capturer import ENGINE, REQUIREMENTS
from sc_analyzer.capture.engine_viewer import RENDER
from sc_analyzer.replay.model import ParsedReplay, ReplayPlayer
from sc_analyzer.tools import ReplayTools
from sc_analyzer.viewer import Moment, ReplayToView
from sc_analyzer.viewer.replay_viewer import sidecar

REPLAY_ID = "ab12" * 16
COMPLETE = {
    "stage": "replay_complete", "map": "Rainfall LE", "game_version": "5.0.17.98745", "engine_build": 98745,
    "last_game_loop": 10771, "sample_count": 98, "peak_units": 154, "wall_seconds": 205.94,
}  # fmt: skip


def install_sc2(root: Path, *builds: int) -> Path:
    for build in builds:
        exe = root / "Versions" / f"Base{build}" / "SC2_x64.exe"
        exe.parent.mkdir(parents=True)
        exe.write_bytes(b"")
    return root


class FakeEngine:
    """Stands in for `uv run ... engine.py`: writes the output and the engine's progress lines."""

    def __init__(self, lines=(json.dumps(COMPLETE),), ok=True):
        self.lines, self.ok, self.calls = lines, ok, []

    def __call__(self, command, log, env, timeout):
        self.calls.append((command, env))
        if self.ok:
            Path(command[-1]).write_text('{"map": "Rainfall LE"}\n')
        with log.open("a") as out:
            out.write("\n".join(self.lines) + "\n")
        return self.ok


def capturer(tmp_path, engine, *builds, fetch=lambda replay: ["cached s2ma a697c634"]):
    sc2 = install_sc2(tmp_path / "StarCraft II", *builds)
    return ReplayCapturer(sc2, tmp_path / "captures", "uv", fetch=fetch, run=engine)


def test_a_capture_runs_the_engine_in_its_own_environment_and_saves_a_summary(tmp_path):
    engine = FakeEngine()
    result = capturer(tmp_path, engine, 98745).capture(tmp_path / "game.SC2Replay", REPLAY_ID, 98745)

    [(command, env)] = engine.calls
    output = tmp_path / "captures" / f"{REPLAY_ID[:16]}.v2.game-state.jsonl"
    assert command == [
        "uv", "run", "--no-project", "--python", "3.12", "--with-requirements", str(REQUIREMENTS),
        "python", str(ENGINE), str(tmp_path / "game.SC2Replay"), str(output),
    ]  # fmt: skip
    assert env["SC2PATH"] == str(tmp_path / "StarCraft II")
    assert result == {
        "path": str(output),
        "log": str(tmp_path / "captures" / f"{REPLAY_ID[:16]}.v2.log"),
        "map": "Rainfall LE",
        "game_version": "5.0.17.98745",
        "game_loops": 10771,
        "samples": 98,
        "seconds_between_samples": 5,
        "peak_units": 154,
        "capture_seconds": 205.94,
        "cached": False,
    }
    assert Path(result["log"]).read_text().startswith("cached s2ma a697c634\n")


def test_a_replay_is_captured_once(tmp_path):
    engine = FakeEngine()
    capture = capturer(tmp_path, engine, 98745)
    first = capture.capture(tmp_path / "game.SC2Replay", REPLAY_ID, 98745)
    again = capture.capture(tmp_path / "copy.SC2Replay", REPLAY_ID, 98745)
    assert len(engine.calls) == 1
    assert again == {**first, "cached": True}


def test_a_capture_from_an_older_engine_is_made_again(tmp_path):
    old = tmp_path / "captures" / f"{REPLAY_ID[:16]}.game-state.jsonl"  # version 1: no cloaked units
    old.parent.mkdir()
    old.write_text("{}\n")
    old.with_name(f"{REPLAY_ID[:16]}.summary.json").write_text("{}")
    engine = FakeEngine()
    result = capturer(tmp_path, engine, 98745).capture(tmp_path / "game.SC2Replay", REPLAY_ID, 98745)
    assert len(engine.calls) == 1 and result["cached"] is False


def test_the_engine_matching_the_replay_must_be_installed(tmp_path):
    engine = FakeEngine()
    with pytest.raises(CaptureError, match="needs StarCraft II build 98310, and this computer has 98745, 99001"):
        capturer(tmp_path, engine, 98745, 99001).capture(tmp_path / "old.SC2Replay", REPLAY_ID, 98310)
    assert engine.calls == []


def test_a_failed_capture_reports_the_end_of_its_log_and_can_be_retried(tmp_path):
    failing = FakeEngine(lines=['{"stage": "engine_ready"}', "ConnectError: Failed to connect to the SC2 websocket"], ok=False)
    capture = capturer(tmp_path, failing, 98745)
    with pytest.raises(CaptureError, match="Failed to connect to the SC2 websocket"):
        capture.capture(tmp_path / "game.SC2Replay", REPLAY_ID, 98745)
    capture._run = FakeEngine()
    assert capture.capture(tmp_path / "game.SC2Replay", REPLAY_ID, 98745)["cached"] is False


def test_an_engine_that_stops_early_fails_the_capture(tmp_path):
    with pytest.raises(CaptureError, match="replay_started"):
        capturer(tmp_path, FakeEngine(lines=['{"stage": "replay_started"}']), 98745).capture(
            tmp_path / "game.SC2Replay", REPLAY_ID, 98745
        )


def test_starcraft_and_uv_are_found_from_the_environment(tmp_path):
    sc2 = install_sc2(tmp_path / "Games" / "StarCraft II", 98745)
    assert find_sc2_dir({"SC2PATH": str(sc2)}) == sc2
    assert find_sc2_dir({"SC2PATH": str(tmp_path / "missing")}) in (None, Path(r"C:\Program Files (x86)\StarCraft II"))
    assert find_uv({"UV": r"C:\Users\me\.local\bin\uv.exe"}) == r"C:\Users\me\.local\bin\uv.exe"


class OneReplayCache:
    def get(self, path):
        return ParsedReplay(
            replay_id=REPLAY_ID, map_name="Rainfall LE", game_version="5.0.17.98745", base_build=98745,
            duration_loops=10771, players=(ReplayPlayer(1, "SpeCial", "", "Terran", "Win", "", "Blue"),), units=(),
        )  # fmt: skip


def test_capture_replay_is_a_tool_only_with_a_capturer(tmp_path):
    engine = FakeEngine()
    tools = ReplayTools(OneReplayCache(), capturer=capturer(tmp_path, engine, 98745))
    spec = next(s for s in tools.specs() if s.name == "capture_replay")
    result = spec.fn({"path": str(tmp_path / "game.SC2Replay")})
    assert result["samples"] == 98 and engine.calls
    assert "capture_replay" not in {s.name for s in ReplayTools(OneReplayCache()).specs()}


@dataclass
class Handle:
    hash: str
    type: str
    url: str


def handle_for(data, kind="s2ma"):
    digest = hashlib.sha256(data).hexdigest()
    return Handle(digest, kind, f"https://us-s2-depot.classic.blizzard.com/{digest}.{kind}")


def test_missing_dependencies_are_downloaded_into_the_cache_layout(tmp_path):
    cached, missing = handle_for(b"mod"), handle_for(b"map")
    cached_path = tmp_path / cached.hash[:2] / cached.hash[2:4] / f"{cached.hash}.s2ma"
    cached_path.parent.mkdir(parents=True)
    cached_path.write_bytes(b"mod")
    downloads = []

    def download(url):
        downloads.append(url)
        return b"map"

    lines = deps.fetch_dependencies([cached, missing], cache=tmp_path, download=download)

    assert downloads == [missing.url]
    assert (tmp_path / missing.hash[:2] / missing.hash[2:4] / f"{missing.hash}.s2ma").read_bytes() == b"map"
    assert lines[0] == f"cached s2ma {cached.hash}"
    assert lines[1].startswith(f"downloaded s2ma {missing.hash} (3 bytes)")


def test_a_download_that_does_not_match_its_hash_is_rejected(tmp_path):
    handle = handle_for(b"map")
    with pytest.raises(ValueError, match="doesn't match its hash"):
        deps.fetch_dependencies([handle], cache=tmp_path, download=lambda url: b"tampered")
    assert list(tmp_path.rglob("*.s2ma")) == []


def test_the_engine_scripts_need_nothing_from_this_project():
    for script in (ENGINE, RENDER):
        assert "sc_analyzer" not in script.read_text().split('"""', 2)[2]  # they run in their own environment


class FakeRender:
    """Stands in for `uv run ... render.py`: saves each requested moment, auto-centering on (40, 50)."""

    def __init__(self, stop_after=None):
        self.requests, self.stop_after = [], stop_after

    def __call__(self, command, log, env, timeout):
        assert command[-3] == str(RENDER)
        request = json.loads(Path(command[-1]).read_text())
        self.requests.append(request)
        with log.open("a") as out:
            for i, moment in enumerate(request[: self.stop_after]):
                Path(moment["screenshot"]).write_bytes(b"png")
                Path(moment["minimap"]).write_bytes(b"png")
                shot = {"stage": "shot", "index": i, "loop": moment["loop"] + 1, "center": moment["center"] or [40.0, 50.0], "group": 12}
                out.write(json.dumps(shot) + "\n")
        return self.stop_after is None


def engine_viewer(tmp_path, render):
    return EngineReplayViewer(capturer(tmp_path, render, 98745), tmp_path / "shots")


GAME = ReplayToView(Path("game.SC2Replay"), REPLAY_ID, 480, None, 98745)


def test_moments_are_rendered_in_one_engine_run(tmp_path):
    render = FakeRender()
    result = engine_viewer(tmp_path, render).view(GAME, [Moment(400, (80, 30), "fight"), Moment(300)])

    [request] = render.requests
    folder = tmp_path / "shots" / REPLAY_ID[:16]
    assert request == [
        {"loop": 8960, "center": [80, 30], "distance": 45.0, "screenshot": str(folder / "06m40s_80_30.png"), "minimap": str(folder / "06m40s_80_30_minimap.png")},
        {"loop": 6720, "center": None, "distance": 45.0, "screenshot": str(folder / "05m00s_army.png"), "minimap": str(folder / "05m00s_army_minimap.png")},
    ]  # fmt: skip
    fight, army = result.shots
    assert (fight.moment, fight.shown_seconds, fight.reused) == (Moment(400, (80, 30), "fight"), 400, False)
    assert army.moment.center == (40.0, 50.0)  # where the engine put the camera
    assert result.status == "ready"


def test_rendered_moments_are_reused_and_only_new_ones_rendered(tmp_path):
    render = FakeRender()
    viewer = engine_viewer(tmp_path, render)
    viewer.view(GAME, [Moment(300)])
    again = viewer.view(GAME, [Moment(300, note="again"), Moment(60, (10, 20))])

    assert [m["loop"] for m in render.requests[1]] == [1344]
    reused, new = again.shots
    assert (reused.reused, reused.moment) == (True, Moment(300, (40.0, 50.0), "again"))
    assert new.reused is False


def test_wide_moments_are_rendered_farther_out_and_saved_apart(tmp_path):
    render = FakeRender()
    viewer = engine_viewer(tmp_path, render)
    viewer.view(GAME, [Moment(300, (80, 30))])
    result = viewer.view(GAME, [Moment(300, (80, 30), wide=True), Moment(300, (80, 30))])

    [wide] = render.requests[1]  # the close-up was reused
    assert (wide["distance"], Path(wide["screenshot"]).name) == (60.0, "05m00s_80_30_wide.png")
    assert [(s.moment.wide, s.reused) for s in result.shots] == [(True, False), (False, True)]


def test_shots_taken_with_another_camera_distance_are_rendered_again(tmp_path):
    render = FakeRender()
    viewer = engine_viewer(tmp_path, render)
    [shot] = viewer.view(GAME, [Moment(300)]).shots
    meta = json.loads(sidecar(shot.screenshot).read_text())
    sidecar(shot.screenshot).write_text(json.dumps(meta | {"distance": 0}))

    assert viewer.view(GAME, [Moment(300)]).shots[0].reused is False
    assert len(render.requests) == 2


def test_a_render_that_stops_early_fails_with_its_log(tmp_path):
    with pytest.raises(CaptureError, match="couldn't render"):
        engine_viewer(tmp_path, FakeRender(stop_after=1)).view(GAME, [Moment(60), Moment(120)])


def test_view_replay_through_the_engine(tmp_path):
    render = FakeRender()
    tools = ReplayTools(OneReplayCache(), viewer=engine_viewer(tmp_path, render))
    specs = {s.name: s for s in tools.specs()}
    assert "replay_viewer_status" not in specs and "close_replay" not in specs  # nothing stays open
    assert "biggest group of army units" in specs["view_replay"].description
    result = specs["view_replay"].fn({"path": str(tmp_path / "game.SC2Replay"), "moments": [{"time": "5:00"}]})
    [moment] = result["moments"]
    assert (moment["time"], moment["center"]) == ("5:00", [40.0, 50.0])
    assert result["players"] == [{"name": "SpeCial", "you": False, "race": "Terran"}]  # no color: the images don't use it
    assert "wide" in specs["view_replay"].input_schema["properties"]["moments"]["items"]["properties"]
    result = specs["view_replay"].fn({"path": str(tmp_path / "game.SC2Replay"), "moments": [{"time": "5:00", "wide": True}]})
    assert result["moments"][0]["wide"] is True
    assert render.requests[-1][0]["distance"] == 60.0


def test_the_rendered_loop_is_kept_and_reused(tmp_path):
    render = FakeRender()
    viewer = engine_viewer(tmp_path, render)
    [shot] = viewer.view(GAME, [Moment(300)]).shots
    assert shot.shown_loop == 6721  # FakeRender shows the loop after the one asked for
    assert json.loads(sidecar(shot.screenshot).read_text())["shown_loop"] == 6721
    [again] = viewer.view(GAME, [Moment(300)]).shots
    assert again.reused and again.shown_loop == 6721


def test_shots_saved_without_their_loop_are_still_reused(tmp_path):
    viewer = engine_viewer(tmp_path, FakeRender())
    [shot] = viewer.view(GAME, [Moment(300)]).shots
    meta = json.loads(sidecar(shot.screenshot).read_text())
    del meta["shown_loop"]
    sidecar(shot.screenshot).write_text(json.dumps(meta))
    [again] = viewer.view(GAME, [Moment(300)]).shots
    assert again.reused and (again.shown_seconds, again.shown_loop) == (300, None)


def test_moments_with_the_same_file_are_rendered_once(tmp_path):
    render = FakeRender()
    viewer = engine_viewer(tmp_path, render)
    shots = viewer.view(GAME, [Moment(300, note="a"), Moment(300, note="b"), Moment(60, (10, 20)), Moment(60, (10.3, 19.8))]).shots
    [request] = render.requests
    assert [m["loop"] for m in request] == [6720, 1344]
    assert [s.moment for s in shots] == [
        Moment(300, (40.0, 50.0), "a"), Moment(300, (40.0, 50.0), "b"),  # where the engine put the camera
        Moment(60, (10, 20)), Moment(60, (10, 20)),  # where it was rendered
    ]  # fmt: skip
    [again] = viewer.view(GAME, [Moment(60, (10.3, 19.8))]).shots
    assert again.reused and again.moment.center == (10, 20)
