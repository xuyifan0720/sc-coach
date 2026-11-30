import sqlite3
from datetime import UTC, datetime, timedelta, timezone

import pytest

from sc_analyzer.index import (
    BuildRow,
    FightRow,
    FightSideRow,
    FileStamp,
    HarassRow,
    IndexedGame,
    MinuteRow,
    PlayerRow,
    ReplayIndex,
    TimingRow,
    UnitsMadeRow,
)
from sc_analyzer.index.store import IndexVersionError

ME = "1-S2-1-1111111"
OTHER = "1-S2-1-2222222"


def stamp(name: str, size: int = 100, mtime_ns: int = 1) -> FileStamp:
    return FileStamp(f"/replays/{name}.SC2Replay", size, mtime_ns)


def game(replay_id: str = "a" * 64, my_race: str = "Protoss", their_race: str = "Zerg", **changes) -> IndexedGame:
    """A ladder game ME (pid 1) won against OTHER (pid 2), with ME's third base at 4:00."""
    fields = dict(
        replay_id=replay_id,
        played_at=datetime(2026, 11, 1, 20, 30, tzinfo=UTC),
        map="Blackrock LE",
        length_seconds=600,
        game_version="5.0.17.98310",
        category="Ladder",
        players=(
            PlayerRow(1, "Me", "CLAN", ME, my_race, "Win", 4600),
            PlayerRow(2, "Them", "", OTHER, their_race, "Loss", None),
        ),
        timings=(TimingRow(1, "base_3", 240), TimingRow(2, "base_3", 200)),
        minutes=(MinuteRow(1, 1, 16, 17.0, 23, 0, 50, 0, 600, 0, 0, 0),),
        units_made=(UnitsMadeRow(1, 3, "Stalker", 2),),
        fights=(FightRow(1, 300, 320, "army fight"),),
        fight_sides=(FightSideRow(1, 1, 500, 0, 1500, 1000), FightSideRow(1, 2, 1200, 100, 1400, None)),
        harassment=(HarassRow(1, 2, 200, 210, 4, 30, 26),),
        builds=(BuildRow(1, '[["Pylon","supply",100,403,1]]'), BuildRow(2, "[]")),
    )
    return IndexedGame(**(fields | changes))


@pytest.fixture
def index(tmp_path) -> ReplayIndex:
    index = ReplayIndex(tmp_path / "cache" / "index.sqlite")  # the folder doesn't exist yet
    index.set_my_handles([ME])
    return index


def test_new_index_is_empty(index):
    assert index.game_count() == 0
    assert index.known_files() == {}
    assert index.query("SELECT * FROM my_games") == []


def test_my_games_shows_a_game_from_my_side(index):
    assert index.add_game(stamp("a"), game())

    assert index.query("SELECT * FROM my_games") == [
        {
            "game_id": 1, "path": "/replays/a.SC2Replay", "played_at": "2026-11-01 20:30:00",
            "map": "Blackrock LE", "length_seconds": 600, "category": "Ladder", "game_version": "5.0.17.98310",
            "matchup": "PvZ", "pid": 1, "name": "Me", "race": "Protoss", "result": "Win", "mmr": 4600,
            "opponent_pid": 2, "opponent_name": "Them", "opponent_clan": "", "opponent_handle": OTHER,
            "opponent_race": "Zerg", "opponent_mmr": None,
        }
    ]


def test_my_games_follows_my_handles(index):
    index.add_game(stamp("a"), game())

    index.set_my_handles([OTHER])
    assert [(g["matchup"], g["result"]) for g in index.query("SELECT * FROM my_games")] == [("ZvP", "Loss")]

    index.set_my_handles([])  # a game I only watched stays indexed
    assert index.query("SELECT * FROM my_games") == []
    assert index.game_count() == 1


def test_played_at_is_stored_in_utc(index):
    pacific = timezone(timedelta(hours=-8))
    index.add_game(stamp("a"), game(played_at=datetime(2026, 11, 1, 20, 30, tzinfo=pacific)))

    assert index.query("SELECT played_at FROM games") == [{"played_at": "2026-11-02 04:30:00"}]


def test_timings_aggregate_by_matchup(index):
    index.add_game(stamp("a"), game("a" * 64))
    index.add_game(stamp("b"), game("b" * 64, timings=(TimingRow(1, "base_3", 300),)))
    index.add_game(stamp("c"), game("c" * 64, their_race="Terran", timings=(TimingRow(1, "base_3", 210),)))

    rows = index.query(
        "SELECT matchup, COUNT(*) AS games, AVG(t.seconds) AS third_base "
        "FROM my_games JOIN timings t USING (game_id, pid) WHERE t.what = ? GROUP BY matchup ORDER BY matchup",
        ("base_3",),
    )
    assert rows == [
        {"matchup": "PvT", "games": 1, "third_base": 210},
        {"matchup": "PvZ", "games": 2, "third_base": 270},  # mine only, not the opponent's 200
    ]


def test_minute_stats_are_stored(index):
    index.add_game(stamp("a"), game())

    assert index.query("SELECT minute, workers, supply_used, supply_cap, mineral_income FROM minute_stats") == [
        {"minute": 1, "workers": 16, "supply_used": 17.0, "supply_cap": 23, "mineral_income": 600}
    ]


def test_units_fights_and_harassment_are_stored(index):
    index.add_game(stamp("a"), game())

    assert index.query("SELECT pid, minute, unit, count FROM units_made") == [
        {"pid": 1, "minute": 3, "unit": "Stalker", "count": 2}
    ]
    assert index.query("SELECT * FROM fights") == [
        {"game_id": 1, "fight": 1, "start_seconds": 300, "end_seconds": 320, "kind": "army fight"}
    ]
    sides = index.query(
        "SELECT pid, army_value_lost + structure_value_lost AS lost, army_value_after "
        "FROM fights JOIN fight_sides USING (game_id, fight) ORDER BY pid"
    )
    assert sides == [{"pid": 1, "lost": 500, "army_value_after": 1000}, {"pid": 2, "lost": 1300, "army_value_after": None}]
    assert index.query("SELECT pid, workers_lost, workers_after FROM harassment") == [
        {"pid": 2, "workers_lost": 4, "workers_after": 26}
    ]
    assert index.query("SELECT * FROM builds ORDER BY pid") == [
        {"game_id": 1, "pid": 1, "steps": '[["Pylon","supply",100,403,1]]'},
        {"game_id": 1, "pid": 2, "steps": "[]"},
    ]


def test_baseline_games_are_marked(index):
    index.add_game(stamp("mine"), game())
    index.add_game(stamp("pro"), game("b" * 64), baseline=True)

    assert index.query("SELECT path, baseline FROM games ORDER BY path") == [
        {"path": "/replays/mine.SC2Replay", "baseline": 0},
        {"path": "/replays/pro.SC2Replay", "baseline": 1},
    ]


def test_changed_file_replaces_its_game(index):
    index.add_game(stamp("a"), game("a" * 64))
    index.add_game(stamp("a", size=200, mtime_ns=2), game("b" * 64, map="Tourmaline LE", timings=()))

    assert index.query("SELECT map FROM games") == [{"map": "Tourmaline LE"}]
    assert index.query("SELECT COUNT(*) AS n FROM game_players") == [{"n": 2}]
    assert index.query("SELECT * FROM timings") == []
    assert index.known_files() == {"/replays/a.SC2Replay": stamp("a", size=200, mtime_ns=2)}


def test_copy_of_a_replay_is_not_counted_twice(index):
    index.add_game(stamp("a"), game())

    assert not index.add_game(stamp("a (2)"), game())
    assert index.game_count() == 1
    assert index.query("SELECT path, reason FROM skipped_files") == [
        {"path": "/replays/a (2).SC2Replay", "reason": "copy of /replays/a.SC2Replay"}
    ]


def test_removing_the_original_lets_its_copy_be_read_again(index):
    index.add_game(stamp("a"), game())
    index.add_game(stamp("a (2)"), game())

    index.remove_file(stamp("a").path)

    assert index.known_files() == {}
    assert index.add_game(stamp("a (2)"), game())


def test_remove_file_drops_all_its_rows(index):
    index.add_game(stamp("a"), game())
    index.remove_file(stamp("a").path)

    for table in (
        "games", "game_players", "timings", "minute_stats", "units_made", "fights", "fight_sides", "harassment", "builds",
    ):
        assert index.query(f"SELECT COUNT(*) AS n FROM {table}") == [{"n": 0}], table


def test_skipped_files_are_known(index):
    index.skip_file(stamp("coop"), "not a 1v1 game")
    index.add_game(stamp("a"), game())

    assert index.known_files() == {s.path: s for s in (stamp("coop"), stamp("a"))}
    assert index.game_count() == 1

    index.skip_file(stamp("a", mtime_ns=5), "unreadable")  # the file changed into something else
    assert index.game_count() == 0
    assert index.known_files()[stamp("a").path].mtime_ns == 5


def test_reopening_keeps_the_games(index, tmp_path):
    index.add_game(stamp("a"), game())

    again = ReplayIndex(tmp_path / "cache" / "index.sqlite")
    assert again.game_count() == 1
    assert len(again.query("SELECT * FROM my_games")) == 1  # my handles are kept too


@pytest.mark.parametrize("version", [0, 1, 99])
def test_index_from_another_version_is_preserved(index, version):
    index.add_game(stamp("a"), game())
    index.skip_file(stamp("coop"), "not a 1v1 game")
    with sqlite3.connect(index.path) as con:
        con.execute(f"PRAGMA user_version = {version}")

    with pytest.raises(IndexVersionError, match=f"schema version {version}, expected"):
        ReplayIndex(index.path)

    assert index.query("PRAGMA user_version") == [{"user_version": version}]
    assert index.game_count() == 1
    assert set(index.known_files()) == {stamp("a").path, stamp("coop").path}


def test_index_rebuilt_by_a_newer_version_is_not_written_to(index, tmp_path):
    """A session that is still running old code must not add its rows to the new tables."""
    index.add_game(stamp("a"), game())
    con = sqlite3.connect(tmp_path / "cache" / "index.sqlite")
    con.execute("PRAGMA user_version = 99")  # another sc_analyzer process rebuilt the file
    con.commit()
    con.close()

    with pytest.raises(IndexVersionError, match="schema version 99, expected"):
        index.add_game(stamp("b"), game("b" * 64))
    assert index.game_count() == 1  # reading still works


def test_query_cannot_change_the_index(index):
    index.add_game(stamp("a"), game())

    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        index.query("DELETE FROM games")
    assert index.game_count() == 1


def test_failed_write_leaves_nothing_behind(index):
    broken = game(players=(PlayerRow(1, "Me", "", ME, "Protoss", "Win", 4600),) * 2)  # same pid twice

    with pytest.raises(sqlite3.IntegrityError):
        index.add_game(stamp("a"), broken)
    assert index.game_count() == 0
    assert index.known_files() == {}
