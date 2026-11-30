import os

from pathlib import Path

import pytest

from sc_analyzer.replay.library import baseline_replay_dirs, default_replay_dirs, recent_replays, scan_replays


def make_replay(folder, name, mtime):
    path = folder / name
    path.write_bytes(b"x")
    os.utime(path, (mtime, mtime))
    return path


def test_default_replay_dirs_finds_every_account(tmp_path):
    accounts = tmp_path / "Library/Application Support/Blizzard/StarCraft II/Accounts"
    for region in ("1-S2-1-111", "2-S2-1-222"):
        (accounts / "100000001" / region / "Replays/Multiplayer").mkdir(parents=True)
    (accounts / "100000001" / "Hotkeys").mkdir()

    dirs = default_replay_dirs(home=tmp_path)
    assert [d.parent.parent.name for d in dirs] == ["1-S2-1-111", "2-S2-1-222"]


def test_default_replay_dirs_none(tmp_path):
    assert default_replay_dirs(home=tmp_path) == []


def test_recent_replays_newest_first_with_paging(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    make_replay(a, "old.SC2Replay", 1_000)
    make_replay(b, "newest.SC2Replay", 3_000)
    make_replay(a, "middle.SC2Replay", 2_000)
    make_replay(a, "notes.txt", 4_000)  # not a replay

    names = [f.path.name for f in recent_replays([a, b], limit=10)]
    assert names == ["newest.SC2Replay", "middle.SC2Replay", "old.SC2Replay"]
    assert [f.path.name for f in recent_replays([a, b], limit=1, offset=1)] == ["middle.SC2Replay"]


def test_recent_replays_skips_missing_folder(tmp_path):
    assert recent_replays([tmp_path / "gone"]) == []


def test_scan_replays_with_subfolders(tmp_path):
    (tmp_path / "IEM" / "final").mkdir(parents=True)
    make_replay(tmp_path, "loose.SC2Replay", 1_000)
    make_replay(tmp_path / "IEM" / "final", "map1.SC2Replay", 1_000)
    make_replay(tmp_path / "IEM", "notes.txt", 1_000)

    assert [e.name for e in scan_replays([tmp_path])] == ["loose.SC2Replay"]
    assert sorted(e.name for e in scan_replays([tmp_path], subfolders=True)) == ["loose.SC2Replay", "map1.SC2Replay"]


def test_baseline_replay_dirs_come_from_the_config(tmp_path):
    config = tmp_path / "config.toml"
    assert baseline_replay_dirs(config) == []  # no config file

    config.write_text('[player]\nhandles = ["1-S2-1-1111111"]\n')
    assert baseline_replay_dirs(config) == []  # nothing set

    config.write_text('[baseline]\nfolders = ["~/pros", "/data/packs"]\n')
    assert baseline_replay_dirs(config) == [Path.home() / "pros", Path("/data/packs")]


def test_bad_baseline_folders_in_config(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text('[baseline]\nfolders = "~/pros"\n')
    with pytest.raises(ValueError, match="list of folder paths"):
        baseline_replay_dirs(config)
