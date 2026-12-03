"""Index of position evidence per unit.

Combines evidence collected while parsing with evidence that follows from unit
lifespans: where a unit was created and died, and that a killer was within its
reach of the victim when it died.
"""

from __future__ import annotations

from collections import defaultdict

from sc_analyzer.replay.model import ParsedReplay, PositionEvidence
from sc_analyzer.replay.unit_stats import REACH

# How far off each kind of exact evidence can be (map units).
CREATED_RADIUS = 1.5
DIED_RADIUS = 1.0


def build_position_index(replay: ParsedReplay) -> dict[int, tuple[PositionEvidence, ...]]:
    by_unit: dict[int, list[PositionEvidence]] = defaultdict(list)
    for e in replay.evidence:
        by_unit[e.unit_id].append(e)

    units = replay.units_by_id
    for u in replay.units:
        if u.start_pos is not None:
            by_unit[u.unit_id].append(
                PositionEvidence(u.unit_id, u.started_loop, *u.start_pos, CREATED_RADIUS, "created")
            )
        if u.died_loop is None or u.death_pos is None:
            continue
        by_unit[u.unit_id].append(
            PositionEvidence(u.unit_id, u.died_loop, *u.death_pos, DIED_RADIUS, "died")
        )
        killer = units.get(u.killer_unit_id) if u.killer_unit_id is not None else None
        # A killer can die on the same loop (e.g. a Baneling), so only check it existed.
        if killer is not None and killer.started_loop <= u.died_loop:
            reach = REACH.get(killer.type_at(u.died_loop))
            if reach is not None:
                by_unit[killer.unit_id].append(
                    PositionEvidence(killer.unit_id, u.died_loop, *u.death_pos, reach + 1, "killer")
                )

    return {uid: tuple(sorted(evs, key=lambda e: (e.loop, e.radius))) for uid, evs in by_unit.items()}
