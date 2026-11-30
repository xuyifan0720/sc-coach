from types import SimpleNamespace

import pytest

from sc_analyzer.replay import InvalidReplayError, ReplayPlayer
from sc_analyzer.replay.sc2reader_loader import _Hallucination, _is_hallucination, _player, load_parsed_replay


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
