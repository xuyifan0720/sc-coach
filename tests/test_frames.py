"""The engine pass without the engine: capture/frames.py driven by a fake controller."""

import hashlib
import json

import pytest

from sc_analyzer.capture import frames
from sc_analyzer.capture.recorder import Recorder
from sc_analyzer.recording.reader import load_segment, read_manifest
from tests.fake_engine import ARMY_TYPES, NAMES, FakeController, LaggingController, ended, passenger, unit


def test_a_row_has_only_the_fields_the_engine_reported():
    stalker = unit(7, 2, 74, 30.5, 40.25, health=80.0, health_max=80.0, shield=80.0, shield_max=80.0, cloak=3, is_flying=False)
    [row] = frames.unit_lines(stalker, NAMES)
    assert row == {
        "id": 7, "owner": 2, "type": "Stalker", "x": 30.5, "y": 40.25, "z": 10.0,
        "hp": 80.0, "hp_max": 80.0, "shield": 80.0, "shield_max": 80.0, "cloak": "NotCloaked", "flying": False,
    }  # fmt: skip
    assert "energy" not in row and "build_progress" not in row  # not reported, so not zero


def test_a_position_needs_both_coordinates():
    [row] = frames.unit_lines(unit(7, 2, 74, x=30.0), NAMES)  # only x reported
    assert "x" not in row and "y" not in row
    assert not frames.has_xy(unit(7, 2, 74, x=30.0))


def test_cargo_is_listed_inside_its_carrier():
    medivac = unit(3, 1, 54, 50.0, 60.0, passengers=[passenger(9, 48, health=45.0, health_max=45.0)])
    carrier, marine = frames.unit_lines(medivac, NAMES)
    assert marine == {"id": 9, "owner": 1, "type": "Marine", "in": 3, "hp": 45.0, "hp_max": 45.0}
    assert carrier["id"] == 3


def test_float32_values_are_kept_exactly_and_short():
    import struct

    value = struct.unpack("<f", struct.pack("<f", 45.1))[0]  # 45.099998474121094
    assert frames.f32(value) == 45.1
    assert struct.pack("<f", frames.f32(value)) == struct.pack("<f", value)


def test_a_replay_is_read_only_if_it_is_the_one_identified(tmp_path):
    replay = tmp_path / "game.SC2Replay"
    replay.write_bytes(b"replay")
    expected = hashlib.sha256(b"replay").hexdigest()
    assert frames.verified_replay(replay, expected) == b"replay"
    replay.write_bytes(b"another game")  # replaced after the call identified it
    with pytest.raises(frames.ReplayMismatch):
        frames.verified_replay(replay, expected)


def marines(loop):
    """A Marine of each player walking right, and a Nexus; a Stalker from loop 50."""
    units = [unit(1, 1, 48, 10.0 + loop, 20.0), unit(2, 2, 48, 100.0 - loop, 20.0), unit(3, 2, 59, 150.0, 150.0)]
    if loop >= 50:
        units.append(unit(4, 2, 74, 120.0, 120.0))
    return units


def run(tmp_path, moments, *, record=True, start=0, end=200, sample=8, keyframe=40):
    controller = FakeController(marines, loop=start, end=end)
    stages = []
    recorder = Recorder(tmp_path / "rec", "t0", sample, keyframe, {"replay_id": "r", "players": [], "duration_loops": end}) if record else None
    moments = [
        {"index": i, "loop": loop, "center": center, "distance": 45.0, "units": str(tmp_path / f"m{i}.jsonl")}
        for i, (loop, center) in enumerate(moments)
    ]
    shown = frames.play(
        controller, moments, players={1, 2}, names=NAMES, army_types=ARMY_TYPES, middle=(88.0, 88.0),
        last=end - 2, duration_loops=end, move_camera=lambda c, d: controller.cameras.append((c, d)),
        save_images=lambda observation, m: None, ended=ended, log=stages.append,
        recorder=recorder, sample_loops=sample if record else None,
    )
    return controller, recorder, shown, stages


def recorded_loops(recorder):
    recorder.finish(0, set())
    manifest = read_manifest(recorder.folder)
    return [loop for i in range(len(manifest.segments)) for loop, _ in load_segment(manifest, i).states()]


def test_samples_and_moments_share_one_pass(tmp_path):
    controller, recorder, shown, _ = run(tmp_path, [(30, None), (100, [5.0, 5.0])])
    loops = recorded_loops(recorder)
    assert all(b - a <= 8 for a, b in zip(loops, loops[1:]))  # never more than sample_loops apart
    assert 30 in loops and 31 in loops  # the moment's frame, then the one after the camera step
    assert shown[0]["loop"] == 31 and shown[1]["loop"] == 101
    assert loops[-1] == 200  # recorded to the end of the game


def test_a_moment_is_shown_with_every_unit_of_its_frame(tmp_path):
    _, _, shown, _ = run(tmp_path, [(60, None)])
    rows = [json.loads(line) for line in (tmp_path / "m0.jsonl").read_text().splitlines()]
    marine = next(r for r in rows if r["id"] == 1)
    assert marine["x"] == 10.0 + shown[0]["loop"]  # the frame after the camera step
    assert {r["id"] for r in rows} == {1, 2, 3, 4}


def test_the_camera_goes_to_the_biggest_army_group(tmp_path):
    controller, _, shown, _ = run(tmp_path, [(45, None)], record=False)
    assert controller.cameras == [((55.0, 20.0), 45.0)]  # the two Marines meet in the middle at 45
    assert shown[0]["group"] == 2


def test_two_moments_at_one_time_show_consecutive_loops(tmp_path):
    controller, _, shown, _ = run(tmp_path, [(40, None), (40, [1.0, 1.0])])
    assert {shown[0]["loop"], shown[1]["loop"]} == {41, 42}


def test_a_moment_at_the_start_needs_no_step_back(tmp_path):
    controller, _, shown, _ = run(tmp_path, [(0, None)], start=0)
    assert shown[0]["loop"] == 1  # the camera step


def test_moments_at_the_end_stay_inside_the_game(tmp_path):
    controller, recorder, shown, _ = run(tmp_path, [(200, None)] * 5, end=200)
    assert sorted(s["loop"] for s in shown.values()) == [194, 195, 196, 197, 198]  # last = end - 2
    assert recorded_loops(recorder)[-1] == 200


def test_a_pass_that_starts_late_still_fits_its_moments(tmp_path):
    _, _, shown, _ = run(tmp_path, [(10, None), (20, None)], start=15, record=False)
    assert sorted(s["loop"] for s in shown.values()) == [16, 21]
    with pytest.raises(RuntimeError, match="loops left"):
        run(tmp_path, [(10, None)] * 3, start=196, end=200, record=False)


def test_without_recording_the_pass_stops_at_the_last_moment(tmp_path):
    controller, _, _, _ = run(tmp_path, [(60, None)], record=False)
    assert controller.loop == 61


def test_a_replay_that_stops_advancing_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(frames, "SETTLE_STALL_S", 0.0)
    monkeypatch.setattr(frames.time, "sleep", lambda s: None)
    controller = FakeController(marines, loop=0, end=100)
    controller.step = lambda loops: None  # the loop never moves
    with pytest.raises(RuntimeError, match="stopped"):
        frames.play(
            controller, [], players={1, 2}, names=NAMES, army_types=ARMY_TYPES, middle=(0.0, 0.0),
            last=98, duration_loops=100, move_camera=None, save_images=None, ended=ended, log=lambda s: None,
            recorder=Recorder(tmp_path / "rec", "t", 8, 40, {}), sample_loops=8,
        )


def test_progress_is_logged_as_the_game_plays(tmp_path):
    _, _, _, stages = run(tmp_path, [], end=1000)
    progress = [s["loop"] for s in stages if s["stage"] == "progress"]
    assert progress[0] == 0 and progress[-1] >= 1000 - frames.PROGRESS_LOOPS


def test_a_step_the_engine_answers_early_is_waited_for(tmp_path, monkeypatch):
    monkeypatch.setattr(frames.time, "sleep", lambda s: None)
    controller = LaggingController(marines, loop=0, end=2000, per_observe=100)
    moments = [{"index": i, "loop": loop, "center": None, "distance": 45.0, "units": str(tmp_path / f"m{i}.jsonl")} for i, loop in enumerate((700, 1500))]
    shown = frames.play(
        controller, moments, players={1, 2}, names=NAMES, army_types=ARMY_TYPES, middle=(0.0, 0.0),
        last=1998, duration_loops=2000, move_camera=lambda c, d: None, save_images=lambda o, m: None,
        ended=ended, log=lambda s: None,
    )
    assert [shown[0]["loop"], shown[1]["loop"]] == [701, 1501]  # not past the moment
    assert controller.steps == [700, 1, 799, 1]
