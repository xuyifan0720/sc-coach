import pytest

from sc_analyzer.replay.unit_kinds import (
    ARMY,
    IGNORED,
    STRUCTURES,
    SUPPORT,
    WORKERS,
    is_cosmetic_upgrade,
    unit_kind,
)


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("Probe", "worker"),
        ("Stalker", "army"),
        ("SiegeTankSieged", "army"),
        ("ShieldBattery", "structure"),
        ("SupplyDepotLowered", "structure"),
        ("Overlord", "support"),
        ("Larva", "ignored"),
        ("MULE", "ignored"),
        ("BeaconArmy", "ignored"),
        ("SomeNewUnit", "other"),
    ],
)
def test_unit_kind(name, kind):
    assert unit_kind(name) == kind


def test_categories_do_not_overlap():
    sets = [WORKERS, ARMY, STRUCTURES, SUPPORT, IGNORED]
    for i, a in enumerate(sets):
        for b in sets[i + 1 :]:
            assert not a & b, a & b


@pytest.mark.parametrize(
    ("name", "cosmetic"),
    [("SprayProtoss", True), ("RewardDanceStalker", True), ("GhostAlternate", True),
     ("GameHeartActive", True), ("WarpGateResearch", False), ("Stimpack", False)],
)
def test_is_cosmetic_upgrade(name, cosmetic):
    assert is_cosmetic_upgrade(name) is cosmetic
