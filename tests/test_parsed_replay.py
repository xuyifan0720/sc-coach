from types import SimpleNamespace

import pytest

from sc_analyzer.replay import InvalidReplayError, ReplayPlayer
from sc_analyzer.replay.sc2reader_loader import (
    _Hallucination,
    _is_hallucination,
    _player,
    _Replay,
    ability_table,
    load_parsed_replay,
)


def test_computer_player_has_no_account():
    # sc2reader's Computer has no clan_tag or mmr attribute at all.
    ai = SimpleNamespace(pid=2, name="A.I. 1 (Very Easy)", play_race="Zerg", result="Win", toon_handle=None, is_human=False)
    assert _player(ai) == ReplayPlayer(2, "A.I. 1 (Very Easy)", "", "Zerg", "Win", "", None, mmr=None, is_human=False)


def _fake_unit(name, born, killer_pid=None, killer_name=None):
    # Shaped like sc2reader's unit, as _is_hallucination reads it.
    return SimpleNamespace(
        name=name,
        type_history={born: SimpleNamespace(name=name)},
        started_at=born,
        hallucinated=False,  # never selected
        killed_by=SimpleNamespace(pid=killer_pid) if killer_pid else None,
        killing_unit=SimpleNamespace(name=killer_name) if killer_name else None,
    )


def test_hallucination_killed_by_the_enemy_is_marked_by_the_cast():
    # LiquidClem's 5:25 Phoenix in a pro PvT: never selected, shot down by a Marine
    # before it expired, so only the HallucinatePhoenix cast on its loop gives it away.
    casts = [_Hallucination(7292, 1, "Phoenix")]
    assert _is_hallucination(_fake_unit("Phoenix", 7292, killer_pid=2, killer_name="Marine"), 1, casts)


def test_real_unit_is_not_a_hallucination():
    casts = [_Hallucination(7292, 1, "Phoenix")]
    assert not _is_hallucination(_fake_unit("Phoenix", 9000, killer_pid=2, killer_name="Marine"), 1, casts)
    assert not _is_hallucination(_fake_unit("Stalker", 7292), 1, casts)  # another type
    assert not _is_hallucination(_fake_unit("Phoenix", 7292), 2, casts)  # the other player's cast


@pytest.mark.parametrize(
    "content",
    [b"", b"not a replay" * 20, b"MPQ\x1a" + b"\x00" * 60],
    ids=["empty", "garbage", "broken-mpq"],
)
def test_invalid_files_raise_invalid_replay_error(content):
    with pytest.raises(InvalidReplayError, match="bad.SC2Replay"):
        load_parsed_replay(content, "id", "bad.SC2Replay")


# --- sc2reader's ability table, chosen by patch ---


@pytest.mark.parametrize(
    ("patch", "table"),
    [
        ((5, 0, 12), "89720"), ((5, 0, 13), "89720"),
        ((5, 0, 14), "96883"), ((5, 0, 15), "96883"),  # the ids changed in 5.0.14
        ((5, 0, 16), "97364"), ((5, 0, 17), "97364"),
        ((5, 0, 11), None), ((4, 11, 4), None), ((5, 0, 18), None),  # unchecked: sc2reader's own choice
    ],
)  # fmt: skip
def test_ability_table_by_patch(patch, table):
    assert ability_table(patch) == table


def _sc2reader_replay(version, build, fallback="sc2reader's choice"):
    replay = _Replay.__new__(_Replay)  # just what _get_datapack reads
    replay.versions = [1, *version, build, build]
    replay.expansion = "LotV"
    replay.registered_datapacks = [(lambda r: True, fallback)]
    return replay


@pytest.mark.parametrize(
    ("version", "build", "table"),
    [
        ((5, 0, 15), 95435, "96883"),  # China's 5.0.15 at the 2025 relaunch
        ((5, 0, 17), 96516, "97364"),  # a newer patch with a lower build than the global one
        ((5, 0, 16), 97172, "97364"),  # an early global 5.0.16 build, below sc2reader's cutoff
        ((5, 0, 14), 94137, "96883"),
    ],
)  # fmt: skip
def test_the_table_follows_the_patch_not_the_build(version, build, table):
    assert _sc2reader_replay(version, build)._get_datapack().id == table


@pytest.mark.parametrize(("version", "build"), [((5, 0, 11), 88500), ((5, 0, 18), 99000)])
def test_unchecked_patches_keep_sc2readers_choice(version, build):
    assert _sc2reader_replay(version, build)._get_datapack() == "sc2reader's choice"


def test_base_build_is_the_engine_not_the_release(monkeypatch):
    # 5.0.15.96592 is a hotfix that runs on the 95841 engine (its metadata says Base95841);
    # process_replay needs Versions/Base95841, and there's no Base96592.
    from sc_analyzer.replay import sc2reader_loader

    game = SimpleNamespace(
        tracker_events=[], players=[], release_string="5.0.15.96592", build=96592, base_build=95841,
        map_name="Ruby Rock LE", frames=0, map_hash=None, end_time=None, real_type="1v1", category="Ladder",
    )  # fmt: skip
    loaded = []
    monkeypatch.setattr(sc2reader_loader._FACTORY, "load", lambda cls, *args, **kwargs: loaded.append(cls) or game)
    parsed = load_parsed_replay(b"", "id")
    assert (parsed.game_version, parsed.base_build) == ("5.0.15.96592", 95841)
    assert loaded == [_Replay]  # our Replay, which picks sc2reader's tables by patch
