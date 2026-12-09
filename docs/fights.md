# Fights, harassment and unit positions

A replay doesn't store the game; it stores player inputs, and the engine replays them. What the file does record exactly comes from its tracker events:

- When each unit was born and when it died, with positions.
- Who killed it.
- Morphs, structure placement and upgrades.
- Per-player stats about every 7 s.

Units that dealt or took damage get a position about every 10.7 s. Idle or moving units don't, and HP, energy and vision aren't recorded at all. Everything on this page is built from those events, without running StarCraft II. (On Windows, `process_replay` records exact unit states instead; see [Recording and rendering replays](starcraft.md#recording-and-rendering-replays-windows).)

The code is in `src/sc_analyzer/analysis/`.

## Losses

A **loss** is a unit killed by the enemy (`losses.py`). Deaths without a killer are morphs: Larva into eggs, Drones into buildings, High Templar into an Archon. Deaths credited to the unit's own player are MULEs and grenades expiring, or Sentry hallucinations ending. Neither kind counts as a loss, and hallucinations never count.

A loss's **value** is its minerals + gas. Summed over a game, these values match Blizzard's own `resources_lost`: the median ratio is 1.01, and 80% of 82 player-games fall within 0.94–1.06.

## Grouping deaths into events

Fights and harassment both group deaths by **time and place**. Two deaths are linked if they're close enough in both, and a chain of linked deaths forms one event, so a fight that moves across the map stays one event.

This was chosen over spotting spikes in losses per time bin, for two reasons: two fights at the same time in different places stay separate, and there's no bin size to tune.

## Engagements

`get_engagements` (`engagements.py`) groups army and structure deaths (workers are left to harassment):

- **Linked** within 10 s and 15 map units.
- **Kept** if at least 1,000 resources' worth died (`min_value`).
- **Peak:** the 5 s inside the fight in which the most value died.
- **Kind:**
  - *base attack*: at least half the value lost was structures.
  - *army fight*: each side lost at least 10% of the value as army.
  - *one-sided*: anything else.
- **Per side:**
  - Units lost, army and structure value lost.
  - Army value from the stats sample just before the fight and the first sample after.
  - The army units **involved**: units with evidence (a combat position, a kill, a death) within 10 map units of the fight, from 5 s before it started until it ended. This is a lower bound, because a unit that never shot or got hit leaves no trace.

The summary also gives the losses that happened outside the listed fights.

## Harassment

`get_harassment` (`harassment.py`) groups one player's worker deaths:

- **Linked** within 20 s and 15 map units, because harassment trickles in: a mine drop, an Oracle, Hellions running by.
- **Kept** if at least 3 workers died (`min_workers`) **within 25 map units of one of the victim's town halls**. Workers dying far from home were pulled into an attack (an SCV pull, a worker rush) or were scouting. Workers that die in a big army fight at a base show up here too.
- **Reported:**
  - Victim and attacker.
  - Workers lost and what killed them.
  - The nearest town hall.
  - Workers before and after, from the stats samples.
  - The attacking army units the victim killed during the event or within 10 s after.

## Unit positions

`get_unit_positions` (`positions.py`) estimates where units were at any moment. Each estimate comes with a radius it promises to be within.

**Evidence** is collected per unit while parsing:

| Evidence | Radius |
|---|---|
| Created, at its birth position | 1.5 |
| Died, at its death position | 1.0 |
| Combat position sample (rounded to whole map units) | 1.5 |
| The worker that started a structure, at the structure (matched through its Build command and selection) | 3.5 |
| The killer, within its weapon reach of the victim | reach + 1 |
| A Terran building landing | 1.5 |

**Estimate.** For a moment, take the nearest evidence before and after it. Each one's radius grows by the unit's top speed × the time gap, as if the unit moved at full speed the whole time. The estimate uses whichever of the two is tighter. A unit that can change form is assumed to move at its fastest form's speed: a sieged tank can unsiege and drive away. Structures that never lifted off are where they were built.

**Confidence** comes from the radius: *high* up to 3 map units, *medium* up to 10, *low* up to 25, and *unknown* beyond that, in which case the tool reports when the unit was last seen.

**Groups.** Estimates of the same confidence are grouped greedily so that no two members are more than 8 map units apart. The tool repeatedly takes the unit with the most others within 4 as a seed, puts everything within 4 of it in a group, and goes on with what's left. Same replay, same answer.

**Accuracy:** each combat sample was hidden in turn and estimated from the rest (30 replays, 19.6k samples).

- The promised radius held 96–98% of the time at every confidence level.
- Median error: 0.0 map units at *high*, 2.2 at *medium*, 6.0 at *low* and 13.6 at *unknown*.
- 76% of hidden samples landed in *unknown*. The test is pessimistic, because hiding a sample removes the nearest evidence.

Tried and dropped:

- Blink target points: the radius held only 74% of the time.
- Interpolating between two pieces of evidence: the median gap is 43 s, and it gave no gain.

Not tried yet: dead reckoning from move commands, the camera position, and pathing.
