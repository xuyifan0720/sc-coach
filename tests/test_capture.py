"""process_replay on Windows without StarCraft II: the engine run around render.py (a fake that
writes what it would), the background job, the shot files, and dependency fetching."""

from dataclasses import dataclass
import hashlib
import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from sc_analyzer.capture import CaptureError, EngineJobs, EngineReplayViewer, ReplayCapturer, capturer as capturer_module, deps, find_sc2_dir, find_uv
from sc_analyzer.capture import engine_viewer as engine_viewer_module
from sc_analyzer.capture.capturer import REQUIREMENTS
from sc_analyzer.capture.engine_viewer import RENDER, SAMPLE_LOOPS
from sc_analyzer.capture.locks import file_lock
from sc_analyzer.capture.recorder import Recorder
from sc_analyzer.recording import RecordingStore
from sc_analyzer.tools import ReplayTools
from sc_analyzer.viewer import Moment, ReplayToView
from tests.fake_replay import LENGTH_LOOPS, REPLAY, REPLAY_ID, FakeReplayCache

PLAYERS = ((1, "SpeCial"), (2, "Me"))
GAME = ReplayToView(Path("game.SC2Replay"), REPLAY_ID, 481, None, 98745, players=PLAYERS, length_loops=LENGTH_LOOPS)


def install_sc2(root: Path, *builds: int) -> Path:
    for build in builds:
        exe = root / "Versions" / f"Base{build}" / "SC2_x64.exe"
        exe.parent.mkdir(parents=True)
        exe.write_bytes(b"")
    return root


def units_at(loop):
    """What the fake engine sees: two Marines walking east, a Stalker, an SCV, and a Medivac with a Marine inside."""
    walk = loop / 100
    return [
        {"id": 1, "owner": 1, "type": "Marine", "x": 40.0 + walk, "y": 50.0, "hp": 45.0},
        {"id": 2, "owner": 1, "type": "Marine", "x": 41.0 + walk, "y": 50.0, "hp": 45.0},
        {"id": 5, "owner": 1, "type": "SCV", "x": 20.0, "y": 20.0},
        {"id": 6, "owner": 1, "type": "Medivac", "x": 60.0, "y": 60.0},
        {"id": 7, "owner": 1, "type": "Marine", "in": 6, "hp": 45.0},
        {"id": 3, "owner": 2, "type": "Stalker", "x": 80.0, "y": 30.0, "shield": 80.0},
    ]


class FakeRender:
    """Stands in for `uv run ... render.py`: records the game (a real recording of units_at) and
    saves each requested moment, auto-centering on (40, 50), as render.py would."""

    def __init__(self, stop_after=None, ok=True):
        self.requests, self.stop_after, self.ok = [], stop_after, ok

    def __call__(self, command, log, env, timeout):
        assert command[-3] == str(RENDER)
        request = json.loads(Path(command[-1]).read_text())
        self.requests.append(request)
        with log.open("a") as out:
            record = request["record"]
            if record is not None:
                with file_lock(record["lock"], blocking=False) as acquired:
                    if not acquired:
                        out.write('{"stage": "recording_elsewhere"}\n')
                    else:
                        out.write('{"stage": "replay_started", "recording": true}\n')
                        recorder = Recorder(record["folder"], record["token"], record["sample_loops"], record["keyframe_loops"], {
                            "replay_id": request["replay_id"], "base_build": 98745, "duration_loops": LENGTH_LOOPS, "players": request["players"],
                        })  # fmt: skip
                        for loop in [*range(0, LENGTH_LOOPS, record["sample_loops"]), LENGTH_LOOPS]:
                            recorder.observe(loop, units_at(loop))
                        recorder.finish(LENGTH_LOOPS - record["sample_loops"], {p["pid"] for p in request["players"]})
                        recorder.close()
                        out.write('{"stage": "recorded"}\n')
            if request["moments"]:
                out.write('{"stage": "replay_started", "recording": false}\n')
            for i, moment in enumerate(request["moments"][: self.stop_after]):
                Path(moment["screenshot"]).write_bytes(b"png")
                Path(moment["minimap"]).write_bytes(b"png")
                loop = moment["loop"] + 1
                Path(moment["units"]).write_text("".join(json.dumps(r) + "\n" for r in units_at(loop)))
                shot = {"stage": "shot", "index": i, "loop": loop, "center": moment["center"] or [40.0, 50.0], "group": 2}
                out.write(json.dumps(shot) + "\n")
        return self.ok and self.stop_after is None


def capturer(tmp_path, engine, *builds, fetch=lambda replay: ["cached s2ma a697c634"]):
    sc2 = install_sc2(tmp_path / "StarCraft II", *builds)
    return ReplayCapturer(sc2, "uv", fetch=fetch, run=engine)


def at_once(work):
    work()


def engine_viewer(tmp_path, render, jobs=None, builds=(98745,)):
    sc2 = tmp_path / "StarCraft II"
    capture = ReplayCapturer(sc2 if sc2.exists() else install_sc2(sc2, *builds), "uv", fetch=lambda replay: ["cached s2ma a697c634"], run=render)
    return EngineReplayViewer(capture, tmp_path / "cache" / "shots", RecordingStore(tmp_path / "cache" / "recordings"), jobs or EngineJobs(spawn=at_once))


# --- the engine's environment ---


def test_the_engine_runs_in_its_own_environment(tmp_path):
    render = FakeRender()
    calls = []

    def run(command, log, env, timeout):
        calls.append((command, env))
        return render(command, log, env, timeout)

    engine_viewer(tmp_path, run).view(GAME, [Moment(60)])
    [(command, env)] = calls
    assert command[:8] == ["uv", "run", "--no-project", "--python", "3.12", "--with-requirements", str(REQUIREMENTS), "python"]
    assert command[8] == str(RENDER) and command[9] == "game.SC2Replay"
    assert env["SC2PATH"] == str(tmp_path / "StarCraft II")
    log = next((tmp_path / "cache" / "shots" / REPLAY_ID[:16]).glob("_render-*.log"))
    assert log.read_text().startswith("cached s2ma a697c634\n")


def test_the_engine_matching_the_replay_must_be_installed(tmp_path):
    render = FakeRender()
    viewer = engine_viewer(tmp_path, render, builds=(98745, 99001))
    with pytest.raises(CaptureError, match="needs StarCraft II build 98310, and this computer has 98745, 99001"):
        viewer.record(GAME.__class__(**{**GAME.__dict__, "base_build": 98310}))
    assert render.requests == []


def test_starcraft_and_uv_are_found_from_the_environment(tmp_path):
    sc2 = install_sc2(tmp_path / "Games" / "StarCraft II", 98745)
    assert find_sc2_dir({"SC2PATH": str(sc2)}) == sc2
    assert find_sc2_dir({"SC2PATH": str(tmp_path / "missing")}) in (None, Path(r"C:\Program Files (x86)\StarCraft II"))
    assert find_uv({"UV": r"C:\Users\me\.local\bin\uv.exe"}) == r"C:\Users\me\.local\bin\uv.exe"


def test_the_engine_scripts_need_nothing_from_this_project():
    folder = RENDER.parent
    for name in ("render.py", "engine.py", "frames.py", "recorder.py", "locks.py"):
        assert "sc_analyzer" not in (folder / name).read_text().split('"""', 2)[2]  # they run in their own environment


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_engines_still_running_are_stopped_when_the_server_exits(platform, monkeypatch):
    class Process:
        pid, killed, waited = 4321, False, False

        def kill(self):
            self.killed = True

        def wait(self, timeout=None):
            self.waited = True
            return 0

    commands = []
    monkeypatch.setattr(capturer_module.sys, "platform", platform)
    monkeypatch.setattr(capturer_module.subprocess, "run", lambda args, **kw: commands.append(args))
    process = Process()
    capturer_module._RUNNING.add(process)
    try:
        capturer_module._stop_engines()
    finally:
        capturer_module._RUNNING.discard(process)
    if platform == "win32":  # the engine and the StarCraft II it started
        assert commands == [["taskkill", "/F", "/T", "/PID", "4321"]] and not process.killed
    else:
        assert commands == [] and process.killed
    assert process.waited


# --- recording and rendering ---


def test_recording_is_a_run_of_its_own(tmp_path):
    render = FakeRender()
    viewer = engine_viewer(tmp_path, render)
    result = viewer.record(GAME)

    [request] = render.requests
    assert request["replay_id"] == REPLAY_ID
    assert request["players"] == [{"pid": 1, "name": "SpeCial"}, {"pid": 2, "name": "Me"}]
    assert request["record"]["sample_loops"] == SAMPLE_LOOPS
    assert request["record"]["lock"] == str(viewer.recordings.writer_lock(REPLAY_ID))
    assert request["moments"] == []  # render.py minimizes an engine that only records
    assert (result.status, result.shots) == ("ready", ()) and viewer.recordings.manifest(REPLAY_ID) is not None


def test_screenshots_dont_need_the_recording(tmp_path):
    render = FakeRender()
    viewer = engine_viewer(tmp_path, render)
    result = viewer.view(GAME, [Moment(400, (80, 30), "fight"), Moment(300)])

    [request] = render.requests
    assert request["record"] is None and viewer.recordings.manifest(REPLAY_ID) is None
    assert [(m["loop"], m["center"], m["distance"]) for m in request["moments"]] == [(8960, [80, 30], 45.0), (6720, None, 45.0)]
    token = Path(request["moments"][0]["units"]).stem.split("-")[-1].removesuffix("_units")
    assert Path(request["moments"][0]["screenshot"]).name == f"06m40s_80_30-{token}.png"  # files of this run's own
    assert result.status == "ready"
    fight, army = result.shots
    assert (fight.moment, fight.shown_loop, fight.reused) == (Moment(400, (80, 30), "fight"), 8961, False)
    assert army.moment.center == (40.0, 50.0)  # where the engine put the camera
    assert {r["id"] for r in fight.unit_rows} == {1, 2, 3, 5, 6, 7} and fight.units.name.endswith("_units.jsonl")


def test_shots_are_reused(tmp_path):
    render = FakeRender()
    viewer = engine_viewer(tmp_path, render)
    viewer.view(GAME, [Moment(300)])
    again = viewer.view(GAME, [Moment(300, note="again"), Moment(60, (10, 20))])

    assert len(render.requests) == 2
    assert [m["loop"] for m in render.requests[1]["moments"]] == [1344]  # only the new one
    reused, new = again.shots
    assert (reused.reused, reused.moment) == (True, Moment(300, (40.0, 50.0), "again"))
    assert new.reused is False
    assert viewer.view(GAME, [Moment(300)]).shots[0].reused and len(render.requests) == 2


def test_a_game_is_recorded_once(tmp_path):
    render = FakeRender()
    viewer = engine_viewer(tmp_path, render)
    assert viewer.record(GAME).status == "ready"
    assert viewer.record(GAME).status == "ready" and len(render.requests) == 1  # no engine needed
    viewer.view(GAME, [Moment(300)])
    assert render.requests[1]["record"] is None  # screenshots never record


def test_screenshots_need_a_moment(tmp_path):
    with pytest.raises(ValueError, match="at least one moment"):
        engine_viewer(tmp_path, FakeRender()).view(GAME, [])


def test_wide_moments_are_rendered_farther_out_and_saved_apart(tmp_path):
    render = FakeRender()
    viewer = engine_viewer(tmp_path, render)
    viewer.view(GAME, [Moment(300, (80, 30))])
    result = viewer.view(GAME, [Moment(300, (80, 30), wide=True), Moment(300, (80, 30))])

    [wide] = render.requests[1]["moments"]  # the close-up was reused
    assert wide["distance"] == 60.0 and Path(wide["screenshot"]).name.startswith("05m00s_80_30_wide-")
    assert [(s.moment.wide, s.reused) for s in result.shots] == [(True, False), (False, True)]


def pointer(tmp_path, stem="05m00s_army"):
    return tmp_path / "cache" / "shots" / REPLAY_ID[:16] / f"{stem}.json"


@pytest.mark.parametrize("damage", [
    lambda meta: meta | {"distance": 0},  # another camera
    lambda meta: meta | {"version": 1},  # before units were saved
    lambda meta: meta | {"observer": 1},
    lambda meta: {k: v for k, v in meta.items() if k != "shown_loop"},
    lambda meta: "{not json",
])  # fmt: skip
def test_a_shot_that_isnt_complete_and_current_is_rendered_again(tmp_path, damage):
    render = FakeRender()
    viewer = engine_viewer(tmp_path, render)
    viewer.view(GAME, [Moment(300)])
    meta = json.loads(pointer(tmp_path).read_text())
    changed = damage(meta)
    pointer(tmp_path).write_text(changed if isinstance(changed, str) else json.dumps(changed))
    assert viewer.view(GAME, [Moment(300)]).shots[0].reused is False
    assert len(render.requests) == 2


def test_a_shot_whose_files_are_gone_is_rendered_again(tmp_path):
    render = FakeRender()
    viewer = engine_viewer(tmp_path, render)
    [shot] = viewer.view(GAME, [Moment(300)]).shots
    shot.units.unlink()
    assert viewer.view(GAME, [Moment(300)]).shots[0].reused is False


def test_moments_with_the_same_file_are_rendered_once(tmp_path):
    render = FakeRender()
    viewer = engine_viewer(tmp_path, render)
    shots = viewer.view(GAME, [Moment(300, note="a"), Moment(300, note="b"), Moment(60, (10, 20)), Moment(60, (10.3, 19.8))]).shots
    [request] = render.requests
    assert [m["loop"] for m in request["moments"]] == [6720, 1344]
    assert [s.moment for s in shots] == [
        Moment(300, (40.0, 50.0), "a"), Moment(300, (40.0, 50.0), "b"),  # where the engine put the camera
        Moment(60, (10, 20)), Moment(60, (10, 20)),  # where it was rendered
    ]  # fmt: skip


def test_a_run_that_fails_is_reported_once_and_retried(tmp_path):
    viewer = engine_viewer(tmp_path, FakeRender(stop_after=1))
    with pytest.raises(CaptureError, match="couldn't process"):
        viewer.view(GAME, [Moment(60), Moment(120)])
    assert not pointer(tmp_path, "02m00s_army").exists()  # nothing published for the shot it didn't finish
    viewer._capturer._run = FakeRender()
    assert viewer.view(GAME, [Moment(60), Moment(120)]).status == "ready"


def test_a_failed_run_is_reported_to_the_tool_that_needs_it(tmp_path):
    later = Later()
    viewer = engine_viewer(tmp_path, FakeRender(), EngineJobs(spawn=later))
    assert viewer.record(GAME).status == "processing"
    later.finish()
    viewer._capturer._run = FakeRender(stop_after=0)
    assert viewer.view(GAME, [Moment(60)]).status == "processing"
    later.finish()  # fails, and nobody has polled yet
    assert viewer.record(GAME).status == "ready"  # recorded: the screenshots' failure isn't its own
    viewer._capturer._run = FakeRender()
    assert viewer.view(GAME, [Moment(300)]).status == "processing"  # other shots: not its failure either
    later.finish()
    with pytest.raises(CaptureError):
        viewer.view(GAME, [Moment(60)])


def test_two_failed_screenshot_runs_are_each_reported(tmp_path):
    later = Later()
    viewer = engine_viewer(tmp_path, FakeRender(stop_after=0), EngineJobs(spawn=later))
    for seconds in (60, 300):
        assert viewer.view(GAME, [Moment(seconds)]).status == "processing"
        later.finish()  # fails, nobody has polled yet
    for seconds in (60, 300):
        with pytest.raises(CaptureError):
            viewer.view(GAME, [Moment(seconds)])


def test_a_call_for_other_shots_of_a_running_game_waits_its_turn(tmp_path):
    later = Later()
    viewer = engine_viewer(tmp_path, FakeRender(), EngineJobs(spawn=later))
    assert viewer.view(GAME, [Moment(60)]).status == "processing"
    other = viewer.view(GAME, [Moment(300)])
    assert (other.status, other.busy_with) == ("busy", "screenshots of game.SC2Replay")
    assert viewer.view(GAME, [Moment(60)]).status == "processing"


def test_a_shot_whose_pointer_cant_be_saved_is_still_returned(tmp_path, monkeypatch):
    real = os.replace

    def locked(src, dst):
        if Path(dst).parent.parent.name == "shots":  # a shot's pointer (not the recording's manifest)
            raise PermissionError("in use")
        return real(src, dst)

    monkeypatch.setattr(engine_viewer_module.os, "replace", locked)
    render = FakeRender()
    viewer = engine_viewer(tmp_path, render)
    [shot] = viewer.view(GAME, [Moment(300)]).shots
    assert shot.screenshot.is_file() and not pointer(tmp_path).exists()


def test_returned_files_survive_trimming(tmp_path):
    render = FakeRender()
    viewer = engine_viewer(tmp_path, render)
    [old] = viewer.view(GAME, [Moment(300)]).shots
    past = time.time() - 3 * 3600
    for f in (tmp_path / "cache" / "shots").rglob("*"):
        os.utime(f, (past, past))
    viewer._max_cache_bytes = 1
    [again] = viewer.view(GAME, [Moment(300)]).shots
    assert again.reused and all(f.is_file() for f in again.files())
    assert pointer(tmp_path).is_file()  # kept with its files, so the shot is still found
    viewer.view(GAME, [Moment(300)])
    assert len(render.requests) == 1


# --- in the background ---


class Later:
    """Runs a job when told to."""

    def __init__(self):
        self.work = []

    def __call__(self, work):
        self.work.append(work)

    def finish(self):
        while self.work:
            self.work.pop(0)()


def test_a_long_run_is_polled_until_ready(tmp_path):
    later = Later()
    viewer = engine_viewer(tmp_path, FakeRender(), EngineJobs(spawn=later))
    first = viewer.view(GAME, [Moment(300)])
    assert first.status == "processing" and first.ready_in_s > 0
    assert viewer.view(GAME, [Moment(300)]).status == "processing"  # same job, not a second one
    other = GAME.__class__(**{**GAME.__dict__, "replay_id": "ff" * 32, "path": Path("other.SC2Replay")})
    busy = viewer.record(other)
    assert (busy.status, busy.busy_with) == ("busy", "screenshots of game.SC2Replay")
    recording = viewer.record(GAME)  # the same game, but other work: it waits too
    assert (recording.status, recording.busy_with) == ("busy", "screenshots of game.SC2Replay")
    later.finish()
    [shot] = viewer.view(GAME, [Moment(300)]).shots
    assert shot.reused is False  # rendered for this request


def test_a_running_job_survives_rebuilt_tools(tmp_path):
    later, jobs = Later(), EngineJobs(spawn=Later())
    jobs = EngineJobs(spawn=later)
    render = FakeRender()
    engine_viewer(tmp_path, render, jobs).view(GAME, [Moment(300)])
    rebuilt = engine_viewer(tmp_path, render, jobs)  # e.g. after a settings change
    assert rebuilt.view(GAME, [Moment(300)]).status == "processing"
    later.finish()
    assert len(render.requests) == 1 and rebuilt.view(GAME, [Moment(300)]).status == "ready"


def test_a_game_being_recorded_elsewhere_isnt_recorded_twice(tmp_path):
    render = FakeRender()
    viewer = engine_viewer(tmp_path, render)
    with file_lock(viewer.recordings.writer_lock(REPLAY_ID)):  # another server's engine
        result = viewer.record(GAME)
        assert (result.status, result.elsewhere) == ("processing", True)
    assert render.requests == []
    assert viewer.record(GAME).status == "ready"  # the lock was released without a recording: record here


def test_progress_comes_from_the_engine_log(tmp_path):
    from sc_analyzer.capture.jobs import Job

    log = tmp_path / "run.log"
    job = Job(REPLAY_ID, "game.SC2Replay", log, 36000, record=True, moment_loops=(), started=0.0)
    log.write_text('{"stage": "replay_started", "recording": true}\n{"stage": "progress", "loop": 0, "s": 0.0}\n'
                   '{"stage": "progress", "loop": 6000, "s": 60.0}\n')
    progress = EngineJobs().progress(job, now=90.0)
    assert progress.loop == 6000
    assert progress.ready_in_s == 300  # 30000 loops left at 100 loops a second


# --- the tool ---


def test_process_replay_on_windows(tmp_path):
    render = FakeRender()
    tools = ReplayTools(FakeReplayCache(), viewer=engine_viewer(tmp_path, render))
    specs = {s.name: s for s in tools.specs()}
    assert {"process_replay", "view_replay", "get_unit_paths"} <= set(specs)
    assert not {"replay_viewer_status", "close_replay", "capture_replay"} & set(specs)
    assert set(specs["process_replay"].input_schema["properties"]) == {"path", "me"}
    result = specs["process_replay"].fn({"path": "game.SC2Replay"})
    assert (result["status"], result["recorded"], result["game_length"]) == ("ready", True, "8:01")
    assert result["players"][0] == {"name": "SpeCial", "you": False, "race": "Terran", "id": 1}
    assert tools.get_unit_positions({"path": "game.SC2Replay", "time": "5:00"})["source"] == "recording"


def test_view_replay_on_windows(tmp_path):
    render = FakeRender()
    tools = ReplayTools(FakeReplayCache(), viewer=engine_viewer(tmp_path, render))
    view = next(s for s in tools.specs() if s.name == "view_replay")
    assert view.description.startswith("Screenshots of moments") and "process_replay" in view.description
    assert "wide" in view.input_schema["properties"]["moments"]["items"]["properties"]
    result = view.fn({"path": "game.SC2Replay", "moments": [{"time": "5:00"}, {"time": "6:00", "wide": True}]})
    assert result["positions"] == "exact" and "recorded" not in result
    # Not a ladder game: no color, since custom games' colors in the images aren't known.
    assert result["players"][0] == {"name": "SpeCial", "you": False, "race": "Terran", "id": 1}
    moment = result["moments"][0]
    assert moment["units_file"].endswith("_units.jsonl")
    terran = moment["players"][0]
    assert terran["army_groups"][0] == {"units": {"Marine": 2}, "center": [108, 50], "spread": 0.5}
    assert {"units": {"Marine": 1, "Medivac": 1}, "center": [60, 60], "spread": 0.0} in terran["army_groups"]  # cargo at its carrier
    assert render.requests[-1]["moments"][-1]["distance"] == 60.0


def test_ladder_players_get_their_colors_in_the_images(tmp_path):
    from dataclasses import replace

    class Ladder:
        def get(self, path):
            return replace(REPLAY, category="Ladder")  # recorded as player 1 Red, player 2 Blue

    tools = ReplayTools(Ladder(), viewer=engine_viewer(tmp_path, FakeRender()))
    result = tools.view_replay({"path": "game.SC2Replay", "moments": [{"time": "5:00"}]})
    assert [(p["id"], p["color"]) for p in result["players"]] == [(1, "Blue"), (2, "Red")]  # the API swaps them


def test_only_1v1_games_are_processed(tmp_path):
    from dataclasses import replace

    class TeamGame:
        def get(self, path):
            return replace(REPLAY, game_type="2v2")

    tools = ReplayTools(TeamGame(), viewer=engine_viewer(tmp_path, FakeRender()))
    with pytest.raises(ValueError, match="Only 1v1"):
        tools.process_replay({"path": "game.SC2Replay"})


# --- dependencies ---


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
    assert list(tmp_path.rglob("*.tmp")) == []


def test_a_download_that_does_not_match_its_hash_is_rejected(tmp_path):
    handle = handle_for(b"map")
    with pytest.raises(ValueError, match="doesn't match its hash"):
        deps.fetch_dependencies([handle], cache=tmp_path, download=lambda url: b"tampered")
    assert list(tmp_path.rglob("*.s2ma")) == []


def test_two_fetches_of_one_file_dont_trip_over_each_other(tmp_path, monkeypatch):
    handle = handle_for(b"map")
    final = tmp_path / handle.hash[:2] / handle.hash[2:4] / f"{handle.hash}.s2ma"

    def download(url):
        # The other server finishes its download of the same file meanwhile, and holds it open.
        final.parent.mkdir(parents=True, exist_ok=True)
        final.write_bytes(b"map")
        monkeypatch.setattr(Path, "replace", lambda self, target: (_ for _ in ()).throw(PermissionError("in use")))
        return b"map"

    lines = deps.fetch_dependencies([handle], cache=tmp_path, download=download)
    assert lines[0].startswith("downloaded") and final.read_bytes() == b"map"
    assert list(tmp_path.rglob("*.tmp")) == []
