"""Approximate unit speeds and reach, used to estimate positions.

Values are in map units, speeds per real second at "Faster" game speed, from
Liquipedia (LotV). TOP_SPEED is the fastest a unit can move with upgrades, stim
or creep, so a radius grown with it is an upper bound. Approximate on purpose:
small errors only change how fast an estimate's radius grows.
"""

from __future__ import annotations

DEFAULT_SPEED = 4.0
FLYING_STRUCTURE_SPEED = 1.4

TOP_SPEED: dict[str, float] = {
    # Workers
    "Probe": 3.94, "SCV": 3.94, "Drone": 4.9, "DroneBurrowed": 0.0,
    # Protoss
    "Zealot": 4.72, "Stalker": 4.13, "Sentry": 3.15, "Adept": 3.5, "HighTemplar": 2.62,
    "DarkTemplar": 3.94, "Archon": 3.94, "Observer": 3.94, "ObserverSiegeMode": 0.0,
    "WarpPrism": 5.36, "WarpPrismPhasing": 0.0, "Immortal": 3.15, "Colossus": 3.15,
    "Disruptor": 3.15, "Phoenix": 5.95, "VoidRay": 4.65, "Oracle": 5.6, "Tempest": 3.15,
    "Carrier": 2.62, "Mothership": 2.62,
    # Terran
    "Marine": 4.72, "Marauder": 4.72, "Reaper": 5.25, "Ghost": 3.94, "GhostAlternate": 3.94,
    "GhostNova": 3.94, "Hellion": 5.95, "BattleHellion": 3.15, "WidowMine": 3.94,
    "WidowMineBurrowed": 0.0, "SiegeTank": 3.15, "SiegeTankSieged": 0.0, "Cyclone": 4.72,
    "Thor": 2.62, "ThorAP": 2.62, "Viking": 3.85, "VikingAssault": 3.15, "Medivac": 5.94,
    "Liberator": 4.72, "LiberatorAG": 0.0, "Raven": 3.85, "Banshee": 5.25, "Battlecruiser": 2.62,
    # Zerg (creep speeds)
    "Queen": 3.5, "QueenBurrowed": 0.0, "Zergling": 8.55, "ZerglingBurrowed": 0.0,
    "Baneling": 5.25, "BanelingBurrowed": 0.0, "Roach": 5.46, "RoachBurrowed": 4.2,
    "Ravager": 5.0, "RavagerBurrowed": 0.0, "Hydralisk": 4.6, "HydraliskBurrowed": 0.0,
    "Lurker": 5.37, "LurkerBurrowed": 0.0, "Infestor": 4.1, "InfestorBurrowed": 4.1,
    "SwarmHost": 4.1, "SwarmHostBurrowed": 0.0, "Ultralisk": 6.1, "UltraliskBurrowed": 0.0,
    "Mutalisk": 5.6, "Corruptor": 4.72, "BroodLord": 1.97, "Viper": 4.13,
    "Overlord": 2.63, "OverlordTransport": 2.63, "Overseer": 3.37, "OverseerSiegeMode": 0.0,
}

# How far from its victim a unit can be when it kills: max of weapon range and the
# range of damaging spells (Storm, Snipe, Bile, ...). Units not listed give no evidence.
REACH: dict[str, float] = {
    "Probe": 1, "SCV": 1, "Drone": 1, "MULE": 1,
    "Zealot": 1, "Stalker": 6, "Sentry": 5, "Adept": 4, "HighTemplar": 9, "DarkTemplar": 1,
    "Archon": 3, "Immortal": 6, "Colossus": 9, "Phoenix": 7, "VoidRay": 6, "Oracle": 4,
    "Tempest": 14, "Mothership": 7, "PhotonCannon": 7,
    "Marine": 5, "Marauder": 6, "Reaper": 5, "Ghost": 10, "GhostAlternate": 10, "GhostNova": 10,
    "Hellion": 5, "BattleHellion": 2, "WidowMineBurrowed": 5, "SiegeTank": 7,
    "SiegeTankSieged": 13, "Cyclone": 7, "Thor": 10, "ThorAP": 11, "Viking": 9,
    "VikingAssault": 6, "Liberator": 5, "LiberatorAG": 13, "Banshee": 6, "Battlecruiser": 6,
    "Bunker": 7, "MissileTurret": 7, "PlanetaryFortress": 7, "AutoTurret": 7,
    "Queen": 7, "Zergling": 1, "Baneling": 2.5, "Roach": 4, "Ravager": 9, "Hydralisk": 7,
    "Lurker": 10, "LurkerBurrowed": 10, "Infestor": 10, "Ultralisk": 2, "Mutalisk": 3,
    "Corruptor": 6, "BroodLord": 10, "Viper": 9, "SpineCrawler": 7, "SporeCrawler": 7,
}

FLYING_STRUCTURES = frozenset({
    "CommandCenterFlying", "OrbitalCommandFlying", "BarracksFlying", "FactoryFlying",
    "StarportFlying",
})
