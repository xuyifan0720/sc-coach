import math

import pytest

from sc_analyzer.analysis.positions import PositionEstimate, confidence_for, estimate_from_evidence, group_estimates
from sc_analyzer.replay.gametime import seconds_to_loop
from sc_analyzer.replay.model import PositionEvidence, UnitRecord
from sc_analyzer.replay.unit_stats import TOP_SPEED

STALKER = UnitRecord(
    unit_id=1, owner_pid=1, types=((0, "Stalker"),), started_loop=0, finished_loop=0,
    died_loop=None, start_pos=(10, 10),
)


def ev(loop, x, y, radius=1.0, source="combat"):
    return PositionEvidence(1, loop, x, y, radius, source)


# --- estimating one unit -------------------------------------------------------

def test_radius_grows_with_time_at_top_speed():
    est = estimate_from_evidence(STALKER, [ev(0, 10, 10)], loop=224)  # exactly 10s
    assert (est.x, est.y, est.source) == (10, 10, "combat")
    assert est.radius == pytest.approx(1.0 + TOP_SPEED["Stalker"] * 10)


def test_uses_evidence_after_the_moment_when_it_is_closer():
    loop = seconds_to_loop(10)
    evidence = [ev(0, 10, 10), ev(loop + 22, 50, 50, source="died")]
    est = estimate_from_evidence(STALKER, evidence, loop)
    assert (est.x, est.y, est.source) == (50, 50, "died")


def test_exact_evidence_at_the_moment_is_high_confidence():
    est = estimate_from_evidence(STALKER, [ev(100, 20, 30)], loop=100)
    assert est.radius == 1.0 and est.confidence == "high"


def test_no_estimate_before_unit_exists():
    unit = UnitRecord(1, 1, ((500, "Stalker"),), 500, 500, None, (10, 10))
    assert estimate_from_evidence(unit, [ev(500, 10, 10)], loop=100) is None


def test_structure_that_never_flew_is_exact():
    nexus = UnitRecord(2, 1, ((0, "Nexus"),), 0, 0, None, (40, 40))
    est = estimate_from_evidence(nexus, [], loop=seconds_to_loop(300))
    assert (est.x, est.y, est.radius, est.source) == (40, 40, 1.0, "structure")


def test_flying_building_is_not_treated_as_fixed():
    barracks = UnitRecord(3, 2, ((0, "Barracks"), (1000, "BarracksFlying")), 0, 0, None, (40, 40))
    est = estimate_from_evidence(barracks, [PositionEvidence(3, 0, 40, 40, 1.5, "created")], loop=2000)
    assert est.source == "created" and est.radius > 1.5


@pytest.mark.parametrize(
    ("radius", "label"), [(2.5, "high"), (3.0, "high"), (9.9, "medium"), (25, "low"), (25.1, "unknown")]
)
def test_confidence_labels(radius, label):
    assert confidence_for(radius) == label


# --- grouping ------------------------------------------------------------------

def estimate_at(uid, x, y):
    unit = UnitRecord(uid, 1, ((0, "Marine"),), 0, 0, None, (x, y))
    return PositionEstimate(unit, "Marine", x, y, 1.0, "combat", 0)


def test_groups_split_distant_clusters():
    near_a = [estimate_at(i, 10 + i, 10) for i in range(3)]
    near_b = [estimate_at(10 + i, 60, 60 + i) for i in range(2)]
    groups = group_estimates(near_a + near_b, max_size=8)
    assert sorted(len(g) for g in groups) == [2, 3]


def test_groups_stay_compact():
    line = [estimate_at(i, 3 * i, 0) for i in range(10)]  # a long line of units
    for g in group_estimates(line, max_size=8):
        for a in g:
            for b in g:
                assert math.dist((a.x, a.y), (b.x, b.y)) <= 8


def test_grouping_is_deterministic():
    units = [estimate_at(i, (i * 7) % 30, (i * 11) % 30) for i in range(25)]
    first = [[e.unit.unit_id for e in g] for g in group_estimates(units)]
    again = [[e.unit.unit_id for e in g] for g in group_estimates(list(reversed(units)))]
    assert first == again


# --- on the real replay ----------------------------------------------------------
