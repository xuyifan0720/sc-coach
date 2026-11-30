from datetime import UTC, datetime

import pytest

from sc_analyzer.index import GameQuery, ReplayIndex, find_games, parse_value
from tests.index_games import ME, OTHER, add_game

RIVAL = ("Rival", "1-S2-1-3333333")


@pytest.fixture
def index(tmp_path) -> ReplayIndex:
    """Four games of mine, newest first: d (custom), a, b, c."""
    index = ReplayIndex(tmp_path / "index.sqlite")
    index.set_my_handles([ME])
    add_game(index, "a", "2026-11-01 20:30", third=240, their_third=200, workers_at_6=50)
    add_game(index, "b", "2026-10-10 18:00", result="Loss", map="Tourmaline LE", length=300, third=300, opponent=RIVAL)
    add_game(index, "c", "2026-09-01 09:00", their_race="Terran", length=1200, mmr=4500)
    add_game(index, "d", "2026-11-05 21:00", category="Private", third=250)
    return index


def names(games) -> list[str]:
    return [g.path.removeprefix("/replays/").removesuffix(".SC2Replay") for g in games]


def found(index, **filters) -> list[str]:
    return names(find_games(index, GameQuery(**filters)))


def test_games_are_from_my_side_newest_first(index):
    games = find_games(index, GameQuery())

    assert names(games) == ["a", "b", "c"]  # ladder games unless asked otherwise
    b = games[1]
    assert (b.matchup, b.result, b.opponent, b.opponent_handle) == ("PvZ", "Loss", "Rival", RIVAL[1])
    assert (b.map, b.length_seconds, b.played_at) == ("Tourmaline LE", 300, datetime(2026, 10, 10, 18, tzinfo=UTC))


def test_category(index):
    assert found(index, category="custom") == ["d"]
    assert found(index, category="all") == ["d", "a", "b", "c"]


def test_filters(index):
    assert found(index, matchups=("PvT",)) == ["c"]
    assert found(index, matchups=("PvT", "PvZ")) == ["a", "b", "c"]
    assert found(index, result="Loss") == ["b"]
    assert found(index, map="tourmaline") == ["b"]  # a part of the name, any case
    assert found(index, min_length=600) == ["a", "c"]
    assert found(index, max_length=600) == ["a", "b"]
    assert found(index, matchups=("PvZ",), result="Win", category="all") == ["d", "a"]  # all must hold


def test_patch(index):
    add_game(index, "e", "2026-08-01 12:00", version="5.0.16.97563")
    add_game(index, "f", "2026-07-01 12:00", version="5.0.16.97425")  # another build of the same patch

    assert found(index, patches=("5.0.16",)) == ["e", "f"]
    assert found(index, patches=("5.0.16", "5.0.17")) == ["a", "b", "c", "e", "f"]
    assert [g.patch for g in find_games(index, GameQuery(patches=("5.0.16",)))] == ["5.0.16", "5.0.16"]
    with pytest.raises(ValueError, match="No indexed game is on patch '5.0.1'"):  # not a part of '5.0.16' or '5.0.17'
        found(index, patches=("5.0.1",))


def test_since_and_until(index):
    oct_10 = datetime(2026, 10, 10, 18, tzinfo=UTC)

    assert found(index, since=oct_10) == ["a", "b"]  # from that moment on
    assert found(index, until=oct_10) == ["c"]  # before it
    assert found(index, since=datetime(2026, 9, 2, tzinfo=UTC), until=datetime(2026, 11, 1, tzinfo=UTC)) == ["b"]


def test_last_games_counts_after_the_other_filters(index):
    assert found(index, last_games=2) == ["a", "b"]
    assert found(index, last_games=2, result="Win") == ["a", "c"]


def test_opponent_by_name_or_handle(index):
    assert found(index, opponent="rival") == ["b"]
    assert found(index, opponent=OTHER) == ["a", "c"]
    with pytest.raises(ValueError, match="No player 'Nobody'"):
        found(index, opponent="Nobody")


def test_values_are_read_per_game(index):
    values = tuple(
        parse_value(v) for v in ("timing:base_3", "opponent.timing:base_3", "workers@6", "length", "mmr", "opponent.mmr")
    )

    a, b, c = find_games(index, GameQuery(values=values))

    assert a.values == (240, 200, 50, 600, 4600, None)
    assert b.values == (300, None, None, 300, 4600, None)  # what a game doesn't have is None
    assert c.values == (None, None, None, 1200, 4500, None)


def test_units_fights_and_harassment_values(index):
    add_game(
        index, "e", "2026-11-10 12:00", length=500,
        stalkers=((3, 2), (6, 3), (8, 1)),
        fights=((300, 500, 1500), (400, 2000, 1000), (450, 800, 800)),  # won, lost, even
        harassed=((200, 4), (350, 6)),
    )

    def read(*names):
        return find_games(index, GameQuery(values=tuple(parse_value(n) for n in names)))

    e, a, *_ = read("made:Stalker", "made:Stalker@6", "made:Stalker@8", "made:Stalker@9")
    assert e.values == (6, 5, 6, None)  # the game ended at 8:20, before minute 9
    assert a.values == (0, 0, 0, 0)  # none made is 0, not missing

    e, a, *_ = read("fights", "first_fight", "fights_won", "fights_lost", "fight_value_lost", "opponent.fight_value_lost")
    assert e.values == (3, 300, 1, 1, 3300, 3300)
    assert a.values == (0, None, 0, 0, 0, 0)

    e, a, *_ = read("opponent.fights_won", "opponent.fights_lost")
    assert e.values == (1, 1)

    e, a, *_ = read("harassed", "harass_workers_lost", "first_harassed", "opponent.harassed", "opponent.first_harassed")
    assert e.values == (2, 10, 200, 0, None)
    assert a.values == (0, 0, None, 0, None)


def test_misspelled_unit_is_an_error(index):
    add_game(index, "e", "2026-11-10 12:00", stalkers=((3, 2),))

    with pytest.raises(ValueError, match="No indexed game has 'stalker' .in 'made:stalker@6'.. Did you mean Stalker"):
        find_games(index, GameQuery(values=(parse_value("made:stalker@6"),)))


def test_another_players_games_from_their_side(index):
    (b,) = find_games(index, GameQuery(me="Rival", values=(parse_value("opponent.timing:base_3"),)))

    assert (b.matchup, b.result, b.opponent) == ("ZvP", "Win", "Me")
    assert b.values == (300,)  # the opponent is now me
    assert found(index, me="<CLAN> Me") == ["a", "b", "c"]
    with pytest.raises(ValueError, match="No player 'Serral'"):
        found(index, me="Serral")


def test_baseline_games_are_read_from_every_players_side(index):
    serral, clem = ("Serral", "2-S2-1-4444444"), ("Clem", "2-S2-1-5555555")
    add_game(
        index, "p", "2026-11-08 12:00", me=serral, opponent=clem, my_race="Zerg", their_race="Terran",
        category="Private", third=150, their_third=180, baseline=True,
    )
    third = (parse_value("timing:base_3"),)

    z, t = find_games(index, GameQuery(baseline=True, category="all", values=third))  # one game, two sides

    assert (z.matchup, z.result, z.opponent, z.values) == ("ZvT", "Win", "Clem", (150,))
    assert (t.matchup, t.result, t.opponent, t.values) == ("TvZ", "Loss", "Serral", (180,))
    assert [g.matchup for g in find_games(index, GameQuery(baseline=True, category="all", result="Loss"))] == ["TvZ"]
    assert [g.matchup for g in find_games(index, GameQuery(baseline=True, category="all", me="Clem"))] == ["TvZ"]
    assert found(index, baseline=True) == []  # ladder games only, and it was a custom game
    index.set_my_handles([])
    assert len(find_games(index, GameQuery(baseline=True, category="all"))) == 2  # nobody has to be me


def test_baseline_games_stay_out_of_my_games(index):
    add_game(index, "p", "2026-11-08 12:00", me=("Serral", "2-S2-1-4444444"), category="Private", baseline=True)

    assert found(index, category="all") == ["d", "a", "b", "c"]
    assert found(index, category="all", me="Serral") == ["p"]  # a named player's games, baseline or not
    assert found(index, category="all", baseline=True, me="Me") == []  # only the baseline games


def test_nobody_is_me_without_handles(index):
    index.set_my_handles([])

    with pytest.raises(ValueError, match="`me`"):
        find_games(index, GameQuery())
    assert found(index, me=ME) == ["a", "b", "c"]


@pytest.mark.parametrize(
    "name",
    [
        "workers", "workers@", "workers@0", "workers@six", "worker@6", "timing:", "opponent.length", "path", "",
        "made:", "made:@6", "made:Stalker@", "made:Stalker@x", "opponent.fights", "opponent.first_fight", "fights@6",
    ],
)
def test_unknown_values_are_rejected(name):
    with pytest.raises(ValueError, match="Unknown value"):
        parse_value(name)


def test_misspelled_timing_is_an_error_not_an_empty_answer(index):
    with pytest.raises(ValueError, match="No indexed game has 'base3' .in 'timing:base3'.. Did you mean base_3"):
        find_games(index, GameQuery(values=(parse_value("timing:base3"),)))


@pytest.mark.parametrize(
    ("filters", "message"),
    [
        ({"matchups": ("ZvX",)}, "Unknown matchup 'ZvX'"),
        ({"result": "Draw"}, "result must be"),
        ({"category": "coop"}, "category must be"),
        ({"patches": ("5.0",)}, "Unknown patch '5.0'"),
        ({"patches": ("5.0.%",)}, "Unknown patch"),
        ({"last_games": 0}, "last_games"),
        ({"since": datetime(2026, 10, 1)}, "time zone"),
    ],
)
def test_bad_filters(index, filters, message):
    with pytest.raises(ValueError, match=message):
        find_games(index, GameQuery(**filters))


def test_nothing_from_the_caller_runs_as_sql(index):
    attack = "x'; DELETE FROM games; --"

    assert found(index, map=attack) == []
    for value in (f"timing:{attack}", f"workers@6{attack}", f"{attack}@6"):
        with pytest.raises(ValueError):
            find_games(index, GameQuery(values=(parse_value(value),)))
    with pytest.raises(ValueError):
        found(index, me=attack)
    assert index.game_count() == 4
