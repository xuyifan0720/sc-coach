from datetime import UTC, datetime, timedelta, timezone

import pytest

from sc_analyzer.index import IndexStatus, ReplayIndex
from sc_analyzer.tools.query_tool import REFRESH_WAIT_S, QueryTool
from tests.index_games import ME, OTHER, add_game

PACIFIC = timezone(timedelta(hours=-8))
NOW = datetime(2026, 11, 12, 12, tzinfo=UTC)
RIVAL = ("Rival", "1-S2-1-3333333")


class StubIndexer:
    """The index as it is: no replay folder to keep in step."""

    def __init__(self, index: ReplayIndex) -> None:
        self.index = index
        self.status = IndexStatus(games=5, skipped=0, pending=0, indexing=False)
        self.waits: list[float] = []

    def refresh(self, wait_s: float = 0) -> IndexStatus:
        self.waits.append(wait_s)
        return self.status


@pytest.fixture
def indexer(tmp_path) -> StubIndexer:
    """Five ladder games of mine. Newest first: e, a, b, c, d."""
    index = ReplayIndex(tmp_path / "index.sqlite")
    index.set_my_handles([ME])
    add_game(index, "a", "2026-11-01 20:30", third=240, workers_at_6=50)
    add_game(index, "b", "2026-11-01 04:30", result="Loss", third=300, workers_at_6=44, opponent=RIVAL)  # Oct 31 in Pacific
    add_game(index, "c", "2026-10-10 18:00", third=200, opponent=RIVAL, map="Tourmaline LE", length=1200)
    add_game(index, "d", "2026-09-01 09:00", their_race="Terran", result="Loss")
    add_game(index, "e", "2026-11-10 22:00", their_race="Terran", third=260, workers_at_6=47)
    return StubIndexer(index)


@pytest.fixture
def query(indexer):
    return QueryTool(indexer, tz=PACIFIC, now=lambda: NOW).query_replays


def names(result) -> list[str]:
    return [g["path"].removeprefix("/replays/").removesuffix(".SC2Replay") for g in result["games"]]


def test_lists_games_newest_first_with_a_summary(query):
    result = query({"values": ["timing:base_3", "workers@6"]})

    assert names(result) == ["e", "a", "b", "c", "d"]
    assert result["games"][2] == {
        "path": "/replays/b.SC2Replay", "played_at": "2026-10-31 20:30", "map": "Blackrock LE",
        "matchup": "PvZ", "result": "Loss", "opponent": "Rival", "length": "10:00", "patch": "5.0.17",
        "timing:base_3": "5:00", "workers@6": 44,
    }
    assert result["games"][4]["timing:base_3"] is None  # no third base in that game
    assert result["summary"] == {
        "games": 5, "wins": 3, "losses": 2,
        "timing:base_3": {"average": "4:10", "median": "4:10", "games": 4},
        "workers@6": {"average": 47, "median": 47, "games": 3},
    }


def test_groups_by_month_in_the_users_time_zone(query):
    result = query({"matchup": "PvZ", "values": ["timing:base_3"], "group_by": ["month"]})

    assert result["groups"] == [
        {"month": "2026-10", "games": 2, "wins": 1, "losses": 1,
         "timing:base_3": {"average": "4:10", "median": "4:10", "games": 2}},
        {"month": "2026-11", "games": 1, "wins": 1, "losses": 0,
         "timing:base_3": {"average": "4:00", "median": "4:00", "games": 1}},
    ]
    assert result["summary"]["games"] == 3
    assert "games" not in result  # groups, not a list of games


def test_groups_by_week_and_matchup(query):
    result = query({"since": "2026-10-26", "group_by": ["week", "matchup"]})

    assert [(g["week"], g["matchup"], g["games"]) for g in result["groups"]] == [
        ("2026-10-26", "PvZ", 2),  # the Monday; a and b are that week's Saturday and Sunday
        ("2026-11-09", "PvT", 1),
    ]


def test_groups_by_opponent(query):
    result = query({"group_by": ["opponent"], "sort": "games", "descending": True})

    assert [(g["opponent"], g["opponent_handle"], g["games"], g["wins"]) for g in result["groups"]] == [
        ("Them", OTHER, 3, 2),
        ("Rival", RIVAL[1], 2, 1),
    ]


def test_patch_filters_and_groups(query, indexer):
    add_game(indexer.index, "old", "2026-08-01 12:00", version="5.0.16.97563", third=280)
    add_game(indexer.index, "older", "2025-01-01 12:00", version="5.0.9.81009", result="Loss")

    assert names(query({"patch": "5.0.16"})) == ["old"]
    assert names(query({"patch": ["5.0.16", "5.0.9"]})) == ["old", "older"]
    assert query({"patch": "5.0.16"})["games"][0]["patch"] == "5.0.16"  # without the build number
    groups = query({"values": ["timing:base_3"], "group_by": ["patch"]})["groups"]
    assert [(g["patch"], g["games"], g["timing:base_3"]["median"]) for g in groups] == [
        ("5.0.9", 1, None),  # by number, not by spelling: before 5.0.16
        ("5.0.16", 1, "4:40"),
        ("5.0.17", 5, "4:10"),
    ]
    with pytest.raises(ValueError, match="No indexed game is on patch '5.0.15'; the indexed games are on 5.0.17, 5.0.16, 5.0.9"):
        query({"patch": "5.0.15"})
    with pytest.raises(ValueError, match="Unknown patch '5.0.16.97563'; a patch is three numbers"):
        query({"patch": "5.0.16.97563"})


def test_sorts_games_by_a_value(query):
    late_first = query({"values": ["timing:base_3"], "sort": "timing:base_3", "descending": True})
    early_first = query({"values": ["timing:base_3"], "sort": "timing:base_3"})

    assert names(late_first) == ["b", "e", "a", "c", "d"]  # d has no third base: last either way
    assert names(early_first) == ["c", "a", "e", "b", "d"]


def test_sorts_groups_by_a_values_median(query):
    result = query({"values": ["timing:base_3"], "group_by": ["matchup"], "sort": "timing:base_3"})

    assert [(g["matchup"], g["timing:base_3"]["median"]) for g in result["groups"]] == [("PvZ", "4:00"), ("PvT", "4:20")]


def test_groups_can_be_reversed(query):
    assert [g["month"] for g in query({"group_by": ["month"], "descending": True})["groups"]] == [
        "2026-11", "2026-10", "2026-09",
    ]


def test_limit(query):
    two = query({"limit": 2})
    assert names(two) == ["e", "a"] and two["games_not_shown"] == 3
    assert two["summary"]["games"] == 5  # the summary is over every match

    assert query({"limit": 0})["games"] == []
    months = query({"group_by": ["month"], "limit": 1})
    assert [g["month"] for g in months["groups"]] == ["2026-09"] and months["groups_not_shown"] == 2
    assert "games_not_shown" not in query({})


def test_dates_are_days_in_the_users_time_zone(query):
    assert names(query({"since": "2026-11-01"})) == ["e", "a"]  # b ended on Oct 31, Pacific time
    assert names(query({"until": "2026-10-31"})) == ["b", "c", "d"]  # to the end of that day
    assert names(query({"since": "2026-10-31", "until": "2026-10-31"})) == ["b"]


def test_days_back_from_now(query):
    assert names(query({"since": "3d"})) == ["e"]
    assert names(query({"since": "60d", "until": "3d"})) == ["a", "b", "c"]


def test_filters_reach_the_query(query):
    assert names(query({"matchup": ["pvt", "PvP"], "result": "loss"})) == ["d"]
    assert names(query({"map": "tourmaline", "min_length": "15:00"})) == ["c"]
    assert names(query({"opponent": "Rival", "last_games": 1})) == ["b"]
    assert names(query({"me": "Rival"})) == ["b", "c"]


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ({"opponent_race": "Zerg"}, "Unknown argument 'opponent_race'"),
        ({"values": ["apm"]}, "Unknown value 'apm'"),
        ({"group_by": ["day"]}, "Can't group by 'day'"),
        ({"sort": "workers@6"}, "Can't sort by 'workers@6'; list it in `values`"),
        ({"values": ["length"], "sort": "games"}, "Can't sort by 'games'; choose from length"),
        ({"since": "last week"}, "Invalid date 'last week'"),
        ({"limit": 500}, "limit must be"),
        ({"min_length": "soon"}, "m:ss"),
    ],
)
def test_bad_arguments(query, args, message):
    with pytest.raises(ValueError, match=message):
        query(args)


def test_reports_the_index_and_waits_for_new_games(query, indexer):
    assert query({})["index"] == {"games": 5, "pending": 0, "indexing": False}
    assert indexer.waits == [REFRESH_WAIT_S]

    indexer.status = IndexStatus(games=5, skipped=1, pending=40, indexing=True, error="OSError: disk full")
    building = query({})["index"]
    assert building["pending"] == 40 and building["indexing"] and building["error"] == "OSError: disk full"
    assert "40 replay files aren't indexed yet" in building["note"]


def test_baseline_games(query, indexer):
    with pytest.raises(ValueError, match=r"no baseline games.*\[baseline\] folders"):
        query({"baseline": True})
    indexer.status = IndexStatus(games=5, skipped=0, pending=3, indexing=True)
    assert query({"baseline": True})["games"] == []  # they may be among the files still to index
    add_game(
        indexer.index, "p", "2026-11-08 12:00", me=("Serral", "2-S2-1-4444444"), opponent=("Clem", "2-S2-1-5555555"),
        my_race="Zerg", their_race="Terran", category="Private", third=150, their_third=180, baseline=True,
    )

    result = query({"baseline": True, "values": ["timing:base_3"], "group_by": ["matchup"]})

    assert result["summary"]["games"] == 2  # the one game from both sides; custom games count here
    assert [(g["matchup"], g["wins"], g["timing:base_3"]["median"]) for g in result["groups"]] == [
        ("TvZ", 0, "3:00"),
        ("ZvT", 1, "2:30"),
    ]
    assert [g["opponent"] for g in query({"baseline": True, "me": "Clem"})["games"]] == ["Serral"]
    assert query({"baseline": True, "category": "ladder"})["games"] == []
    assert names(query({})) == ["e", "a", "b", "c", "d"]  # the user's games are as before
