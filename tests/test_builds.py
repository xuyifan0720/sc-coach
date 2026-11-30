"""The build comparison library (sc_analyzer.builds), on made-up builds."""

import ast
from pathlib import Path

import pytest

import sc_analyzer.builds
from sc_analyzer.builds import (
    Build,
    BuildPool,
    BuildTrie,
    Step,
    Token,
    compare_sequences,
    cosine,
    level,
    full_sequence,
    read_builds,
    spending,
    tech_path,
)

COSTS = {
    "Pylon": 100, "Gateway": 150, "Assimilator": 75, "Nexus": 400, "CyberneticsCore": 150, "Forge": 150,
    "Stargate": 300, "TwilightCouncil": 250, "Probe": 50, "Stalker": 175, "BlinkTech": 300, "ShieldBattery": 100,
}
KINDS = {
    "Pylon": "supply", "Assimilator": "gas", "Nexus": "townhall", "Probe": "worker", "Stalker": "unit",
    "BlinkTech": "upgrade", "ShieldBattery": "defense",
}


def tokens(*items: str) -> tuple[Token, ...]:
    return tuple(Token(item, COSTS[item]) for item in items)


def build(*items: str, result: str | None = None, every_s: float = 10, patch: str | None = None) -> Build:
    """A Protoss build with one step every `every_s` seconds."""
    steps = tuple(Step(item, KINDS.get(item, "structure"), COSTS[item], i * every_s) for i, item in enumerate(items))
    return Build("game", "me", "Protoss", "Zerg", steps, result, patch)


OPENING = tokens("Pylon", "Gateway", "Assimilator", "Nexus", "CyberneticsCore", "Assimilator", "Pylon", "Stargate")
TOTAL = sum(t.cost for t in OPENING)  # 1550


def test_same_sequence_is_fully_alike():
    same = compare_sequences(OPENING, OPENING)

    assert (same.similarity, same.cost, same.only_a, same.only_b, same.moved) == (1.0, 0, (), (), ())
    assert compare_sequences((), ()).similarity == 1.0


def test_nothing_in_common_is_not_alike_at_all():
    assert compare_sequences(tokens("Pylon", "Gateway"), tokens("Forge", "Nexus")).similarity == 0.0


def test_an_extra_item_costs_its_resources():
    extra = compare_sequences(OPENING, OPENING + tokens("Stargate"))

    assert extra.cost == 300
    assert extra.only_b == tokens("Stargate") and extra.only_a == ()
    assert extra.similarity == pytest.approx(1 - 300 / (2 * TOTAL + 300))
    # The same, seen from the other side.
    assert compare_sequences(OPENING + tokens("Stargate"), OPENING).cost == 300


def test_a_replaced_item_costs_both():
    with_forge = tokens("Pylon", "Gateway", "Forge")

    assert compare_sequences(with_forge, tokens("Pylon", "Gateway", "Stargate")).cost == 150 + 300
    assert compare_sequences(with_forge, tokens("Pylon", "Gateway", "CyberneticsCore")).cost == 150 + 150


def test_a_moved_item_costs_a_tenth_of_itself_for_each_dearer_item_it_passes():
    # The second Pylon three steps earlier: before the Nexus, the Core and the second Assimilator.
    early_pylon = tokens("Pylon", "Gateway", "Assimilator", "Pylon", "Nexus", "CyberneticsCore", "Assimilator", "Stargate")

    moved = compare_sequences(OPENING, early_pylon)

    # It passed the Nexus and the Core (10 each); the Assimilator is cheaper, so that one moved past it (7.5).
    assert moved.cost == pytest.approx(10 + 10 + 7.5)
    assert [(m.item, m.copy, m.steps) for m in moved.moved] == [("Pylon", 2, -3), ("Assimilator", 2, 1)]
    assert moved.only_a == moved.only_b == ()
    assert moved.cost < compare_sequences(OPENING, OPENING + tokens("Stargate")).cost / 10


def test_a_dear_item_passing_cheap_ones_costs_what_the_cheap_ones_would():
    late = tokens("Pylon", "Gateway", "Assimilator", "CyberneticsCore", "Assimilator", "Pylon", "Nexus", "Stargate")

    moved = compare_sequences(OPENING, late)  # the Nexus three steps later

    assert moved.cost == pytest.approx(0.1 * (150 + 75 + 100))  # not 3 x 40 for the Nexus
    assert {m.item for m in moved.moved} == {"CyberneticsCore", "Assimilator", "Pylon"}


def test_swapped_items_of_equal_cost_share_the_move():
    swapped = compare_sequences(tokens("Gateway", "Forge"), tokens("Forge", "Gateway"))

    assert swapped.cost == pytest.approx(0.1 * 150)
    assert [(m.item, m.steps) for m in swapped.moved] == [("Gateway", 1), ("Forge", -1)]


def test_a_move_never_costs_more_than_the_item():
    pylon_first = tokens("Pylon") + tokens("Gateway") * 15
    pylon_last = tokens("Gateway") * 15 + tokens("Pylon")

    assert compare_sequences(pylon_first, pylon_last).cost == 100


def test_copies_pair_up_in_order():
    two = tokens("Gateway", "Pylon", "Gateway")
    three = tokens("Gateway", "Pylon", "Gateway", "Gateway")

    more = compare_sequences(two, three)

    assert more.only_b == tokens("Gateway") and more.moved == ()


def test_cosine():
    assert cosine({"Probe": 1000, "Stalker": 500}, {"Probe": 2000, "Stalker": 1000}) == pytest.approx(1.0)  # same mix, more of it
    assert cosine({"Probe": 1000}, {"Stalker": 500}) == 0.0
    assert cosine({}, {}) == 1.0 and cosine({}, {"Probe": 50}) == 0.0


def test_full_sequence_keeps_structures_units_and_worker_milestones():
    b = build(
        "Pylon", "Probe", "Probe", "Probe", "Gateway", "Probe", "Stalker", "Pylon", "Stalker",
        "Probe", "Probe", "Probe", "Probe", "BlinkTech",
    )

    assert [(t.item, t.cost) for t in full_sequence(b)] == [
        ("Pylon", 100), ("Gateway", 150), ("Probe 16", 200), ("Stalker", 175), ("Pylon", 100), ("Stalker", 175),
        ("Probe 20", 200), ("BlinkTech", 300),
    ]


def test_units_can_count_in_steps_like_workers():
    b = build("Gateway", "Stalker", "Stalker", "Pylon", "Stalker", "Stalker", "Stalker")

    assert [(t.item, t.cost) for t in full_sequence(b, unit_step=2)] == [
        ("Gateway", 150), ("Stalker 2", 350), ("Pylon", 100), ("Stalker 4", 350),  # the fifth isn't a step yet
    ]


def test_how_many_units_is_a_difference():
    two = build("Pylon", "Gateway", "Stalker", "Stalker")
    four = build("Pylon", "Gateway", "Stalker", "Stalker", "Stalker", "Stalker")

    more = compare_sequences(full_sequence(two), full_sequence(four))

    assert [t.item for t in more.only_b] == ["Stalker", "Stalker"]
    assert more.similarity == pytest.approx(1 - 350 / 1550)
    in_fours = compare_sequences(full_sequence(two, unit_step=4), full_sequence(four, unit_step=4))
    assert in_fours.only_b == (Token("Stalker 4", 700),)


def test_pool_takes_the_unit_step():
    stalkers = build("Pylon", "Gateway", "Stalker", "Stalker", "Stalker", "Stalker", patch="5.0.16")
    pool = BuildPool([stalkers], unit_step=4)

    assert pool.full_sequence(stalkers) == ("Pylon", "Gateway", "Stalker 4")
    assert pool.by_patch()["5.0.16"].full_sequence(stalkers) == ("Pylon", "Gateway", "Stalker 4")  # kept


def test_tech_path_is_first_structures_every_town_hall_and_upgrades():
    b = build(
        "Pylon", "Gateway", "Assimilator", "Nexus", "CyberneticsCore", "Gateway", "ShieldBattery", "Stargate",
        "Nexus", "BlinkTech", "Stargate",
    )

    assert [t.item for t in tech_path(full_sequence(b))] == [
        "Gateway", "Nexus", "CyberneticsCore", "Stargate", "Nexus", "BlinkTech",
    ]


def test_views_stop_at_the_window():
    b = build("Pylon", "Gateway", "Probe", "Nexus", every_s=100)  # at 0:00, 1:40, 3:20, 5:00

    assert [t.item for t in full_sequence(b, window_s=300)] == ["Pylon", "Gateway"]
    assert spending(b, window_s=300) == {"Pylon": 100, "Gateway": 150, "Probe": 50}
    assert spending(b) == {"Pylon": 100, "Gateway": 150, "Probe": 50, "Nexus": 400}


def test_unknown_kind_is_rejected():
    with pytest.raises(ValueError, match="Unknown kind 'building'"):
        Step("Pylon", "building", 100, 0)


def test_trie_counts_games_along_each_path():
    trie = BuildTrie()
    trie.add(["Gateway", "Nexus", "Stargate"], "Win")
    trie.add(["Gateway", "Nexus", "Stargate"], "Loss")
    trie.add(["Gateway", "Nexus", "TwilightCouncil"], "Win")
    trie.add(["Gateway", "Nexus"], None)
    trie.add(["Forge"], "Loss")

    assert list(trie.lines()) == [
        "Gateway  4 games, 2 wins",
        "  Nexus  4 games, 2 wins",
        "    Stargate  2 games, 1 wins",
        "    TwilightCouncil  1 games, 1 wins",
        "Forge  1 games, 0 wins",
    ]
    assert list(trie.lines(min_games=2, max_depth=2)) == ["Gateway  4 games, 2 wins", "  Nexus  4 games, 2 wins"]
    nexus = trie.root.children["Gateway"].children["Nexus"]
    assert (nexus.games, nexus.wins, nexus.losses, nexus.ended) == (4, 2, 1, 1)


def test_trie_walk_stops_where_a_build_leaves_the_tree():
    trie = BuildTrie()
    trie.add(["Gateway", "Nexus", "Stargate"])

    assert [n.item for n in trie.walk(["Gateway", "Nexus", "Forge", "Stargate"])] == ["Gateway", "Nexus"]
    assert trie.walk(["Forge"]) == []


def test_pool_ranks_the_closest_builds_first():
    stargate = build("Pylon", "Gateway", "Nexus", "CyberneticsCore", "Stargate", result="Win")
    stargate_again = build("Pylon", "Gateway", "Nexus", "CyberneticsCore", "Pylon", "Stargate", result="Loss")
    twilight = build("Pylon", "Gateway", "CyberneticsCore", "TwilightCouncil", "BlinkTech", result="Win")
    pool = BuildPool([stargate, stargate_again, twilight])

    first, second = pool.closest(stargate)

    assert (first.build, second.build) == (stargate_again, twilight)
    assert first.overall > second.overall
    assert first.tech.similarity == 1.0  # the same choices in the same order
    assert [t.item for t in second.tech.only_b] == ["TwilightCouncil", "BlinkTech"]
    assert pool.tech_path(twilight) == ("Gateway", "CyberneticsCore", "TwilightCouncil", "BlinkTech")
    assert list(pool.tech_trie().lines(max_depth=1)) == ["Gateway  3 games, 2 wins"]


def test_pool_matches_within_a_patch():
    opening = ("Pylon", "Gateway", "Nexus", "CyberneticsCore", "Stargate")
    on_15, on_16, on_17 = (build(*opening, patch=p) for p in ("5.0.15", "5.0.16", "5.0.17"))
    twilight_on_15 = build("Pylon", "Gateway", "CyberneticsCore", "TwilightCouncil", patch="5.0.15")
    builds = [on_15, on_16, on_17, twilight_on_15]

    apart = BuildPool(builds)
    assert [m.build for m in apart.closest(on_15)] == [twilight_on_15]  # not the same build on another patch
    assert apart.closest(on_16) == []
    assert apart.compare(on_15, on_16).overall == 1.0  # any two can still be compared

    joined = BuildPool(builds, same_patches=[["5.0.15", "5.0.17"]])
    assert [m.build for m in joined.closest(on_15)] == [on_17, twilight_on_15]
    assert [m.build for m in joined.closest(on_17)] == [on_15, twilight_on_15]
    assert (joined.patch_group(on_17), joined.patch_group(on_16)) == ("5.0.15", "5.0.16")
    groups = joined.by_patch()
    assert {g: pool.builds for g, pool in groups.items()} == {"5.0.15": [on_15, on_17, twilight_on_15], "5.0.16": [on_16]}
    assert list(groups) == ["5.0.15", "5.0.16"]  # the most builds first
    assert list(groups["5.0.15"].tech_trie().lines(max_depth=1)) == ["Gateway  3 games, 0 wins"]
    assert [m.build for m in groups["5.0.15"].closest(on_17)] == [on_15, twilight_on_15]  # the mapping is kept


def test_a_patch_listed_more_than_once_counts_where_it_is_first():
    on = {p: build("Pylon", "Gateway", patch=p) for p in ("5.0.14", "5.0.15", "5.0.16", "5.0.17", "5.0.18")}
    pool = BuildPool(
        on.values(),
        same_patches=[["5.0.15", "5.0.17", "5.0.15"], ["5.0.17", "5.0.16", "5.0.18"], ["5.0.15", "5.0.17"], []],
    )

    assert {p: pool.patch_group(b) for p, b in on.items()} == {
        "5.0.14": "5.0.14",  # not listed: on its own
        "5.0.15": "5.0.15",
        "5.0.17": "5.0.15",  # the first list has it, so the second doesn't
        "5.0.16": "5.0.16",  # and the second list's group is named after the first patch it does have
        "5.0.18": "5.0.16",
    }
    assert [m.build for m in pool.closest(on["5.0.17"])] == [on["5.0.15"]]
    assert [m.build for m in pool.closest(on["5.0.16"])] == [on["5.0.18"]]


def test_builds_without_a_patch_are_matched_together():
    a, b = build("Pylon", "Gateway"), build("Pylon", "Gateway", "Nexus")
    pool = BuildPool([a, b, build("Pylon", "Gateway", patch="5.0.16")])

    assert [m.build for m in pool.closest(a)] == [b]
    assert list(pool.by_patch()) == [None, "5.0.16"]


def test_a_longer_run_of_the_same_build_is_the_same_build():
    short = build("Pylon", "Gateway", "Nexus", "CyberneticsCore")
    long = build("Pylon", "Gateway", "Nexus", "CyberneticsCore", "Stargate", "Pylon", "Nexus")
    pool = BuildPool([short, long])

    match = pool.compare(short, long)

    assert match.full.similarity == 1.0 and match.tech.similarity == 1.0


def test_level_drops_only_what_the_shorter_build_never_reached():
    short = tokens("Pylon", "Gateway", "Nexus", "Stargate")
    long = tokens("Pylon", "Gateway", "Nexus", "Pylon", "Stargate", "Forge", "Nexus")

    # The Stargate is past the short build's length but both have it; the extra Pylon is within it.
    assert level(short, long) == (short, tokens("Pylon", "Gateway", "Nexus", "Pylon", "Stargate"))
    assert level(long, short) == (tokens("Pylon", "Gateway", "Nexus", "Pylon", "Stargate"), short)
    assert level(short, short) == (short, short)


def test_read_builds_takes_any_parser(tmp_path):
    def parser(path: Path) -> list[Build]:
        if path.name == "bad":
            raise ValueError("not a replay")
        return [build("Pylon"), build("Gateway")]

    failed = []
    builds = read_builds([tmp_path / "a", tmp_path / "bad", tmp_path / "b"], parser, lambda p, e: failed.append(p.name))

    assert len(builds) == 4 and failed == ["bad"]
    with pytest.raises(ValueError, match="not a replay"):
        read_builds([tmp_path / "bad"], parser)


def test_the_library_stands_alone():
    """It may become its own package: nothing else from sc_analyzer, nothing beyond the standard library."""
    for file in Path(sc_analyzer.builds.__file__).parent.glob("*.py"):
        for node in ast.walk(ast.parse(file.read_text())):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else []
            if isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            for name in names:
                top = name.split(".")[0]
                assert top in ("__future__", "collections", "dataclasses", "math", "pathlib", "re", "typing") or name.startswith(
                    "sc_analyzer.builds"
                ), f"{file.name} imports {name}"
