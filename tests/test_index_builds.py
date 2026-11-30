"""Builds stored in the replay index and read back (sc_analyzer.index.builds)."""


import pytest

from sc_analyzer.builds import Step
from sc_analyzer.index import FileStamp, ReplayIndex, stored_builds
from sc_analyzer.index.builds import decode_steps, encode_steps, stored_players
from sc_analyzer.replay.gametime import loop_to_seconds
from tests.index_games import ME, OTHER, add_game

MINE = (Step("Pylon", "supply", 100, loop_to_seconds(403)), Step("Probe", "worker", 50, loop_to_seconds(410), 2))
THEIRS = (Step("SpawningPool", "structure", 200, loop_to_seconds(900)),)


@pytest.fixture
def index(tmp_path) -> ReplayIndex:
    index = ReplayIndex(tmp_path / "index.sqlite")
    index.set_my_handles([ME])
    return index


def test_steps_come_back_as_they_went_in():
    text = encode_steps(MINE)

    assert text == '[["Pylon","supply",100,403,1],["Probe","worker",50,410,2]]'
    assert decode_steps(text) == MINE  # the same seconds, to the last digit
    assert decode_steps(encode_steps(())) == ()


def test_stored_builds_are_the_games_with_each_players_build(index):
    a = add_game(index, "a", "2026-11-01 20:30", result="Loss", version="5.0.16.97563", length=500, steps=(MINE, THEIRS))
    b = add_game(index, "b", "2026-11-02 20:30")

    stored = stored_builds(index, [b, a, "/replays/unknown.SC2Replay"])

    assert list(stored.games) == [a, b] and stored.skipped == {}  # the unknown file is in neither
    game = stored.games[a]
    assert (game.replay_id, game.map, game.length_s, game.patch) == ("a".ljust(64, "0"), "Blackrock LE", 500, "5.0.16")
    assert game.played_at.isoformat() == "2026-11-01T20:30:00+00:00"
    me, them = game.players
    assert (me.name, me.clan, me.handle, them.name, them.handle) == ("Me", "CLAN", ME, "Them", OTHER)
    assert (me.build.race, me.build.opponent_race, me.build.result, me.build.patch) == ("Protoss", "Zerg", "Loss", "5.0.16")
    assert (them.build.race, them.build.opponent_race, them.build.result) == ("Zerg", "Protoss", "Win")
    assert (me.build.replay, me.build.player, me.build.steps, them.build.steps) == (a, ME, MINE, THEIRS)


def test_skipped_files_come_with_the_reason_and_copies_with_the_game(index):
    a = add_game(index, "a", "2026-11-01 20:30", steps=(MINE, THEIRS))
    index.skip_file(FileStamp("/replays/coop.SC2Replay", 1, 1), "not a 1v1 game (3v3)")
    index.skip_file(FileStamp("/packs/a again.SC2Replay", 1, 1), f"copy of {a}")
    index.skip_file(FileStamp("/packs/orphan.SC2Replay", 1, 1), "copy of /replays/gone.SC2Replay")

    stored = stored_builds(index, ["/replays/coop.SC2Replay", "/packs/a again.SC2Replay", "/packs/orphan.SC2Replay"])

    assert stored.skipped == {
        "/replays/coop.SC2Replay": "not a 1v1 game (3v3)",
        "/packs/orphan.SC2Replay": "copy of /replays/gone.SC2Replay",
    }
    assert stored.games["/packs/a again.SC2Replay"].players[0].build.steps == MINE  # the original wasn't asked for

    copy = "/packs/a again.SC2Replay"
    skipped = "/replays/coop.SC2Replay"
    rosters = stored_players(index, [copy, skipped, "/packs/missing.SC2Replay"])
    assert {(p.name, p.race) for p in rosters[copy]} == {("<CLAN> Me", "Protoss"), ("Them", "Zerg")}
    assert rosters[skipped] == []
    assert "/packs/missing.SC2Replay" not in rosters


def test_many_paths_are_asked_for_in_parts(index):
    paths = [add_game(index, f"g{i}", "2026-11-01 20:30", steps=(MINE, ())) for i in range(3)]
    asked = paths + [f"/replays/none{i}.SC2Replay" for i in range(1200)]

    assert list(stored_builds(index, asked).games) == paths
