"""Searching builds by keywords: sc_analyzer.builds.search."""

import pytest

from sc_analyzer.builds import Build, Step
from sc_analyzer.builds.search import SCAN_S, Term, fitted_window, parse_term, search, term_times


def timed(*steps: tuple[str, float], name: str = "game") -> Build:
    """A Protoss build from (item, seconds) pairs; 'Probe' is a worker, 'BlinkTech' an upgrade."""
    kinds = {"Probe": "worker", "BlinkTech": "upgrade", "Stalker": "unit"}
    return Build(name, "me", "Protoss", "Terran", tuple(Step(i, kinds.get(i, "structure"), 100, s) for i, s in steps))


def terms(*texts: str) -> list[Term]:
    return [parse_term(t) for t in texts]


def ranked(builds: list[Build], *texts: str) -> list[str]:
    return [h.build.replay for h in search(builds, terms(*texts)).hits]


def test_a_term_is_an_item_and_which_one():
    assert parse_term("Gateway 4") == Term("Gateway", 4)
    assert parse_term(" Robotics Facility ") == Term("RoboticsFacility", 1)
    assert str(Term("Gateway", 4)) == "Gateway 4" and str(Term("BlinkTech", 1)) == "BlinkTech"
    with pytest.raises(ValueError, match="Empty"):
        parse_term("  ")
    with pytest.raises(ValueError, match="count from 1"):
        parse_term("Gateway 0")


def test_copies_are_numbered_and_workers_count_the_starting_ones():
    b = Build(
        "game", "me", "Protoss", "Terran",
        (
            Step("Gateway", "structure", 150, 40),
            Step("Probe", "worker", 50, 50, count=2),
            Step("Gateway", "structure", 150, 90),
            Step("Nexus", "townhall", 400, 100),
            Step("Gateway", "structure", 150, 400),  # after the window
        ),
    )

    assert term_times(b, window_s=360) == {
        ("gateway", 1): 40, ("probe", 13): 50, ("probe", 14): 50, ("gateway", 2): 90, ("nexus", 1): 100,
    }


def test_earlier_scores_higher_and_the_earliest_scores_1():
    builds = [timed(("TwilightCouncil", 200), name="late"), timed(("TwilightCouncil", 150), name="early")]

    result = search(builds, terms("TwilightCouncil"))

    assert [(h.build.replay, h.times) for h in result.hits] == [("early", (150,)), ("late", (200,))]
    assert result.hits[0].score == 1.0 and 0 < result.hits[1].score < 1.0
    assert result.builds_with == (2,)


def test_a_rare_term_weighs_more_than_a_common_one():
    builds = [timed(("Gateway", 40), ("RoboticsFacility", 200), name=f"robo{i}") for i in range(7)]
    builds.append(timed(("Gateway", 40), ("DarkShrine", 200), name="dark_shrine"))

    # Listed second, so it weighs half by place, but only one build of eight has it.
    assert ranked(builds, "RoboticsFacility", "DarkShrine")[0] == "dark_shrine"
    # Among a few builds rarity can't make up for being named second.
    assert ranked(builds[-2:], "RoboticsFacility", "DarkShrine")[0] == "robo6"


def test_the_term_named_first_weighs_most():
    blink_first = timed(("TwilightCouncil", 150), ("BlinkTech", 250), ("RoboticsFacility", 300), name="blink_first")
    robo_first = timed(("RoboticsFacility", 150), ("TwilightCouncil", 200), ("BlinkTech", 300), name="robo_first")

    assert ranked([robo_first, blink_first], "BlinkTech", "RoboticsFacility") == ["blink_first", "robo_first"]
    assert ranked([blink_first, robo_first], "RoboticsFacility", "BlinkTech") == ["robo_first", "blink_first"]


def test_how_many_is_part_of_the_term():
    two_gates = timed(("Gateway", 40), ("Gateway", 120), name="two")
    four_gates = timed(("Gateway", 60), ("Gateway", 130), ("Gateway", 200), ("Gateway", 210), name="four")

    result = search([two_gates, four_gates], terms("Gateway 4"))

    assert [h.build.replay for h in result.hits] == ["four"]  # a build without any term isn't a hit
    assert result.hits[0].times == (210,)


def test_a_repeated_term_counts_once_and_a_term_no_build_has_scores_nothing():
    builds = [timed(("Stargate", 150), name="stargate")]

    result = search(builds, terms("Stargate", "stargate", "Carrier"))

    assert result.terms == (Term("Stargate", 1), Term("Carrier", 1))
    assert result.builds_with == (1, 0)
    assert result.hits[0].score == 1.0  # as good as these builds allow
    assert result.hits[0].times == (150, None)


def test_only_the_window_is_searched():
    builds = [timed(("DarkShrine", 400), name="late")]

    assert search(builds, terms("DarkShrine"), window_s=360).hits == ()
    assert len(search(builds, terms("DarkShrine"), window_s=420).hits) == 1


def test_the_window_fits_the_terms():
    one_gate = [timed(("Gateway", 40), ("Nexus", 100 + i), ("Stargate", 300), name=f"one_gate{i}") for i in range(3)]
    two_gate = timed(("Gateway", 40), ("Gateway", 90), ("Nexus", 130), ("Stargate", 320), name="two_gate")
    carrier = timed(("Gateway", 40), ("Nexus", 100), ("Stargate", 300), ("FleetBeacon", 500), name="carrier")
    builds = [*one_gate, two_gate, carrier]

    opening = search(builds, terms("Gateway", "Nexus 1"))
    # Nexus 1 at 1:40-1:42 in four builds and 2:10 in one: the 75th percentile is 1:42.
    assert opening.window_s == 120
    assert [h.build.replay for h in opening.hits][-1] == "two_gate"
    assert opening.hits[-1].times == (40, None)  # its Nexus is after the window
    assert search(builds, terms("Stargate", "FleetBeacon")).window_s == 510
    assert search(builds, terms("Stargate", "Carrier")).window_s == 330  # no Carrier anywhere: left out
    assert search(builds, terms("Carrier")).window_s == SCAN_S
    assert search(builds, terms("Nexus 1"), window_s=60).window_s == 60  # given: as given


def test_the_fitted_window_takes_the_latest_terms_75th_percentile():
    assert fitted_window([[10, 200], [20, None], [30, None], [40, None]]) == 210  # the later term, though rare
    assert fitted_window([[10], [20], [30], [100]]) == 60  # 75th percentile of 4: the 3rd
    assert fitted_window([[30]]) == 60  # past a round time: the next one
    assert fitted_window([[599]]) == SCAN_S
    assert fitted_window([[None]]) == fitted_window([]) == SCAN_S
