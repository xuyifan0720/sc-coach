# Matching and searching builds

Two tools find builds:

- `compare_builds` starts from a game: "which of my PvT openings were most like my last game?"
- `search_builds` starts from a description: "pro PvT games with Blink and Robo".

The code is in `src/sc_analyzer/builds/`. The [build search page](analysis.md#build-search-page) uses the same search.

## What counts as a build

A build is every structure, unit, worker and upgrade a player started and didn't cancel, with its resource cost (minerals + gas) and when it was started. The replay index stores builds, so comparing hundreds of games doesn't need the replay files again.

`compare_builds` looks at the first 6:00 of a build in three ways (`builds/views.py`):

| View | What it holds | How it's compared |
|---|---|---|
| **Full sequence** | Everything in order: structures (supply included), units, upgrades, and every 4th worker as a milestone (`Probe 16`, `Probe 20`, counting the 12 a game starts with), which puts the size of the economy into the order | Step by step |
| **Tech path** | Only the choices that define the strategy: the first of each structure type other than supply, gas and defense, every town hall, and the first of each upgrade | Step by step |
| **Spending** | The resources put into each item, every copy counted, in any order | Proportions (cosine similarity) |

## How two builds are compared

`compare_sequences` (`builds/compare.py`) compares two sequences by what they contain and the order of what they share. Copies pair up in order: the second Gateway of one build with the second Gateway of the other.

- **Something only one build has** costs its resource cost. A second Stargate is a bigger difference than a second Pylon.
- **Two shared items in opposite order** cost 10% of the cheaper one, which is counted as having moved past the other. An item that passes several others pays 10% for each, up to its own cost. A moved item spends the same resources at another point, so a move costs much less than an extra item.

**Similarity** is 1 minus the cost of the differences divided by the cost of everything in both sequences. Two identical sequences score 1, and two sequences with nothing in common score 0.

**A faster player isn't penalized.** In 6:00 a faster player gets further into the same build. Before comparing, the longer sequence drops its steps past the length of the shorter one that the shorter one doesn't have at all. Cutting both to the same length would also drop a shared step when one player fits a cheap extra step in before it.

**The overall score** combines the three views: 0.4 × full sequence + 0.4 × tech path + 0.2 × spending.

**Clock time and supply play no part.** A slower run of the same build scores 1. This is deliberate: the point is to find, say, a pro game with the same idea and better execution, and that comparison always has a timing gap, so a gap says nothing about whether the ideas match. Similarity measures the idea (what was made, in what order). Compare timings afterwards with `get_build_order`, snapshots or screenshots.

## Which builds get compared

- **Same matchup.** By default the target's matchup, or another one with `race` and `opponent_race`. From each replay the tool takes the build of whoever played that matchup, so player order doesn't matter. In a mirror matchup without `players`, it takes your build if you played the game, and otherwise both builds.
- **1v1 games only.**
- **Same patch.** Research times and costs change between patches, so the same build can come out in a different order. Patches that play the same can be grouped in `~/.config/sc_analyzer/config.toml`:

  ```toml
  [patches]
  same = [["5.0.15", "5.0.17"]]
  ```

- **Long enough.** Games that ended before 6:00 are left out. A target game that ended sooner is compared up to its end.

The response lists the left-out games and why. It also gives `pool.median_similarity`, how a typical build in the pool scores against the target: a match's similarity means more next to that number. For each match it lists what only the target has, what only the match has, and what the match made earlier or later in the order (`Forge 3 earlier`: three places earlier).

## Searching by description

`search_builds` (`builds/search.py`) ranks builds by a few terms, using TF-IDF adapted to build orders.

**Terms.** A term is an item, plus which copy of it if that matters, spelled as the game spells it:

- `BlinkTech` or `RoboticsFacility`: the first one.
- `Gateway 4`: the fourth Gateway.
- `Probe 20`: the 20th worker, counting the 12 a game starts with.
- `Nexus 1`: the first expansion. Town halls count only the ones built.

A build has a term once it made that copy within the search window.

**How early (TF).** The build is read as a series of prefixes ending every 10 s up to the end of the window (0:10, 0:20, …). A term counts once for each prefix it's in, so earlier counts more. In a 6:00 window, an item made at 0:20 counts 35, at 0:40 counts 33, and at 5:55 counts 1. Each count is divided by the largest count of that term among the builds, so each term gives 0 to 1.

**How rare (IDF).** A term most builds have says little about which build is meant. Each term is weighted by `ln((1 + builds) / (1 + builds with the term)) + 1`.

**Term order.** The i-th term weighs 1/i, so the first term matters most. "blink robo" and "robo blink" favor different builds: roughly, the ones that made the first-named item sooner.

**Score.** The weighted sum over the terms, divided by the most it could be. A build that has every term as early as any build has it scores 1.

**Window.** Unless `until` is given, the window fits the query. For each term, the tool takes the 75th percentile of when the builds that have it made it (looking at most 10:00 in). The window ends at the next 30 s after the latest of these. "1 gate expand" is searched over about 2:00 and a Carrier build over up to 10:00, so a slow opening doesn't lose to builds that only got its items late.

**Misspellings.** A term no build has is reported with the items the builds do have, so a misspelled name can be fixed.

## Opening tree

`BuildPool.tech_trie()` (`builds/trie.py`) groups builds by their tech paths into a prefix tree, like an opening book. Each node counts the games that got there and how they ended. It needs exact matches, so it suits short sequences like tech paths. `scripts/build_similarity.py` prints it for a folder of replays.
