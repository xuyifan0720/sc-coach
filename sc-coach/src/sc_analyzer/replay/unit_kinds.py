"""Unit type categories.

sc2reader's own army/worker/building flags are inconsistent across builds (e.g. a
Shield Battery or Thor sometimes comes back as neither), so we keep our own table.
Names are the game's internal unit type names as they appear in replays. Names not
listed here count as "other" so new units after a patch are visible, not dropped.
"""

from __future__ import annotations

from typing import Literal

UnitKind = Literal["worker", "army", "structure", "support", "ignored", "other"]

WORKERS = frozenset({"Probe", "SCV", "Drone", "DroneBurrowed"})

ARMY = frozenset({
    # Protoss
    "Zealot", "Stalker", "Sentry", "Adept", "HighTemplar", "DarkTemplar", "Archon",
    "Observer", "ObserverSiegeMode", "WarpPrism", "WarpPrismPhasing", "Immortal",
    "Colossus", "Disruptor", "Phoenix", "VoidRay", "Oracle", "Tempest", "Carrier",
    "Mothership",
    # Terran
    "Marine", "Marauder", "Reaper", "Ghost", "GhostAlternate", "GhostNova", "Hellion",
    "BattleHellion",
    "WidowMine", "WidowMineBurrowed", "SiegeTank", "SiegeTankSieged", "Cyclone",
    "Thor", "ThorAP", "Viking", "VikingAssault", "Medivac", "Liberator", "LiberatorAG",
    "Raven", "Banshee", "Battlecruiser",
    # Zerg
    "Queen", "QueenBurrowed", "Zergling", "ZerglingBurrowed", "Baneling",
    "BanelingBurrowed", "Roach", "RoachBurrowed", "Ravager", "RavagerBurrowed",
    "Hydralisk", "HydraliskBurrowed", "Lurker", "LurkerBurrowed", "Infestor",
    "InfestorBurrowed", "SwarmHost", "SwarmHostBurrowed", "Ultralisk",
    "UltraliskBurrowed", "Mutalisk", "Corruptor", "BroodLord", "Viper",
})

STRUCTURES = frozenset({
    # Protoss
    "Nexus", "Pylon", "Assimilator", "AssimilatorRich", "Gateway", "WarpGate", "Forge",
    "CyberneticsCore", "PhotonCannon", "ShieldBattery", "TwilightCouncil",
    "RoboticsFacility", "RoboticsBay", "Stargate", "FleetBeacon", "TemplarArchive",
    "DarkShrine",
    # Terran
    "CommandCenter", "CommandCenterFlying", "OrbitalCommand", "OrbitalCommandFlying",
    "PlanetaryFortress", "SupplyDepot", "SupplyDepotLowered", "Refinery",
    "RefineryRich", "Barracks", "BarracksFlying", "BarracksTechLab", "BarracksReactor",
    "EngineeringBay", "Bunker", "MissileTurret", "SensorTower", "GhostAcademy",
    "Factory", "FactoryFlying", "FactoryTechLab", "FactoryReactor", "Armory",
    "Starport", "StarportFlying", "StarportTechLab", "StarportReactor", "FusionCore",
    "TechLab", "Reactor",
    # Zerg
    "Hatchery", "Lair", "Hive", "Extractor", "ExtractorRich", "SpawningPool",
    "EvolutionChamber", "SpineCrawler", "SpineCrawlerUprooted", "SporeCrawler",
    "SporeCrawlerUprooted", "RoachWarren", "BanelingNest", "HydraliskDen",
    "LurkerDen", "InfestationPit", "Spire", "GreaterSpire", "NydusNetwork",
    "NydusWorm", "UltraliskCavern", "CreepTumor", "CreepTumorBurrowed",
    "CreepTumorQueen",
})

TOWNHALLS = frozenset({
    "Nexus", "CommandCenter", "OrbitalCommand", "PlanetaryFortress", "Hatchery", "Lair", "Hive",
})
GAS_BUILDINGS = frozenset({
    "Assimilator", "AssimilatorRich", "Refinery", "RefineryRich", "Extractor", "ExtractorRich",
})

# Supply providers and utility units that aren't fighting army.
SUPPORT = frozenset({
    "Overlord", "OverlordTransport", "Overseer", "OverseerSiegeMode",
})

# Temporary, summoned, cosmetic or in-between units that would clutter counts.
IGNORED = frozenset({
    "MULE", "AutoTurret", "Interceptor", "Locust", "LocustMP", "LocustMPFlying",
    "LocustMPPrecursor", "Broodling", "BroodlingEscort", "AdeptPhaseShift",
    "DisruptorPhased", "KD8Charge", "Nuke", "OracleStasisTrap", "InvisibleTargetDummy",
    "ParasiticBombDummy", "ParasiticBombRelayDummy", "Changeling", "ChangelingZealot",
    "ChangelingMarine", "ChangelingMarineShield", "ChangelingZergling",
    "ChangelingZerglingWings", "Larva", "Egg", "BanelingCocoon", "RavagerCocoon",
    "BroodLordCocoon", "OverseerCocoon", "TransportOverlordCocoon", "LurkerEgg",
})

IGNORED_PREFIXES = ("Beacon",)


def unit_kind(type_name: str) -> UnitKind:
    if type_name in WORKERS:
        return "worker"
    if type_name in ARMY:
        return "army"
    if type_name in STRUCTURES:
        return "structure"
    if type_name in SUPPORT:
        return "support"
    if type_name in IGNORED or type_name.startswith(IGNORED_PREFIXES):
        return "ignored"
    return "other"


# Upgrade names that aren't research: cosmetics (sprays, dances, skins) and the marker
# the GameHeart tournament mod sets when the game starts.
COSMETIC_UPGRADE_PREFIXES = ("Reward", "Spray", "GhostAlternate", "GameHeart")


def is_cosmetic_upgrade(name: str) -> bool:
    return name.startswith(COSMETIC_UPGRADE_PREFIXES)
