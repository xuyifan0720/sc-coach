from sc_analyzer.analysis.losses import Death, group_deaths
from sc_analyzer.replay.gametime import seconds_to_loop
from sc_analyzer.replay.model import UnitRecord


# --- which deaths count ----------------------------------------------------------


# --- grouping ------------------------------------------------------------------

def death(uid, seconds, x, y, value=100):
    unit = UnitRecord(uid, 1, ((0, "Marine"),), 0, 0, seconds_to_loop(seconds), (x, y))
    return Death(unit, seconds_to_loop(seconds), (x, y), "Marine", "army", value, 2, "Zealot")


def test_group_deaths_links_by_time_and_place():
    deaths = [
        death(1, 100, 10, 10), death(2, 105, 15, 10),  # one fight
        death(3, 106, 80, 80),  # same time, far away: separate
        death(4, 130, 15, 10),  # same place, 25s later: separate
    ]
    groups = group_deaths(deaths, max_gap_s=10, max_distance=15)
    assert [[d.unit.unit_id for d in g] for g in groups] == [[1, 2], [3], [4]]


def test_a_moving_fight_stays_one_group():
    deaths = [death(i, 100 + 5 * i, 10 + 12 * i, 10) for i in range(6)]  # walks 60 units
    assert len(group_deaths(deaths, max_gap_s=10, max_distance=15)) == 1


# --- engagements on the real replay ------------------------------------------------


# --- harassment ------------------------------------------------------------------
