"""Recordings: written by capture/recorder.py, read back by sc_analyzer.recording."""

import errno
import hashlib
import json
import os
import sys
import threading
import time

import pytest

from sc_analyzer.capture.locks import file_lock
from sc_analyzer.capture.recorder import Recorder, RecordingError, check_manifest
from sc_analyzer.recording import RecordingDamaged, RecordingStore, last_seen, position
from sc_analyzer.recording.reader import load_segment, read_manifest

REPLAY_ID = "ab12" * 16
HISTORY = {"last_x", "last_y", "last_loop"}


def marine(x, **extra):
    return {"id": 1, "owner": 1, "type": "Marine", "x": x, "y": 20.0, "hp": 45.0, **extra}


# What the engine saw, loop by loop: a Marine walks, loads into a Medivac and unloads; a
# Stalker appears, loses its shield field, then dies; a Zergling morphs and changes owner.
OBSERVATIONS = {
    0: [marine(10.0), {"id": 2, "owner": 2, "type": "Stalker", "x": 50.0, "y": 50.0, "shield": 80.0}],
    3: [marine(12.0), {"id": 2, "owner": 2, "type": "Stalker", "x": 50.0, "y": 50.0}],  # shield not reported
    6: [marine(14.0), {"id": 3, "owner": 1, "type": "Medivac", "x": 14.0, "y": 21.0}],  # Stalker gone
    9: [{"id": 1, "owner": 1, "type": "Marine", "hp": 45.0, "in": 3}, {"id": 3, "owner": 1, "type": "Medivac", "x": 30.0, "y": 25.0}],
    10: [{"id": 1, "owner": 1, "type": "Marine", "hp": 45.0, "in": 3}, {"id": 3, "owner": 1, "type": "Medivac", "x": 40.0, "y": 25.0}],
    13: [marine(40.5), {"id": 3, "owner": 1, "type": "Medivac", "x": 40.0, "y": 25.0}],
    16: [marine(40.5), {"id": 3, "owner": 1, "type": "Medivac", "x": 40.0, "y": 25.0}, {"id": 4, "owner": 2, "type": "Baneling", "x": 5.0, "y": 5.0}],
    19: [marine(40.5), {"id": 3, "owner": 1, "type": "Medivac", "x": 40.0, "y": 25.0}, {"id": 4, "owner": 1, "type": "BanelingCocoon", "x": 5.0, "y": 5.0}],
    21: [marine(40.5), {"id": 3, "owner": 1, "type": "Medivac", "x": 40.0, "y": 25.0}, {"id": 2, "owner": 2, "type": "Stalker"}],  # back, no position
}  # fmt: skip
META = {"replay_id": REPLAY_ID, "base_build": 98745, "duration_loops": 21, "players": [{"pid": 1, "name": "A"}, {"pid": 2, "name": "B"}]}


def record(folder, observations=OBSERVATIONS, keyframe=10, token="t1", players=frozenset({1, 2})):
    recorder = Recorder(folder, token, 3, keyframe, {**META, "duration_loops": max(observations)})
    for loop, units in observations.items():
        recorder.observe(loop, units)
    recorder.finish(max(observations) - 3, players)
    return read_manifest(folder)


def without_history(state):
    return {i: {k: v for k, v in r.items() if k not in HISTORY} for i, r in state.items()}


def state_at(manifest, loop):
    return load_segment(manifest, manifest.segment_index(loop)).state_at(loop)


def test_the_state_at_every_recorded_loop_is_what_the_engine_saw(tmp_path):
    manifest = record(tmp_path / "rec")
    for loop, units in OBSERVATIONS.items():
        as_of, state = state_at(manifest, loop)
        assert as_of == loop
        assert without_history(state) == {u["id"]: u for u in units}


def test_keyframes_start_each_interval_at_an_actual_loop(tmp_path):
    manifest = record(tmp_path / "rec")
    assert [(s["first_loop"], s["last_loop"]) for s in manifest.segments] == [(0, 9), (10, 19), (21, 21)]
    lines = (tmp_path / "rec" / manifest.segments[1]["file"]).read_text().splitlines()
    assert json.loads(lines[0])["keyframe"] == 10 and len(lines) == 4


def test_between_samples_the_last_recorded_loop_is_given(tmp_path):
    manifest = record(tmp_path / "rec")
    assert state_at(manifest, 5)[0] == 3
    assert state_at(manifest, 500)[0] == 21  # past the end: clamped to the last loop
    assert state_at(manifest, -4)[0] == 0


def test_only_changed_fields_are_written(tmp_path):
    manifest = record(tmp_path / "rec")
    lines = [json.loads(line) for line in (tmp_path / "rec" / manifest.segments[0]["file"]).read_text().splitlines()]
    assert lines[1] == {"loop": 3, "set": [{"id": 1, "x": 12.0}, {"id": 2, "shield": None}]}  # cleared: null
    assert lines[2]["gone"] == [2]
    unchanged = {0: [marine(10.0)], 3: [marine(10.0)]}
    lines = [json.loads(line) for line in (tmp_path / "same" / record(tmp_path / "same", unchanged, players={1}).segments[0]["file"]).read_text().splitlines()]
    assert lines[1] == {"loop": 3}  # recorded, with nothing to say


def test_cargo_is_where_its_carrier_is(tmp_path):
    _, state = state_at(record(tmp_path / "rec"), 10)
    assert position(state[1], state) == (40.0, 25.0)
    assert last_seen(state[1]) == (14.0, 20.0, 6)  # where it boarded


def test_a_unit_back_without_a_position_says_where_it_was_last(tmp_path):
    _, state = state_at(record(tmp_path / "rec"), 21)  # gone at 6, back at 21 in a new segment
    assert position(state[2], state) is None
    assert last_seen(state[2]) == (50.0, 50.0, 3)


def test_morphs_and_owner_changes_are_recorded(tmp_path):
    _, state = state_at(record(tmp_path / "rec"), 19)
    assert (state[4]["type"], state[4]["owner"]) == ("BanelingCocoon", 1)


def test_an_unfinished_recording_isnt_published(tmp_path):
    recorder = Recorder(tmp_path / "rec", "t1", 3, 10, META)
    recorder.observe(0, OBSERVATIONS[0])
    with pytest.raises(RecordingError):
        recorder.finish(21, {1, 2})
    recorder.close()
    assert read_manifest(tmp_path / "rec") is None
    recorder = Recorder(tmp_path / "one", "t1", 3, 10, META)
    recorder.observe(0, [marine(10.0)])
    with pytest.raises(RecordingError, match="never seen"):
        recorder.finish(0, {1, 2})


def test_a_recording_that_starts_late_isnt_published(tmp_path):
    recorder = Recorder(tmp_path / "rec", "t1", 16, 1344, {**META, "duration_loops": 64})
    for loop in (32, 48, 64):
        recorder.observe(loop, OBSERVATIONS[0])
    with pytest.raises(RecordingError, match="doesn't cover the game"):
        recorder.finish(48, {1, 2})
    assert read_manifest(tmp_path / "rec") is None


def test_observations_further_apart_than_a_sample_fail_the_recording(tmp_path):
    recorder = Recorder(tmp_path / "rec", "t1", 3, 10, META)
    recorder.observe(0, OBSERVATIONS[0])
    with pytest.raises(RecordingError, match="at most 3"):
        recorder.observe(4, OBSERVATIONS[3])
    recorder.close()


def test_a_segment_with_a_gap_inside_is_damaged(tmp_path):
    manifest = record(tmp_path / "rec")
    path = tmp_path / "rec" / manifest.segments[0]["file"]
    lines = path.read_text().splitlines(keepends=True)
    path.write_text(lines[0] + lines[-1])  # loops 0 and 9, 3 apart at most
    edit_manifest(tmp_path / "rec", lambda m: m["segments"][0].update(lines=2, sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
    with pytest.raises(RecordingDamaged, match="more than 3 apart"):
        load_segment(read_manifest(tmp_path / "rec"), 0)


def test_a_loop_is_never_recorded_twice(tmp_path):
    recorder = Recorder(tmp_path / "rec", "t1", 3, 10, META)
    recorder.observe(0, [marine(10.0)])
    recorder.observe(0, [marine(99.0)])
    recorder.observe(2, [marine(11.0)])
    recorder.close()
    assert recorder.last_loop == 2
    assert len((tmp_path / "rec" / "seg-0-t1.jsonl").read_text().splitlines()) == 2


def edit_manifest(folder, change):
    path = folder / "manifest.json"
    manifest = json.loads(path.read_text())
    change(manifest)
    path.write_text(json.dumps(manifest))


@pytest.mark.parametrize("change", [
    lambda m: m["segments"].pop(1),  # a middle segment missing: a gap
    lambda m: m["segments"].pop(0),  # the start of the game missing
    lambda m: m.update(segments=m["segments"][:1], last_loop=9),  # the end missing
    lambda m: m.update(duration_loops=100),  # a longer game than recorded
    lambda m: m["segments"][0].update(first_loop="0"),  # loops are numbers
    lambda m: m.update(sample_loops=3.0),
    lambda m: m["segments"].reverse(),
    lambda m: m.update(last_loop=30),
    lambda m: m.update(version=2),
    lambda m: m.update(observer=1),
    lambda m: m["segments"][0].update(file="../elsewhere.jsonl"),
])  # fmt: skip
def test_an_inconsistent_manifest_is_no_recording(tmp_path, change):
    record(tmp_path / "rec")
    edit_manifest(tmp_path / "rec", change)
    assert read_manifest(tmp_path / "rec") is None


def test_malformed_or_missing_manifests_are_no_recording(tmp_path):
    assert read_manifest(tmp_path / "nothing") is None
    record(tmp_path / "rec")
    for text in ("{not json", '{"version": 1}'):
        (tmp_path / "rec" / "manifest.json").write_text(text)
        assert read_manifest(tmp_path / "rec") is None


def test_the_engine_accepts_the_recordings_the_reader_does(tmp_path):
    record(tmp_path / "rec")
    raw = json.loads((tmp_path / "rec" / "manifest.json").read_text())
    check_manifest(raw, REPLAY_ID)  # render.py's check before recording again
    for bad, replay_id in (({**raw, "replay_id": "cd34" * 16}, REPLAY_ID), ({"version": 1}, None)):
        with pytest.raises((ValueError, KeyError)):
            check_manifest(bad, replay_id)


def test_a_segment_that_lost_its_last_line_is_damaged(tmp_path):
    manifest = record(tmp_path / "rec")
    path = tmp_path / "rec" / manifest.segments[0]["file"]
    path.write_text("".join(path.read_text().splitlines(keepends=True)[:-1]))  # cut at a line boundary
    with pytest.raises(RecordingDamaged):
        load_segment(manifest, 0)


# --- the store ---


@pytest.fixture
def store(tmp_path):
    return RecordingStore(tmp_path / "recordings")


def test_a_query_loads_the_segments_it_covers(store):
    record(store.folder(REPLAY_ID))
    loaded = store.load(REPLAY_ID, 5, 15)
    assert sorted(loaded.segments) == [0, 1]
    assert store.load("ff" * 32, 0, 0) is None  # no recording


def test_a_damaged_recording_is_dropped_and_made_again(store):
    manifest = record(store.folder(REPLAY_ID))
    path = store.folder(REPLAY_ID) / manifest.segments[1]["file"]
    path.write_text(path.read_text() + '{"loop": 99}\n')
    with pytest.raises(RecordingDamaged):
        store.load(REPLAY_ID, 15, 15)
    assert store.manifest(REPLAY_ID) is None  # the next process_replay records it again
    record(store.folder(REPLAY_ID), token="t2")
    assert store.load(REPLAY_ID, 15, 15) is not None


def test_eviction_removes_the_least_recently_used_recordings(tmp_path):
    store = RecordingStore(tmp_path / "recordings", max_bytes=1)
    old, new = "aa" * 32, "bb" * 32
    record(store.folder(old), {**OBSERVATIONS, **{}}, token="o")
    edit_manifest(store.folder(old), lambda m: m.update(replay_id=old))
    record(store.folder(new), token="n")
    edit_manifest(store.folder(new), lambda m: m.update(replay_id=new))
    past = time.time() - 100
    os.utime(store.folder(old) / "manifest.json", (past, past))
    with file_lock(store.writer_lock(new)):  # being written: skipped
        store.evict()
    assert not store.folder(old).exists() and store.folder(new).exists()


def test_left_over_files_are_cleaned_once_old(tmp_path, store):
    record(store.folder(REPLAY_ID))
    orphan = store.folder(REPLAY_ID) / "seg-0-dead.jsonl"
    orphan.write_text("{}\n")
    store.evict()
    assert orphan.exists()  # maybe a run still writing
    past = time.time() - 3 * 3600
    os.utime(orphan, (past, past))
    store.evict()
    assert not orphan.exists() and store.manifest(REPLAY_ID) is not None


def test_a_read_and_an_eviction_never_overlap(tmp_path):
    store = RecordingStore(tmp_path / "recordings", max_bytes=1)
    record(store.folder(REPLAY_ID))
    started = threading.Event()
    with file_lock(tmp_path / "recordings.lock"):  # a reader holding the lock
        evicting = threading.Thread(target=lambda: (started.set(), store.evict()))
        evicting.start()
        started.wait()
        time.sleep(0.2)
        assert store.folder(REPLAY_ID).exists()  # eviction waits for the reader
    evicting.join()
    assert not store.folder(REPLAY_ID).exists()


@pytest.mark.parametrize("error, held", [(errno.EACCES, True), (errno.EIO, False)])
def test_on_windows_only_a_lock_held_elsewhere_counts_as_held(tmp_path, monkeypatch, error, held):
    class Msvcrt:
        LK_NBLCK, LK_UNLCK = 2, 0

        @staticmethod
        def locking(fd, mode, size):
            raise OSError(error, os.strerror(error))

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "msvcrt", Msvcrt)
    if held:
        with file_lock(tmp_path / "a.lock", blocking=False) as acquired:
            assert not acquired
    else:
        with pytest.raises(OSError, match="a.lock"), file_lock(tmp_path / "a.lock"):
            pass
